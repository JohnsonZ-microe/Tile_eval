import unittest,struct,itertools,math,json,hashlib
from pathlib import Path
import numpy as np
from model.reference import Upgrade,RramParameters,Identity,geometry,convert,RMSNORM,LAYERNORM,ADD
from model.hub import Collector,Statistic,StageBarrier,RowCredits
from model.protocol import Command,control,data,UpAssembler
from model.hdma import Ing,Header,Hdma,align64
from model.integration import HubSession,ParameterBinding,begin_commands

ROOT=Path(__file__).resolve().parents[1]
DIMS=(1,63,65,128,512,1536,7168,8192)
ID=Identity(7,2,3,0)

def r32(x): return struct.unpack('<f',struct.pack('<f',float(x)))[0]
def tree(values):
    a=list(values)
    while len(a)>1: a=[r32(a[i]+a[i+1]) for i in range(0,len(a),2)]
    return a[0]
def independent(op,x,r,g,b,eps,main_dt,res_dt,out_dt):
    # Scalar Python double arithmetic rounded after EACH FP32 primitive.
    # FP32 products/additions have sufficient precision here before r32;
    # sqrt/division are independently rounded through struct packing.
    a=list(map(float,convert(x,main_dt)))
    if r is not None: a=[r32(v+w) for v,w in zip(a,map(float,convert(r,res_dt)))]
    if op==ADD: return convert(a,out_dt),a
    width,counts=geometry(len(a))
    def reduce(fn):
        partial=[]
        for t,n in enumerate(counts):
            acc=0.
            for start in range(0,n,8):
                row=[fn(a[t*width+j]) for j in range(start,min(n,start+8))]
                row += [0.]*(8-len(row));acc=r32(acc+tree(row))
            partial.append(acc)
        return tree(partial)
    mu=r32(reduce(lambda v:v)/len(a)) if op==LAYERNORM else 0.
    center=lambda v:r32(v-mu) if op==LAYERNORM else v
    q=reduce(lambda v:r32(center(v)*center(v)))
    v=r32(q/len(a));u=r32(v+r32(eps));root=r32(math.sqrt(u));scale=r32(1./root)
    y=[r32(r32(center(v)*scale)*float(g[i])) for i,v in enumerate(a)]
    if op==LAYERNORM and b is not None: y=[r32(v+float(b[i])) for i,v in enumerate(y)]
    return convert(y,out_dt),a

