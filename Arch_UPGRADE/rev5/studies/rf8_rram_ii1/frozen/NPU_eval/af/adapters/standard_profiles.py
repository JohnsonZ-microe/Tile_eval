"""Reviewed MiniMax M2 / GLM4 MoE / GPT-OSS actual-operator synthetic layers.

All layer experts resident. Official Transformers implementation, frozen configs.

No checkpoint fidelity or optimized serving claim.

"""

import copy,hashlib,importlib,inspect,json,sys

from pathlib import Path

import torch

from transformers.cache_utils import DynamicCache

sys.path.insert(0,str(Path(__file__).parent))

from qwen3_synthetic import Engine as Transport
from semantic_contracts import (minimax_layer_config, require_cache_api, glm_prefill_reserve, glm_prefill_by_batch, independent_dense)

ROOT=Path(__file__).parents[1]/'model_sources'

FAMILIES={'minimax_m2':('MiniMaxM2','intermediate_size','num_local_experts'),'glm4_moe':('Glm4Moe','moe_intermediate_size','n_routed_experts'),'gpt_oss':('GptOss','intermediate_size','num_local_experts')}

FAMILIES['deepseek_v32']=('DeepseekV32','moe_intermediate_size','n_routed_experts')

FAMILIES['minimax_m3_vl_text']=('MiniMaxM3VL','intermediate_size','num_local_experts')

FAMILIES['glm5_next_text']=('Glm5NextText','moe_intermediate_size','n_routed_experts')

FAMILIES.update(kimi_k2=('DeepseekV3','moe_intermediate_size','n_routed_experts'),glm_moe_dsa=('GlmMoeDsa','moe_intermediate_size','n_routed_experts'),glm4_moe_lite=('Glm4MoeLite','moe_intermediate_size','n_routed_experts'),qwen3_next=('Qwen3Next','moe_intermediate_size','num_experts'),qwen3_5_moe_text=('Qwen3_5Moe','moe_intermediate_size','num_experts'))

def config(job):

    model=job['binding']['model'];path=ROOT/(model+'.json')

    source=json.loads((ROOT/'expansion-registry.json').read_text())[model]

    if hashlib.sha256(path.read_bytes()).hexdigest()!=source['sha256']:

        raise ValueError('frozen official config hash mismatch: '+model)

    raw=json.loads(path.read_text());d=raw.get('text_config',raw)

    if model=='minimax-m3':

        d=minimax_layer_config(d)

    return d

def profiles(job):

    d=config(job);family=d['model_type']

    if family not in FAMILIES:raise ValueError('unsupported reviewed family '+family)

    result=[];sequence=[];first=d.get('first_k_dense_replace',0)

    for layer in range(d['num_hidden_layers']):

        kind=('dense' if d['mlp_layer_types'][layer]=='dense' else 'moe') if 'mlp_layer_types' in d else ('dense' if layer<first else 'moe')

        vi=next(i for i,v in enumerate(job['visit_requirements']) if v['kind']==kind)

        attention=d.get('layer_types',['full_attention' if (i+1)%d.get('full_attention_interval',1)==0 else 'linear_attention' for i in range(d['num_hidden_layers'])])[layer]

        indexer_mode=d.get('indexer_types',['full']*d['num_hidden_layers'])[layer] if family=='glm5_next_text' and attention!='linear_attention' else None
        label=family+'/'+attention+'/'+kind+('/indexer='+indexer_mode if indexer_mode else '')

        index=next((i for i,p in enumerate(result) if p['layer_type']==label),len(result))

        if index==len(result):result.append(dict(visit_index=vi,layer_type=label,representative_layer=layer,attention=attention,indexer_mode=indexer_mode))

        sequence.append([index])

    return result,sequence



