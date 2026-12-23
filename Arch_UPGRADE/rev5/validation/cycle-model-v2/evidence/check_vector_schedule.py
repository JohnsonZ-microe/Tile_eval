"""Audit measured vector work and fast-credit schedules against the model.

All manifest numeric cases must appear; all port counts are checked. Absolute
request/packet/lease clocks are compared only for the period=1 scenarios.
The explicit 500-cycle credit-stop case and period=19 return policy are not
silently interpreted as the model's different delay-after-receive policy.
"""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import sys


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('trace',type=Path)
    ap.add_argument('--tile',type=int,required=True)
    ap.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[3])
    ap.add_argument('--out',type=Path,required=True)
    a=ap.parse_args();root=a.root.resolve()
    sys.path.insert(0,str(root));sys.path.insert(0,str(root/'tools'))
    from model.tile_cycles import TileCycleModel
    from analyze_timing import read_trace,analyze
    rows=read_trace(a.trace);latency=analyze(rows)
    manifest=root/'results/vectors/manifest.json'
    cases=[c for c in json.loads(manifest.read_text())['cases'] if c['tile']==a.tile]
    if not cases:raise ValueError('missing numeric manifest')
    events=collections.defaultdict(list)
    for e in rows:events[e['operation']].append(e)
    windows={w['operation']:w for w in latency['vector_windows']}
    result=dict(status='running',tile=a.tile,numeric_cases=0,fast_schedules=0,
        scope='numeric request counts and observed fast-credit request/packet/lease edges; not full Tile calibration',
        skipped_schedules=[],failure_examples=[])
    kinds={'begin_ack':(11,1),'main_row_ack':(11,2),'main_ready':(11,3),'residual_row_ack':(11,4),
        'stat_mean':(8,0),'stat_scale':(8,1),'export':(9,0),'export_residual':(10,0),'done':(11,6),'release_ack':(11,7)}
    def req(e):
        if e['event']=='bank_req':return 'bank_write' if e['detail'] else 'bank_read'
        if e['event']=='math_req':return 'mul' if e['detail']==0 else 'add'
        if e['event']=='param_req':return 'param'
    for c in cases:
        op=c['operation'];observed=events[op]
        begin=[e['cycle'] for e in observed if e['event']=='down' and e['stage']==6 and e['detail']==0]
        if len(begin)!=1 or op not in windows:raise ValueError('missing/duplicate operation '+str(op))
        dt=['BF16' if c['dtypes']&(1<<i) else 'FP32' for i in range(4)]
        m=TileCycleModel().run_vector(c['opcode'],c['d'],c['tile'],fused=c['fused'],beta=c['opcode']==3,
            export_residual=c['fused'] and c['opcode']!=4,main_dtype=dt[0],residual_dtype=dt[1],out_dtype=dt[2],residual_out_dtype=dt[3],
            operation=op,environment=dict(row_delay=2,up_credit_period=1,main_ready_delay=0,coef_delay_mean=39,coef_delay_scale=39,release_delay=2))
        counts=collections.Counter(req(e) for e in observed if req(e))
        expected={p:m.counters[p] for p in ('bank_read','bank_write','mul','add','param')}
        if expected!={p:counts[p] for p in expected}:raise ValueError('request count mismatch '+str(op))
        result['numeric_cases']+=1
        skip='period19 uses global modulo return policy' if op%2==0 else ('explicit 500-cycle credit pause' if c['opcode']==4 and c['d']==8192 and c['dtypes']==0 else None)
        if skip:
            result['skipped_schedules'].append(dict(operation=op,reason=skip));continue
        pairs={
            'request_edges': ([(e['cycle']-begin[0],req(e)) for e in observed if req(e)],
                              [(e['cycle'],e['port']) for e in m.events if e['event']=='req_fire']),
            'event_capture_edges': ([(e['cycle']-begin[0],e['detail'],e['stage']) for e in observed if e['event']=='event_fire'],
                              [(e['cycle'],*kinds[e['kind']]) for e in m.events if e['event']=='event_fire']),
            'physical_output_edges': ([e['cycle']-begin[0] for e in observed if e['event']=='up_observed'],
                              [e['cycle'] for e in m.events if e['event']=='up_observed']),
            'lease_edges': ([(e['event'],e['cycle']-begin[0]) for e in observed if e['event'] in ('lock_grant','lock_release')],
                              [(e['event'],e['cycle']) for e in m.events if e['event'] in ('lock_grant','lock_release')])}
        failed=False
        for label,(actual,predicted) in pairs.items():
            if actual!=predicted:
                failed=True
                first=next((i for i,(x,y) in enumerate(zip(actual,predicted)) if x!=y),min(len(actual),len(predicted)))
                result['failure_examples'].append(dict(operation=op,comparison=label,index=first,
                    actual=actual[first:first+2],predicted=predicted[first:first+2],lengths=[len(actual),len(predicted)]))
        if not failed:result['fast_schedules']+=1
    result['status']='failed' if result['failure_examples'] else 'passed'
    result['source_hashes']={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__),a.trace,manifest,root/'model/tile_cycles.py',root/'tools/analyze_timing.py')}
    a.out.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('source_hashes','skipped_schedules','failure_examples')}))
    print('mismatches',result['failure_examples'][:4])
    return 0 if result['status']=='passed' else 1

if __name__=='__main__':raise SystemExit(main())
