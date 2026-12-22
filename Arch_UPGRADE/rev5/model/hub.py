"""Bounded 64-Tile statistics/coefficient model; no invented RTL latency."""
from dataclasses import dataclass
import numpy as np
from .reference import Identity, sum32, geometry

@dataclass(frozen=True)
class Statistic:
    identity: Identity
    stage: int
    tile: int
    count: int
    value: np.float32

class Collector:
    def __init__(self, identity, d, stage):
        if stage not in (0,1): raise ValueError('stage')
        self.identity,self.d,self.stage=identity,d,stage
        self.width,self.counts=geometry(d)
        self.slots=np.zeros(64,dtype=np.float32)
        self.bitmap=0
    def receive(self, packet):
        if packet.identity!=self.identity or packet.stage!=self.stage:
            raise ValueError('identity/stage mismatch')
        t=packet.tile
        if not 0<=t<64 or packet.count!=self.counts[t]: raise ValueError('source/range mismatch')
        if self.bitmap & (1<<t): raise ValueError('duplicate statistic')
        v=np.float32(packet.value)
        if not np.isfinite(v) or (packet.count==0 and v!=0) or (self.stage==1 and v<0):
            raise ValueError('numeric statistic')
        self.slots[t]=v; self.bitmap|=1<<t
    @property
    def complete(self): return self.bitmap==(1<<64)-1
    def coefficient(self,epsilon=1e-6):
        if not self.complete: raise RuntimeError('missing Tile statistics')
        with np.errstate(over='raise',invalid='raise',divide='raise',under='ignore'):
            result=np.float32(sum32(self.slots)/np.float32(self.d))
            if self.stage==1:
                eps=np.float32(epsilon)
                if not np.isfinite(eps) or eps<=0: raise ValueError('epsilon')
                u=np.float32(result+eps)
                root=np.sqrt(u,dtype=np.float32)
                result=np.float32(np.float32(1.)/root)
            if not np.isfinite(result): raise FloatingPointError('global arithmetic overflow')
        return result

class StageBarrier:
    def __init__(self,identity): self.identity=identity; self.bits=0
    def ready(self,tile,identity):
        if identity!=self.identity or not 0<=tile<64 or self.bits & (1<<tile): raise ValueError('barrier identity/duplicate')
        self.bits|=1<<tile
    @property
    def complete(self): return self.bits==(1<<64)-1

class RowCredits:
    """One outstanding downstream row per Tile, separate from up phit credits."""
    def __init__(self): self.available=[False]*64; self.expected=[None]*64
    def grant(self,tile,identity,kind,offset):
        if self.available[tile]: raise ValueError('credit over-return')
        self.available[tile]=True; self.expected[tile]=(identity,kind,offset)
    def consume(self,tile,identity,kind,offset):
        if not self.available[tile] or self.expected[tile]!=(identity,kind,offset):
            raise ValueError('uncredited or stale row')
        self.available[tile]=False