def restore_dsa_weight_precision(layer,family):
    """Preserve initialized BF16 values, but honor the V3.2 FP32 score projection."""
    if family!='deepseek_v32':return None
    projection=layer.self_attn.indexer.weights_proj
    if projection.bias is not None or projection.weight.dtype!=torch.bfloat16:
        raise ValueError('unexpected DeepSeek V3.2 score projection initialization')
    projection.float()
    return dict(version='deepseek-v32-dsa-fp32-v1',parameter='self_attn.indexer.weights_proj.weight',
                dtype='float32',initial_value_dtype='bfloat16',initial_values_preserved=True)

class Engine(Transport):

    def __init__(self,job,profile):

        self.job=job;self.profile=profile;self.model=job['binding']['model'];self.data=config(job);self.family=self.data['model_type']

        require_cache_api(self.family,DynamicCache)
        if profile.get('indexer_mode')=='shared':raise ValueError('shared GLM indexer requires preceding physical layer replay; homogeneous extrapolation forbidden')
        prefix,interkey,expertskey=FAMILIES[self.family]

        module={'qwen3_5_moe_text':'qwen3_5_moe','kimi_k2':'deepseek_v3','minimax_m3_vl_text':'minimax_m3_vl','glm5_next_text':'glm5_next'}.get(self.family,self.family)

        self.hc=self.family=='glm5_next_text'

        self.hybrid=self.family in ('qwen3_next','qwen3_5_moe_text');self.linear=profile['attention']=='linear_attention'

        self.mod=importlib.import_module('transformers.models.'+module+'.modeling_'+module)

        cm=importlib.import_module('transformers.models.'+module+'.configuration_'+module)

        self.cfg=getattr(cm,prefix+('TextConfig' if self.family in ('qwen3_5_moe_text','minimax_m3_vl_text') else 'Config'))(**self.data);self.cfg._attn_implementation='eager' if self.family=='gpt_oss' else 'sdpa'

        self.cfg._experts_implementation='eager'

        self.h=self.cfg.hidden_size;self.b=job['binding']['batch'];self.c=job['binding']['initial_context']

        self.vi=profile['visit_index'];v=job['visit_requirements'][self.vi];self.is_moe=v['kind']=='moe';mp=v['mapping']

        if mp['hidden']!=self.h:raise ValueError('hidden mismatch')

        classes={x['cls']:x for x in mp['classes']};inter=self.data[interkey] if self.is_moe else self.data['intermediate_size']

        if self.family=='minimax_m3_vl_text' and not self.is_moe:inter=self.cfg.dense_intermediate_size

        cls=classes['routed' if self.is_moe else 'dense']

        if cls['inter']!=inter or cls['count']!=(self.data[expertskey] if self.is_moe else 1):raise ValueError('expert geometry mismatch')

        if self.family in ('glm4_moe','glm4_moe_lite','glm_moe_dsa','kimi_k2','deepseek_v32','glm5_next_text') and self.is_moe:

            if classes.get('shared',{}).get('inter')!=inter or classes['shared']['count']!=self.cfg.n_shared_experts:raise ValueError('shared expert mismatch')

        if self.hybrid:

            if classes.get('shared',{}).get('inter')!=self.cfg.shared_expert_intermediate_size or classes['shared']['count']!=1:raise ValueError('shared expert mismatch')

            if getattr(self.cfg,'mlp_only_layers',[]) or getattr(self.cfg,'decoder_sparse_step',1)!=1:raise ValueError('unreviewed hybrid sparse layout')

        if self.family=='minimax_m3_vl_text' and self.is_moe:

            if classes.get('shared',{}).get('inter')!=self.cfg.shared_intermediate_size or classes['shared']['count']!=1:raise ValueError('shared expert mismatch')

        if bool(job['binding']['bias'])!=(self.family=='gpt_oss'):raise ValueError('FFN bias mismatch')

        torch.manual_seed(1)

        layerclass=getattr(self.mod,prefix+'DecoderLayer')

        with torch.device('meta'):template=layerclass(self.cfg,profile['representative_layer']).to(torch.bfloat16)

        weights=sum(p.numel()*p.element_size() for p in template.parameters())
        precision_extra=template.self_attn.indexer.weights_proj.weight.numel()*2 if self.family=='deepseek_v32' else 0
        weights+=precision_extra

        weights+=self.h*self.cfg.vocab_size*2*(1 if self.cfg.tie_word_embeddings else 2)

        self.window=self.cfg.sliding_window if profile['attention']=='sliding_attention' else None

        self.kvlength=min(self.c+128,self.window) if self.window else self.c+128

        self.kdim=getattr(self.cfg,'qk_head_dim',getattr(self.cfg,'head_dim',0));self.vdim=getattr(self.cfg,'v_head_dim',self.kdim)

        self.kvheads=self.cfg.num_key_value_heads

        if self.family=='deepseek_v32' or self.hc:

            self.kdim=self.cfg.kv_lora_rank;self.vdim=self.cfg.qk_rope_head_dim;self.kvheads=1

        if not self.kdim:raise ValueError('unknown KV dimensions')

        kv=self.b*self.kvheads*self.kvlength*(self.kdim+self.vdim)*2

        prefill=self.b*self.c*(self.h+6*getattr(self.cfg,'linear_num_value_heads',getattr(self.cfg,'linear_num_heads',0))*getattr(self.cfg,'linear_value_head_dim',getattr(self.cfg,'linear_head_dim',0)))*4 if self.linear else 0

        self.prefix_policy=None
        if self.hc and self.linear:
            self.prefix_policy=glm_prefill_reserve(self.b,self.c,self.h,self.cfg.linear_num_heads,self.cfg.linear_head_dim)
            prefill=self.prefix_policy['estimated_peak_bytes']
        self.required=weights+3*kv+4_000_000_000+prefill;free,_=torch.cuda.mem_get_info()

        self.capacity=dict(weights_bytes=weights,kv_bytes=kv,prefill_reserve=prefill,workspace_reserve=4_000_000_000,estimated_peak=self.required,free_bytes=free)

        if self.required>free:raise MemoryError('capacity '+json.dumps(self.capacity))

        self.layer=template.to_empty(device='cuda').eval()

        self.attention=self.layer.linear_attn if self.linear and not self.hc else self.layer.self_attn

        self.attention.layer_idx=0

        if self.hc and not self.linear:

            if self.attention.indexer is None:raise ValueError('shared DSA indexer needs preceding-layer replay')

            self.attention.indexer.layer_idx=0

            # The frozen reference returns int32 indices; torch 2.7 scatter requires int64.

            # Cast indices only, preserving selected positions; cost remains in gpu_before.

            self.attention.indexer.register_forward_hook(lambda module,args,output: output.to(torch.int64))

        if self.family=='deepseek_v32':self.layer.self_attn.indexer.layer_idx=0

        if self.family=='minimax_m3_vl_text' and self.layer.self_attn.indexer is not None:self.layer.self_attn.indexer.layer_idx=0

        with torch.device('cuda'):

            self.rotary=None if self.hc else getattr(self.mod,prefix+('TextRotaryEmbedding' if self.family=='qwen3_5_moe_text' else 'RotaryEmbedding'))(self.cfg)

            self.norm=getattr(self.mod,prefix+'RMSNorm')(self.h,eps=self.cfg.rms_norm_eps).to(torch.bfloat16)

            self.embedding=torch.nn.Embedding(self.cfg.vocab_size,self.h,dtype=torch.bfloat16)

            self.head=torch.nn.Linear(self.h,self.cfg.vocab_size,bias=False,dtype=torch.bfloat16)

        if self.cfg.tie_word_embeddings:self.head.weight=self.embedding.weight

        for obj in (self.layer,self.embedding,self.head,self.norm):

            obj.requires_grad_(False)

            for name,p in obj.named_parameters():

                if 'norm' in name or obj is self.norm:p.fill_(1)

                else:p.normal_(0,.02)

        for b in self.layer.buffers():b.zero_()
        self.runtime_precision=restore_dsa_weight_precision(self.layer,self.family)
        if self.runtime_precision is not None:self.capacity['required_fp32_extra_bytes']=precision_extra

        self.input=torch.randn(self.b,1,self.h,device='cuda',dtype=torch.bfloat16)

        if self.hc:self.stream_input=torch.randn(self.b,1,self.cfg.hc_mult,self.h,device='cuda',dtype=torch.bfloat16)

        shape=(self.b,self.kvheads,self.kvlength,self.kdim)

        self.k=torch.randn(shape,device='cuda',dtype=torch.bfloat16);self.v=torch.randn((*shape[:-1],self.vdim),device='cuda',dtype=torch.bfloat16)

        if self.family in ('glm_moe_dsa','deepseek_v32'):self.index_keys=torch.randn(self.b,self.c+128,self.cfg.index_head_dim,device='cuda',dtype=torch.bfloat16)

        if self.family=='minimax_m3_vl_text':self.index_keys=torch.randn(self.b,1,self.c+128,self.cfg.index_head_dim,device='cuda',dtype=torch.bfloat16)

        if self.hc and not self.linear:

            self.index_keys=torch.randn(self.b,self.c+128,self.attention.indexer.head_dim+self.attention.indexer.index_kpool_compress_gate.shape[0]+1,device='cuda',dtype=torch.bfloat16)

            self.index_keys[:,:,-1]=1

        self.tokens=torch.arange(self.b,device='cuda').view(self.b,1)+100

        self.header=mp['header_bytes'];self.chips=mp['chip_count'];self.record_bytes=self.h+self.h//32+self.header

        self.packed=torch.empty((self.b,self.record_bytes),dtype=torch.uint8,device='cuda');self.host_in=torch.empty_like(self.packed,device='cpu',pin_memory=True)

        self.host_out=torch.zeros((self.chips,self.b,self.h),dtype=torch.float32 if self.chips>1 else torch.bfloat16,pin_memory=True);self.device_out=torch.empty_like(self.host_out,device='cuda')

        if self.is_moe:

            selections=[set() for _ in range(self.b)]

            for w in job['stimulus_worklists'][self.vi]:

                if w['cls']=='routed':

                    for token in w['tokens']:selections[token].add(w['expert'])

            if any(len(x)!=self.cfg.num_experts_per_tok for x in selections):raise ValueError('route mismatch')

            self.routes=torch.tensor([sorted(x) for x in selections],device='cuda')

            self.route_weights=torch.full(self.routes.shape,1/self.cfg.num_experts_per_tok,device='cuda',dtype=torch.float32)

            if self.family!='minimax_m3_vl_text':self.route_weights*=getattr(self.cfg,'routed_scaling_factor',1.)

        if self.linear:

            if self.hc:

                cachecfg=copy.deepcopy(self.cfg);cachecfg.layer_types=['linear_attention'];self.cache=DynamicCache(config=cachecfg)

            else:

                self.cacheclass=getattr(self.mod,prefix+'DynamicCache');self.cache=self.cacheclass(self.cfg);self.cache.last_linear_layer=0

            # Valid prefix state is produced by the actual model token mixer,

            # outside timing. Each repetition starts from the same saved state.

            prompt=torch.randn(self.b,self.c,self.h,device='cuda',dtype=torch.bfloat16)

            if self.hc:self.cache=glm_prefill_by_batch(self.attention,self.layer.input_layernorm,prompt,lambda: DynamicCache(config=cachecfg))

            else:self.attention(self.layer.input_layernorm(prompt),cache_params=self.cache)

            del prompt

            if self.hc:

                self.initial_cache=copy.deepcopy(self.cache);self.initial_recurrent=self.cache.get_recurrent_state(0).clone()

            else:self.initial_conv=self.cache.conv_states[0].clone();self.initial_recurrent=self.cache.recurrent_states[0].clone()

            if not torch.isfinite(self.initial_recurrent).all():raise ValueError('nonfinite prefix recurrent state')

        self.validation=self.check_profile()



    def prepare(self,position,repeat):

        self.position=self.c+position

        if self.linear:

            if position==0:

                if self.hc:self.cache=copy.deepcopy(self.initial_cache)

                else:

                    self.cache=self.cacheclass(self.cfg);self.cache.last_linear_layer=0

                    self.cache.conv_states[0]=self.initial_conv.clone();self.cache.recurrent_states[0]=self.initial_recurrent.clone()

            return

        # One isolated layer cache; full cache for global attention, bounded tail

        # for sliding attention. Absolute RoPE positions remain c+position.

        cachecfg=copy.deepcopy(self.cfg)

        if self.family=='minimax_m3_vl_text' or self.hc:cachecfg.layer_types=['indexed_attention' if self.hc else self.profile['attention']]

        self.cache=DynamicCache(config=cachecfg) if self.family in ('deepseek_v32','minimax_m3_vl_text','glm5_next_text') else DynamicCache()

        length=min(self.position,self.window-1) if self.window else self.position

        self.cache.update(self.k[:,:,:length].clone(),self.v[:,:,:length].clone(),0)

        if self.family=='deepseek_v32':self.cache.update_indexer(self.index_keys[:,:self.position].clone(),0)

        if self.hc:self.cache.update_indexer(self.index_keys[:,:self.position].clone(),0)

        if self.family=='minimax_m3_vl_text' and self.layer.self_attn.indexer is not None:self.cache.layers[0].update_index(self.index_keys[:,:,:self.position].clone())

        if self.family=='glm_moe_dsa':self.layer.self_attn.indexer._cached_keys=self.index_keys[:,:self.position].clone()

    def before(self):

        if self.hc:

            post,comb,x=self.layer.attn_hc(self.stream_input)

            x=self.layer.input_layernorm(x)

            if self.linear:y=self.attention(x,cache=self.cache)

            else:y=self.attention(x,cache=self.cache,attention_mask=torch.ones(self.b,1,device='cuda',dtype=torch.bool))[0]

            streams=post.to(y.dtype).unsqueeze(-1)*y.unsqueeze(-2)+torch.matmul(comb.to(y.dtype).transpose(-1,-2),self.stream_input)

            self.hc_post,self.hc_comb,x=self.layer.ffn_hc(streams);self.residual=streams

            self.ffn_input=self.layer.post_attention_layernorm(x)

            if self.is_moe:self.router_result=self.layer.mlp.gate(self.ffn_input)

            return

        positions=torch.full((self.b,1),self.position,device='cuda',dtype=torch.long)

        if self.linear:y=self.layer.linear_attn(self.layer.input_layernorm(self.input),cache_params=self.cache)

        else:

            if self.family=='qwen3_5_moe_text':positions=positions.unsqueeze(0).expand(3,-1,-1)

            if self.family in ('deepseek_v32','minimax_m3_vl_text'):

                mask=torch.zeros(self.b,1,1,self.position+1,device='cuda',dtype=torch.bfloat16)

                y,_=self.layer.self_attn(self.layer.input_layernorm(self.input),position_embeddings=self.rotary(self.input,positions),attention_mask=mask,cache=self.cache,position_ids=positions)

            else:y,_=self.layer.self_attn(self.layer.input_layernorm(self.input),position_embeddings=self.rotary(self.input,positions),attention_mask=None,past_key_values=self.cache)

        self.residual=self.input+y;self.ffn_input=self.layer.post_attention_layernorm(self.residual)

        if self.is_moe:

            mlp=self.layer.mlp;x=self.ffn_input.reshape(-1,self.h)

            if self.family=='minimax_m2':self.router_result=mlp.gate(x,mlp.e_score_correction_bias)

            elif self.family in ('glm4_moe','glm4_moe_lite','glm_moe_dsa','kimi_k2'):self.router_result=mlp.route_tokens_to_experts(mlp.gate(x))

            elif self.family in ('deepseek_v32','minimax_m3_vl_text'):self.router_result=mlp.gate(x)

            elif self.hybrid:

                self.router_result=mlp.gate(x);self.shared_scale=torch.sigmoid(mlp.shared_expert_gate(x))

            else:self.router_result=mlp.router(x)

    def ffn(self):

        if not self.is_moe:self.ffn_out=self.layer.mlp(self.ffn_input)

        else:

            self.ffn_out=self.layer.mlp.experts(self.ffn_input.reshape(-1,self.h),self.routes,self.route_weights).reshape(self.b,1,self.h)

            if self.family in ('glm4_moe','glm4_moe_lite','glm_moe_dsa','kimi_k2','deepseek_v32'):self.ffn_out=self.ffn_out+self.layer.mlp.shared_experts(self.ffn_input)

            if self.family=='minimax_m3_vl_text':self.ffn_out=self.ffn_out*self.cfg.routed_scaling_factor+self.layer.mlp.shared_experts(self.ffn_input)

            if self.hc:self.ffn_out=self.ffn_out+self.layer.mlp.shared_experts(self.ffn_input)

            if self.hybrid:self.ffn_out=self.ffn_out+(self.shared_scale*self.layer.mlp.shared_expert(self.ffn_input.reshape(-1,self.h))).reshape(self.b,1,self.h)

    def operations(self):return dict(prefix=self.prefix,suffix=self.suffix,gpu_before=self.before,gpu_ffn=self.ffn,gpu_after=self.after,pack=self.pack,d2h=self.d2h,h2d=self.h2d,unpack_combine=self.unpack)

    def after(self):

        if self.hc:self.result=self.hc_post.to(self.ffn_out.dtype).unsqueeze(-1)*self.ffn_out.unsqueeze(-2)+torch.matmul(self.hc_comb.to(self.ffn_out.dtype).transpose(-1,-2),self.residual)

        else:super().after()

    def prefix(self):

        super().prefix()

        if self.hc:self.embedded=self.embedded.unsqueeze(2).expand(-1,-1,self.cfg.hc_mult,-1).contiguous()

    def suffix(self):

        if self.hc:self.predicted=self.head(self.norm(self.result.mean(dim=2))).argmax(dim=-1)

        else:super().suffix()

    def check_profile(self):

        self.prepare(0,0);self.before();self.ffn();self.after();self.pack();self.d2h();torch.cuda.synchronize()

        if not torch.equal(self.packed.cpu(),self.host_in):raise ValueError('D2H mismatch')

        ref=torch.zeros_like(self.ffn_out)

        if self.is_moe:

            ex=self.layer.mlp.experts

            for token in range(self.b):

                x=self.ffn_input[token,0]

                for rank in range(self.cfg.num_experts_per_tok):

                    idx=int(self.routes[token,rank])

                    if self.family=='gpt_oss':

                        gu=x@ex.gate_up_proj[idx]+ex.gate_up_proj_bias[idx]

                        g=gu[::2].clamp(max=7);u=gu[1::2].clamp(-7,7)

                        value=((u+1)*g*torch.sigmoid(1.702*g))@ex.down_proj[idx]+ex.down_proj_bias[idx]

                    else:

                        g,u=torch.nn.functional.linear(x,ex.gate_up_proj[idx]).chunk(2,-1)

                        if self.family=='minimax_m3_vl_text':

                            g=g.clamp(max=self.cfg.swiglu_limit);u=u.clamp(-self.cfg.swiglu_limit,self.cfg.swiglu_limit)

                            activated=(u+1)*(g*torch.sigmoid(g*self.cfg.swiglu_alpha))

                        else:

                            if self.hc:g=g.clamp(max=self.cfg.swiglu_limit);u=u.clamp(-self.cfg.swiglu_limit,self.cfg.swiglu_limit)

                            activated=torch.nn.functional.silu(g)*u

                        value=torch.nn.functional.linear(activated,ex.down_proj[idx])

                    ref[token,0]+=(value*self.route_weights[token,rank]).to(ref.dtype)

            if self.family in ('glm4_moe','glm4_moe_lite','glm_moe_dsa','kimi_k2','deepseek_v32'):ref+=(independent_dense(self.layer.mlp.shared_experts,self.ffn_input,self.family,self.cfg) if self.family in ('deepseek_v32','minimax_m3_vl_text','glm5_next_text') else self.layer.mlp.shared_experts(self.ffn_input))

            if self.family=='minimax_m3_vl_text':ref=ref*self.cfg.routed_scaling_factor+(independent_dense(self.layer.mlp.shared_experts,self.ffn_input,self.family,self.cfg) if self.family in ('deepseek_v32','minimax_m3_vl_text','glm5_next_text') else self.layer.mlp.shared_experts(self.ffn_input))

            if self.hc:ref+=(independent_dense(self.layer.mlp.shared_experts,self.ffn_input,self.family,self.cfg) if self.family in ('deepseek_v32','minimax_m3_vl_text','glm5_next_text') else self.layer.mlp.shared_experts(self.ffn_input))

            if self.hybrid:ref+=(self.shared_scale*self.layer.mlp.shared_expert(self.ffn_input.reshape(-1,self.h))).reshape(self.b,1,self.h)

        else:

            mlp=self.layer.mlp;x=self.ffn_input

            if self.family=='minimax_m3_vl_text':

                g,u=(x@mlp.gate_up_proj.weight.T).chunk(2,-1)

                g=g.clamp(max=self.cfg.swiglu_limit);u=u.clamp(-self.cfg.swiglu_limit,self.cfg.swiglu_limit)

                ref=((u+1)*(g*torch.sigmoid(g*self.cfg.swiglu_alpha)))@mlp.down_proj.weight.T

            else:

                g=x@mlp.gate_proj.weight.T;u=x@mlp.up_proj.weight.T

                if self.hc:g=g.clamp(max=self.cfg.swiglu_limit);u=u.clamp(-self.cfg.swiglu_limit,self.cfg.swiglu_limit)

                ref=(torch.nn.functional.silu(g)*u)@mlp.down_proj.weight.T

        torch.testing.assert_close(self.ffn_out,ref,rtol=.05,atol=.125)

        if not torch.isfinite(self.result).all():raise ValueError('nonfinite output')

        self.host_out.copy_(self.ffn_out[:,0].float().cpu().unsqueeze(0).expand_as(self.host_out)/self.chips);self.h2d();self.unpack();torch.cuda.synchronize()

        torch.testing.assert_close(self.af_output,self.ffn_out[:,0],rtol=.02,atol=.02)

        prior=self.ffn_input.clone();self.prepare(0,0);self.before();torch.testing.assert_close(prior,self.ffn_input,rtol=0,atol=0)

        return dict(ffn_token_oracle=True,finite=True,copy_roundtrip=True,state_restore=True,attention_backend=self.cfg._attn_implementation,linear_prefix_generated_by_official_operator=self.linear)

    def manifest(self):

        return dict(semantic_revision='semantic-adapter-repair-v1',prefix_policy=self.prefix_policy,cache_source_sha256=hashlib.sha256(Path(inspect.getfile(DynamicCache)).read_bytes()).hexdigest(),runtime_precision=self.runtime_precision,runtime_compatibility='DSA index positions cast int32 to int64 for torch scatter' if self.hc else None,config=self.data,config_source=json.loads((ROOT/'expansion-registry.json').read_text())[self.model],transformers_source_sha256=hashlib.sha256(Path(inspect.getfile(self.mod)).read_bytes()).hexdigest(),capacity=self.capacity,validation=self.validation,layer_profile=self.profile,weights='synthetic normal seed 1; all experts resident',states='independent synthetic hidden and KV tail; restored per position, not complete-model rollout',routing='bound expert/token sets, fixed uniform weights with model scaling; actual router work retained',implementation='official Transformers reference operators; not optimized serving',transport='pinned copies; synthetic NPU return and non-firmware header',scope='homogeneous profile extrapolation in physical layer order')



def create(job,profile):return Engine(job,profile)

