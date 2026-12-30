"""Reproducible single-tile model sensitivity, not RTL throughput evidence."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
MODEL=ROOT/'Tile_eval/rev4/model/tile_cycles.py'
sys.path.insert(0,str(MODEL.parent))
from tile_cycles import TileCycleModel, FORMATS


def evaluate():
    rows=[]
    cases={'default':{},'slow_input':dict(x_gap=8,h_gap=8),
           'slow_up_credit':dict(up_credit_period=16)}
    for fmt in FORMATS:
        for tokens in range(1,5):
            for name,parameters in cases.items():
                model=TileCycleModel(fmt=fmt,n_tok=tokens,**parameters)
                report=model.run_pass()
                gu=report.phases[0]
                accepts=[entry['cycle'] for entry in model.events if entry['event']=='pe_accept']
                if report.stalls['rram_credit']!=report.stalls['rram_inflight']+report.stalls['rq_full']:
                    raise ValueError('memory stall decomposition does not conserve aggregate')
                rows.append(dict(format=FORMATS[fmt],tokens=tokens,scenario=name,parameters=parameters,
                                 finish_cycle=report.finish_cycle,gu_words_per_cycle=gu.matrix_rate,
                                 pe_accepts=len(accepts),pe_active_span=accepts[-1]-accepts[0]+1,
                                 stalls=report.stalls,counters=report.counters))
    return rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.output.exists():parser.error('output must be a new directory')
    rows=evaluate()
    manifest=dict(schema=1,created=datetime.now(timezone.utc).isoformat(),
                  evidence='analytical model; not RTL calibrated',
                  sources=[dict(path=str(path.relative_to(ROOT)).replace('\\','/'),
                                sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                           for path in (MODEL,Path(__file__).resolve())],
                  constraints=['one GU/D pass; no bias; no full network',
                               'rram_credit is legacy aggregate; do not add to its subtotals',
                               'inflight priority over RQ-full when both block',
                               'issue stalls may coincide with consume occupancy stalls',
                               'input/credit gaps are sensitivity parameters, not measured traffic'])
    args.output.mkdir(parents=True)
    for name,value in (('results.json',rows),('manifest.json',manifest)):
        (args.output/name).write_text(json.dumps(value,indent=2),encoding='utf-8')
    lines=['# Tile throughput sensitivity','',manifest['evidence'],'',
           '| Format | Tokens | Scenario | Finish cycle | GU words/cycle | Inflight stall | RQ-full stall | RF occupancy stall |',
           '|---|---:|---|---:|---:|---:|---:|---:|']
    for row in rows:
        lines.append('| %s | %s | %s | %s | %.6f | %s | %s | %s |'%(
            row['format'],row['tokens'],row['scenario'],row['finish_cycle'],row['gu_words_per_cycle'],
            row['stalls']['rram_inflight'],row['stalls']['rq_full'],row['stalls']['occupancy']))
    lines.extend(['','## Interpretation boundaries','']+['- '+item for item in manifest['constraints']])
    (args.output/'REPORT.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(json.dumps(dict(rows=len(rows),output=str(args.output),status='model evaluation completed')))


if __name__=='__main__':main()
