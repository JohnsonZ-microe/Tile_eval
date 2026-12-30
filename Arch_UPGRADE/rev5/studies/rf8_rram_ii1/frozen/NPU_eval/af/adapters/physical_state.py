"""Owned physical-layer state, with explicit position and exact restore checks."""
import hashlib,json
from dataclasses import dataclass
import torch

def tensor_bytes(tensor):
    return tensor.detach().contiguous().reshape(-1).view(torch.uint8).cpu().numpy().tobytes()

def tensor_digest(tensor):
    return hashlib.sha256(tensor_bytes(tensor)).hexdigest()

def exact_tensor(a, b):
    return a.dtype == b.dtype and a.shape == b.shape and tensor_bytes(a) == tensor_bytes(b)

@dataclass(frozen=True)
class StateSpec:
    name: str
    producer: int
    consumers: tuple
    lag: int = 0

class PhysicalState:
    def __init__(self, layers, specs):
        self.layers=tuple(layers); self.specs={s.name:s for s in specs}
        if len(set(self.layers))!=len(self.layers) or len(self.specs)!=len(specs):
            raise ValueError('duplicate layer/state declaration')
        order={layer:i for i,layer in enumerate(self.layers)}
        for spec in specs:
            if spec.producer not in order or not spec.consumers or spec.lag not in (0,1):
                raise ValueError('invalid state dependency')
            for consumer in spec.consumers:
                if consumer not in order or (not spec.lag and order[consumer]<=order[spec.producer]):
                    raise ValueError('consumer precedes current-position producer')
        self.values={};self.position=None;self.next_layer=0;self.active=None;self.reads=[];self.published=set()
        self.graph_sha256=hashlib.sha256(json.dumps(dict(layers=self.layers,specs=[vars(s) for s in specs]),sort_keys=True).encode()).hexdigest()

    def seed(self, name, producer, value):
        spec=self.specs[name]
        if self.position is not None or spec.lag!=1 or producer!=spec.producer:
            raise ValueError('only declared recurrent prefix state may be seeded')
        self._store(name,-1,value)

    def _store(self, name, position, value):
        if (name,position) in self.values:raise ValueError('state producer executed twice')
        self.values[name,position]=(value.detach().clone(),tensor_digest(value))

    def begin(self, position):
        expected=0 if self.position is None else self.position+1
        if position!=expected or self.active is not None or (self.position is not None and self.next_layer!=len(self.layers)):
            raise ValueError('missing position/layer or active execution')
        self.position=position;self.next_layer=0;self.reads=[];self.published=set()
        self.values={k:v for k,v in self.values.items() if k[1]>=position-1}

    def enter(self, layer):
        if self.position is None or self.active is not None or self.next_layer>=len(self.layers) or self.layers[self.next_layer]!=layer:
            raise ValueError('physical layer order mismatch')
        self.active=layer

    def publish(self, name, value):
        if self.active!=self.specs[name].producer:raise ValueError('foreign state producer')
        self._store(name,self.position,value);self.published.add(name)

    def consume(self, name):
        spec=self.specs[name]
        if self.active not in spec.consumers:raise ValueError('undeclared state consumer')
        key=(name,self.position-spec.lag)
        if key not in self.values:raise ValueError('missing real preceding-layer state: '+name)
        value,digest=self.values[key]
        if tensor_digest(value)!=digest:raise ValueError('shared state was mutated')
        self.reads.append((self.active,name,key[1],digest))
        return value.clone()

    def leave(self):
        if self.active is None:raise ValueError('no active physical layer')
        required={s.name for s in self.specs.values() if s.producer==self.active}
        if not required<=self.published:raise ValueError('declared state was not produced')
        required_reads={s.name for s in self.specs.values() if self.active in s.consumers}
        if not required_reads<={r[1] for r in self.reads if r[0]==self.active}:raise ValueError('declared state was not consumed')
        self.active=None;self.next_layer+=1

    def snapshot(self):
        if self.active is not None or (self.position is not None and self.next_layer!=len(self.layers)):
            raise ValueError('cannot snapshot partial physical position')
        return dict(graph_sha256=self.graph_sha256,position=self.position,next_layer=self.next_layer,
            values={k:(v.clone(),h) for k,(v,h) in self.values.items()})

    def restore(self, snapshot):
        if snapshot.get('graph_sha256')!=self.graph_sha256:raise ValueError('restore dependency graph changed')
        position=snapshot['position'];cursor=snapshot['next_layer']
        if (position is None and cursor!=0) or (position is not None and (type(position) is not int or position<0 or cursor!=len(self.layers))):
            raise ValueError('restore position/cursor corrupted')
        expected=set()
        if position is not None:
            expected={(name,position) for name in self.specs}
            if not expected<=set(snapshot['values']):raise ValueError('restore missing produced state')
        for (name,produced),(value,digest) in snapshot['values'].items():
            if name not in self.specs or tensor_digest(value)!=digest:raise ValueError('restore snapshot corrupted')
            if type(produced) is not int or (position is None and (produced!=-1 or self.specs[name].lag!=1)) or (position is not None and produced not in (position-1,position)):
                raise ValueError('restore state position corrupted')
        self.position=snapshot['position'];self.next_layer=snapshot['next_layer'];self.active=None
        self.values={k:(v.clone(),h) for k,(v,h) in snapshot['values'].items()};self.reads=[];self.published=set()

