"""Create immutable 207-case AF evidence snapshot; never impute missing GPU timings."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from composition import binding, fingerprint, compose, formal_wall, CONTROL_US, CONTEXTS
from scheduler import visit_transport

ROOT = Path(__file__).resolve().parents[2]


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--npu-source', type=Path, default=ROOT/'reports/npu-generic/20261102-all-presets-b1-b4-b20')
    ap.add_argument('--gpu-evidence', type=Path)
    ap.add_argument('--coverage', type=Path, help='per-model reviewed blockers')
    ap.add_argument('--transport-cache', type=Path, help='existing immutable snapshot from the exact same NPU source and scheduler')
    ap.add_argument('--preflight', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    if args.output.exists():
        ap.error('output must be a new directory')
    source = args.npu_source/'results.json'
    rows = json.loads(source.read_text(encoding='utf-8'))
    gpu_records = json.loads(args.gpu_evidence.read_text(encoding='utf-8')) if args.gpu_evidence else []
    keys = [fingerprint(e['binding']) for e in gpu_records]
    if len(set(keys)) != len(keys):
        raise ValueError('duplicate GPU evidence binding')
    gpu = dict(zip(keys, gpu_records))
    preflight = json.loads(args.preflight.read_text(encoding='utf-8'))
    coverage = json.loads(args.coverage.read_text(encoding='utf-8')) if args.coverage else {}
    for evidence in gpu_records:
        if evidence.get('hardware',{}).get('gpu_uuid') != preflight.get('gpu_uuid'):
            raise ValueError('mixed or unidentified GPU platforms')
    output, transports, jobs, consumed = [], {}, [], set()
    if args.transport_cache:
        cached=json.loads((args.transport_cache/'manifest.json').read_text(encoding='utf-8'))
        expected_files=[source,Path(__file__).parent/'scheduler.py',Path(__file__).parents[1]/'rev4/drain_leaf_timing.py']
        frozen={str(Path(x['path']).resolve()):x['sha256'] for x in cached['sources']}
        # Legacy cache manifests included scheduler but not the imported leaf source.
        # Require the NPU manifest too: it freezes imported leaf/tree source hashes.
        expected_files=[source,args.npu_source/'manifest.json',Path(__file__).parent/'scheduler.py']
        for p in expected_files:
            if frozen.get(str(p.resolve()))!=hashlib.sha256(p.read_bytes()).hexdigest():raise ValueError('transport cache source mismatch: '+str(p))
        cache_path=args.transport_cache/'transports.json'
        transports=json.loads(cache_path.read_text(encoding='utf-8'))
    for row in rows:
        print(row['model'], row['batch'], flush=True)
        scenarios = []
        for si, scenario in enumerate(row['scenarios']):
            refs = {}
            for mhz in (1000, 800):
                refs[str(mhz)] = []
                for visit in scenario['visits']:
                    key = fingerprint(dict(visit=visit, batch=row['batch'], mhz=mhz))
                    if key not in transports:
                        transports[key] = visit_transport(visit, row['batch'], mhz)
                    refs[str(mhz)].append(key)
            scenarios.append(dict(bias=scenario['bias'], transport_refs=refs,
                                  npu_resident_cycles=scenario['all_layers_npu_cycles'],
                                  visit_count=sum(v['layer_count'] for v in scenario['visits']),
                                  dedicated_pipeline_chips=scenario['dedicated_pipeline_chips']))
        for context in CONTEXTS:
            variants = []
            for si, scenario in enumerate(row['scenarios']):
                expected = binding(row, context, si)
                key = fingerprint(expected)
                job = dict(binding=expected, binding_sha256=key, status='pending_gpu_measurements',
                           stimulus_worklists=[v['worklist'] for v in scenario['visits']],
                           visit_requirements=[dict(kind=v['kind'], layer_count=v['layer_count'], mapping=v['mapping']) for v in scenario['visits']])
                jobs.append(job)
                measurements = gpu.get(key)
                reason = ['缺少与模型、精度、路由和上下文匹配的独立 GPU 层测量及 pinned-buffer 拷贝测量。',
                          '该模型的 GPU 采集适配器尚未完成核验；需要真实 attention/KV、路由与数据转换实现。',
                          '历史 H4096/I12288/32层诊断不匹配本评估预设，不能移植其 TPOT 或耗时。']
                if preflight.get('gpu_busy'):
                    reason.append('采集检查时所选 GPU 不满足独占条件；未接纳竞争计时数据。')
                if row['model'] in coverage:
                    reason = coverage[row['model']]['reasons']
                if key in coverage:
                    reason = coverage[key]['reasons']
                formal = None
                predictions = []
                if measurements:
                    consumed.add(key)
                    formal = formal_wall(measurements.get('formal_wall'), expected)
                    for mhz in (1000, 800):
                        local_transports = [transports[k] for k in scenarios[si]['transport_refs'][str(mhz)]]
                        for overhead in CONTROL_US:
                            result = compose(measurements, expected, scenario['visits'], local_transports, overhead)
                            result['mhz'] = mhz
                            result['baseline_error_percent'] = (result['gpu_predicted_tpot_ms']/formal['mean_ms']-1)*100 if formal else None
                            predictions.append(result)
                    job['status'] = 'predicted'
                    reason = []
                variants.append(dict(**scenarios[si], binding=expected, binding_sha256=key,
                                     status='predicted' if predictions else 'pending_gpu_measurements',
                                     missing_reasons=reason, formal_wall=formal, predictions=predictions,
                                     gpu_evidence=({k:measurements.get(k) for k in ('hardware','adapter_manifest','stability','source_sha256','implementation_sha256')} if measurements else None)))
            output.append(dict(model=row['model'], batch=row['batch'], initial_context=context,
                               warnings=row['warnings'], variants=variants))
    if set(gpu)-consumed:
        raise ValueError('unmatched GPU evidence; refusing silent omission')
    assert len(output)==len(rows)*len(CONTEXTS)
    args.output.mkdir(parents=True, exist_ok=False)
    files = [source, args.npu_source/'manifest.json', args.preflight,
             *sorted(Path(__file__).parent.glob('*.py')), ROOT/'docs/specs/af-composition.md']
    if args.gpu_evidence:
        files.append(args.gpu_evidence)
    if args.coverage:files.append(args.coverage)
    if args.transport_cache:files.extend([args.transport_cache/'manifest.json',args.transport_cache/'transports.json'])
    manifest = dict(schema=1, spec='AF-COMPOSITION-001 revision 2', timestamp=datetime.now(timezone.utc).isoformat(),
                    sources=[dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in files],
                    assumptions=dict(bandwidth_bytes_s_per_direction=3.15e9, topology='shared_gen3_x4_full_duplex',
                                     control_us=list(CONTROL_US), clocks_mhz=[1000,800],
                                     precision_claim='mixed precision scenario; no iso-quality claim',
                                     npu_spec='NPU-GENERIC-CYCLES-001 revision 1',
                                     semantics='conditional generic ACT/VACC; not RTL validation'),
                    preflight=preflight)
    checks = dict(cases=len(output), models=len({r['model'] for r in output}), predicted_cases=sum(any(v['predictions'] for v in r['variants']) for r in output),
                  formal_cases=sum(any(v['formal_wall'] for v in r['variants']) for r in output),
                  finite_output_reservations=all(t['max_occupied']<=2 for t in transports.values()),
                  transport_profiles=len(transports))
    for name, obj in [('results.json',output),('transports.json',transports),('measurement-jobs.json',jobs),('manifest.json',manifest),('checks.json',checks)]:
        dump(args.output/name,obj)
    print(json.dumps(checks))


if __name__=='__main__':
    main()
