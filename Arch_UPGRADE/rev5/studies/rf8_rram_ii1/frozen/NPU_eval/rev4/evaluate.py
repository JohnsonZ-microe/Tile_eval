"""Evaluate every frozen NPU preset against native rev4. Pure standard library."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random

from npu_cycles import HERE, ROOT, drain, pass_profile, support_reasons, tile

SOURCE_ROOT = Path('D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources():
    paths = sorted(p for p in (HERE / 'vendor/rram_npu').rglob('*')
                   if p.is_file() and p.suffix in ('.py', '.json', '.md'))
    records = []
    for p in paths:
        relative = p.relative_to(HERE / 'vendor/rram_npu')
        origin = SOURCE_ROOT / relative
        records.append(dict(snapshot=str(p.relative_to(ROOT)), sha256=digest(p),
                            origin=str(origin), origin_sha256=digest(origin) if origin.exists() else None))
        if origin.exists() and records[-1]['sha256'] != records[-1]['origin_sha256']:
            raise ValueError('architecture source changed since snapshot: ' + str(origin))
    for p in sorted((ROOT / 'Tile_eval/rev4/model').glob('*.py')):
        records.append(dict(snapshot=str(p.relative_to(ROOT)), sha256=digest(p)))
    for p in [ROOT / 'Tile_eval/rev4/docs/SPEC.md', ROOT / 'Tile_eval/rev4/docs/CYCLE_MODEL.md',
              HERE / 'SPEC.md', HERE / 'npu_cycles.py', HERE / 'drain_leaf_timing.py', HERE / 'tests/test_drain_leaf_timing.py', HERE / 'evaluate.py', HERE / 'tests/test_npu.py']:
        records.append(dict(snapshot=str(p.relative_to(ROOT)), sha256=digest(p)))
    return records


def worklist(m, batch, seed):
    rng = random.Random(seed)
    routed = {}
    for token in range(batch):
        for expert in rng.sample(range(m['n_routed']), m['top_k']):
            routed.setdefault(expert, []).append(token)
    specs = [('routed', e, tokens) for e, tokens in sorted(routed.items())]
    specs += [('shared', e, list(range(batch))) for e in range(m['n_shared'])]
    out = []
    for cls, expert, tokens in specs:
        for i in range(0, len(tokens), 4):
            out.append(dict(cls=cls, expert=expert, tokens=tokens[i:i + 4],
                            fmt=m['chip_formats'][cls]))
    return out


def capacity(m):
    per_tile = 0
    classes = {}
    for cls, count in [('routed', m['n_routed']), ('shared', m['n_shared'])]:
        if not count:
            continue
        fmt = next(k for k, v in tile.FORMATS.items() if v == m['chip_formats'][cls])
        *_, gu, d = tile.format_params(fmt)
        # Three unique tail words, even though middle word is read twice.
        words = gu + d + (3 if m['expert_bias'] else 0)
        classes[cls] = dict(experts=count, words_per_expert_per_tile=words)
        per_tile += count * words * 128
    return dict(classes=classes, bytes_per_tile=per_tile, image_bytes=per_tile * 64,
                capacity_bytes=10_000_000_000, fits=per_tile * 64 <= 10_000_000_000,
                layout='rev4 scale-first (not original packed-scale image)')


def evaluate(key, m, batch, seed, buffer_hold):
    row = dict(model=key, batch=batch, seed=seed, source=m['source'],
               status='unsupported', reasons=support_reasons(m), latency_cycles=None,
               latency_us_1ghz=None, full_model_tpot_ms=None)
    if row['reasons']:
        return row
    cap = capacity(m)
    row['capacity'] = cap
    if not cap['fits']:
        row['reasons'].append('rev4 image exceeds 10 GB; EP unsupported')
        return row
    work = worklist(m, batch, seed)
    cursor = 0
    counters = Counter()
    for item in work:
        p = pass_profile(item['fmt'], len(item['tokens']), m['expert_bias'])
        item.update(start_cycle=cursor, end_cycle_exclusive=cursor + p['cycles'],
                    profile=f"{item['fmt']}_r{len(item['tokens'])}_bias{int(m['expert_bias'])}")
        cursor += p['cycles']
        counters.update(p['counters_per_tile'])
    output = drain(batch, buffer_hold)
    total = cursor + output['cycles']
    row.update(status='supported', worklist=work, pass_count=len(work),
               pass_histogram=dict(Counter(item['profile'] for item in work)),
               compute_and_gather_cycles=cursor, drain=output, latency_cycles=total,
               latency_us_1ghz=total / 1000, latency_us_800mhz=total / 800,
               ffn_layers=m['layers_moe'],
               ffn_only_all_layers_ms_1ghz=total * m['layers_moe'] / 1e6,
               counters_per_tile=dict(counters),
               note='Resident inputs/contexts, serial passes, synthetic routing; not full TPOT.')
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--batches', default='1,4,20')
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--buffer-hold', type=int, default=0,
                    help='external consumer hold cycles after Y capture; 0 = explicit ideal sink')
    ap.add_argument('--output', type=Path)
    args = ap.parse_args()
    batches = [int(x) for x in args.batches.split(',')]
    if any(b < 1 or b > 64 for b in batches) or args.buffer_hold < 0:
        ap.error('batch must be 1..64; buffer hold must be nonnegative')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out = args.output or ROOT / 'reports/npu-rev4' / stamp
    out.mkdir(parents=True, exist_ok=False)  # immutable results: never overwrite
    provenance = sources()
    models = json.loads((HERE / 'vendor/rram_npu/model/models.json').read_text(encoding='utf-8'))
    rows = [evaluate(k, m, b, args.seed, args.buffer_hold)
            for k, m in models.items() if not k.startswith('_') for b in batches]
    profiles = {}
    for row in rows:
        for item in row.get('worklist', []):
            profiles[item['profile']] = pass_profile(item['fmt'], len(item['tokens']),
                                                     models[row['model']]['expert_bias'])
    manifest = dict(spec='NPU-REV4-INTEGRATION-001 revision 1', generated_utc=stamp,
                    scope='native rev4, serial resident FFN layer timing',
                    batches=batches, seed=args.seed, buffer_hold=args.buffer_hold,
                    sources=provenance, assumptions=(HERE / 'SPEC.md').read_text(encoding='utf-8'),
                    command=f'python NPU_eval/rev4/evaluate.py --batches {args.batches} '
                            f'--seed {args.seed} --buffer-hold {args.buffer_hold}',
                    unknown=['GPU attention', 'host/DMA latency', 'queueing', 'full-model TPOT'])
    for name, value in [('manifest.json', manifest), ('results.json', rows), ('pass_profiles.json', profiles)]:
        (out / name).write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding='utf-8')
    supported = [r for r in rows if r['status'] == 'supported']
    checks = dict(preset_count=len(rows) // len(batches), case_count=len(rows),
                  supported_cases=len(supported), unsupported_cases=len(rows) - len(supported),
                  unsupported_latency_is_null=all(r['latency_cycles'] is None for r in rows if r['status'] != 'supported'),
                  full_tpot_never_fabricated=all(r['full_model_tpot_ms'] is None for r in rows),
                  profiles_have_64_h_slices=all(len(p['h_slice_arrival']) == 64 for p in profiles.values()),
                  all_profiles_wait_for_h=all(p['phases'][1]['first_issue'] >= p['h_ready_cycle'] for p in profiles.values()),
                  vendor_hashes_match=all(s.get('origin_sha256', s['sha256']) == s['sha256'] for s in provenance))
    assert all(checks[k] for k in checks if isinstance(checks[k], bool)), checks
    (out / 'checks.json').write_text(json.dumps(checks, indent=2), encoding='utf-8')
    text = ['# Rev4 NPU latency evaluation', '',
            'NPU-REV4-INTEGRATION-001 revision 1. Cycle-stepped timing model, not whole-chip RTL proof.', '',
            '**Boundary:** resident input/context → final Y at hub. Serial expert passes; '
            'external output sink releases next cycle (or the configured hold). No GPU/PCIe/queue time included.', '',
            '| Model | Batch | Passes | Layer cycles | Layer µs @1GHz | Layer µs @800MHz | 40-layer FFN-only ms @1GHz |',
            '|---|---:|---:|---:|---:|---:|---:|']
    for r in supported:
        text.append(f"| {r['model']} | {r['batch']} | {r['pass_count']} | {r['latency_cycles']:,} | "
                    f"{r['latency_us_1ghz']:.3f} | {r['latency_us_800mhz']:.3f} | {r['ffn_only_all_layers_ms_1ghz']:.3f} |")
    text += ['', 'The all-layer column assumes this same synthetic routing workload at every layer. '
             'It is an FFN contribution, **not TPOT**, not a serving benchmark, and not the pipelined steady state.', '',
             '## Compatibility (all requested batches)', '', '| Model | Status / reasons |', '|---|---|']
    for k in models:
        matching = [r for r in rows if r['model'] == k]
        if matching:
            r = matching[0]
            text.append(f"| {k} | {r['status']}: {'; '.join(r['reasons']) or 'native fixed rev4'} |")
    text += ['', '## Provenance and reproducibility', '',
             '- `manifest.json`: command, assumptions, source SHA-256, source metadata.',
             '- `results.json`: all cases, exact routed token/expert worklists and pass timestamps.',
             '- `pass_profiles.json`: real network H-slice arrivals, broadcast schedule, tile phase timings/counters.',
             '- `checks.json`: completeness and dependency checks.', '',
             'Rev4 RRAM image capacity is recalculated from rev4 words, not inherited from the old packed-scale layout.']
    (out / 'REPORT.md').write_text('\n'.join(text) + '\n', encoding='utf-8')
    print(json.dumps(dict(output=str(out), checks=checks,
                          supported=[{k:r[k] for k in ('model','batch','pass_count','latency_cycles','latency_us_1ghz')}
                                     for r in supported]), indent=2))


if __name__ == '__main__':
    main()
