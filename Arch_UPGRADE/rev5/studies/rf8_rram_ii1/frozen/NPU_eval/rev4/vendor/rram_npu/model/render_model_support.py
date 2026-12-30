#!/usr/bin/env python3
"""Render model_support section 5 tables from production model results.

Run: python3 model/render_model_support.py
Or reuse a run: python3 model/render_model_support.py --results <results.json>
No output directory is required. A fresh run uses a temporary directory and
the same 200-trial matrix command documented in model_support.md.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile


def format_label(result, spaced=False):
    separator = ', ' if spaced else ','
    return separator.join('%s=%s' % (name[0], value)
                          for name, value in result['formats'].items() if value is not None)


def table(header, rows):
    return '\n'.join([header[0], header[1]] + rows)


def render_tables(data):
    """Return the seven numerical tables, preserving preset and policy order."""
    results = data['models']
    presets = list(dict.fromkeys(key.split('|')[0] for key in results))

    def select(model, policy, precision='bf16', depth=64, placement='replicate', k3='colocated'):
        matches = [result for key, result in results.items()
                   if key.split('|')[0] == model
                   and policy in result['format_policies']
                   and result['partial_y'] == precision
                   and result['layer_slots'] == depth
                   and result['shared_placement'] == placement
                   and (result['k3_placement'] is None or result['k3_placement'] == k3)]
        if len(matches) != 1:
            raise ValueError('need complete --matrix results for %s/%s/%s/%s/%s/%s' %
                             (model, policy, precision, depth, placement, k3))
        return matches[0]

    compatibility_header = (
        '| Preset | Present class formats | GB/main layer | Chips | B_max | Warm-context layer lower bound µs | Chip service µs | User tok/s upper bound | Batch tok/s/chip |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|')
    rendered = []
    for policy, title in [('native', '5.1 Native preset formats'),
                          ('fp4', '5.2 Uniform FP4 comparison'),
                          ('fp8', '5.3 Uniform FP8 comparison')]:
        rows = []
        for model in presets:
            result = select(model, policy)
            packing = result['packing']
            rows.append('| %s | %s | %.3f | %d | %d | %.2f | %.2f | %.2f | %.0f |' %
                        (model, format_label(result, True), result['main_layer_weight_bytes']/1e9,
                         packing['selected_chips'], min(v['shape']['b_max'] for v in result['visits']),
                         result['main_layer_latency_s']*1e6, packing['max_service_s']*1e6,
                         result['user_tps'], result['batch']/packing['max_service_s']))
        rendered.append((title, table(compatibility_header, rows)))

    rows = []
    for model in presets:
        four, eight = select(model, 'fp4'), select(model, 'fp8')
        visits = ['routed', 'shared'] if four['k3_placement'] else [four['visits'][-1]['kind']]
        for kind in visits:
            left = next(v for v in four['visits'] if v['kind'] == kind)['shape']
            right = next(v for v in eight['visits'] if v['kind'] == kind)['shape']
            r4, r8 = left.get('routed', left.get('shared')), right.get('routed', right.get('shared'))
            label = model + (' / ' + kind if four['k3_placement'] else '')
            rows.append('| %s | %d | %d × %d | %d / %d | %d / %d | %d | %d | %.1f / %.1f | %s |' %
                        (label, left['hidden'], r4['iv'], r4['vsplit'],
                         r4['gu_words'], r4['d_words'], r8['gu_words'], r8['d_words'],
                         r4['bias_words'], r4['d_sweeps'], r4['pass_efficiency']*100,
                         r8['pass_efficiency']*100, ' '.join(left['flags']) or '—'))
    rendered.append(('5.4 Per-virtual-pass reads and efficiency', table((
        '| Preset / visit | H | I_v × VSPLIT | GU / D words FP4 | GU / D words FP8 | Stored bias words | D sweeps | Matrix-word eff % FP4 / FP8 | FP4 flags |',
        '|---|---:|---:|---:|---:|---:|---:|---:|---|'), rows)))

    rows = []
    for model in presets:
        result = select(model, 'native')
        packing, comparison = result['packing'], result['budget_comparison']
        rows.append('| %s | %s | %d / %.2f | %d / %d / %.2f | %d / %d |' %
                    (model, format_label(result), packing['minimum_chips'], packing['max_service_s']*1e6,
                     comparison['explicit_chip_budget'], comparison['selected_chips'],
                     comparison['max_service_s']*1e6, packing['max_slots_per_chip'], packing['max_metadata_bytes']))
    rendered.append(('5.5 Customer packing modes and EP precision', table((
        '| Native model (BF16, 64 slots) | Formats | min chips / service us | budget / selected / service us | max slots / metadata B |',
        '|---|---|---:|---:|---:|'), rows)))

    rows = []
    for model in presets:
        for policy in ('fp4', 'fp8'):
            result = select(model, policy)
            primary = result['visits'][-1]
            if result['k3_placement'] or primary['result']['chips'] <= 1 or not primary['shape'].get('shared'):
                continue
            for precision in ('bf16', 'fp32'):
                replica = select(model, policy, precision)
                shard = select(model, policy, precision, placement='shard')
                left, right = replica['visits'][-1]['result'], shard['visits'][-1]['result']
                rows.append('| %s %s | %s | %.2f / %.2f | %.2f / %.2f | %.2f / %.2f |' %
                            (model, format_label(replica), precision,
                             left['max_service_s']*1e6, right['max_service_s']*1e6,
                             left['aggregate_input_bytes']/1e3, right['aggregate_input_bytes']/1e3,
                             left['aggregate_output_bytes']/1e3, right['aggregate_output_bytes']/1e3))
    rendered.append(('5.5 EP shared-placement comparison', table((
        '| EP model / formats | partial | replica / shard service us | replica / shard host ingress kB | replica / shard partial host→GPU kB |',
        '|---|---|---:|---:|---:|'), rows)))

    rows = []
    if 'kimi-k3' in presets:
        for policy in ('fp4', 'fp8'):
            for depth in (64, 128):
                for precision in ('bf16', 'fp32'):
                    for mode in ('colocated', 'disjoint'):
                        result = select('kimi-k3', policy, precision, depth, k3=mode)
                        packing, comparison = result['packing'], result['budget_comparison']
                        rows.append('| %s / %s | %s / %d | %d / %.2f | %.2f | %d / %d / %.2f | %d / %d |' %
                                    (format_label(result), mode, precision, depth,
                                     packing['minimum_chips'], packing['max_service_s']*1e6,
                                     result['main_layer_latency_s']*1e6, comparison['explicit_chip_budget'],
                                     comparison['selected_chips'], comparison['max_service_s']*1e6,
                                     packing['max_slots_per_chip'], packing['max_metadata_bytes']))
    rendered.append(('5.6 Kimi-K3 placement, depth and output precision', table((
        '| K3 formats / placement | partial / slots | min chips / service us | warm-context layer lower bound µs | budget / selected / service us | max slots / metadata B |',
        '|---|---|---:|---:|---:|---:|'), rows)))
    return rendered


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results_path', type=Path, nargs='?', help='optional production matrix results.json')
    parser.add_argument('--results', type=Path, help='production --matrix results.json; otherwise run the model')
    parser.add_argument('--trials', type=int, default=200, help='trial count for a fresh production run')
    parser.add_argument('--output', type=Path, help='optional Markdown output; default stdout')
    args = parser.parse_args()
    if args.trials < 1:
        parser.error('--trials must be positive')
    args.results = args.results or args.results_path
    if args.results:
        data = json.loads(args.results.read_text())
    else:
        with tempfile.TemporaryDirectory(prefix='rram-support-tables-') as directory:
            subprocess.run([sys.executable, str(Path(__file__).with_name('model_fit.py')),
                            '--uniform-formats', 'native,fp4,fp8', '--matrix',
                            '--comparison-budget-multiplier', '1.25', '--shared-comparison',
                            '--trials', str(args.trials), '--output', directory],
                           check=True, stdout=subprocess.PIPE, text=True)
            data = json.loads((Path(directory) / 'results.json').read_text())
    markdown = '\n\n'.join('### %s\n\n%s' % item for item in render_tables(data)) + '\n'
    if args.output:
        args.output.write_text(markdown)
    else:
        print(markdown, end='')


if __name__ == '__main__':
    main()
