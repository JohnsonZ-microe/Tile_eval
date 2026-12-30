"""Schema-2 wrapper around the accepted Qwen3 actual-operator engine."""
import hashlib,inspect,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent))
import qwen3_synthetic as base
from transformers.cache_utils import DynamicCache

def profiles(job):
    if len(job['visit_requirements'])!=1:raise ValueError('Qwen3 wrapper requires one homogeneous visit')
    count=job['visit_requirements'][0]['layer_count']
    return [dict(visit_index=0,layer_type='qwen3/full_attention',representative_layer=0,attention='full_attention')],[[0] for _ in range(count)]

class Engine(base.Engine):
    def __init__(self,job,profile):
        super().__init__(job);self.setup(job);self.profile=profile
    def prepare(self,position,repeat):
        self.position=self.c+position;self.cache=DynamicCache(config=self.cfg)
        self.cache.update(self.k[:,:,:self.position],self.v[:,:,:self.position],0)
    def operations(self):
        return dict(prefix=self.prefix,suffix=self.suffix,gpu_before=self.before,gpu_ffn=self.ffn,gpu_after=self.after,pack=self.pack,d2h=self.d2h,h2d=self.h2d,unpack_combine=self.unpack)
    def manifest(self):
        return dict(config=json.loads((base.ROOT/(self.model+'.json')).read_text()),
            config_source=json.loads((base.ROOT/'registry.json').read_text())[self.model],
            transformers_source_sha256=hashlib.sha256(Path(inspect.getfile(self.mod)).read_bytes()).hexdigest(),
            validation=self.validation,layer_profile=self.profile,
            weights='synthetic fixed seed; all experts resident',states='independent synthetic hidden and KV; reset each position',
            routing='bound real expert/token sets, uniform weights; actual router retained',
            transport='real pinned copies, synthetic NPU return',scope='homogeneous physical-layer extrapolation; not complete model measurement')
def create(job,profile):return Engine(job,profile)
