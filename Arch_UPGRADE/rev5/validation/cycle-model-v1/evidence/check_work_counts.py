"""Reproduce the numeric-scenario RTL/model request-count audit.

This checks work counts, not total-cycle equivalence. Fault scenarios are
outside the numeric manifest and are reported separately.
"""
import argparse
import collections
import csv
import hashlib
import json
from pathlib import Path
import sys


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('trace',type=Path)
    ap.add_argument('--tile',type=int,required=True)
    ap.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[3])
    ap.add_argument('--out',type=Path)
    a=ap.parse_args();root=a.root.resolve();sys.path.insert(0,str(root))
    from model.tile_cycles import TileCycleModel
    manifest=root/'results/vectors/manifest.json'
    cases=[c for c in json.loads(manifest.read_text())['cases'] if c['tile']==a.tile]
    if not cases:raise ValueError('no numeric scenarios for Tile')
    actual=collections.defaultdict(collections.Counter);seen=set()
    with a.trace.open(newline='',encoding='utf-8') as f:
        for e in csv.DictReader(f):
            name=e['event'];detail=int(e['detail']);op=int(e['operation'])
            if name=='event_fire':seen.add(op)
            if name=='bank_req':actual[op]['bank_write' if detail else 'bank_read']+=1
            elif name=='math_req':actual[op]['mul' if detail==0 else 'add']+=1
            elif name=='param_req':actual[op]['param']+=1
    for c in cases:
        if c['operation'] not in seen:raise ValueError('scenario missing from trace')
        dt=['BF16' if c['dtypes']&(1<<i) else 'FP32' for i in range(4)]
        r=TileCycleModel().run_vector(c['opcode'],c['d'],c['tile'],fused=c['fused'],beta=c['opcode']==3,
            export_residual=c['fused'] and c['opcode']!=4,main_dtype=dt[0],residual_dtype=dt[1],out_dtype=dt[2],residual_out_dtype=dt[3],
            environment=dict(row_delay=2,up_credit_period=1,main_ready_delay=0,coef_delay_mean=39,coef_delay_scale=39))
        expected={k:r.counters[k] for k in ('bank_read','bank_write','mul','add','param')}
        observed={k:actual[c['operation']][k] for k in expected}
        if expected!=observed:raise ValueError(str((c,expected,observed)))
    paths=[Path(__file__),a.trace,manifest,root/'model/tile_cycles.py']
    result=dict(status='passed',scope='request counts only; not complete cycle calibration',tile=a.tile,numeric_cases=len(cases),
        extra_operation_ids=sorted(seen-{c['operation'] for c in cases}),
        sha256={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths})
    text=json.dumps(result,indent=2)+'\n'
    if a.out:a.out.write_text(text,encoding='utf-8')
    else:print(text)

if __name__=='__main__':main()
