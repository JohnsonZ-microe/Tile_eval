"""Strict evidence contract for matched GPU/NPU dependency graphs."""
import hashlib
import json
import math
from collections import Counter
from scheduler import Graph, positive

CONTROL_US = (0, 1, 2, 5, 10, 20, 50)
CONTEXTS = (512, 2048, 8192)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


def binding(row, context, scenario):
    s = row['scenarios'][scenario]
    result = dict(model=row['model'], batch=row['batch'], initial_context=context,
                decode_steps=128, model_metadata_sha256=fingerprint(row['metadata']),
                route_sha256=fingerprint([[{k: w[k] for k in ('cls','expert','tokens','chunk')} for w in v['worklist']] for v in s['visits']]),
                mapping_sha256=fingerprint([v['mapping'] for v in s['visits']]),
                gpu_precision='bfloat16', npu_formats=row['metadata']['chip_formats'],
                bias=s['bias'], partition='AF-FFN-ONLY-001', route_policy='synthetic_uniform_seed_1')
    if 'format_config_id' in row:
        result['format_config_id']=row['format_config_id']
    return result


def validate_gpu(evidence, expected, visits):
    if 'format_reuse' in evidence:
        from format_reuse import validate_reuse
        validate_reuse(evidence, visits)
    if evidence.get('schema') == 2:
        normalized, expanded, _ = expand_profiles(evidence, visits)
        validate_gpu(normalized, expected, expanded)
        return evidence
    if evidence.get('schema') != 1 or evidence.get('binding') != expected:
        raise ValueError('GPU/NPU binding mismatch: model, shape, precision, context, routing or mapping')
    if evidence.get('measurement_kind') != 'isolated_layer_wall' or evidence.get('instrumentation') != 'none':
        raise ValueError('prediction requires independent wall measurements, not profiler aggregates')
    if not evidence.get('implementation_sha256') or not evidence.get('source_sha256'):
        raise ValueError('missing implementation/source fingerprint')
    if evidence.get('gpu_exclusive') is not True:
        raise ValueError('GPU competition invalidates timing')
    if evidence.get('context_policy') != '128_actual_decode_positions':
        raise ValueError('context positions must be measured, not copied from another context')
    if 'hardware' in evidence:
        if not evidence['hardware'].get('gpu_uuid') or evidence['hardware'].get('gpu_busy') is not False:
            raise ValueError('missing selected-device qualification')
        stability=evidence.get('stability',{})
        samples=stability.get('repeat_ms',[])
        if len(samples)!=5 or any(not math.isfinite(x) or x<=0 for x in samples):
            raise ValueError('five positive independent repeats required')
        import statistics
        actual_cv=statistics.stdev(samples)/statistics.mean(samples)
        if actual_cv>0.05 or abs(actual_cv-stability.get('cv',-1))>1e-9:
            raise ValueError('unstable or inconsistent repeats')
        if not evidence.get('adapter_manifest',{}).get('config_source',{}).get('sha256'):
            raise ValueError('missing official config provenance')
    for field in ('prefix_ms', 'suffix_ms'):
        positive(evidence[field], field, zero=True)
    records = evidence['visits']
    if len(records) != len(visits):
        raise ValueError('visit count mismatch')
    sequence=evidence.get('execution_order')
    if not isinstance(sequence,list) or any(type(i) is not int or not 0<=i<len(visits) for i in sequence):
        raise ValueError('explicit layer/visit execution order required')
    if Counter(sequence)!=Counter({i:v['layer_count'] for i,v in enumerate(visits)}):
        raise ValueError('execution order does not cover every layer visit')
    for measured, visit in zip(records, visits):
        if measured['kind'] != visit['kind'] or measured['layer_count'] != visit['layer_count']:
            raise ValueError('visit identity mismatch')
        for field in ('gpu_before_ms','gpu_ffn_ms','gpu_after_ms','pack_ms','d2h_ms','h2d_ms','unpack_combine_ms'):
            positive(measured[field], field, zero=True)
        # Zero is only legitimate for an explicitly absent operation.
        for field in ('gpu_before_ms','gpu_ffn_ms','gpu_after_ms','pack_ms','d2h_ms','h2d_ms','unpack_combine_ms','prefix_ms','suffix_ms'):
            owner = evidence if field in ('prefix_ms', 'suffix_ms') else measured
            if owner[field] == 0 and field not in owner.get('not_required', []):
                raise ValueError('unexplained zero: ' + field)
        if measured['gpu_ffn_ms'] <= 0 or measured['d2h_ms'] <= 0 or measured['h2d_ms'] <= 0:
            raise ValueError('FFN and host copies require positive actual measurements')
    return evidence


