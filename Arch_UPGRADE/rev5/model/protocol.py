"""Rev5 wire codec v1. Offsets match pe5_pkg/pe5_vec_link exactly."""
from dataclasses import dataclass
import struct
import numpy as np
from .reference import Identity, geometry, convert

BEGIN,COEF,RELEASE,MAIN,RESIDUAL=0,2,3,4,5
STAT,RESULT,RESIDUAL_OUT,ACK,ERROR=8,9,10,11,12
def u32(x): return struct.pack('<I',int(x))
def fbits(x): return int(np.asarray([x],dtype=np.float32).view(np.uint32)[0])
def fvalue(bits): return np.asarray([bits],dtype=np.uint32).view(np.float32)[0]

@dataclass
class Command:
    identity: Identity
    d: int
    tile: int
    opcode: int
    flags: int
    dtypes: int=15
    gamma_base: int=0
    beta_base: int=0
    param_begin: int=0
    param_limit: int=8192
    epsilon: float=1e-6
    param_version: int=1
    param_id: int=1
    def encode(self):
        w,counts=geometry(self.d)
        if not 0<=self.tile<64: raise ValueError('tile')
        p=bytearray(64)
        p[:4]=bytes([BEGIN,1,self.opcode,self.flags])
        struct.pack_into('<IIIIIHBB',p,4,self.identity.operation,self.identity.token,
            self.identity.group,self.identity.epoch,self.d,counts[self.tile],self.tile,self.dtypes)
        struct.pack_into('<IIIIIIII',p,28,self.gamma_base,self.beta_base,self.param_begin,
            self.param_limit,fbits(self.epsilon),self.param_version,self.param_id,self.tile*w)
        return bytes(p),6

def control(identity,tile,kind,stage=0,value=0):
    if kind not in (COEF,RELEASE): raise ValueError('control subtype')
    p=bytearray(64);p[:2]=bytes([kind,1]);p[26]=tile
    struct.pack_into('<IIII',p,4,identity.operation,identity.token,identity.group,identity.epoch)
    struct.pack_into('<I',p,20,fbits(value));p[24]=stage
    return bytes(p),6

def data(identity,tile,kind,offset,values,bf16):
    a=convert(values,'BF16' if bf16 else 'FP32')
    if a.ndim!=1 or not 1<=a.size<=8 or kind not in (MAIN,RESIDUAL): raise ValueError('row')
    p=bytearray(64);p[:4]=bytes([kind,1,tile,len(a)])
    struct.pack_into('<III',p,4,identity.operation,identity.epoch,offset)
    raw=((a.view(np.uint32)>>16).astype('<u2').tobytes() if bf16 else a.astype('<f4').tobytes())
    p[16:16+len(raw)]=raw
    return bytes(p),7

class UpAssembler:
    def __init__(self): self.partial={}
    def receive(self,payload,sideband):
        if len(payload)!=16 or sideband&3!=3 or sideband>>18: raise ValueError('up framing')
        source=(sideband>>2)&127; tag=(sideband>>9)&255; last=(sideband>>17)&1
        a=self.partial.setdefault(source,[])
        if a and a[0][1]!=tag: raise ValueError('tag changed in packet')
        a.append((payload,tag))
        if len(a)>3: raise ValueError('packet length')
        if not last: return None
        raw=b''.join(x[0] for x in a); del self.partial[source]
        kind,version,stage,count,operation,epoch,offset=struct.unpack('<BBBBIII',raw[:16])
        if version!=1 or kind not in (STAT,RESULT,RESIDUAL_OUT,ACK,ERROR) or tag!=(operation&255):
            raise ValueError('up header')
        expected=(32,) if kind==STAT else (32,48) if kind in (RESULT,RESIDUAL_OUT) else (16,)
        if len(raw) not in expected: raise ValueError('up payload length')
        return dict(kind=kind,stage=stage,count=count,operation=operation,epoch=epoch,
                    offset=offset,source=source,payload=raw[16:])
