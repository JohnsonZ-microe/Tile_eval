"""Executable physical-link stimulus + bit-exact expected phits for single Tile.

The other 63 Tiles are reference calculations, not instantiated RTL.
"""
from pathlib import Path
import sys,argparse,json,struct,itertools
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from model.reference import Upgrade,RramParameters,Identity,geometry,convert
from model.protocol import Command,control,data

class Script:
    def __init__(self,tile): self.lines=[];self.tile=tile;self.cases=[]
    def put(self,s): self.lines.append(s)
    def reset(self): self.put('0 6')
    def delay(self,n): self.put(f'4 {n}')
    def send(self,wire):
        p,s=wire;self.put(f'2 {s:08x} {int.from_bytes(p,"little"):0128x}')
    def program(self,address,word): self.put(f'1 {address:06x} {int.from_bytes(word,"little"):0256x}')
    def expect(self,identity,kind,stage=0,count=0,offset=0,payload=b''):
        p=struct.pack('<BBBBIII',kind,1,stage,count,identity.operation,identity.epoch,offset)+payload
        assert len(p)%16==0
        for i in range(0,len(p),16):
            sb=3|((16+self.tile)<<2)|((identity.operation&255)<<9)|((i+16==len(p))<<17)
            self.put(f'3 {sb:06x} {int.from_bytes(p[i:i+16],"little"):032x}')
    def ack(self,identity,stage,offset=0): self.expect(identity,11,stage,offset=offset)
    def release(self,identity):
        self.send(control(identity,self.tile,3));self.ack(identity,7);self.delay(6);self.put('6 0')
    def case(self,op,d,dt,fused=True,pattern='random'):
        seq=len(self.cases)+1;ident=Identity(seq,seq%3,seq%7,0)
        rng=np.random.default_rng(seq+500)
        x=rng.uniform(-2,2,d).astype('f4');r=rng.uniform(-1,1,d).astype('f4') if fused else None
        if pattern=='constant': x[:]=3
        if pattern=='near': x[:]=3;x[::2]=np.nextafter(np.float32(3),np.float32(4))
        if pattern=='subnormal': x[:]=np.float32(2**-149);r=np.zeros(d,dtype='f4')
        g=rng.uniform(.5,1.5,d).astype('f4');b=rng.uniform(-.1,.1,d).astype('f4') if op==3 else None
        params=RramParameters();params.program('p',g,b);m=Upgrade(params)
        types=[('BF16' if dt&(1<<i) else 'FP32') for i in range(4)]
        y=m.execute(op,x,identity=ident,residual=r,parameter='p',main_dtype=types[0],residual_dtype=types[1],out_dtype=types[2])
        width,counts=geometry(d);n=counts[self.tile];start=self.tile*width
        flags=8|int(fused)|(2 if fused and op!=4 else 0)|(4 if op==3 else 0)
        self.reset();self.put(f'5 {1 if seq%2 else 19}')
        for kind,base in (('gamma',1024),('beta',1200)):
            if kind=='beta' and op!=3: continue
            v=g if kind=='gamma' else b
            for k in range(0,n,32):
                pad=np.zeros(32,dtype='<f4');pad[:min(32,n-k)]=v[start+k:start+min(n,k+32)]
                self.program(base+k//32,pad.tobytes())
        self.send(Command(ident,d,self.tile,op,flags,dt,1024,1200,1024,1400).encode())
        self.ack(ident,1 if n else 3)
        for k in range(0,n,8):
            self.send(data(ident,self.tile,4,k,x[start+k:start+min(n,k+8)],bool(dt&1)))
            self.ack(ident,3 if k+8>=n else 2,0 if k+8>=n else k+8)
        if fused:
            for k in range(0,n,8):
                self.send(data(ident,self.tile,5,k,r[start+k:start+min(n,k+8)],bool(dt&2)))
                if k+8<n: self.ack(ident,4,k+8)
        for stage,name,coef_name in ((0,'mean','mean'),(1,'centered_square' if op==3 else 'square','rsqrt')):
            if op==4 or (stage==0 and op!=3): continue
            stats=[e for e in m.trace if e[0]=='stat' and e[1]==name and e[2]==self.tile]
            coeff=[e for e in m.trace if e[0]=='coefficient' and e[1]==coef_name][0][2]
            self.expect(ident,8,stage,payload=struct.pack('<fH',stats[0][4],n)+bytes(10))
            self.delay(37);self.send(control(ident,self.tile,2,stage,coeff))
        if op==4 and d==8192 and dt==0:
            self.put('5 0');self.delay(500);self.put('7 0');self.put('5 1')
        streams=[(9,y,bool(dt&4))]
        if flags&2: streams.append((10,m.residual(ident,types[3]),bool(dt&8)))
        for kind,values,bf in streams:
            for k in range(0,n,8):
                count=min(8,n-k);pad=np.zeros(8,dtype='<f4');pad[:count]=values[start+k:start+k+count]
                raw=(pad.view('u4')>>16).astype('<u2').tobytes() if bf else pad.tobytes()
                self.expect(ident,kind,count=count,offset=k,payload=raw)
        self.ack(ident,6);self.release(ident)
        self.cases.append(dict(operation=seq,opcode=op,d=d,dtypes=dt,fused=fused,pattern=pattern,tile=self.tile,count=n))
    def errors(self):
        if self.tile!=0: return
        # Wrong epoch data, nonfinite input, invalid RRAM bounds, no credit,
        # wrong token in coefficient, early release, reset with math in flight.
        for case in range(7):
            self.reset();ident=Identity(1000+case,2,3,0)
            cmd=Command(ident,512,0,2,8,0,1024,1200,1024,1400)
            if case==2: cmd.gamma_base=1400
            self.send(cmd.encode())
            if case==2: self.expect(ident,12,1);self.release(ident);continue
            self.ack(ident,1)
            if case==5:
                self.send(control(ident,0,3));self.expect(ident,12,2);self.release(ident);continue
            di=Identity(ident.operation,2,3,1) if case==0 else ident
            vals=[float('inf')]*8 if case==1 else [1.]*8
            self.send(data(di,0,4,0,vals,False))
            if case in (0,1): self.expect(ident,12,2 if case==0 else 3);self.release(ident);continue
            if case==3:
                self.send(data(ident,0,4,0,vals,False))
                self.expect(ident,12,2);self.release(ident);continue
            self.ack(ident,3)
            if case==6:
                self.delay(7);self.reset();self.put('6 0');continue
            self.expect(ident,8,1,payload=struct.pack('<fH',8.,8)+bytes(10))
            self.send(control(Identity(ident.operation,99,3,0),0,2,1,1.))
            self.expect(ident,12,2);self.release(ident)

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--outdir',type=Path,default=ROOT/'results/vectors');a=ap.parse_args()
    a.outdir.mkdir(parents=True,exist_ok=True);manifest=[]
    for tile in (0,1,63):
        s=Script(tile)
        for d,op,dt in itertools.product((1,63,65,128,512,1536,7168,8192),(2,3,4),range(16)):
            s.case(op,d,dt)
        for d,op,pattern in itertools.product((1,65,8192),(2,3),('constant','near')):
            s.case(op,d,0,False,pattern)
        s.case(4,65,0,True,'subnormal');s.errors()
        (a.outdir/f'tile{tile}.txt').write_text('\n'.join(s.lines)+'\n',encoding='ascii')
        manifest.extend(s.cases)
    (a.outdir/'manifest.json').write_text(json.dumps({'cases':manifest,'numeric_cases':len(manifest),
        'fault_scenarios':7,'scope':'single Tile files; global coefficients from 64-Tile reference'},indent=2))
    print('Generated',len(manifest),'numeric single-Tile scenarios and 7 fault scenarios')
if __name__=='__main__': main()
