"""Profile Rev5 STEP/vector cycles or sweep one explicit environment delay."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from model.tile_cycles import TileCycleModel, rev4_compat


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--kind',choices=['step','vector'],default='step')
    ap.add_argument('--environment',help='JSON file or explicit rev4_compat profile')
    ap.add_argument('--fmt',default='fp4');ap.add_argument('--tokens',type=int,default=4)
    ap.add_argument('--passes',type=int,default=1);ap.add_argument('--bias',action='store_true')
    ap.add_argument('--activation',default='clamp10')
    ap.add_argument('--activation-words',help='eight comma-separated uint32 words, decimal or 0xhex')
    ap.add_argument('--opcode',choices=['ADD','RMSNORM','LAYERNORM'],default='RMSNORM')
    ap.add_argument('--d',type=int,default=8192);ap.add_argument('--tile',type=int,default=0)
    ap.add_argument('--fused',action='store_true');ap.add_argument('--beta',action='store_true')
    ap.add_argument('--export-residual',action='store_true')
    ap.add_argument('--dtypes',default='BF16,BF16,BF16,BF16')
    ap.add_argument('--sweep',help='environment key=value1,value2,...')
    ap.add_argument('--out',type=Path);ap.add_argument('--events',action='store_true')
    ap.add_argument('--evidence',type=Path,help='successful run_timing manifest; hashes must match current sources')
    a=ap.parse_args()
    env=rev4_compat() if a.environment=='rev4_compat' else (json.loads(Path(a.environment).read_text(encoding='utf-8')) if a.environment else {})
    variants=[(None,None)]
    if a.sweep:
        key,values=a.sweep.split('=',1);variants=[(key,int(v)) for v in values.split(',')]
    activation=tuple(int(v,0) for v in a.activation_words.split(',')) if a.activation_words else a.activation
    evidence=None
    if a.evidence:
        evidence=json.loads(a.evidence.read_text(encoding='utf-8'))
        if evidence.get('status')!='passed' or not evidence.get('checks') or not evidence.get('source_hashes'):
            ap.error('evidence is not a completed timing capture')
        sys.path.insert(0,str(ROOT/'tools'))
        from frozen_inputs import source_paths
        if set(evidence['source_hashes'])!=source_paths(ROOT):
            ap.error('evidence source inventory does not match current model')
        for name,digest in evidence['source_hashes'].items():
            path=(ROOT/name).resolve()
            if ROOT not in path.parents or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
                ap.error('evidence source mismatch: '+name)
        evidence={k:evidence[k] for k in ('tool','scope','checks')}
    reports=[]
    for key,value in variants:
        config=dict(env)
        if key:config[key]=value
        m=TileCycleModel(fmt=a.fmt,n_tok=a.tokens,bias_en=a.bias,activation=activation,environment=config)
        if a.kind=='step':r=m.run_step(a.passes)
        else:
            dt=a.dtypes.split(',')
            if len(dt)!=4:ap.error('--dtypes needs four values')
            r=m.run_vector(a.opcode,a.d,a.tile,fused=a.fused,beta=a.beta,export_residual=a.export_residual,
                main_dtype=dt[0],residual_dtype=dt[1],out_dtype=dt[2],residual_out_dtype=dt[3])
        result=r.summary()
        if evidence:result['observed_component_evidence']=evidence
        if a.events:result['events']=r.events
        reports.append(result)
    output=dict(model='rev5-cycle-performance-v1',source_hashes={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in
        (ROOT/'model/tile_cycles.py',ROOT/'baseline/Tile_eval/rev4/model/tile_cycles.py')},reports=reports)
    text=json.dumps(output,indent=2)+'\n'
    if a.out:
        a.out.parent.mkdir(parents=True,exist_ok=True);a.out.write_text(text,encoding='utf-8')
    else:print(text)

if __name__=='__main__':main()
