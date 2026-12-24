"""DSV4.1-Flash B1 decode accounting; no hardware or model API changes.

Three distinct byte ledgers: useful A/F tensors, actual Tile packets, and an
explicit hypothetical Host relay envelope. Only the latter has PCIe budget
times. Missing GPU/integration times stay None, never silently become zero.
"""
import argparse
import ast
import csv
import hashlib
import json
import math
import statistics
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'studies/gu_linear_mapping'))
import mapping as gu
from model.gu_export import mapping as raw_mapping
from model.tile_cycles import TileCycleModel

SOURCE = ROOT / 'studies/gu_linear_mapping/sources'
REVISION = '2cba9e42aa026125f3ed06c6d98c1db82f7ca027'
URL = 'https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/raw/' + REVISION + '/inference/model.py'
RAW_NAMES = {'attention.wo_b', 'engram.wkv'}
SCHEMES = ('ffn-only', 'gu8', 'current10')
DEFAULT_WORK = Path('D:/Documents/ChatGPT/AF分离数字近存加速器架构设计')


def read(p):
    return json.loads(Path(p).read_text(encoding='utf-8-sig'))


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def dump(p, value):
    Path(p).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def align(n, unit=32):
    return (n + unit - 1) // unit * unit


def known_sum(values):
    """A missing required term invalidates the total, including an empty list."""
    return sum(values) if values and all(v is not None for v in values) else None


def layers(name, c):
    if name == 'indexer.wk':
        return sorted(set(c['kv_source_layer_ids']) & set(c['index_source_layer_ids']))
    if name.startswith('indexer.'):
        return c['index_source_layer_ids']
    if name.startswith('compressor.'):
        return [int(name.split('.')[1][1:])]
    if name == 'engram.wkv':
        return c['engram_layer_ids']
    if name == 'lm_head':
        return [-1]
    return list(range(c['num_hidden_layers']))


def active_layers(name, c, start_pos):
    ids = layers(name, c)
    if name == 'indexer.wk':
        return [i for i in ids if (start_pos + 1) % c['compress_ratios'][i] == 0]
    return ids


def relay_packets(raw=False):
    """Budget only: 32 B application header + 32 B alignment per stage.

    Down packets preserve 512+32 bits; up preserves 128+24 bits. This is not
    an implemented HDMA opcode. GU->D and D->DRAIN waits forbid coalescing the
    three mode0 down stages. One return packet per stage gathers 64 Tiles.
    Sync/completion descriptor traffic remains outside this byte ledger.
    """
    down = [('ctx_gu_x_xs', 101)]
    if not raw:
        down += [('zero_D_and_H', 73), ('discard_DRAIN', 1)]
    up = [('raw_FP32', 576)] if raw else [('BF16_HUP', 320), ('discard_Y', 64)]
    packets = []
    for direction, rows, size in [('H2F', down, 68), ('F2H', up, 19)]:
        for name, count in rows:
            payload = count * size
            packets.append(dict(direction=direction, stage=name, internal_messages=count,
                                payload_bytes=payload, header_bytes=32,
                                alignment_bytes=align(payload + 32) - payload - 32,
                                protocol_bytes=align(payload + 32)))
    return packets


