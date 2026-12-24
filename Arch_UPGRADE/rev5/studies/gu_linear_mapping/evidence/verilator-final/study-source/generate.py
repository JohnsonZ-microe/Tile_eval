"""Real-shape synthetic mapping stimuli; scalar oracle independent of TileRef/ACT."""
import argparse
from fractions import Fraction
import json
from pathlib import Path
import struct
import mapping as m

def fp(x):return struct.unpack('<f',struct.pack('<f',float(x)))[0]
def e4(c):
 e=(c>>3)&15;f=c&7
 if c&127==127:raise ValueError('nonfinite')
 x=Fraction(f,512) if e==0 else Fraction(8+f)*Fraction(2)**(e-10)
 return -x if c&128 else x
def bf(x):
 b=struct.unpack('<I',struct.pack('<f',x))[0]
 return ((b+32767+((b>>16)&1))&0xffffffff)>>16
def active(k):return {0,1,31,32,127,128,256,k-32,k-1}
def fixture(o):
 positions=active(o['K'])
 def weight(g,n,k):return (0x38,0x3c,0xb8,0x30)[(g+3*n+k)%4] if k in positions else 0
 def scale(g,n,b):return 0x3f000001+((g*13+n*7+b)%9)*0x100003
 def xcode(g,l,k):return (0x38,0xb8,0x30,0x40)[(g+l+k)%4] if k in positions else 0
 def xscale(g,l,b):return 126+(g+l+b)%3
 return weight,scale,xcode,xscale
def oracle(o,p,tile,nt):
 w,s,x,xs=fixture(o);out=[]
 for lane in range(nt):
  row=[]
  for col in range(36):
   coord=m.coordinate(o,p,tile,col)
   if coord is None:row.append(0);continue
   g,n=coord;acc=0.0
   for kb in range(160):
    dot=sum((e4(w(g,n,k))*e4(x(g,lane,k)) for k in active(o['K']) if k//32==kb),Fraction(0))
    partial=fp(dot)
    partial=fp(partial*2.0**(xs(g,lane,kb)-127))
    partial=fp(partial*m.value(s(g,n,kb//4)))
    acc=partial if kb==0 else fp(acc+partial)
   row.append(bf(fp(acc+0.0)))
  out.append(row)
 return out

def cases():
 out=[]
 for row in m.OPERATORS:
  o=m.plan(row[0]);p=dict(o['passes'][-1]);tile=(p['valid_n']-1)//36
  out.append((o,p,tile,1))
 for name in ('attention.wq_b','attention.wo_a'):
  o=m.plan(name);out.append((o,dict(o['passes'][0]),0,1))
 for nt in (2,3,4):
  o=m.plan('indexer.weights_proj',nt);out.append((o,dict(o['passes'][0]),0,nt))
 return out

def generate(out):
 out.mkdir(parents=True,exist_ok=False);script=[];expect=[];meta=[]
 for i,(o,p,tile,nt) in enumerate(cases()):
  p.update(index=i,tag=40+i,ctx=i%2,gu_base=0 if i%2==0 else 4494,d_base=0,chip=0)
  w,s,x,xs=fixture(o)
  image=dict(m.gu_image(o,p,tile,w,s))
  if i==0:image.update(m.cleanup_image())
  path=out/('image-%02d.hex'%i)
  path.write_text(''.join('%08x %0256x\n'%(a,image[a]) for a in sorted(image)),encoding='ascii')
  script.append('L %d'%i);script+=m.command_sequence(o,p,nt,x,xs)
  expected=oracle(o,p,tile,nt);packets=m.hup_encode(expected,p['tag'],16)
  packets += [(1|(16<<2)|((lane<<1)<<9)|(1<<17),0) for lane in range(nt)]
  expect+=packets
  meta.append(dict(case=i,operator=o['operator'],K=o['K'],N=o['N'],groups=o['groups'],group=p['group'],
   segment=p['segment'],logical_tile_fixture=tile,physical_tile=0,n_tok=nt,gu_base=p['gu_base'],ctx=p['ctx'],
   phits=len(packets),gu_tag=p['tag'],image_words=len(image),image_sha256=m.sha(path),
   note='Logical tile weights relocated to physical Tile0 fixture; host demultiplex tested separately across all64 sources'))
 (out/'script.txt').write_text('\n'.join(script)+'\n',encoding='ascii')
 (out/'expect.txt').write_text(''.join('%06x %032x\n'%p for p in expect),encoding='ascii')
 (out/'checks.txt').write_text('%d %d %d\n'%(len(meta),len(expect),sum(z['n_tok'] for z in meta)),encoding='ascii')
 result=dict(cases=meta,total_phits=len(expect),phase_count=2*len(meta),reset_count=1,
  source_model='pinned official config shapes; synthetic nonzero weights and activations',
  oracle='independent Fraction E4M3 dot32; struct FP32 RNE; separate scaled partial accumulation; BF16 RNE',
  fixed_geometry=dict(K=5120,N_per_tile=36,VSPLIT=1,RRAM_WORDS=8192),
  files={p.name:m.sha(p) for p in out.iterdir() if p.is_file()})
 (out/'manifest.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
 print('Generated %d cases, %d phits'%(len(meta),len(expect)));return result

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True);a=p.parse_args();generate(a.out)