class Numerics(unittest.TestCase):
    def test_dimension_dtype_opcode_matrix(self):
        rng=np.random.default_rng(505)
        for d,op,dt in itertools.product(DIMS,(RMSNORM,LAYERNORM,ADD),itertools.product(('BF16','FP32'),repeat=3)):
            with self.subTest(d=d,op=op,dt=dt):
                x=rng.uniform(-2,2,d).astype('f4');r=rng.uniform(-1,1,d).astype('f4')
                g=rng.uniform(.5,1.5,d).astype('f4');b=rng.uniform(-.1,.1,d).astype('f4')
                p=RramParameters();p.program('p',g,b);m=Upgrade(p)
                y=m.execute(op,x,identity=ID,residual=r,parameter='p',main_dtype=dt[0],residual_dtype=dt[1],out_dtype=dt[2])
                expect,s=independent(op,x,r,g,b,1e-6,*dt)
                np.testing.assert_array_equal(y.view('u4'),expect.view('u4'))
                if op!=ADD:
                    np.testing.assert_array_equal(m.residual(ID,'FP32').view('u4'),np.asarray(s,dtype='f4').view('u4'))
                    self.assertEqual(m.output_bank,0);self.assertEqual(m.sum_bank,1)
                m.release(ID)
    def test_independent_norm_constants_and_near_constants(self):
        for d,op,near in itertools.product(DIMS,(2,3),(False,True)):
            x=np.full(d,3,dtype='f4')
            if near: x[::2]=np.nextafter(np.float32(3),np.float32(4))
            p=RramParameters();p.program('p',np.ones(d,dtype='f4'),np.full(d,.25,dtype='f4'))
            m=Upgrade(p);y=m.execute(op,x,identity=ID,parameter='p',main_dtype='FP32',out_dtype='FP32')
            e,_=independent(op,x,None,np.ones(d),np.full(d,.25),1e-6,'FP32','FP32','FP32')
            np.testing.assert_array_equal(y.view('u4'),e.view('u4'))
            self.assertEqual(m.output_bank,1)
            self.assertTrue(np.isnan(m.banks[63,0,m.counts[63]:]).all())
    def test_subnormal_retained(self):
        x=np.asarray([1,0x80000001,0x00010000],dtype='u4').view('f4')
        m=Upgrade();y=m.execute(4,x,identity=ID,residual=np.zeros(3),main_dtype='FP32',residual_dtype='FP32',out_dtype='FP32')
        np.testing.assert_array_equal(y.view('u4'),x.view('u4'))
    def test_numerical_errors_invalidate(self):
        for x,r in (([float('nan')],[0]),([float('inf')],[0]),([3e38],[3e38])):
            m=Upgrade()
            with self.assertRaises((ValueError,FloatingPointError)):
                m.execute(4,x,identity=ID,residual=r,main_dtype='FP32',residual_dtype='FP32')
            self.assertFalse(m.ready)
        p=RramParameters();p.program('p',[1]);m=Upgrade(p)
        with self.assertRaises(FloatingPointError):
            m.execute(2,[2e20],identity=ID,parameter='p',main_dtype='FP32')
        self.assertEqual(m.owner,ID)
        with self.assertRaises(RuntimeError):
            m.execute(2,[1],identity=ID,parameter='p')
        m.release(ID);self.assertIsNone(m.owner)
    def test_banks_lifetime_identity_reset(self):
        m=Upgrade();m.execute(4,[1],identity=ID,residual=[2])
        with self.assertRaises(RuntimeError): m.execute(4,[1],identity=ID,residual=[2])
        with self.assertRaises(ValueError): m.output(Identity(8,2,3,0))
        m.reset()
        with self.assertRaises(ValueError): m.output(ID)
        with self.assertRaises(ValueError): m.execute(4,[1],identity=ID,residual=[2])
        m.execute(4,[1],identity=Identity(8,2,3,1),residual=[2])
    def test_aggregation_and_quiescence(self):
        for args in ({'aggregated':False},{'compute_quiescent':False}):
            with self.assertRaises((ValueError,RuntimeError)):
                Upgrade().execute(4,[1],identity=ID,residual=[2],**args)
    def test_parameters_padding_and_boundaries(self):
        p=RramParameters(2);p.program('p',np.ones(65),np.zeros(65))
        self.assertEqual(len(p.words[0]),2);self.assertEqual(len(p.words[63][0]),128)
        self.assertEqual(p.read('p','gamma',63,65).size,0)
        with self.assertRaises(ValueError): p.program('full',np.ones(65))
        self.assertNotIn('full',p.entries)
        with self.assertRaises(ValueError): geometry(327681)
        self.assertEqual(sum(geometry(327680)[1]),327680)

