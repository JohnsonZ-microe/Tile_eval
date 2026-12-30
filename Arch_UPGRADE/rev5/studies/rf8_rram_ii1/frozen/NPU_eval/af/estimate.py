"""Separate analytical AF snapshot. Never emits isolated_layer_wall evidence."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from composition import CONTEXTS, CONTROL_US, binding, fingerprint
from gpu_estimate import validate_config, gpu_profile, compose_estimate
from scheduler import visit_transport

ROOT = Path(__file__).resolve().parents[2]


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--npu-source', type=Path, required=True)
    parser.add_argument('--native-source', type=Path, default=ROOT/'reports/npu-rev4/20261110-reassessment-v1')
    parser.add_argument('--config', type=Path, default=Path(__file__).with_name('estimate_config.json'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('use a new output directory')
    config = json.loads(args.config.read_text(encoding='utf-8'))
    validate_config(config)
    rows = json.loads((args.npu_source/'results.json').read_text(encoding='utf-8'))
    native = {(row['model'],row['batch']):row for row in json.loads((args.native_source/'results.json').read_text(encoding='utf-8'))}
    if len(rows) != 69 or len({row['model'] for row in rows}) != 23 or any(row['seed'] != 1 for row in rows):
        raise ValueError('expected 23 presets x B1/4/20, seed 1')
    output, transport_cache, profiles = [], {}, {}
    for row in rows:
        print('estimate', row['model'], row['batch'], flush=True)
        for context in CONTEXTS:
            for scenario_index, scenario in enumerate(row['scenarios']):
                for tier in config['tiers']:
                    profile = gpu_profile(row, scenario, context, config, tier)
                    key = f"{row['model']}-b{row['batch']}-c{context}-s{scenario_index}-{tier}"
                    profiles[key] = profile
                    for mhz in (800, 1000):
                        transports = []
                        if profile['status'] == 'estimated':
                            for visit in scenario['visits']:
                                transport_key = fingerprint(dict(visit=visit,batch=row['batch'],mhz=mhz,bandwidth=config['link_bytes_s_per_direction']))
                                if transport_key not in transport_cache:
                                    transport_cache[transport_key] = visit_transport(visit,row['batch'],mhz,config['link_bytes_s_per_direction'])
                                transports.append(transport_cache[transport_key])
                        for control in CONTROL_US:
                            result = dict(model=row['model'],batch=row['batch'],context=context,scenario=scenario_index,
                                          tier=tier,mhz=mhz,control_us=control,status=profile['status'],
                                          reason=profile.get('reason'),profile=key,capacity=profile['capacity'],
                                          npu_cycles=scenario['all_layers_npu_cycles'],
                                          npu_resident_ms=scenario['all_layers_npu_cycles']/(mhz*1000),
                                          npu_chips=scenario['dedicated_pipeline_chips'],
                                          npu_storage_bytes=sum(visit['layer_count']*visit['mapping']['image_bytes'] for visit in scenario['visits']),
                                          npu_calibration='not RTL calibrated',measurement_kind='analytical_estimate',
                                          npu_mapping='native configuration' if native[(row['model'],row['batch'])]['status']=='supported' else 'generic extension, RTL unverified',
                                          binding=binding(row,context,scenario_index),gpu_ms=None,af_ms=None,speedup=None)
                            if transports:
                                result.update(compose_estimate(profile,transports,control))
                            output.append(result)
    files = [args.config,args.npu_source/'results.json',args.npu_source/'manifest.json',args.native_source/'results.json',
             ROOT/'Tile_eval/rev4/model/tile_cycles.py',*sorted(Path(__file__).parent.glob('*.py'))]
    manifest = dict(schema=1,spec='AF-ESTIMATE-001 revision 2',created=datetime.now(timezone.utc).isoformat(),
                    measurement_kind='analytical_estimate',npu_calibration='not RTL calibrated',
                    source=str(args.npu_source.relative_to(ROOT) if args.npu_source.is_absolute() else args.npu_source).replace('\\','/'),
                    config=config,sources=[dict(path=str(path.resolve().relative_to(ROOT)).replace('\\','/'),
                                               sha256=hashlib.sha256(path.read_bytes()).hexdigest()) for path in files])
    checks = dict(models=len({row['model'] for row in output}),rows=len(output),
                  estimated=sum(row['speedup'] is not None for row in output),
                  all_models_present=len({row['model'] for row in output})==23,
                  null_when_unavailable=all(row['speedup'] is None for row in output if row['status']!='estimated'),
                  positive_speedup=all(row['speedup']>0 for row in output if row['speedup'] is not None),
                  finite_buffers=all(value['max_occupied']<=2 for value in transport_cache.values()),
                  no_wall_measurements=True,no_rtl_calibration_claim=True)
    args.output.mkdir(parents=True,exist_ok=False)
    for name,value in [('results.json',output),('profiles.json',profiles),('transports.json',transport_cache),('manifest.json',manifest),('checks.json',checks)]:
        write(args.output/name,value)
    lines=['# AF vs H100 NVL deployment — analytical estimate','',
           'GPU cards are capacity lower bounds, not validated deployment counts. Reserve 4 GB per 94 GB card. Ideal sharding is assumed; TP/EP/PP and interconnect latency remain unmodeled. No linear latency division by card count.', '',
           'NPU is not RTL-calibrated. Mixed precision, not iso-quality or equal-cost. Base tier, B4/C2048/1GHz/control10us, scenario0.','',
           '| Model | Full GPU cards (minimum) | Capacity basis | NPU chips | GPU ms | AF ms | Speedup | Status |','|---|---:|---|---:|---:|---:|---:|---|']
    for row in output:
        if (row['batch'],row['context'],row['mhz'],row['control_us'],row['scenario'],row['tier']) == (4,2048,1000,10,0,'base'):
            values=['N/A' if row[name] is None else '%.4f'%row[name] for name in ('gpu_ms','af_ms','speedup')]
            lines.append('| %s | %s | %s | %s | %s | %s | %s | %s |'%(row['model'],row['capacity'].get('gpu_cards_min','unknown'),row['capacity'].get('card_count_basis','unknown'),row['npu_chips'],*values,row.get('reason') or row['status']))
    (args.output/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps(checks))


if __name__ == '__main__':
    main()