def make_operator(row, c, b1_cycles, raw_cycles, clock_mhz):
    name = row['operator']
    moved = row['matrix_placement'] == 'F'
    raw = name in RAW_NAMES
    k, n, groups = row['K'], row['N'], row['groups']
    if moved:
        plan = raw_mapping(k, n) if raw else gu.plan(name)
        passes = plan['chip_commands'] if raw else plan['pass_count']
    else:
        plan, passes = None, 0
    # Current A execution format, not the checkpoint's original storage dtype.
    dtype = ('FP32' if not moved else 'BF16' if name in {
        'attention.wo_a', 'indexer.wk', 'indexer.weights_proj', 'compressor.l20.wkv'}
        else 'FP8_UE8M0_32x32')
    weight_bytes = k * n * groups * (4 if dtype == 'FP32' else 2 if dtype == 'BF16' else 1)
    scale_bytes = math.ceil(k / 32) * math.ceil(n / 32) * groups if dtype.startswith('FP8') else 0
    packets = relay_packets(raw) if moved else []
    inp = (k + math.ceil(k / 32)) * groups if moved else 0
    out = plan['useful_partial_bytes'] if raw else n * groups * 2 if moved else 0
    return dict(operator=name, current_side='F' if moved else 'A', baseline_side='A',
                K=k, N=n, groups=groups, layer_ids=layers(name, c), native_A_format=dtype,
                source=dict(url=URL, line=row['source'][0]['line']),
                raw_K_merge_on_A=raw, GU_passes_per_call=passes,
                D_cleanup_passes_per_call=passes if moved and not raw else 0,
                F_local_cycles_per_call=passes * (raw_cycles if raw else b1_cycles) if moved else None,
                F_local_us_per_call=passes * (raw_cycles if raw else b1_cycles) / clock_mhz if moved else None,
                F_evidence=('isolated_cycle_model_not_calibrated' if raw else
                            'single_Tile_synthetic_RTL_command_to_reusable' if moved else None),
                actual_A_us_per_call=None, actual_F_system_us_per_call=None,
                native_weight_read_bytes_per_call=weight_bytes + scale_bytes,
                weight_only_us_at_1TBps=(weight_bytes + scale_bytes) / 1e6,
                weight_read_scope='one read from device memory; excludes cache effects, activations, kernels, conversions, TP',
                gpu_host_useful_input_bytes_per_call=inp,
                gpu_host_useful_output_bytes_per_call=out,
                relay_H2F_bytes_per_call=passes * sum(p['protocol_bytes'] for p in packets if p['direction'] == 'H2F'),
                relay_F2H_bytes_per_call=passes * sum(p['protocol_bytes'] for p in packets if p['direction'] == 'F2H'),
                relay_submission_count_per_call=passes * (1 if raw else 3),
                relay_packets_per_pass=packets, mapping=plan)


# Non-matrix retained stages. These rows deliberately do not assign guessed
# latency to unlike mHC / indexing / sparse-attention kernels from V3.2.
def a_inventory(c, start_pos):
    completed = sum((start_pos + 1) % c['compress_ratios'][i] == 0 for i in c['kv_source_layer_ids'])
    rows = [
        ('token_embedding', 1, '1 x 5120 BF16; lookup/HC expansion', 1261),
        ('ngram_hash', 1, 'two layers x 24 hash indices; state update', 1260),
        ('engram_lookup_dequant', 2, '24 x 256 FP8 + scales per layer', 314),
        ('engram_gate_residual', 2, '4 x 5120 FP32 norms/dot/signed-sqrt/sigmoid/add', 355),
        ('hc_statistics', 80, 'RMS over flattened 20480 FP32 values; distinct from hc Linear', 951),
        ('hc_split_sinkhorn', 80, '4 x 4 matrix, 20 iterations, coefficient split', 954),
        ('hc_pre', 81, '4 x 5120 -> 5120, FP32 reduction then BF16', 956),
        ('hc_post', 80, '4 x 4 x 5120 residual mixture + post scaling', 962),
        ('attn_norm', 40, 'RMSNorm D=5120', 987),
        ('q_norm', 40, 'RMSNorm D=1280', 774),
        ('query_RoPE', 40, '64 heads x 64 rotary elements', 776),
        ('window_kv_norm_rope_quant_cache', 40, 'RMSNorm D=512, RoPE64, FP8 quant, ring128', 710),
        ('compressor_state_pool', 3, 'FP32 state writes each token; pool only at odd start_pos', 481),
        ('compressor_norm', completed, 'RMSNorm D=512 when latent exists', 495),
        ('compressed_kv_rope_quant_cache', completed, 'RoPE64, FP4 groups16, cache update', 752),
        ('index_key_norm_rope_quant_cache', completed, 'RMSNorm128, RoPE64, FP4 groups32', 541),
        ('index_query_rope_quant', 8, '32 x 128; rotary64; FP4', 548),
        ('index_scores_reduce', 8, '32 x 128 against floor((start_pos+1)/ratio) cached keys', 556),
        ('candidate_block_selection', 1, 'source20: blocks8, topk min(2048, block_count)', 569),
        ('candidate_mask', 4, 'layers24/28/32/36', 573),
        ('index_topk_sort', 8, 'top512 and ascending index order', 579),
        ('sparse_attention_window', 2, '64 x 512 heads; 128 KV positions; QK, softmax+sink, AV', 784),
        ('sparse_attention_compressed', 38, '64 x 512 heads; 128 window + 512 selected KV positions', 784),
        ('attention_inverse_RoPE', 40, '64 heads x 64 rotary elements', 785),
        ('ffn_norm', 40, 'RMSNorm D=5120', 994),
        ('router_post', 40, '384 sqrtsoftplus/bias/top6/normalization; Linear separate', 813),
        ('final_norm', 1, 'RMSNorm D=5120', 1280),
        ('sampling', 1, '129280 logits; temperature-dependent', 1301),
    ]
    anchors = {
        'token_embedding': ('Transformer', 'forward'), 'ngram_hash': ('Transformer', 'forward'),
        'engram_lookup_dequant': ('ParallelEngramEmbedding','forward'), 'engram_gate_residual': ('Engram','forward'),
        'hc_statistics': ('Block','hc_mixes'), 'hc_split_sinkhorn': ('Block','hc_mixes'),
        'hc_pre': ('Block','hc_pre'), 'hc_post': ('Block','hc_post'),
        'attn_norm': ('Block','forward'), 'ffn_norm': ('Block','forward'),
        'window_kv_norm_rope_quant_cache': ('Attention','_window_kv'),
        'compressor_state_pool': ('Compressor','forward'), 'compressor_norm': ('Compressor','forward'),
        'compressed_kv_rope_quant_cache': ('Attention','_compress_kv'),
        'router_post': ('Gate','forward'), 'final_norm': ('Transformer','forward'), 'sampling': ('','sample'),
    }
    for name in ['index_key_norm_rope_quant_cache','index_query_rope_quant','index_scores_reduce',
                 'candidate_block_selection','candidate_mask','index_topk_sort']:
        anchors[name] = ('Indexer','forward')
    tree = ast.parse((SOURCE/'official_model.py.txt').read_text(encoding='utf-8'))
    locations = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    locations[(node.name,method.name)] = method.lineno
        elif isinstance(node, ast.FunctionDef):
            locations[('',node.name)] = node.lineno
    result = []
    for n,count,shape,_ in rows:
        anchor = anchors.get(n, ('Attention','forward'))
        result.append(dict(operator=n, side='A', calls=count, shape=shape,
                      measured_us=None, estimated_us=None,
                      source=dict(url=URL, line=locations[anchor], function='.'.join(anchor).strip('.'))))
    return result