class Network(unittest.TestCase):
    def test_full_protocol_model_replay(self):
        d=65;x=np.arange(d,dtype='f4')/64;params=RramParameters();params.program('p',np.ones(d),np.zeros(d))
        m=Upgrade(params);y=m.execute(3,x,identity=ID,residual=x,parameter='p',main_dtype='FP32',residual_dtype='FP32',out_dtype='FP32')
        hub=HubSession(ID,d,3,15,0)
        def send(t,kind,stage=0,count=0,offset=0,payload=b''):
            raw=struct.pack('<BBBBIII',kind,1,stage,count,ID.operation,ID.epoch,offset)+payload
            result=[]
            for i in range(0,len(raw),16):
                sb=3|((16+t)<<2)|(ID.operation<<9)|((i+16==len(raw))<<17)
                result=hub.receive(raw[i:i+16],sb)
            return result
        for t in range(64): send(t,11,3)
        for stage,name in ((0,'mean'),(1,'centered_square')):
            rows=[e for e in m.trace if e[0]=='stat' and e[1]==name]
            for e in reversed(rows): response=send(e[2],8,stage,payload=struct.pack('<fH',e[4],e[3])+bytes(10))
            self.assertEqual(len(response),64)
            coefficient=[e for e in m.trace if e[0]=='coefficient' and e[1]==('mean' if stage==0 else 'rsqrt')][0][2]
            self.assertEqual(struct.unpack_from('<f',response[0][0],20)[0],coefficient)
        width,counts=geometry(d)
        for t in reversed(range(64)):
            for kind,values in ((9,y),(10,m.residual(ID,'FP32'))):
                for k in range(0,counts[t],8):
                    n=min(8,counts[t]-k);v=np.zeros(8,dtype='<f4');v[:n]=values[t*width+k:t*width+k+n]
                    send(t,kind,count=n,offset=k,payload=v.tobytes())
            send(t,11,6)
        self.assertTrue(hub.done.complete)
        with self.assertRaises(ValueError): send(0,11,6)
    def test_parameter_identity_and_rram_manifest(self):
        p=ParameterBinding(1,7,8192,(1024,)*64,(1100,)*64,1024,1200)
        p.validate(8192,1,7,True)
        with self.assertRaises(ValueError): p.validate(8192,1,8,True)
        q=ParameterBinding(1,7,8192,(1199,)*64,(1100,)*64,1024,1200)
        with self.assertRaises(ValueError): q.validate(8192,1,7,True)
        ing,header=transaction();dma=Hdma();dma.submit(ing.encode(),header.encode());dma.doorbell(1);a=dma.start()
        p=ParameterBinding(1,1,65,(1024,)*64,(),1024,1200)
        commands=begin_commands(a['header'],a['identity'],p)
        self.assertEqual(len(commands),64);self.assertEqual(commands[63][0][26],63)
        self.assertEqual(struct.unpack_from('<I',commands[0][0],28)[0],1024)
    def test_64_tile_statistics_reordering_and_rounded_scalar(self):
        for stage in (0,1):
            c=Collector(ID,65,stage)
            with self.assertRaises(RuntimeError): c.coefficient()
            for t in reversed(range(64)): c.receive(Statistic(ID,stage,t,c.counts[t],np.float32(c.counts[t])))
            self.assertTrue(c.complete)
            expected=1. if stage==0 else r32(1./r32(math.sqrt(r32(1.+r32(1e-6)))))
            self.assertEqual(float(c.coefficient()),expected)
            with self.assertRaises(ValueError): c.receive(Statistic(ID,stage,0,2,2))
    def test_identity_stage_empty_overflow(self):
        c=Collector(ID,1,1)
        for packet in (Statistic(Identity(7,2,3,1),1,0,1,1),Statistic(ID,0,0,1,1),Statistic(ID,1,63,0,1),Statistic(ID,1,0,1,-1)):
            with self.assertRaises(ValueError): c.receive(packet)
        c=Collector(ID,64,1)
        for t in range(64): c.receive(Statistic(ID,1,t,1,np.float32(3e38)))
        with self.assertRaises(FloatingPointError): c.coefficient()
    def test_credits_and_barrier(self):
        c=RowCredits();c.grant(0,ID,4,0)
        with self.assertRaises(ValueError): c.grant(0,ID,4,0)
        c.consume(0,ID,4,0)
        with self.assertRaises(ValueError): c.consume(0,ID,4,0)
        b=StageBarrier(ID)
        for t in range(63): b.ready(t,ID)
        self.assertFalse(b.complete);b.ready(63,ID);self.assertTrue(b.complete)
        with self.assertRaises(ValueError): b.ready(63,ID)
    def test_wire_offsets_and_up(self):
        p,ty=Command(ID,8192,0,3,15).encode()
        self.assertEqual(len(p),64);self.assertEqual(ty,6)
        self.assertEqual(struct.unpack_from('<I',p,20)[0],8192)
        self.assertEqual(struct.unpack_from('<H',p,24)[0],128)
        row,ty=data(ID,0,4,8,[1,2],True)
        self.assertEqual(row[16:20],bytes.fromhex('803f0040'))
        h=struct.pack('<BBBBIII',8,1,1,0,7,0,0)
        a=UpAssembler();sb=3|(16<<2)|(7<<9)
        self.assertIsNone(a.receive(h,sb))
        result=a.receive(struct.pack('<IH',0x3f800000,1)+bytes(10),sb|(1<<17))
        self.assertEqual(result['source'],16)
        with self.assertRaises(ValueError): a.receive(h,sb|(1<<18))

