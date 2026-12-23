"""Measure ROM-input BF16 quantization against FP32-input nonlinear math.
This is a sampled numerical characterization, not model accuracy evidence.
"""
from pathlib import Path
import argparse,json,math,random,sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from model import activation as a

def nonlinear(x,kind):
    v=a.value(x)
    if math.isnan(v):return a.NAN
    if kind=='tanh':return a.bits(math.tanh(v))
    if v>=0:return a.bits(1/(1+math.exp(-v)))
    e=math.exp(v);return a.bits(e/(1+e))

def reference(g,u,w,c):
    qg=a.clamp(a.bf16(a.fp_add(g,0))<<16,c[1],c[2]);qu=a.clamp(a.bf16(a.fp_add(u,0))<<16,c[3],c[4])
    def soft(x,b):return x if b&0x7fffffff==0 else a.fp_mul(b,nonlinear(a.fp_div(x,b),'tanh'))
    gate=a.fp_mul(soft(qg,c[6]),nonlinear(a.fp_mul(c[0],qg),'sigmoid'))
    up=soft(qu,c[7]);up=a.fp_add(up,c[5]) if c[5]&0x7fffffff else up
    return a.bf16(a.fp_mul(a.fp_mul(gate,up),w))

def evaluate(count=2048):
    rng=random.Random(817);rows=[]
    for name,c in a.configurations():
        mismatches=0;max_abs=0;max_rel=0;max_ulp=0;ss=0
        for _ in range(count):
            g,u,w=[a.bits(rng.uniform(-32,32)),a.bits(rng.uniform(-40,40)),a.bits(rng.uniform(-2,2))]
            got=a.activation(g,u,w,c);ref=reference(g,u,w,c)
            x,y=a.value(got<<16),a.value(ref<<16);err=abs(x-y)
            mismatches+=got!=ref;max_abs=max(max_abs,err);ss+=err*err
            if y:max_rel=max(max_rel,err/abs(y))
            def key(b):return (0x8000-(b&0x7fff)) if b&0x8000 else 0x8000+b
            max_ulp=max(max_ulp,abs(key(got)-key(ref)))
        rows.append(dict(configuration=name,samples=count,bf16_output_mismatches=mismatches,max_abs_error=max_abs,
                         max_relative_error_nonzero_reference=max_rel,max_bf16_encoding_distance=max_ulp,rms_abs_error=math.sqrt(ss/count)))
    return {'seed':817,'scope':'sampled ROM-input quantization; GU/output BF16 identical in both references',
            'domain':{'gate':[-32,32],'up':[-40,40],'weight':[-2,2],'bias':0},'configurations':rows}
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',type=Path,default=ROOT/'results/activation-local/precision.json');a_=ap.parse_args()
    report=evaluate();a_.out.parent.mkdir(parents=True,exist_ok=True);a_.out.write_text(json.dumps(report,indent=2)+'\n');print(a_.out)
