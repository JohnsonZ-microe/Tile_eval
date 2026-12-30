"""Reviewed Qwen3 dense/MoE layer experiment; full resident expert weights.
Uses installed official Transformers operators; config and implementation hashes
are recorded. Synthetic independent layer inputs/KV, not a full-model rollout.
"""
import hashlib, inspect, json
from pathlib import Path
import torch
from transformers.cache_utils import DynamicCache
from transformers.models.qwen3.configuration_qwen3 import Qwen3Config
from transformers.models.qwen3 import modeling_qwen3 as dense
from transformers.models.qwen3_moe.configuration_qwen3_moe import Qwen3MoeConfig
from transformers.models.qwen3_moe import modeling_qwen3_moe as moe

ROOT=Path(__file__).resolve().parents[1]/'model_sources'
engine=None

class Engine:
    def __init__(self,job):
        self.model=job['binding']['model'];raw=(ROOT/(self.model+'.json')).read_bytes()
        data=json.loads(raw);self.is_moe=data['model_type']=='qwen3_moe'
        if data['model_type'] not in ('qwen3','qwen3_moe'):raise ValueError('unsupported family')
        self.cfg=(Qwen3MoeConfig if self.is_moe else Qwen3Config)(**data)
        if data.get('mlp_only_layers') or data.get('decoder_sparse_step',1)!=1:raise ValueError('nonuniform layers need a separate adapter')
        self.cfg._attn_implementation='sdpa';self.mod=moe if self.is_moe else dense
        mapping=job['visit_requirements'][0]['mapping']
        if len(job['visit_requirements'])!=1 or mapping['hidden']!=self.cfg.hidden_size:
            raise ValueError('geometry/visit mismatch')
        classes=mapping['classes']
        expected_inter=self.cfg.moe_intermediate_size if self.is_moe else self.cfg.intermediate_size
        if len(classes)!=1 or classes[0]['inter']!=expected_inter:raise ValueError('intermediate mismatch')
        if classes[0]['count']!=(self.cfg.num_experts if self.is_moe else 1):raise ValueError('expert count mismatch')
        if job['visit_requirements'][0]['layer_count']!=self.cfg.num_hidden_layers:raise ValueError('layer mismatch')
        if job['binding']['bias']:raise ValueError('Qwen3 has no expert bias')
        self.h=self.cfg.hidden_size
        # Reserve peak KV/activations/workspace in addition to ALL expert parameters.
        experts=self.cfg.num_experts if self.is_moe else 1
        param=3*experts*self.h*expected_inter+2*self.cfg.vocab_size*self.h
        param+=self.h*(2*self.cfg.num_attention_heads+2*self.cfg.num_key_value_heads)*self.cfg.head_dim
        kv=2*20*self.cfg.num_key_value_heads*(8192+128)*self.cfg.head_dim*2
        self.required=param*2+kv*3+4_000_000_000
        free,_=torch.cuda.mem_get_info()
        if self.required>free:raise MemoryError('capacity: estimated peak %d > free %d'%(self.required,free))
        torch.manual_seed(1);old=torch.get_default_dtype();torch.set_default_dtype(torch.bfloat16)
        try:
            with torch.device('cuda'):
                self.layer=(moe.Qwen3MoeDecoderLayer if self.is_moe else dense.Qwen3DecoderLayer)(self.cfg,0).eval()
                self.rotary=(moe.Qwen3MoeRotaryEmbedding if self.is_moe else dense.Qwen3RotaryEmbedding)(self.cfg)
                self.norm=(moe.Qwen3MoeRMSNorm if self.is_moe else dense.Qwen3RMSNorm)(self.h,eps=self.cfg.rms_norm_eps)
                self.embedding=torch.nn.Embedding(self.cfg.vocab_size,self.h)
                self.head=torch.nn.Linear(self.h,self.cfg.vocab_size,bias=False)
            # Includes torch.empty expert tensors; never measure uninitialized weights.
            with torch.no_grad():
                for obj in (self.layer,self.embedding,self.head):
                    for name,param in obj.named_parameters():
                        if 'norm' in name: param.fill_(1)
                        else:param.normal_(0,0.02)
            for obj in (self.layer,self.embedding,self.head,self.norm):obj.requires_grad_(False)
        finally:torch.set_default_dtype(old)
        self.key=None

    def setup(self,job):
        key=job['binding_sha256']
        if key==self.key:return
        self.key=key;self.job=job;self.b=job['binding']['batch'];self.c=job['binding']['initial_context']
        b,h=self.b,self.h;torch.manual_seed(1)
        self.input=torch.randn(b,1,h,device='cuda',dtype=torch.bfloat16)
        shape=(b,self.cfg.num_key_value_heads,self.c+128,self.cfg.head_dim)
        self.k=torch.randn(shape,device='cuda',dtype=torch.bfloat16);self.v=torch.randn_like(self.k)
        self.tokens=torch.arange(b,device='cuda').view(b,1)+100
        mp=job['visit_requirements'][0]['mapping'];self.header=mp['header_bytes'];self.chips=mp['chip_count']
        self.record_bytes=h+h//32+self.header
        self.packed=torch.empty((b,self.record_bytes),dtype=torch.uint8,device='cuda')
        self.host_in=torch.empty_like(self.packed,device='cpu',pin_memory=True)
        self.host_out=torch.zeros((self.chips,b,h),dtype=torch.float32 if self.chips>1 else torch.bfloat16,pin_memory=True)
        self.device_out=torch.empty_like(self.host_out,device='cuda')
        if self.is_moe:
            selections=[set() for _ in range(b)]
            for w in job['stimulus_worklists'][0]:
                if w['cls']!='routed':raise ValueError('unexpected expert class')
                for token in w['tokens']:selections[token].add(w['expert'])
            if any(len(x)!=self.cfg.num_experts_per_tok for x in selections):raise ValueError('route mismatch')
            self.routes=torch.tensor([sorted(x) for x in selections],device='cuda')
            self.route_weights=torch.full(self.routes.shape,1/self.cfg.num_experts_per_tok,device='cuda',dtype=torch.float32)
        self.validation=self.check()

    def before(self):
        x=self.input
        positions=torch.full((self.b,1),self.position,device='cuda',dtype=torch.long)
        pos=self.rotary(x,positions)
        y,_=self.layer.self_attn(self.layer.input_layernorm(x),position_embeddings=pos,attention_mask=None,past_key_values=self.cache)
        self.residual=x+y;self.ffn_input=self.layer.post_attention_layernorm(self.residual)
        if self.is_moe:
            # Router arithmetic stays on GPU, but the selected synthetic worklist
            # is fixed across GPU/NPU; actual model routes are not claimed.
            self.router_result=self.layer.mlp.gate(self.ffn_input.reshape(-1,self.h))

    def ffn(self):
        if self.is_moe:
            self.ffn_out=self.layer.mlp.experts(self.ffn_input.reshape(-1,self.h),self.routes,self.route_weights).reshape(self.b,1,self.h)
        else:self.ffn_out=self.layer.mlp(self.ffn_input)

    def after(self):self.result=self.residual+self.ffn_out
    def prefix(self):self.embedded=self.embedding(self.tokens)
    def suffix(self):self.predicted=self.head(self.norm(self.result)).argmax(dim=-1)

    def pack(self):
        blocks=self.ffn_input.reshape(self.b,-1,32).float()
        amax=blocks.abs().amax(-1).clamp(min=1e-4)
        exponent=torch.ceil(torch.log2(amax/448)).clamp(-22,120)
        scales=torch.pow(2.,exponent)
        q=(blocks/scales.unsqueeze(-1)).clamp(-448,448).to(torch.float8_e4m3fn).view(torch.uint8)
        self.packed[:,:self.h].copy_(q.reshape(self.b,self.h))
        self.packed[:,self.h:self.h+self.h//32].copy_((exponent+127).to(torch.uint8))
        self.packed[:,-self.header:].zero_()
        if self.is_moe:
            # Header bytes are timed transport metadata, fixed route identity is
            # separately bound. These bytes are not a hardware wire-protocol test.
            flat=self.routes.to(torch.int32).view(torch.uint8).reshape(self.b,-1)
            self.packed[:,-self.header:][:,:min(flat.shape[1],self.header)].copy_(flat[:,:self.header])
    def d2h(self):self.host_in.copy_(self.packed,non_blocking=True)
    def h2d(self):self.device_out.copy_(self.host_out,non_blocking=True)
    def unpack(self):
        self.af_output=self.device_out.sum(0).to(torch.bfloat16) if self.chips>1 else self.device_out[0].clone()
        # GPU residual is measured in after; do not charge it a second time.

    def check(self):
        self.position=self.c;self.cache=DynamicCache(config=self.cfg)
        self.cache.update(self.k[:,:,:self.position],self.v[:,:,:self.position],0)
        self.before();self.ffn();self.after();self.pack();self.d2h();torch.cuda.synchronize()
        e=self.packed[:,self.h:self.h+self.h//32].float()-127
        q=self.packed[:,:self.h].contiguous().view(torch.float8_e4m3fn).float().reshape(self.b,-1,32)
        reconstructed=q*torch.pow(2.,e).unsqueeze(-1)
        error=(reconstructed-self.ffn_input.reshape_as(reconstructed).float()).abs().max().item()
        if not torch.equal(self.packed.cpu(),self.host_in):raise ValueError('D2H mismatch')
        # Independent explicit GEMM expression vs official MLP for small token set.
        if not self.is_moe:
            x=self.ffn_input;mlp=self.layer.mlp
            expected=(torch.nn.functional.silu(x@mlp.gate_proj.weight.T)*(x@mlp.up_proj.weight.T))@mlp.down_proj.weight.T
            torch.testing.assert_close(self.ffn_out,expected,rtol=0,atol=0)
        else:
            # Per-token oracle has independent routing traversal and accumulation.
            ref=torch.zeros_like(self.ffn_out)
            ex=self.layer.mlp.experts
            for token in range(self.b):
                x=self.ffn_input[token,0]
                for rank in range(self.cfg.num_experts_per_tok):
                    idx=int(self.routes[token,rank]);g,u=torch.nn.functional.linear(x,ex.gate_up_proj[idx]).chunk(2,-1)
                    value=torch.nn.functional.linear(torch.nn.functional.silu(g)*u,ex.down_proj[idx])
                    ref[token,0]+=(value*self.route_weights[token,rank]).to(ref.dtype)
            torch.testing.assert_close(self.ffn_out,ref,rtol=0.05,atol=0.125)
        if not torch.isfinite(self.result).all():raise ValueError('nonfinite synthetic output')
        self.host_out.copy_(self.ffn_out[:,0].float().cpu().unsqueeze(0).expand_as(self.host_out)/self.chips)
        self.h2d();self.unpack();torch.cuda.synchronize()
        torch.testing.assert_close(self.af_output,self.ffn_out[:,0],rtol=0.02,atol=0.02)
        return dict(finite=True,copy_roundtrip=True,quant_max_abs_error=error,official_dense_mlp_parity=not self.is_moe,moe_token_oracle_parity=self.is_moe)

def get(job):
    global engine
    if engine is None:engine=Engine(job)
    engine.setup(job);return engine

def manifest(job):
    e=get(job);path=Path(inspect.getfile(e.mod))
    return dict(config=json.loads((ROOT/(e.model+'.json')).read_text()),
                config_source=json.loads((ROOT/'registry.json').read_text())[e.model],
                transformers_source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                implementation='official Transformers eager experts + SDPA attention, no custom optimized serving kernel',
                weights='synthetic normal(0,0.02), seed 1; all layer experts resident',
                states='independent synthetic layer hidden states and KV, not recurrent full-model decoding',
                routing='exact bound expert/token sets, uniform top-k weights; router work retained',
                scope='homogeneous isolated-layer extrapolation; full model residency/deployment not verified',
                capacity_estimate_bytes=e.required,validation=e.validation,
                transport='real pinned copies; synthetic NPU return buffer; header serialization is not firmware validation')

def execution_order(job):return [0]*job['visit_requirements'][0]['layer_count']

def prepare(job,position,repeat):
    e=get(job);e.position=e.c+position;e.cache=DynamicCache(config=e.cfg)
    e.cache.update(e.k[:,:,:e.position],e.v[:,:,:e.position],0)
    return dict(prefix=e.prefix,suffix=e.suffix,visits=[dict(gpu_before=e.before,gpu_ffn=e.ffn,gpu_after=e.after,pack=e.pack,d2h=e.d2h,h2d=e.h2d,unpack_combine=e.unpack)])
