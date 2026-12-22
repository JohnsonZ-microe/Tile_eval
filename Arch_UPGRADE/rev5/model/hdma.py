"""Bounded functional HDMA integration contract, NOT HDMA/CDC/PCIe RTL.

One vector operation is active at a time. A 16-entry ING ring may queue work;
only doorbelled entries are visible. HUB gets a tag and relative offsets.
"""
from dataclasses import dataclass
import struct
from .reference import Identity, geometry
from .hub import StageBarrier

def align64(n): return (n+63)&~63
def span(offset,length,capacity):
    if offset<0 or length<0 or offset+length>capacity: raise ValueError('range/capacity')
def host_span(address,length):
    if address<0 or address%64 or length<=0 or address+length>1<<39: raise ValueError('host address/length')

@dataclass(frozen=True)
class Ing:
    input_address:int
    input_bytes:int
    step:int
    output_address:int
    output_capacity:int
    epoch:int
    user_tag:int=0
    layer:int=0
    opcode:int=2
    irq:int=0
    phase:int=1
    def encode(self):
        p=bytearray(64)
        struct.pack_into('<QIIQIII',p,0,self.input_address,self.input_bytes,self.step,
                         self.output_address,self.output_capacity,self.epoch,self.user_tag)
        p[36:40]=bytes([self.layer,self.opcode,self.irq,0]);p[63]=self.phase
        return bytes(p)
    @classmethod
    def decode(cls,p,validate=True):
        if len(p)!=64: raise ValueError('ING length')
        a,n,s,o,c,e,u=struct.unpack_from('<QIIQIII',p)
        if validate:
            if any(p[39:63]) or p[36]&128 or p[38]&~1 or p[63]&~1: raise ValueError('ING reserved')
            host_span(a,n);host_span(o,c)
            if max(a,o)<min(a+n,o+c): raise ValueError('input/output alias')
        return cls(a,n,s,o,c,e,u,p[36],p[37],p[38],p[63])

@dataclass(frozen=True)
class Header:
    opcode:int
    flags:int
    dtypes:int
    layer:int
    step:int
    token:int
    group:int
    d:int
    main_offset:int
    main_bytes:int
    residual_offset:int
    residual_bytes:int
    parameter_id:int=1
    parameter_version:int=1
    epsilon_bits:int=0x358637bd
    output_offset:int=0
    output_bytes:int=0
    residual_out_offset:int=0
    residual_out_bytes:int=0
    def encode(self):
        p=bytearray(128);p[:4]=b'VEC5';struct.pack_into('<HH',p,4,1,128)
        p[8:12]=bytes([self.opcode,self.flags,self.dtypes,self.layer])
        struct.pack_into('<IIII',p,12,self.step,self.token,self.group,self.d)
        struct.pack_into('<HBB',p,28,self.layer,4,0)
        struct.pack_into('<IIIIIII',p,32,self.main_offset,self.main_bytes,self.residual_offset,
                         self.residual_bytes,self.parameter_id,self.parameter_version,self.epsilon_bits)
        struct.pack_into('<IIII',p,64,self.output_offset,self.output_bytes,
                         self.residual_out_offset,self.residual_out_bytes)
        return bytes(p)
    @classmethod
    def decode(cls,p,ing):
        if len(p)!=128 or p[:4]!=b'VEC5' or struct.unpack_from('<HH',p,4)!=(1,128): raise ValueError('vector header')
        if p[31] or any(p[60:64]) or any(p[80:]) or p[30]!=4: raise ValueError('header reserved/visit')
        op,flags,dt,layer=p[8:12];step,token,group,d=struct.unpack_from('<IIII',p,12)
        geometry(d)
        if (op,step,layer)!=(ing.opcode,ing.step,ing.layer) or struct.unpack_from('<H',p,28)[0]!=layer:
            raise ValueError('descriptor/header identity')
        if op not in (2,3,4) or flags&~15 or dt&~15 or not flags&8: raise ValueError('opcode/flags/dtypes/aggregation')
        if (op==4 and (flags&7)!=1) or (flags&2 and not flags&1) or (flags&4 and op!=3): raise ValueError('fusion')
        fields=struct.unpack_from('<IIIIIII',p,32);outs=struct.unpack_from('<IIII',p,64)
        h=cls(op,flags,dt,layer,step,token,group,d,*fields,*outs)
        expected=lambda bit: d*(2 if dt&(1<<bit) else 4)
        if h.main_bytes!=expected(0) or h.residual_bytes!=(expected(1) if flags&1 else 0): raise ValueError('input length')
        if h.output_bytes!=expected(2) or h.residual_out_bytes!=(expected(3) if flags&2 else 0): raise ValueError('output length')
        if h.main_offset<128 or h.main_offset%64: raise ValueError('main offset')
        span(h.main_offset,h.main_bytes,ing.input_bytes)
        if h.residual_bytes:
            if h.residual_offset%64 or h.residual_offset<align64(h.main_offset+h.main_bytes): raise ValueError('residual offset')
            span(h.residual_offset,h.residual_bytes,ing.input_bytes)
        elif h.residual_offset: raise ValueError('unused residual offset')
        if h.output_offset!=0: raise ValueError('output offset')
        span(0,h.output_bytes,ing.output_capacity)
        if h.residual_out_bytes:
            if h.residual_out_offset%64 or h.residual_out_offset<align64(h.output_bytes): raise ValueError('residual output alias')
            span(h.residual_out_offset,h.residual_out_bytes,ing.output_capacity)
        elif h.residual_out_offset: raise ValueError('unused residual output offset')
        if op!=4 and (not 0<h.epsilon_bits<0x7f800000): raise ValueError('epsilon')
        return h