def extract_proxy(work):
    directory = work / 'af-partition-study-20261221/data'
    d = read(directory / 'measurement.json')
    profile = {}
    groups = {'pack': {'pack_x', 'pack_qr', 'pack_av', 'pack_fx'},
              'd2h': {'d2h_x', 'd2h_qr', 'd2h_av', 'd2h_fx'},
              'h2d': {'h2d_early', 'h2d_iq', 'h2d_add1', 'h2d_add2'}}
    for key, operations in groups.items():
        values = [x['ms'] for x in d['means'] if x['mode'] == 'new' and x['operation'] in operations]
        profile[key] = dict(ms=statistics.median(values), min_ms=min(values), max_ms=max(values),
                            source_operations=sorted(operations), sample_layer_means=len(values))
    old = read(directory / 'legacy-transport.json')
    profile['legacy_ffn_boundary_ms'] = sum(x['ms'] for x in old['means'] if x['kind'] == 'moe')
    p = read(directory / 'provenance.json')
    profile.update(device=p['device'], gpu_uuid=p['gpu_uuid'], torch=p['torch'],
                   scope='cross-model flat per-call dispatch proxy, not Flash measurement or a bound; no byte/shape scaling',
                   pack_calls='one pack + D2H + H2D per logical moved operator; group/N/K inputs batched at GPU boundary, Host duplicates per pass',
                   additional_missing=['CPU padding/packet packing/collection', 'K merge/cast', 'actual Host/tree/HDMA',
                                       'unmatched shape/kernel cost', 'GPU parameter residency and TP communication'])
    return profile


