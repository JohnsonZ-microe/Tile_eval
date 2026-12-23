"""Measure STEP component edges and expose autonomous-model phase deltas.

This is a diagnostic, not same-input raw replay or whole Tile calibration.
No offsets are fitted. Phase spans exclude command admission and compare
first memory issue to final consume, using the declared regression config.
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
    ap.add_argument('--checks',type=Path,required=True)
    ap.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[3])
    ap.add_argument('--out',type=Path,required=True)
    a=ap.parse_args();root=a.root.resolve()
    sys.path.insert(0,str(root));sys.path.insert(0,str(root/'baseline/Tile_eval/rev4/model'))
    from calibration_compare import read_events
    from model.tile_cycles import TileCycleModel
    rows=read_events(a.trace);checks=json.loads(a.checks.read_text())
    if not rows or not any(e['event']=='alarm_end_v1' for e in rows):raise ValueError('unfinished STEP trace')
    channels=collections.defaultdict(list)
    for e in rows:channels[e['event']].append(e)
    stats={}
    for start,end in (('memory_issue','memory_return'),('memory_issue','memory_consume'),
                       ('pe_accept','pe_commit_visible'),('staging_request','staging_consume'),
                       ('hbank_request','hbank_consume'),('act_accept','act_consume')):
        left,right=channels[start],channels[end]
        if not left or len(left)!=len(right):raise ValueError('incomplete '+start+' / '+end)
        histogram=collections.Counter()
        for x,y in zip(left,right):
            if x['epoch']!=y['epoch'] or y['cycle']<=x['cycle']:raise ValueError('bad component ordering')
            histogram[y['cycle']-x['cycle']]+=1
        stats[start+' -> '+end]=dict(transactions=len(left),samples=[left[0]['sample'],right[0]['sample']],histogram=dict(sorted(histogram.items())))
    comparisons=[];index=0
    for fmt in checks['formats']:
        for tokens in checks['tokens']:
            pass_id=5+index;bias=index%2==0;index+=1
            report=TileCycleModel(fmt=fmt,n_tok=tokens,bias_en=bias,environment='rev4_compat').run_pass()
            for phase,timing in enumerate(report.phases):
                issue=[e['cycle'] for e in channels['memory_issue'] if e['pass']==pass_id and e['phase']==phase]
                consume=[e['cycle'] for e in channels['memory_consume'] if e['pass']==pass_id and e['phase']==phase]
                if not issue or len(issue)!=len(consume):raise ValueError('missing phase')
                actual=max(consume)-min(issue)
                predicted=timing.last_consume-timing.first_issue
                comparisons.append(dict(fmt=fmt,tokens=tokens,bias=bias,pass_id=pass_id,phase=timing.phase,
                    rtl_issue_to_last_consume=actual,autonomous_model_issue_to_last_consume=predicted,
                    delta_rtl_minus_model=actual-predicted))
    if len(comparisons)!=2*checks['scenarios']:raise ValueError('incomplete STEP scenarios')
    result=dict(status='diagnostic_complete',whole_tile_calibrated=False,
        scope='observed component spans and autonomous phase comparison; inputs are not raw-replayed into model',
        warning='No global offset correction. Full finish is not compared because driver/raw-input and standalone DRAIN schedules differ.',
        component_spans=stats,phase_comparisons=comparisons,
        sha256={str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__),a.trace,a.checks,root/'model/tile_cycles.py')})
    a.out.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(dict(status=result['status'],phases=len(comparisons),deltas=sorted({c['delta_rtl_minus_model'] for c in comparisons}))))

if __name__=='__main__':main()