class Hdma:
    def __init__(self,epoch=0,legacy=None):
        self.epoch=epoch;self.legacy=legacy;self.queue=[];self.visible=0;self.tail=0
        self.active=None;self.completions=[];self.tag_counter=0;self.head=0;self.polled=0
    def submit(self,descriptor,header=None):
        if self.tail-self.polled>=16: raise RuntimeError('ING/EGR ring full')
        ing=Ing.decode(descriptor,False)
        if ing.phase!=(1^((self.tail//16)&1)): raise ValueError('ring phase')
        self.queue.append((ing,header,descriptor));self.tail+=1
    def doorbell(self,count):
        if count<0 or self.visible+count>len(self.queue): raise ValueError('doorbell range')
        self.visible+=count
    def start(self):
        if self.active or not self.visible: return None
        ing,p,raw=self.queue[0]
        try: Ing.decode(raw)
        except ValueError:
            self._complete(ing,1,0);return None
        try:
            if ing.epoch!=self.epoch:
                self._complete(ing,2,0);return None
            if ing.opcode==1:
                if self.legacy is None: raise ValueError('legacy validator not connected')
                self.legacy(ing,p);self._complete(ing,0,0);return None
            h=Header.decode(p,ing)
        except (ValueError,TypeError):
            self._complete(ing,4,0);return None
        ident=Identity(ing.step,h.token,h.group,ing.epoch)
        self.tag_counter+=1
        self.active=dict(ing=ing,header=h,identity=ident,tag=self.tag_counter,
                         barrier=StageBarrier(ident),written=[0,0])
        # No host virtual/physical address is exposed to HUB.
        return dict(hd_tag=self.tag_counter,header=h,identity=ident)
    def main_ready(self,tile,identity): self.active['barrier'].ready(tile,identity)
    def read(self,tag,kind,offset,length):
        a=self._tag(tag);h=a['header']
        if kind=='main': start,n=h.main_offset,h.main_bytes
        elif kind=='residual':
            if not a['barrier'].complete: raise RuntimeError('MAIN_READY barrier incomplete')
            start,n=h.residual_offset,h.residual_bytes
        else: raise ValueError('read kind')
        if length<=0: raise ValueError('read length')
        span(offset,length,n)
        return dict(hd_tag=tag,offset=start+offset,length=length)
    def write(self,tag,stream,offset,length):
        a=self._tag(tag);h=a['header']
        if stream not in (0,1) or length<=0: raise ValueError('write stream/length')
        cap=h.output_bytes if stream==0 else h.residual_out_bytes
        if offset!=a['written'][stream]: raise ValueError('duplicate/out-of-order output')
        span(offset,length,cap);a['written'][stream]+=length
    def finish(self,tag,error=False):
        a=self._tag(tag);h=a['header']
        if not error and a['written']!=[h.output_bytes,h.residual_out_bytes]: raise RuntimeError('partial output')
        self._complete(a['ing'],13 if error else 0,0 if error else sum(a['written']),h.layer,4)
        self.active=None
    def _tag(self,tag):
        if not self.active or tag!=self.active['tag']: raise ValueError('stale HD_TAG')
        return self.active
    def _complete(self,ing,status,n,logical_layer=0,visit_kind=255):
        # chip_arch 5.2.3 byte layout unchanged; visit_kind=4 is Rev5-only.
        e=bytearray(32)
        struct.pack_into('<IIIIHHHBB',e,0,ing.step,n,self.epoch,ing.user_tag,
                         self.head%16,(self.head+1)%16,logical_layer,ing.layer,visit_kind)
        e[24]=status;e[31]=1^((self.head//16)&1)
        self.completions.append(bytes(e));self.head+=1
        self.queue.pop(0);self.visible-=1
    def poll(self):
        if self.polled>=len(self.completions): return None
        result=self.completions[self.polled];self.polled+=1;return result
    def reset(self,new_epoch):
        if new_epoch<=self.epoch: raise ValueError('epoch must advance')
        self.epoch=new_epoch;self.queue=[];self.visible=0;self.active=None;self.tail=0
        self.head=0;self.polled=0
        self.completions=[] # no success published for aborted work; memory must be discarded
