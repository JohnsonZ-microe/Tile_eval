"""Publish a new source/stimulus ledger; never update the migration ledger."""
from pathlib import Path
import json
from frozen_inputs import ROOT,LEDGER,source_paths,VECTOR_FILES,sha

def main():
    names=source_paths(ROOT)|{'results/vectors/'+n for n in VECTOR_FILES}
    record={'contract':'ACT-FIXED-ROM-1','version':1,'dynamic_rtl':'not_implied',
            'historical_migration_ledger':'docs/migration/rev5-import-20261222.json',
            'files':{n:sha(ROOT/n) for n in sorted(names)}}
    p=ROOT/LEDGER;p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(record,indent=2)+'\n',encoding='utf-8')
    print('published %d source/stimulus hashes: %s'%(len(names),p))
if __name__=='__main__':main()