def aggregate(operators, c, start_pos, scheme, proxy, baseline, frequency, link_gbps, control_us=0):
    selected = [o for o in operators if o['current_side'] == 'F' and scheme != 'ffn-only'
                and (scheme == 'current10' or not o['raw_K_merge_on_A'])]
    rows = []
    for o in selected:
        count = len(active_layers(o['operator'], c, start_pos))
        row = {k: o[k] for k in ['operator', 'K', 'N', 'groups', 'GU_passes_per_call', 'F_local_us_per_call']}
        row.update(calls=count, layers=active_layers(o['operator'], c, start_pos))
        for out, source in [('F_local_cycles', 'F_local_cycles_per_call'),
                            ('H2F_bytes', 'relay_H2F_bytes_per_call'), ('F2H_bytes', 'relay_F2H_bytes_per_call'),
                            ('useful_input_bytes', 'gpu_host_useful_input_bytes_per_call'),
                            ('useful_output_bytes', 'gpu_host_useful_output_bytes_per_call'),
                            ('submissions', 'relay_submission_count_per_call'),
                            ('moved_A_weight_bytes', 'native_weight_read_bytes_per_call')]:
            row[out] = o[source] * count
        row['F_local_ms'] = row['F_local_cycles'] / (frequency * 1000)
        row['link_ms'] = (row['H2F_bytes'] + row['F2H_bytes']) / (link_gbps * 1e6)
        row['proxy_pack_ms'] = count * proxy['pack']['ms']
        row['proxy_copy_ms'] = count * (proxy['d2h']['ms'] + proxy['h2d']['ms'])
        row['control_ms'] = row['submissions'] * control_us / 1000
        row['increment_subtotal_ms'] = sum(row[x] for x in ['F_local_ms', 'link_ms', 'proxy_pack_ms', 'proxy_copy_ms', 'control_ms'])
        rows.append(row)
    sums = {k: sum(x[k] for x in rows) for k in ['calls', 'F_local_cycles', 'H2F_bytes', 'F2H_bytes',
            'useful_input_bytes', 'useful_output_bytes', 'submissions', 'moved_A_weight_bytes',
            'F_local_ms', 'link_ms', 'proxy_pack_ms', 'proxy_copy_ms', 'control_ms', 'increment_subtotal_ms']}
    base_bytes = baseline['input_bytes_per_token'] + baseline['output_bytes_per_token']
    current_bytes = base_bytes + sums['H2F_bytes'] + sums['F2H_bytes']
    base_ms = baseline['ffn_service_ms'] + c['num_hidden_layers'] * proxy['legacy_ffn_boundary_ms']
    # FFN anchor already includes PCIe serialization: do NOT charge base_bytes/link twice.
    return dict(scheme=scheme, start_pos=start_pos, context_before_token=start_pos,
                rows=rows, increment=sums, historical_ffn_anchor_ms=baseline['ffn_service_ms'],
                baseline_boundary_proxy_ms=c['num_hidden_layers'] * proxy['legacy_ffn_boundary_ms'],
                base_known_constant_ms=base_ms,
                conditional_known_constant_ms=base_ms + sums['increment_subtotal_ms'],
                conditional_tpot_ms=None, measured_tpot_ms=None, speedup=None,
                formula='C + retained_A_compute_ms + unmoved_candidate_A_ms + missing_integration_ms',
                relay_total_bytes=current_bytes,
                relay_delta_bytes=current_bytes - base_bytes,
                relay_delta_percent=100 * (current_bytes - base_bytes) / base_bytes,
                relay_ratio=current_bytes / base_bytes,
                useful_tensor_total_bytes=base_bytes + sums['useful_input_bytes'] + sums['useful_output_bytes'],
                both_pcie_legs_total_bytes=current_bytes + base_bytes + sums['useful_input_bytes'] + sums['useful_output_bytes'],
                both_pcie_legs_delta_bytes=current_bytes - base_bytes + sums['useful_input_bytes'] + sums['useful_output_bytes'],
                both_pcie_legs_delta_percent=100*(current_bytes - base_bytes + sums['useful_input_bytes'] + sums['useful_output_bytes'])/(2*base_bytes),
                traffic_scope='Host-F application payload budget; no TLP/DLL, descriptor or sync/poll traffic',
                unknown_components=['retained A compute', 'unmoved candidates on A', 'Host packet processing', 'CTX/admission timing',
                                    'tree/HUB/HDMA gaps and buffer waits', 'K merge', 'GPU sharding/weight residency'])


