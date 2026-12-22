"""Reproduce functional evidence and provenance; do not infer RTL performance."""
from pathlib import Path
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import platform
import sys
import unittest
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from model.upgrade import Upgrade, RramParameters, Identity, convert, LAYERNORM
from derive_yacc import derive

def digest(path): return hashlib.sha256(path.read_bytes()).hexdigest()
def dump(path, obj):
    def encode(x):
        if is_dataclass(x): return asdict(x)
        if isinstance(x,np.generic): return x.item()
        raise TypeError(type(x).__name__)
    path.write_text(json.dumps(obj,indent=2,default=encode),encoding='utf-8')

def main():
    out=ROOT/'results'; out.mkdir(exist_ok=True)
    manifest=json.loads((ROOT/'source_manifest.json').read_text(encoding='utf-8'))
    provenance=[]
    for f in manifest['files']:
        p=ROOT/f['copy']; src=Path(f['source'])
        item={'copy':f['copy'],'baseline_matches':digest(p)==f['sha256'],
              'source_matches':digest(src)==f['sha256'] if src.exists() else None}
        provenance.append(item)
    derived_ok=(ROOT/'rtl/pe4_yacc_upgrade.sv').read_text(encoding='utf-8')==derive()
    suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'))
    log=io.StringIO(); result=unittest.TextTestRunner(stream=log,verbosity=2).run(suite)
    (out/'functional-tests.txt').write_text(log.getvalue(),encoding='utf-8')

    d=7168; rng=np.random.default_rng(20261222)
    x=convert(rng.normal(size=d),'BF16'); r=convert(rng.normal(size=d),'BF16')
    g=rng.uniform(.5,1.5,d).astype(np.float32); b=rng.uniform(-.1,.1,d).astype(np.float32)
    p=RramParameters(); p.program('layer0.ln',g,b)
    m=Upgrade(p); key=Identity(1,0,0,0)
    y=m.execute(LAYERNORM,x,identity=key,residual=r,parameter='layer0.ln',out_dtype='FP32')
    s=np.add(x,r,dtype=np.float32); z=s.astype(np.float64); z-=z.mean()
    reference=z/np.sqrt(np.mean(z*z)+1e-6)*g.astype(np.float64)+b
    residual=m.residual(key,'BF16')
    np.savez_compressed(out/'example-inputs-7168.npz',main=x,residual=r,gamma=g,beta=b,
                        output=y,fp32_sum=s,residual_output=residual,fp64_reference=reference)
    dump(out/'example-layernorm-7168.json',{
        'configuration':{'D':d,'tiles':64,'input_dtype':'BF16','output_dtype':'FP32',
                         'operation':'FUSE_ADD_LAYERNORM','epsilon':1e-6,'seed':20261222},
        'artifact_kind':'functional_trace_not_timed_schedule',
        'output_bank':'A','fp32_sum_bank':'B','trace':m.trace,'rram_reads':p.read_log})
    adverse=[]
    for amplitude in (0.,.001):
        xx=np.full(d,100.,np.float32); xx[::2]+=amplitude
        pp=RramParameters(); pp.program('p',np.ones(d),np.zeros(d)); mm=Upgrade(pp)
        yy=mm.execute(LAYERNORM,xx,identity=key,parameter='p',main_dtype='FP32',out_dtype='FP32')
        zz=xx.astype(np.float64); zz-=zz.mean(); rr=zz/np.sqrt(np.mean(zz*zz)+1e-6)
        adverse.append({'mean_level':100,'alternating_amplitude':amplitude,
                        'max_abs_error_vs_fp64':float(np.max(np.abs(yy-rr)))})
    verified=result.wasSuccessful() and derived_ok and all(
        a['baseline_matches'] and a['source_matches'] is not False for a in provenance)
    data={'revision':'0.2','time_utc':datetime.now(timezone.utc).isoformat(),
          'python':platform.python_version(),'numpy':np.__version__,
          'functional_tests':{'run':result.testsRun,'failures':len(result.failures),
                              'errors':len(result.errors),'passed':result.wasSuccessful()},
          'derived_yacc_matches':derived_ok,'provenance':provenance,
          'numerical_diagnostics':{'example_max_abs_error_vs_fp64':float(np.max(np.abs(y-reference))),
             'near_constant_layernorm':adverse,
             'scalar_division_reference':'FP32(sum / FP32(D)); not reciprocal multiply',
             'reciprocal_multiply_counterexample':{
                 'D':7168,'constant_input':100,
                 'mean_via_reciprocal':float(np.float32(np.float32(716800)*np.float32(1/7168))),
                 'mean_via_division':float(np.float32(np.float32(716800)/np.float32(7168))),
                 'measured_prior_max_abs_output_error':0.007629172410815954},
             'qualification':'synthetic stimuli only; not GPU bit parity or task accuracy'},
          'missing_evidence':['dynamic RTL simulation','STEP regression simulation','Norm hardware integration',
                              'tree/backpressure simulation','full model numerical validation',
                              'cycle model','synthesis/PPA'],
          'functional_and_provenance_checks_passed':verified}
    dump(out/'verification.json',data)
    print(log.getvalue())
    print(json.dumps({k:v for k,v in data.items() if k not in ('provenance',)},indent=2))
    if not verified: raise SystemExit(1)

if __name__=='__main__': main()
