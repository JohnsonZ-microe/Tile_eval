"""Explicit A/F stages for the six frozen model families.

The independent oracle runs the original complete decoder on a separate layer
and cache. This adapter never calls that decoder's forward. A collector must
also bind the FFN/transport mapping; this module alone grants no qualification.
"""
import torch
from contextlib import nullcontext
from torch.nn.attention import sdpa_kernel, SDPBackend

MINIMAX_ATTENTION_POLICY='explicit-fp32-qk-scale-softmax-av-v2'

def attention_policy(family):
    # Fix accumulation/rounding before routing. This changes measured work and
    # must be part of the runtime signature; it never overrides expert IDs.
    return sdpa_kernel([SDPBackend.MATH]) if family=='minimax_m3_vl_text' else nullcontext()

def minimax_attention(module, hidden_states, position_embeddings, attention_mask, cache=None, **kwargs):
    """Candidate attention with a frozen accumulation and rounding order.

    Math-SDPA is not a portable operation-order contract: Torch versions may
    scale Q and K before their product. Keep BF16 projections/RoPE/cache bytes,
    then FP32 QK -> scale -> mask -> softmax -> AV -> BF16 -> output projection.
    This is a new measured implementation, not an assertion of official
    correspondence. Natural indexer and router decisions are never replaced.
    """
    if module.training:raise ValueError('evaluation attention required')
    if position_embeddings is None or attention_mask is None:
        raise ValueError('explicit rotary positions and causal/padding mask required')
    shape=hidden_states.shape[:-1];head=(*shape,-1,module.head_dim)
    q=module.q_norm(module.q_proj(hidden_states).view(head)).transpose(1,2)
    k=module.k_norm(module.k_proj(hidden_states).view(head)).transpose(1,2)
    v=module.v_proj(hidden_states).view(head).transpose(1,2)
    cos,sin=(x.unsqueeze(1) for x in position_embeddings);width=cos.shape[-1]
    def rope(value):
        a=value[...,:width];half=width//2
        rotated=torch.cat((-a[...,half:],a[...,:half]),-1)
        return torch.cat((a*cos+rotated*sin,value[...,width:]),-1)
    q,k=rope(q),rope(k)
    if cache is not None:k,v=cache.update(k,v,module.layer_idx,kwargs=kwargs)
    if module.indexer is not None:
        positions=kwargs.get('position_ids')
        if positions is None:raise ValueError('explicit sparse attention positions required')
        indices=module.indexer(hidden_states,position_embeddings,cache,positions)
        attention_mask=module.indexer.build_block_mask(indices,attention_mask,k.shape[2],q.dtype,q.device,positions)
    k=k.repeat_interleave(module.num_key_value_groups,dim=1)
    v=v.repeat_interleave(module.num_key_value_groups,dim=1)
    logits=torch.matmul(q.float(),k.float().transpose(-1,-2))*module.scaling
    if attention_mask.dtype==torch.bool:logits=logits.masked_fill(~attention_mask,float('-inf'))
    else:logits=logits+attention_mask.float()
    probabilities=torch.softmax(logits,dim=-1)
    output=torch.matmul(probabilities,v.float()).to(q.dtype).transpose(1,2).reshape(*shape,-1).contiguous()
    return module.o_proj(output),probabilities

FAMILIES={'deepseek_v32','minimax_m3_vl_text','glm5_next_text','kimi_linear','deepseek_v41_text','qwen4_exp_text'}

def attention_residual(prefix, blocks, projection, norm):
    values=torch.cat((blocks,prefix.unsqueeze(1)),1)
    vf=values.float();keys=vf*torch.rsqrt(vf.square().mean(-1,keepdim=True)+norm.variance_epsilon)
    logits=(keys*(norm.weight.float()*projection.weight.squeeze(0).float())).sum(-1)
    return (logits.softmax(-1).unsqueeze(1)@vf).squeeze(1).to(values.dtype)

