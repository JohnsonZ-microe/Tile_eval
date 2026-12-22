"""Protocol-level 64-source HUB model. Not a 64-Tile RTL simulation.

One active identity; parameter manifests are trusted admission metadata.
Statistics use 64 FP32 slots. No floating point tree node is assumed.
"""
from dataclasses import dataclass
import struct
import numpy as np
from .hub import Collector,Statistic,StageBarrier
from .reference import geometry,Identity
from .protocol import UpAssembler,Command,control,COEF,fvalue

@dataclass(frozen=True)
class ParameterBinding:
    parameter_id:int
    version:int
    d:int
    gamma:tuple  # 64 word addresses
    beta:tuple
    begin:int
    limit:int
    def validate(self,d,parameter_id,version,need_beta):
        if (d,parameter_id,version)!=(self.d,self.parameter_id,self.version): raise ValueError('parameter identity/version/shape')
        _,counts=geometry(d)
        if len(self.gamma)!=64 or (need_beta and len(self.beta)!=64): raise ValueError('parameter mapping')
        if not 0<=self.begin<=self.limit<=8192: raise ValueError('parameter partition')
        for bases in (self.gamma,self.beta if need_beta else ()):
            for t,base in enumerate(bases):
                if not self.begin<=base<=base+(counts[t]+31)//32<=self.limit: raise ValueError('parameter extent')

def begin_commands(header,identity,binding=None):
    """Translate an admitted HDMA operation to 64 bounded Tile contexts."""
    if (header.step,header.token,header.group)!=(identity.operation,identity.token,identity.group):
        raise ValueError('HDMA/HUB context mismatch')
    if header.opcode!=4:
        if binding is None: raise ValueError('parameter manifest required')
        binding.validate(header.d,header.parameter_id,header.parameter_version,bool(header.flags&4))
    commands=[]
    for t in range(64):
        gamma=binding.gamma[t] if header.opcode!=4 else 0
        beta=binding.beta[t] if header.flags&4 else 0
        begin=binding.begin if header.opcode!=4 else 0
        limit=binding.limit if header.opcode!=4 else 0
        commands.append(Command(identity,header.d,t,header.opcode,header.flags,header.dtypes,
            gamma,beta,begin,limit,float(fvalue(header.epsilon_bits)),header.parameter_version,header.parameter_id).encode())
    return commands

class HubSession:
    def __init__(self,identity,d,opcode,flags,dtypes,epsilon=1e-6):
        self.identity=identity;self.d=d;self.opcode=opcode;self.flags=flags;self.dtypes=dtypes;self.epsilon=epsilon
        self.width,self.counts=geometry(d);self.assembler=UpAssembler()
        self.main=StageBarrier(identity);self.done=StageBarrier(identity)
        self.stage=0 if opcode==3 else 1
        self.collector=Collector(identity,d,self.stage) if opcode!=4 else None
        self.out_offsets=[[0,0] for _ in range(64)];self.failed=False
    def receive(self,payload,sideband):
        p=self.assembler.receive(payload,sideband)
        if p is None: return []
        i=self.identity;t=p['source']-16
        if p['operation']!=i.operation or p['epoch']!=i.epoch or not 0<=t<64: raise ValueError('HUB identity/source')
        if self.failed: raise RuntimeError('operation invalidated')
        if p['kind']==12:
            self.failed=True;return []
        if p['kind']==11:
            if p['stage']==3: self.main.ready(t,i)
            if p['stage']==6:
                expected=[self.counts[t],self.counts[t] if self.flags&2 else 0]
                if self.out_offsets[t]!=expected: raise ValueError('DONE before complete outputs')
                self.done.ready(t,i)
            return []
        if p['kind']==8:
            if self.collector is None: raise ValueError('statistics phase')
            bits,count=struct.unpack_from('<IH',p['payload'])
            if any(p['payload'][6:]): raise ValueError('stat reserved')
            self.collector.receive(Statistic(i,p['stage'],t,count,fvalue(bits)))
            if not self.collector.complete: return []
            if not self.main.complete: raise ValueError('missing MAIN_READY')
            value=self.collector.coefficient(self.epsilon)
            response=[control(i,t,COEF,self.stage,value) for t in range(64)]
            if self.stage==0:
                self.stage=1;self.collector=Collector(i,self.d,1)
            else: self.stage=2;self.collector=None
            return response
        if p['kind'] in (9,10):
            if self.opcode!=4 and self.stage!=2: raise ValueError('output before coefficients')
            stream=int(p['kind']==10);offset=self.out_offsets[t][stream]
            if stream and not self.flags&2: raise ValueError('unexpected residual')
            n=min(8,self.counts[t]-offset)
            if n<=0 or p['offset']!=offset or p['count']!=n: raise ValueError('output coverage')
            bf=bool(self.dtypes&(1<<(3 if stream else 2)))
            expected_bytes=16 if bf else 32
            if len(p['payload'])!=expected_bytes: raise ValueError('output dtype')
            vals=np.frombuffer(p['payload'],dtype='<u2' if bf else '<u4').astype('u4')
            if bf: vals<<=16
            if not np.isfinite(vals[:n].view('f4')).all() or np.any(vals[n:]): raise ValueError('output numeric/padding')
            self.out_offsets[t][stream]+=n
            return []
        raise ValueError('unexpected upstream kind')
