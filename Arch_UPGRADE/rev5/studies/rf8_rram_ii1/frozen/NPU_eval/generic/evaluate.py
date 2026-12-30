"""Map all frozen presets onto finite 64-tile chips and evaluate FFN timing."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random

from generic_cycles import HERE, chunks, image_bytes, profile, drain, geometry, ceildiv, ffn

ROOT=HERE.parents[1]
CAPACITY=10_000_000_000


def classes(kind,m):
    if kind=='dense':
        return [dict(cls='dense',count=1,inter=m['dense_inter'],fmt=m['chip_formats']['dense'])]
    result=[]
    if m['n_routed']:
        result.append(dict(cls='routed',count=m['n_routed'],inter=m['moe_inter'],fmt=m['chip_formats']['routed']))
    if m['n_shared']:
        result.append(dict(cls='shared',count=m['n_shared'],inter=m['shared_inter'],fmt=m['chip_formats']['shared']))
    return result


def mapping(kind,m,bias):
    specs=classes(kind,m)
    records=[]
    for s in specs:
        s['chunks']=chunks(s['inter'])
        s['image_bytes_per_expert']=image_bytes(m['hidden'],s['inter'],s['fmt'],bias)
        for expert in range(s['count']):
            records.append(dict(cls=s['cls'],expert=expert,bytes=s['image_bytes_per_expert']))
    bins=[]
    placement={}
    for r in sorted(records,key=lambda r:(-r['bytes'],r['cls'],r['expert'])):
        if r['bytes']>CAPACITY:
            raise ValueError('single expert exceeds chip capacity: explicit intra-expert placement required')
        target=next((i for i,b in enumerate(bins) if b['image_bytes']+r['bytes']<=CAPACITY),len(bins))
        if target==len(bins):
            bins.append(dict(image_bytes=0,experts=[]))
        bins[target]['image_bytes']+=r['bytes']
        bins[target]['experts'].append(r)
        placement[(r['cls'],r['expert'])]=target
    yc=ceildiv(m['hidden'],64)
    entries=(m.get('top_k') or 0)+int(m.get('shared_gate')=='sigmoid_scalar')
    # Unknown gate: reserve room for a possible scalar, retaining the uncertainty.
    if m.get('shared_gate')=='UNVERIFIED':
        entries+=1
    header=max(32,ceildiv(entries,8)*32)
    bmax=min(64,40960//(2*yc*4),339968//(m['hidden']+m['hidden']//32+header))
    return dict(hidden=m['hidden'],classes=specs,chips=bins,chip_count=len(bins),
                image_bytes=sum(b['image_bytes'] for b in bins),capacity_per_chip=CAPACITY,
                batch_max=bmax,header_bytes=header,output_partial='fp32' if len(bins)>1 else 'bf16'),placement


def routed_tokens(m,batch,seed):
    rng=random.Random(seed)
    tokens={}
    for token in range(batch):
        for e in rng.sample(range(m['n_routed']),m.get('top_k') or 0):
            tokens.setdefault(e,[]).append(token)
    return tokens


def simulate_visit(kind,m,batch,seed,bias,act_latency,profiles):
    plan,placement=mapping(kind,m,bias)
    if batch>plan['batch_max']:
        raise ValueError('batch exceeds fixed buffers; split microbatch explicitly')
    routed=routed_tokens(m,batch,seed)
    clocks=[0]*plan['chip_count']
    work=[]
    for cls in plan['classes']:
        for e in range(cls['count']):
            tokens=routed.get(e,[]) if cls['cls']=='routed' else list(range(batch))
            shard=placement[(cls['cls'],e)]
            for first in range(0,len(tokens),4):
                active=tokens[first:first+4]
                for chunk in cls['chunks']:
                    key=f"h{m['hidden']}_i{chunk['padded']}_{cls['fmt']}_r{len(active)}_b{int(bias)}_a{act_latency}"
                    if key not in profiles:
                        profiles[key]=profile(m['hidden'],chunk['padded'],cls['fmt'],len(active),bias,act_latency)
                    p=profiles[key]
                    work.append(dict(chip=shard,cls=cls['cls'],expert=e,tokens=active,chunk=chunk,
                                     bias_enabled=bias,down_bias_nonzero=bias and chunk['index']==0,
                                     weight_placement='h' if m.get('route_weight_at')=='h' else 'y',
                                     vacc_fp32=len(cls['chunks'])>1,profile=key,
                                     start_cycle=clocks[shard],end_cycle_exclusive=clocks[shard]+p['cycles']))
                    clocks[shard]+=p['cycles']
    output=drain(m['hidden'],batch,4 if plan['chip_count']>1 else 2)
    # Inactive shard still sends zeros/valid-empty partial for a uniform EP protocol.
    service=[c+output['cycles'] for c in clocks]
    assert all(c['image_bytes']<=CAPACITY for c in plan['chips'])
    return dict(kind=kind,mapping=plan,pass_count=len(work),worklist=work,
                chip_compute_cycles=clocks,drain_per_chip=output,chip_service_cycles=service,
                npu_cycles=max(service),gpu_combine_cycles=None if plan['chip_count']>1 else 'not_required',
                boundary='resident hub input -> output captured at each chip hub; GPU/link excluded')


def evaluate_model(key,m,batch,seed,act_latency,situ_latency,profiles):
    bias_cases=[m['expert_bias']] if type(m['expert_bias']) is bool else [False,True]
    scenarios=[]
    for bias in bias_cases:
        visits=[]
        for kind,count,visit in ffn.layer_presets(m):
            lat=situ_latency if m['act']=='situ_glu' else act_latency
            v=simulate_visit(kind,visit,batch,seed,bias,lat,profiles)
            v['layer_count']=count
            visits.append(v)
        moe=sum(v['npu_cycles'] for v in visits if v['kind']!='dense')
        dense=sum(v['npu_cycles'] for v in visits if v['kind']=='dense')
        scenarios.append(dict(bias=bias,visits=visits,
                              moe_layer_npu_cycles=moe if m['layers_moe'] else None,
                              dense_layer_npu_cycles=dense if m['layers_dense'] else None,
                              all_layers_npu_cycles=sum(v['layer_count']*v['npu_cycles'] for v in visits),
                              dedicated_pipeline_chips=sum(v['layer_count']*v['mapping']['chip_count'] for v in visits)))
    warnings=['generic ACT/combine timing assumptions; generic RTL unverified',
              'FP8 activation/virtual-chunk numerical parity not established',
              'serial passes; resident inputs, contexts and weights; ideal external output sink']
    if len(bias_cases)>1:
        warnings.append('expert_bias unknown: both scenarios evaluated; activation/gate/weight-placement metadata also unresolved')
    if m.get('expert_proj_dim'):
        warnings.append('two Kimi-K3 visits; latent projections/RMSNorm and shared combine on GPU excluded')
    if any(v['mapping']['chip_count']>1 for s in scenarios for v in s['visits']):
        warnings.append('EP across multiple 64-tile chips; GPU FP32 partial combine and transport unknown')
    return dict(model=key,batch=batch,seed=seed,status='mapped_conditional_timing',scenarios=scenarios,
                warnings=warnings,source=m['source'],metadata=m,full_model_tpot_ms=None,
                gpu_attention_cycles=None,host_transport_cycles=None)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--batches',default='1,4,20')
    ap.add_argument('--models',help='comma-separated model identifiers; default all')
    ap.add_argument('--format-config',help='verified official format_config_id; omit for legacy project scenario')
    ap.add_argument('--seed',type=int,default=1)
    ap.add_argument('--act-latency',type=int,default=24)
    ap.add_argument('--situ-latency',type=int,default=72)
    ap.add_argument('--output',type=Path)
    args=ap.parse_args()
    batches=[int(s) for s in args.batches.split(',')]
    if any(b<1 or b>64 for b in batches) or min(args.act_latency,args.situ_latency)<1:
        ap.error('positive ACT latencies and batch 1..64 required')
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    out=args.output or ROOT/'reports/npu-generic'/stamp
    out.mkdir(parents=True,exist_ok=False)
    models=ffn.load_models()
    if args.models:
        selected=args.models.split(',')
        if set(selected)-set(models): ap.error('unknown model identifier')
        models={key:models[key] for key in selected}
    if args.format_config:
        from format_catalog import apply_scheme, catalog
        directory=catalog()
        models={key:apply_scheme(key,m,args.format_config,directory) for key,m in models.items()}
    profiles={}
    rows=[]
    for key,m in models.items():
        for batch in batches:
            row=evaluate_model(key,m,batch,args.seed,args.act_latency,args.situ_latency,profiles)
            if args.format_config:
                row['format_config_id']=args.format_config
            rows.append(row)
        print(f"mapped {key}: {len(batches)} batches",flush=True)
    inputs=[p for p in (HERE.parent/'rev4/vendor/rram_npu').rglob('*')
            if p.suffix in ('.py','.md','.json') and p.is_file()]
    inputs += list(HERE.glob('*.py'))+list((HERE/'tests').glob('*.py'))+[HERE/'SPEC.md',
               HERE.parent/'rev4/npu_cycles.py',HERE.parent/'rev4/drain_leaf_timing.py',ROOT/'Tile_eval/rev4/model/tile_cycles.py',
               ROOT/'Tile_eval/rev4/docs/SPEC.md',ROOT/'Tile_eval/rev4/docs/CYCLE_MODEL.md']
    if args.format_config:
        inputs += [p for folder in (HERE.parent/'af/model_sources', ROOT/'reports/npu-formats/20261119-official-sources', ROOT/'reports/af-composition/20261118-expansion/official') for p in folder.rglob('*') if p.is_file() and p.suffix in ('.py','.md','.json')]
    manifest=dict(spec='NPU-GENERIC-CYCLES-001 revision 1',timestamp=stamp,
                  command=f'python NPU_eval/generic/evaluate.py --batches {args.batches} --seed {args.seed} '
                          f'--act-latency {args.act_latency} --situ-latency {args.situ_latency}' + (f' --models {args.models}' if args.models else '') + (f' --format-config {args.format_config}' if args.format_config else ''),
                  sources=[dict(path=str(p.relative_to(ROOT)),sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                           for p in sorted(inputs)],assumptions=(HERE/'SPEC.md').read_text(encoding='utf-8'),
                  attention_partition='GPU only',act_latency=args.act_latency,situ_latency=args.situ_latency)
    checks=dict(models=len(models),cases=len(rows),all_mapped=len(rows)==len(models)*len(batches),
                all_capacity_finite=all(c['image_bytes']<=CAPACITY for r in rows for s in r['scenarios']
                                       for v in s['visits'] for c in v['mapping']['chips']),
                all_x_fifos_bounded=all(p['max_x_fifo']<=128 for p in profiles.values()),
                all_h_dependencies=all(p['d_first_matrix_issue']>=p['h_ready_cycle']
                                      for p in profiles.values()),
                attention_never_charged_to_npu=all(r['gpu_attention_cycles'] is None for r in rows),
                no_fabricated_tpot=all(r['full_model_tpot_ms'] is None for r in rows),
                unique_pass_profiles=len(profiles))
    assert all(v for v in checks.values() if type(v) is bool)
    for name,obj in [('results.json',rows),('pass_profiles.json',profiles),('manifest.json',manifest),('checks.json',checks)]:
        (out/name).write_text(json.dumps(obj,indent=2,ensure_ascii=False),encoding='utf-8')
    lines=['# Generic 64-tile NPU mapping and FFN latency','',
           f'**All {len(models)} selected presets map. Attention is on GPU.** These are conditional cycle-stepped NPU timings, not full TPOT.',
           'Serial expert/virtual passes; resident inputs/weights/contexts; 1 GHz (cycles / 1000 = µs).',
           'Generic ACT=24 cycles; SiTU ACT=72 cycles. MiniMax-M3 shows both unknown-bias scenarios.','',
           '| Model | Main-layer chips | Dense-layer chips | Main FFN µs B1 | B4 | B20 | Dense FFN µs B20 | All-layer NPU ms B20 |',
           '|---|---:|---:|---:|---:|---:|---:|---:|']
    def span(values,scale=1000):
        lo,hi=min(values)/scale,max(values)/scale
        return f'{lo:.3f}' if lo==hi else f'{lo:.3f}–{hi:.3f}'
    for key in models:
        matches=[r for r in rows if r['model']==key]
        last=next((r for r in matches if r['batch']==20),matches[-1])
        visits=last['scenarios'][0]['visits']
        mainchips='+'.join(str(v['mapping']['chip_count']) for v in visits if v['kind']!='dense') or '—'
        densechips='+'.join(str(v['mapping']['chip_count']) for v in visits if v['kind']=='dense') or '—'
        cols=[]
        for b in (1,4,20):
            r=next((r for r in matches if r['batch']==b),None)
            cols.append(span([s['moe_layer_npu_cycles'] if s['moe_layer_npu_cycles'] is not None
                              else s['dense_layer_npu_cycles'] for s in r['scenarios']]) if r else '—')
        densevals=[s['dense_layer_npu_cycles'] for s in last['scenarios'] if s['dense_layer_npu_cycles'] is not None]
        lines.append(f"| {key} | {mainchips} | {densechips} | {' | '.join(cols)} | "
                     f"{span(densevals) if densevals else '—'} | {span([s['all_layers_npu_cycles'] for s in last['scenarios']],1e6)} |")
    lines += ['','For the dense-only Qwen3-32B, main FFN columns show its dense layer.',
              'Kimi-K3 `routed+shared` chip counts and times represent distinct serial visits, with GPU work between/beside them excluded.',
              'Multiple main-layer chips mean EP shards of 64 tiles each; GPU partial combination and link time are unknown.',
              'All-layer NPU time includes dense and MoE layer counts. It is NOT token latency including GPU and transport.',
              '', '## Artifacts','',
              '- results.json: exact chip placement, finite image size, virtual chunks, token routing, timestamped worklists and scenarios.',
              '- pass_profiles.json: per-cycle tile/tree output, H slice arrivals, broadcasts, D sweep fences and counters.',
              '- manifest.json: pinned source hashes, command and all timing/partition assumptions.',
              '- checks.json: coverage, finite capacity/buffers and dependency checks.','',
              '## Unverified semantics','',
              'Generic activations and VACC/WPLACE are architecture-level extensions, not current rev4 RTL support. '
              'MiniMax-M3 retains unknown metadata; its numeric range is only the selected bias scenarios under fixed ACT timing, '
              'not an uncertainty bound over all possible implementations. FP8 activation and chunk casts are not claimed bit-identical to checkpoints.']
    (out/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps(dict(output=str(out),checks=checks),indent=2))


if __name__=='__main__':
    main()