def average_records(first, second):
    result = dict(first)
    result['start_pos'] = 'mean_of_two_phases'
    for key in ['historical_ffn_anchor_ms', 'baseline_boundary_proxy_ms', 'base_known_constant_ms',
                'conditional_known_constant_ms', 'relay_total_bytes', 'relay_delta_bytes',
                'relay_delta_percent', 'relay_ratio', 'useful_tensor_total_bytes',
                'both_pcie_legs_total_bytes','both_pcie_legs_delta_bytes','both_pcie_legs_delta_percent']:
        result[key] = (first[key] + second[key]) / 2
    result['increment'] = {k: (first['increment'][k] + second['increment'][k]) / 2 for k in first['increment']}
    result['rows'] = []
    for a, b in zip(first['rows'], second['rows']):
        row = dict(a)
        for k in a:
            if isinstance(a[k], (int, float)):
                row[k] = (a[k] + b[k]) / 2
        row['layers'] = 'phase-dependent; see phase records'
        result['rows'].append(row)
    return result


def write_csv(path, rows, keys=None):
    keys = keys or list(rows[0])
    with Path(path).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, keys, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def verify_sources():
    used = []
    for source in read(SOURCE / 'provenance.json'):
        path = SOURCE / source['local_file']
        if sha(path) != source['sha256']:
            raise ValueError('official source hash mismatch: ' + str(path))
        used.append(path)
    qualification = read(ROOT / 'studies/gu_linear_mapping/evidence/qualification.json')
    for relative, digest in qualification['report_source_manifest']['source_hashes'].items():
        path = ROOT / relative
        if sha(path) != digest:
            raise ValueError('mapping source changed since qualification: ' + str(path))
        used.append(path)
    evidence = ROOT / 'studies/gu_linear_mapping/evidence/verilator-qualified'
    timing = evidence / 'vectors/timing.csv'
    if sha(timing) != qualification['mapping']['timing_sha256']:
        raise ValueError('mapping timing hash mismatch')
    events = list(csv.DictReader(timing.open()))
    vectors = read(evidence / 'vectors/manifest.json')
    measured = []
    parts = []
    for case in vectors['cases']:
        if case['n_tok'] != 1:
            continue
        ev = [x for x in events if int(x['case']) == case['case']]
        edge = lambda name: next(int(x['cycle']) for x in ev if x['event'] == name)
        sync = [int(x['cycle']) for x in ev if x['event'] == 'sync1']
        edges = [edge('GU_cmd'), edge('H_last'), edge('D_cmd'), sync[1], edge('guard_complete'), edge('Y_last'), edge('quiescent')]
        durations = [b - a for a, b in zip(edges, edges[1:])]
        assert sum(durations) == edges[-1] - edges[0]
        measured.append(edges[-1] - edges[0]); parts.append(durations)
    if set(measured) != {10748} or any(p != [5902, 2, 2777, 2048, 11, 8] for p in parts):
        raise ValueError('B1 timing evidence changed')
    used += [timing, evidence / 'manifest.json', evidence / 'vectors/manifest.json',
             ROOT / 'studies/gu_linear_mapping/evidence/qualification.json']
    return used, qualification, measured[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, default=DEFAULT_WORK)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--context', type=int, default=8192, help='tokens already in cache before first decode token')
    parser.add_argument('--frequency-mhz', type=float, choices=[800, 1000], default=1000)
    parser.add_argument('--link-gbps', type=float, default=3.15, help='effective payload GB/s, decimal')
    parser.add_argument('--control-us', type=float, default=0)
    args = parser.parse_args()
    if args.context < 1024 or args.link_gbps <= 0 or args.control_us < 0:
        parser.error('context>=1024, link>0, control>=0 required')
    if args.out.exists():
        raise FileExistsError('choose a new output directory; historical evidence is immutable')
    sources, qual, b1 = verify_sources()
    config = read(SOURCE / 'official_config.json')['text_config']
    work = args.workspace
    partition_path = work / 'rev5-all-linear-study-20261223/fp32-on-a-gu-export-20261223/partition.json'
    comparison_path = work / 'rev5-all-linear-study-20261223/final/comparisons.json'
    partition = read(partition_path)
    historical = next(x for x in read(comparison_path) if x['model'] == 'deepseek-v4.1-flash')['legacy_ffn']
    historical = dict(historical)
    if args.frequency_mhz == 800:
        p = work / 'rev5-all-linear-study-20261223/baseline-ffn-b1-800mhz/results.json'
        d = read(p)
        r = next(v for k, v in d['models'].items() if k.startswith('deepseek-v4.1-flash|'))
        historical['ffn_service_ms'] = 1000 * (r['user_latency_s'] - r['t_other_charges'] * d['assumptions']['t_other'])
        historical['source_file'] = str(p); historical['source_sha256'] = sha(p)
        sources.append(p)
    for key in ['input_bytes_per_token', 'output_bytes_per_token']:
        historical[key] = round(historical[key])
    proxy = extract_proxy(work)
    raw = TileCycleModel(fmt=2, n_tok=1, environment=dict(x_gap=2, h_gap=2, up_credit_period=19, hub_turn=2)).run_gu_export().summary()
    ops = [make_operator(r, config, b1, raw['total_cycles'], args.frequency_mhz) for r in partition['operators']]
    assert len(ops) == 20 and len([o for o in ops if o['current_side'] == 'F']) == 10
    records = {}
    for scheme in SCHEMES:
        phase = [aggregate(ops, config, args.context + i, scheme, proxy, historical,
                           args.frequency_mhz, args.link_gbps, args.control_us) for i in range(2)]
        records[scheme] = dict(phases=phase, mean=average_records(*phase))
    a_rows = a_inventory(config, args.context)
    other_phase = a_inventory(config, args.context + 1)
    for a, b in zip(a_rows, other_phase):
        a['calls'] = (a['calls'] + b['calls']) / 2
    for o in ops:
        count = statistics.mean(len(active_layers(o['operator'], config, args.context+i)) for i in range(2))
        o['mean_calls_per_token'] = count
        o['weight_only_ms_at_1TBps_per_token'] = count * o['weight_only_us_at_1TBps'] / 1000
    for name, count, n in [('attention.wo_b.merge', 40, 5120), ('engram.wkv.merge', 2, 25600)]:
        a_rows.append(dict(operator=name, side='A', calls=count, shape=f'2 x {n} FP32 partials; ordered add then BF16 RNE',
                           measured_us=None, estimated_us=None, source={'file': str(ROOT/'model/gu_export.py'), 'function': 'assemble'}))
    ffn_rows = []
    for kind,count,fmt in [('routed',240,'fp4'),('shared',40,'fp8')]:
        for component,k,n in [('gate',5120,2304),('up',5120,2304),('down',2304,5120)]:
            ffn_rows.append(dict(operator=f'ffn.{kind}.{component}',side='F',calls=count,K=k,N=n,
                                format=fmt, isolated_latency_ms=None,
                                reason='coupled GU/ACT/D/combine; no separate end-to-end operator measurement',
                                source=dict(url=URL, function='MLP.forward / MoE.forward')))
    sensitivity = []
    for control in [0, 1, 2, 5, 10, 20, 50]:
        for scheme in ['gu8', 'current10']:
            m = records[scheme]['mean']; inc = m['increment']
            cost = inc['increment_subtotal_ms'] - inc['control_ms'] + inc['submissions'] * control / 1000
            sensitivity.append(dict(scheme=scheme, frequency_mhz=args.frequency_mhz, control_us=control,
                                    known_break_even_A_saved_ms=cost,
                                    hardware_link_only_ms=inc['F_local_ms']+inc['link_ms']+inc['submissions']*control/1000,
                                    remaining_unknown='additional integration/merge cost minus any saved A-boundary overhead'))
    result = dict(schema='DSV41-TPOT-TRAFFIC-001', model='deepseek-v4.1-flash', source_revision=REVISION,
                  conditions=dict(batch=1, initial_context=args.context, phases=[args.context,args.context+1], reuse=4,
                                  frequency_mhz=args.frequency_mhz, link_GBps=args.link_gbps, control_us=args.control_us,
                                  scheduler='serial logical operators and serial N/K/group passes; no cross-op sharing or F-to-F zero-copy',
                                  native_FP32='A', Norm_ADD='A', weights='resident assumption, full image placement unverified',
                                  TP='global unsharded operation accounting; GPU weight residency/TP timing unknown'),
                  qualification=qual['mapping'], historical_baseline=historical, proxy=proxy,
                  GU_mode0_components_cycles=dict(GU_export=5902, host_gap=2, D_cleanup=2777, guard=2048, discard=11, fence=8),
                  raw_cycle_reference=raw, operators=ops, A_retained=a_rows, FFN_components=ffn_rows, schemes=records,
                  engram_tables_bytes=sum(config['engram_num_embeddings'])*(config['engram_head_dim']+config['engram_head_dim']//32),
                  control_sensitivity=sensitivity,
                  full_TPOT_ms=None, full_speedup=None,
                  actual_pcie_measured_bytes=None,
                  traffic_limitations=['relay envelope is a budget contract, not implemented PCIe Linear HDMA',
                                       'no descriptor/completion/poll or TLP/DLL bytes known',
                                       'Host-GPU useful tensor ledger separate from Host-F relay ledger',
                                       'no weight programming, prefill, vision or MTP/draft'],
                  equation='T_current = C_current + R + U_current; T_old = C_old + R + L + U_old; gain needs L > (C_current-C_old)+(U_current-U_old)',
                  symbols=dict(R='all retained A operators including FP32 linears', L='10 migrated matrix operators on baseline GPU',
                               U='unmeasured integration, K merge, protocol/Host work and unmatched proxy costs'))
    args.out.mkdir(parents=True)
    dump(args.out/'analysis.json', result)
    dump(args.out/'gpu-latency-needed.json', dict(model=result['model'], conditions=result['conditions'],
          note='null is missing; values must be measured on Flash or explicitly qualified estimates, never imported as V3.2 timings',
          operators=[dict(operator=o['operator'], calls=o['mean_calls_per_token'], baseline_A_us_per_call=None) for o in ops] +
                    [dict(operator=o['operator'], calls=o['calls'], current_A_us_per_call=None) for o in a_rows],
          integration=dict(packet_pack_collect_ms=None, actual_tree_HDMA_ms=None, GPU_TP_ms=None)))
    write_csv(args.out/'F-breakdown.csv', records['current10']['mean']['rows'])
    write_csv(args.out/'FFN-components.csv', ffn_rows)
    write_csv(args.out/'A-breakdown.csv', [dict(operator=o['operator'], calls=o['mean_calls_per_token'],
               K=o['K'],N=o['N'],groups=o['groups'], current_side=o['current_side'], actual_A_us_per_call=None,
               weight_only_ms_at_1TBps=o['weight_only_ms_at_1TBps_per_token'], source=o['source']) for o in ops] +
              [dict(operator=o['operator'], calls=o['calls'], current_side='A',actual_A_us_per_call=None,source=o['source']) for o in a_rows])
    write_csv(args.out/'traffic.csv', [dict(scheme=s, phase=label, **{k:m[k] for k in ['relay_total_bytes','relay_delta_bytes',
              'relay_delta_percent','relay_ratio','useful_tensor_total_bytes',
              'both_pcie_legs_total_bytes','both_pcie_legs_delta_bytes','both_pcie_legs_delta_percent']},
              H2F_bytes=historical['input_bytes_per_token']+m['increment']['H2F_bytes'],
              F2H_bytes=historical['output_bytes_per_token']+m['increment']['F2H_bytes'])
              for s,r in records.items() for label,m in [('first',r['phases'][0]),('second',r['phases'][1]),('mean',r['mean'])]])
    write_csv(args.out/'control-sensitivity.csv', sensitivity)
    from plot import plot
    plot(result, args.out)
    from report import render
    (args.out/'REPORT.md').write_text(render(result), encoding='utf-8')
    sources += [partition_path, comparison_path, Path(historical['source_file']),
                work/'af-partition-study-20261221/data/measurement.json',
                work/'af-partition-study-20261221/data/legacy-transport.json',
                work/'af-partition-study-20261221/data/provenance.json',
                work/'af-partition-study-20261221/tools/collect_partition.py',
                ROOT/'model/tile_cycles.py', ROOT/'model/gu_export.py',
                ROOT/'baseline/Tile_eval/rev4/model/tile_cycles.py',
                ROOT/'validation/gu-fp32-v1/inputs.json']
    sources += list(HERE.glob('*.py')) + [HERE/'README.md']
    git = subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip()
    dump(args.out/'inputs.json', dict(git_commit=git, argv=sys.argv, files=[dict(path=str(p),sha256=sha(p)) for p in sorted(set(sources))]))
    dump(args.out/'outputs.json', {p.name:sha(p) for p in args.out.iterdir() if p.is_file()})
    print(json.dumps(dict(out=str(args.out), current=result['schemes']['current10']['mean']['conditional_known_constant_ms'],
                         traffic=result['schemes']['current10']['mean']['relay_total_bytes'], TPOT=None), ensure_ascii=False))


if __name__ == '__main__':
    main()