class StagedLayer:
    def __init__(self, layer, family):
        if family not in FAMILIES:raise ValueError('unsupported frozen model family')
        if layer.training:raise ValueError('evaluation mode required')
        self.layer=layer;self.family=family;self.phase='idle';self.frame={};self.stages={}

    @torch.no_grad()
    def before(self, hidden, **kwargs):
        if self.phase not in ('idle','done'):raise ValueError('unfinished layer cannot restart')
        layer=self.layer;family=self.family;self.frame=dict(kwargs);self.stages={'input':hidden}
        x=hidden;frame=self.frame
        if family=='deepseek_v41_text':
            if 'pre_mix' not in kwargs:raise ValueError('real preceding hyper-connection state required')
            if layer.engram is not None:
                if 'hash_ids' not in kwargs:raise ValueError('frozen token hash input required')
                x=layer.engram(x,kwargs['hash_ids'],kwargs.get('token_mask'))
                self.stages['engram']=x
            residual=x
            attn_pre,post,comb=layer.hc_mixes(x,layer.hc_attn_fn,layer.hc_attn_scale,layer.hc_attn_base)
            x=layer.attn_norm(layer.hc_pre(x,kwargs['pre_mix']))
            att=layer.attn(x,kwargs['start_pos'],*kwargs.get('attention_args',()))
            x=layer.hc_post(att,residual,post,comb);frame['residual']=x
            next_pre,post,comb=layer.hc_mixes(x,layer.hc_ffn_fn,layer.hc_ffn_scale,layer.hc_ffn_base)
            x=layer.ffn_norm(layer.hc_pre(x,attn_pre));frame.update(post=post,comb=comb,next_pre_mix=next_pre)
            frame['mlp']=layer.ffn
        elif family=='qwen4_exp_text':
            if layer.ple is not None:
                if kwargs.get('ple_input_ids') is None:raise ValueError('PLE token history required')
                x=x+layer.ple(x,kwargs['ple_input_ids'],kwargs.get('cache'),conv_mask=kwargs.get('conv_mask'))
                self.stages['ple']=x
            x,residual,weights=layer.attn_hyper_connection(x)
            if layer.layer_type=='linear_attention':
                att=layer.linear_attn(x,cache=kwargs.get('cache'),attention_mask=kwargs.get('conv_mask'))
            else:
                att=layer.self_attn(x,kwargs['position_embeddings'],attention_mask=kwargs.get('attention_mask'),cache=kwargs.get('cache'))[0]
            x=residual+(att.unsqueeze(-2)*weights.unsqueeze(-1)).flatten(-2)
            x,residual,weights=layer.mlp_hyper_connection(x);frame.update(residual=residual,weights=weights,mlp=layer.mlp)
        elif family=='glm5_next_text':
            residual=x;post,comb,x=layer.attn_hc(x);x=layer.input_layernorm(x)
            if layer.block_type=='linear_attention':
                att=layer.self_attn(hidden_states=x,cache=kwargs.get('cache'),attention_mask=kwargs.get('attention_mask'));indices=None
            else:
                if layer.self_attn.skip_topk and kwargs.get('prev_topk_indices') is None:raise ValueError('shared indexer producer missing')
                att,_,indices=layer.self_attn(hidden_states=x,attention_mask=kwargs.get('attention_mask'),position_ids=kwargs.get('position_ids'),
                    cache=kwargs.get('cache'),use_cache=True,position_embeddings=kwargs.get('position_embeddings'),prev_topk_indices=kwargs.get('prev_topk_indices'))
            x=post.to(hidden.dtype).unsqueeze(-1)*att.unsqueeze(-2)+comb.to(hidden.dtype).transpose(-1,-2)@residual
            residual=x;post,comb,x=layer.ffn_hc(x);x=layer.post_attention_layernorm(x)
            frame.update(residual=residual,post=post,comb=comb,topk_indices=indices,mlp=layer.mlp)
        elif family=='kimi_linear':
            residual=x;blocks=kwargs.get('block_residual')
            if layer.use_attn_residuals:
                if blocks is None:raise ValueError('explicit Kimi block residual required')
                if blocks.shape[1]:x=attention_residual(residual.reshape(-1,x.shape[-1]),blocks,layer.self_attention_res_proj,layer.self_attention_res_norm).reshape_as(x)
                if layer.layer_idx%layer.attn_res_block_size==0:
                    blocks=torch.cat((blocks,residual.reshape(-1,x.shape[-1]).unsqueeze(1)),1);residual=None
            x=layer.input_layernorm(x)
            args=dict(hidden_states=x,attention_mask=kwargs.get('attention_mask'),output_attentions=False,use_cache=True)
            if layer.is_linear_attn:args['cache_params']=kwargs.get('cache')
            else:args.update(position_ids=kwargs.get('position_ids'),past_key_values=kwargs.get('cache'))
            att=layer.self_attn(**args);residual=att if residual is None else residual+att
            x=attention_residual(residual.reshape(-1,residual.shape[-1]),blocks,layer.mlp_res_proj,layer.mlp_res_norm).reshape_as(residual) if layer.use_attn_residuals else residual
            x=layer.post_attention_layernorm(x)
            frame.update(residual=residual,block_residual=blocks,mlp=getattr(layer,'block_sparse_moe',getattr(layer,'mlp',None)))
        else:
            residual=x;x=layer.input_layernorm(x)
            if family=='minimax_m3_vl_text':
                att=minimax_attention(layer.self_attn,x,kwargs.get('position_embeddings'),kwargs.get('attention_mask'),
                    cache=kwargs.get('cache'),position_ids=kwargs.get('position_ids'))[0]
            else:
                att=layer.self_attn(hidden_states=x,position_embeddings=kwargs.get('position_embeddings'),attention_mask=kwargs.get('attention_mask'),
                    position_ids=kwargs.get('position_ids'),cache=kwargs.get('cache'),use_cache=True)[0]
            residual=residual+att;x=layer.post_attention_layernorm(residual);frame.update(residual=residual,mlp=layer.mlp)
        self.stages.update(attention=att,ffn_input=x);self.phase='before';return x

    @torch.no_grad()
    def ffn(self, bound_operator=None):
        if self.phase!='before':raise ValueError('FFN execution order mismatch')
        x=self.stages['ffn_input'];mlp=self.frame['mlp']
        if bound_operator is not None:out=bound_operator(mlp,x)
        elif self.family=='deepseek_v41_text':out=mlp(x,self.frame.get('image_mask'))
        else:out=mlp(x)
        self.stages['ffn_output']=out;self.phase='ffn';return out

    @torch.no_grad()
    def after(self, ffn_output=None):
        if self.phase!='ffn':raise ValueError('residual execution order mismatch')
        out=self.stages['ffn_output'] if ffn_output is None else ffn_output;frame=self.frame
        if out.shape!=self.stages['ffn_output'].shape or out.dtype!=self.stages['ffn_output'].dtype:raise ValueError('FFN return shape/dtype mismatch')
        if self.family=='deepseek_v41_text':out=self.layer.hc_post(out,frame['residual'],frame['post'],frame['comb'])
        elif self.family=='glm5_next_text':out=frame['post'].to(out.dtype).unsqueeze(-1)*out.unsqueeze(-2)+frame['comb'].to(out.dtype).transpose(-1,-2)@frame['residual']
        elif self.family=='qwen4_exp_text':out=frame['residual']+(out.unsqueeze(-2)*frame['weights'].unsqueeze(-1)).flatten(-2)
        else:out=frame['residual']+out
        self.stages['output']=out;self.phase='done';return out

    def forward(self, hidden, bound_operator=None, **kwargs):
        self.before(hidden,**kwargs);self.ffn(bound_operator);return self.after()
