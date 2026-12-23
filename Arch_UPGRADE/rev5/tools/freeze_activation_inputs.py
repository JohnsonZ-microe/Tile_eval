"""Publish a new immutable source/stimulus ledger, refusing existing paths."""
import argparse
from pathlib import Path
import json
from frozen_inputs import ROOT,LEDGER,source_paths,VECTOR_FILES,sha

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--ledger',default=LEDGER)
    a=ap.parse_args()
    p=(ROOT/a.ledger).resolve()
    if ROOT/'validation' not in p.parents or p.suffix!='.json':
        raise ValueError('ledger must be a new JSON path under validation')
    if p.exists():raise FileExistsError('immutable ledger already exists: '+str(p))
    names=source_paths(ROOT)|{'results/vectors/'+n for n in VECTOR_FILES}
    record={'contract':'ACT-FIXED-ROM-1','version':2,'snapshot':'REV5-CYCLE-PERFORMANCE-1',
            'dynamic_rtl':'not_implied',
            'predecessor':'validation/cycle-model-v1/inputs.json',
            'files':{n:sha(ROOT/n) for n in sorted(names)}}
    p.parent.mkdir(parents=True,exist_ok=True)
    with p.open('x',encoding='utf-8') as f:json.dump(record,f,indent=2);f.write('\n')
    print('published %d source/stimulus hashes: %s'%(len(names),p))
if __name__=='__main__':main()