def expand_profiles(evidence, visits):
    """Resolve measured GPU layer profiles independently of NPU visit classes."""
    profiles=evidence.get('profiles',[]);layers=evidence.get('layer_sequence',[])
    if not profiles or not layers or any(not isinstance(x,list) or not x for x in layers):
        raise ValueError('explicit physical layer sequence required')
    order=[i for layer in layers for i in layer]
    if any(type(i) is not int or not 0<=i<len(profiles) for i in order):raise ValueError('invalid profile index')
    counts=Counter(order);refs=[];expanded=[];records=[]
    for i,p in enumerate(profiles):
        ref=p.get('visit_index')
        if type(ref) is not int or not 0<=ref<len(visits):raise ValueError('invalid NPU visit reference')
        if not p.get('layer_type') or not counts[i]:raise ValueError('unbound layer profile')
        refs.append(ref);expanded.append(dict(visits[ref],layer_count=counts[i]))
        records.append(dict(p,kind=visits[ref]['kind'],layer_count=counts[i]))
    if Counter(refs[i] for i in order)!=Counter({i:v['layer_count'] for i,v in enumerate(visits)}):
        raise ValueError('physical layers do not conserve NPU visits')
    config=evidence.get('adapter_manifest',{}).get('config',{})
    config=config.get('text_config',config)
    if config.get('num_hidden_layers')!=len(layers):raise ValueError('physical layer count mismatch')
    for layer in layers:
        # Multi-visit FFN layers must not duplicate attention/norm/residual.
        for i in layer[1:]:
            if profiles[i]['gpu_before_ms']!=0 or 'gpu_before_ms' not in profiles[i].get('not_required',[]):raise ValueError('duplicated retained layer prefix')
        for i in layer[:-1]:
            if profiles[i]['gpu_after_ms']!=0 or 'gpu_after_ms' not in profiles[i].get('not_required',[]):raise ValueError('duplicated retained layer suffix')
    normalized=dict(evidence,schema=1,visits=records,execution_order=order)
    if 'format_reuse' in normalized:
        from format_reuse import validate_reuse
        validate_reuse(evidence,visits)
        normalized.pop('format_reuse')
    return normalized,expanded,refs


def formal_wall(evidence, expected):
    if not evidence:
        return None
    if evidence.get('binding') != expected or evidence.get('instrumentation') != 'none' or evidence.get('steps_per_repeat') != 128 or evidence.get('gpu_exclusive') is not True:
        raise ValueError('invalid formal wall provenance')
    samples = evidence.get('raw_repeat_ms', [])
    if len(samples) != 5:
        raise ValueError('formal wall requires five repetitions')
    for value in samples:
        positive(value, 'wall sample')
    return dict(mean_ms=sum(samples)/5, min_ms=min(samples), max_ms=max(samples), raw_repeat_ms=samples,
                source_sha256=evidence['source_sha256'], steps_per_repeat=128, instrumentation='none')


def compose(evidence, expected, visits, transports, control_us):
    if evidence.get('schema') == 2:
        validate_gpu(evidence,expected,visits)
        normalized,expanded,refs=expand_profiles(evidence,visits)
        return compose(normalized,expected,expanded,[transports[i] for i in refs],control_us)
    validate_gpu(evidence, expected, visits)
    positive(control_us, 'control_us', zero=True)
    if len(transports) != len(visits):
        raise ValueError('transport visit count mismatch')
    baseline, af = Graph(), Graph()
    base_tail = baseline.add('prefix', 'gpu_retained', evidence['prefix_ms'], resource='gpu')
    af_tail = af.add('prefix', 'gpu_retained', evidence['prefix_ms'], resource='gpu')
    for layer,index in enumerate(evidence['execution_order']):
            v,m,transport=visits[index],evidence['visits'][index],transports[index]
            prefix = f'v{index}-l{layer}'
            for field in ('gpu_before_ms','gpu_ffn_ms','gpu_after_ms'):
                base_tail = baseline.add(prefix+field, 'gpu_ffn' if field=='gpu_ffn_ms' else 'gpu_retained', m[field], [base_tail], 'gpu')
            for field, category in [('gpu_before_ms','gpu_retained'),('pack_ms','conversion'),('d2h_ms','host_copy')]:
                af_tail = af.add(prefix+field, category, m[field], [af_tail], 'gpu')
            af_tail = af.add(prefix+'control', 'control', control_us/1000, [af_tail], 'host_control')
            origin = af.by_id[af_tail]['end_ms']
            for node in transport['nodes']:
                deps = [prefix+n for n in node['deps']] or [af_tail]
                af.add(prefix+node['id'], node['category'], node['duration_ms'], deps,
                       resource=node['resource'], start=origin+node['start_ms'])
            ends = [prefix+n['id'] for n in transport['nodes']]
            af_tail = af.add(prefix+'join', 'synchronization_wait', 0, ends)
            for field, category in [('h2d_ms','host_copy'),('unpack_combine_ms','conversion'),('gpu_after_ms','gpu_retained')]:
                af_tail = af.add(prefix+field, category, m[field], [af_tail], 'gpu')
    baseline.add('suffix', 'gpu_retained', evidence['suffix_ms'], [base_tail], 'gpu')
    af.add('suffix', 'gpu_retained', evidence['suffix_ms'], [af_tail], 'gpu')
    base_result, af_result = baseline.result(), af.result()
    gpu_ms, af_ms = base_result['duration_ms'], af_result['duration_ms']
    count = sum(v['layer_count'] for v in visits)
    zero_ms = af_ms-count*control_us/1000
    margin = (gpu_ms-zero_ms)*1000/count
    return dict(control_us=control_us, optimistic_boundary=control_us==0,
                gpu_predicted_tpot_ms=gpu_ms, af_predicted_tpot_ms=af_ms,
                speedup=gpu_ms/af_ms, delta_ms=gpu_ms-af_ms,
                af_tokens_s=expected['batch']*1000/af_ms, gpu_tokens_s=expected['batch']*1000/gpu_ms,
                break_even_control_us=margin if margin>=0 else None,
                break_even_status='reachable' if margin>=0 else 'slower_even_at_zero_control',
                critical_breakdown_ms=af_result['critical_breakdown_ms'], timeline=af_result,
                gpu_baseline_graph=base_result)
