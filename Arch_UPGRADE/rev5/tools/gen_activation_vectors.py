"""Independent exact-primitive stimuli for ACT/divider/ROM RTL benches."""
from pathlib import Path
import argparse,hashlib,json,random,sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from model.activation import bits,fp_div,tanh,activation,configurations

def generate(out):
    out.mkdir(parents=True,exist_ok=True);rng=random.Random(817);counts={}
    edge=[0,0x80000000,1,0x80000001,0x007fffff,0x00800000,0x00800001,0x3f000000,
          0x3f800000,0x3f800001,0xbf800000,0x7f7fffff,0x7f800000,0xff800000,0x7fc00000,0x7f800001]
    count=0
    with (out/'div.txt').open('w') as f:
        def emit(a,b):
            nonlocal count
            f.write('%08x %08x %08x\n'%(a,b,fp_div(a,b)));count+=1
        for a in edge:
            for b in edge:emit(a,b)
        # Exact underflow midpoints, both tie parities/signs, and adjacent
        # normal/subnormal and overflow boundaries. Expected bits use Fraction.
        for x in (1,3,5,7,0x007ffffd,0x007fffff,0x00800001,0x00ffffff):
            for sign in (0,0x80000000):emit(x|sign,bits(2))
        for x in (0x007fffff,0x00800000,0x00800001,0x7f7ffffe,0x7f7fffff):
            for y in (0x3f7fffff,0x3f800000,0x3f800001):
                for sign in (0,0x80000000):emit(x|sign,y)
        for beta in (bits(4),bits(25)):
            for code in range(65536):emit(code<<16,beta)
        for _ in range(20000):emit(rng.getrandbits(32),rng.getrandbits(32))
    counts['division']=count
    with (out/'tanh.txt').open('w') as f:
        for code in range(65536):f.write('%04x %08x\n'%(code,tanh(code)))
    counts['tanh']=65536;count=0
    with (out/'act.txt').open('w') as f:
        for name,c in configurations():
            f.write('C '+' '.join('%08x'%x for x in c)+'\n')
            for j in range(256):
                if j==80:f.write('R\n')
                if j%17==0:f.write('B\n')
                gb,ub=((0,0) if j<128 else (0x3e80,0xbe00))
                fields=[gb,ub]
                for lane in range(4):
                    if j<32:
                        g=edge[(j+lane)%len(edge)];u=edge[(j*3+lane)%len(edge)];w=bits(1)
                    elif j<224:
                        g=bits(rng.uniform(-20,20));u=bits(rng.uniform(-40,40));w=bits(rng.uniform(-2,2))
                    else:g=rng.getrandbits(32);u=rng.getrandbits(32);w=bits(rng.uniform(-2,2))
                    fields.extend((g,u,w,activation(g,u,w,c,gb,ub)))
                f.write('A '+' '.join('%08x'%x for x in fields)+'\n');count+=1
            f.write('F\n')
    counts['activation_transactions']=count;counts['activation_lanes']=count*4;counts['configurations']=20
    for p in out.glob('*.txt'):p.write_bytes(p.read_text().encode('ascii'))
    for p in out.glob('*.hex'):p.write_bytes(p.read_text().encode('ascii'))
    manifest={'contract':'ACT-FIXED-ROM-1','seed':817,'counts':counts,
              'files':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.glob('*.txt'))}}
    (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(json.dumps(manifest));return manifest
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--outdir',type=Path,default=ROOT/'tests/activation_vectors');a=ap.parse_args();generate(a.outdir)