def transaction(step=7,epoch=0,d=65,flags=11):
    main=d*4;res=d*4 if flags&1 else 0;out=d*4;rout=d*4 if flags&2 else 0
    h=Header(2,flags,0,0,step,2,3,d,128,main,align64(128+main) if res else 0,res,
             output_bytes=out,residual_out_offset=align64(out) if rout else 0,residual_out_bytes=rout)
    n=(h.residual_offset+res) if res else 128+main
    cap=(h.residual_out_offset+rout) if rout else out
    return Ing(0x10000,n,step,0x20000,cap,epoch),h

class Dma(unittest.TestCase):
    def test_completion_order_capacity_and_write_fence(self):
        dma=Hdma();i,h=transaction();j,k=transaction(8,epoch=1)
        dma.submit(i.encode(),h.encode());dma.submit(j.encode(),k.encode())
        self.assertIsNone(dma.start());dma.doorbell(2);a=dma.start();tag=a['hd_tag']
        self.assertNotIn('input_address',a)
        with self.assertRaises(RuntimeError): dma.read(tag,'residual',0,4)
        for t in range(64): dma.main_ready(t,a['identity'])
        dma.read(tag,'residual',0,4)
        dma.write(tag,0,0,h.output_bytes)
        with self.assertRaises(RuntimeError): dma.finish(tag)
        self.assertEqual(dma.completions,[]);self.assertIsNone(dma.start())
        dma.write(tag,1,0,h.residual_out_bytes);dma.finish(tag);dma.start()
        self.assertEqual([struct.unpack_from('<I',p)[0] for p in dma.completions],[7,8])
        self.assertEqual(dma.completions[0][24],0);self.assertEqual(dma.completions[1][24],2)
        self.assertEqual(dma.completions[0][31],1)
        self.assertEqual(struct.unpack_from('<I',dma.completions[0],4)[0],520)
    def test_header_alias_overflow_and_epoch_reset(self):
        i,h=transaction();bad=bytearray(h.encode());struct.pack_into('<I',bad,68,99999)
        with self.assertRaises(ValueError): Header.decode(bad,i)
        with self.assertRaises(ValueError): Ing.decode(Ing((1<<39)-64,128,1,0x10000,64,0).encode())
        dma=Hdma();dma.submit(i.encode(),h.encode());dma.doorbell(1);a=dma.start()
        with self.assertRaises(ValueError): dma.write(a['hd_tag'],0,4,4)
        dma.reset(1)
        with self.assertRaises(ValueError): dma.finish(a['hd_tag'])
        self.assertEqual(dma.completions,[])
    def test_ring_wrap_and_legacy_dispatch(self):
        seen=[];dma=Hdma(legacy=lambda ing,p:seen.append(ing.step))
        for n in range(32):
            i=Ing(0x10000,64,n,0x20000,64,0,opcode=1,phase=1^((n//16)&1))
            dma.submit(i.encode());dma.doorbell(1);dma.start()
            self.assertEqual(dma.poll()[31],1^((n//16)&1))
        self.assertEqual(seen,list(range(32)))
    def test_ring_blocked_until_completion_consumed(self):
        dma=Hdma(legacy=lambda *args:None)
        for n in range(16):
            dma.submit(Ing(0x10000,64,n,0x20000,64,0,opcode=1).encode());dma.doorbell(1);dma.start()
        with self.assertRaises(RuntimeError): dma.submit(Ing(0x10000,64,16,0x20000,64,0,opcode=1,phase=0).encode())
    def test_bad_descriptor_waits_behind_prior_work(self):
        dma=Hdma();i,h=transaction();dma.submit(i.encode(),h.encode())
        bad=bytearray(i.encode());bad[40]=1;dma.submit(bad,h.encode());dma.doorbell(2)
        a=dma.start();self.assertIsNone(dma.start());self.assertEqual(dma.completions,[])
        dma.finish(a['hd_tag'],True);dma.start()
        self.assertEqual([p[24] for p in dma.completions],[13,1])

class Provenance(unittest.TestCase):
    def test_preserved_sources(self):
        manifest=json.loads((ROOT/'source_manifest.json').read_text())
        sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
        for item in manifest['files']:
            self.assertEqual(sha(ROOT/item['copy']),item['sha256'])
            source=Path(item['source'])
            if source.exists(): self.assertEqual(sha(source),item['sha256'])
        for p,digest in manifest['previous_rev4_prototype'].items():
            self.assertEqual(sha(ROOT.parent/'rev4'/p),digest)

if __name__=='__main__': unittest.main()
