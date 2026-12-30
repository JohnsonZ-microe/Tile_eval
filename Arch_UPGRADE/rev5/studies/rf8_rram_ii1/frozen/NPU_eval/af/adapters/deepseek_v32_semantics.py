"""Explicit BF16 MLA/DSA and FFN for the frozen DeepSeek V3.2 definition.

No Transformers model, module forward or reference helper is imported here.
The independent oracle is the separately imported full frozen decoder package.
The synthetic conditional prefix is projected into real per-layer cache state;
it is not a claim about pretrained weights or end-to-end prompt processing.
"""
import math
import torch
import torch.nn.functional as F

VERSION = 'deepseek-v32-explicit-chain-v1'


def rms(x, weight, eps):
    y = x.float()
    y = y * torch.rsqrt(y.pow(2).mean(-1, keepdim=True) + eps)
    return weight * y.to(x.dtype)


def yarn_parameters(config):
    p = config.rope_parameters
    if p['rope_type'] != 'yarn':
        raise ValueError('this contract requires the frozen YaRN definition')
    dim = int(config.head_dim * p.get('partial_rotary_factor', 1.))
    base = p['rope_theta']; factor = p['factor']
    if factor is None:
        factor = config.max_position_embeddings / p['original_max_position_embeddings']
    def mscale(scale, multiplier=1.):
        return 1. if scale <= 1 else 1. + .1 * multiplier * math.log(scale)
    amplitude = p.get('attention_factor')
    if amplitude is None:
        amplitude = (mscale(factor, p['mscale']) / mscale(factor, p['mscale_all_dim'])
                     if p.get('mscale') and p.get('mscale_all_dim') else mscale(factor))
    def boundary(rotations):
        return dim * math.log(p['original_max_position_embeddings'] / (rotations * 2 * math.pi)) / (2 * math.log(base))
    low = boundary(p.get('beta_fast') or 32); high = boundary(p.get('beta_slow') or 1)
    if p.get('truncate', True):
        low, high = math.floor(low), math.ceil(high)
    low, high = max(low, 0), min(high, dim - 1)
    if low == high: high += .001
    ramp = ((torch.arange(dim // 2, dtype=torch.float32) - low) / (high - low)).clamp(0, 1)
    frequencies = base ** (torch.arange(0, dim, 2).float() / dim)
    extrapolate = 1 - ramp
    return (1 / (factor * frequencies)) * (1 - extrapolate) + (1 / frequencies) * extrapolate, amplitude


def rotary(config, positions, dtype):
    inv, amplitude = yarn_parameters(config)
    angles = positions[..., None].float() * inv.to(positions.device)
    angles = torch.cat((angles, angles), -1)
    return (angles.cos() * amplitude).to(dtype), (angles.sin() * amplitude).to(dtype)


def rotate(x, cos, sin, head_axis, interleaved=False):
    if interleaved:
        cos, sin = cos[..., :cos.shape[-1] // 2], sin[..., :sin.shape[-1] // 2]
        a, b = x[..., 0::2], x[..., 1::2]
        return torch.cat((a * cos.unsqueeze(head_axis) - b * sin.unsqueeze(head_axis),
                          b * cos.unsqueeze(head_axis) + a * sin.unsqueeze(head_axis)), -1)
    first, second = x.chunk(2, -1)
    return x * cos.unsqueeze(head_axis) + torch.cat((-second, first), -1) * sin.unsqueeze(head_axis)


class DecodeCache:
    """A single physical layer owns three independent state tensors."""
    def __init__(self, layer, latent, rope, index):
        self.layer = layer
        if latent.shape[2] != rope.shape[2] or latent.shape[2] != index.shape[1]:
            raise ValueError('prefix cache lengths differ')
        self.latent, self.rope, self.index = latent.clone(), rope.clone(), index.clone()

    @property
    def length(self): return self.latent.shape[2]

    def append(self, layer, position, latent, rope, index):
        if layer != self.layer or position != self.length or latent.shape[2] != 1 or index.shape[1] != 1:
            raise ValueError('foreign cache producer, skipped position or repeated decode')
        self.latent = torch.cat((self.latent, latent), 2)
        self.rope = torch.cat((self.rope, rope), 2)
        self.index = torch.cat((self.index, index), 1)

    def snapshot(self):
        return dict(layer=self.layer, length=self.length,
                    tensors={k: getattr(self, k).clone() for k in ('latent', 'rope', 'index')})

    def restore(self, saved):
        if saved['layer'] != self.layer: raise ValueError('foreign physical layer snapshot')
        t = saved['tensors']
        if t['latent'].shape[2] != saved['length'] or t['rope'].shape[2] != saved['length'] or t['index'].shape[1] != saved['length']:
            raise ValueError('corrupted snapshot length')
        self.latent, self.rope, self.index = (t[k].clone() for k in ('latent', 'rope', 'index'))


class DeepseekLayer:
    def __init__(self, config, tensors, physical_layer):
        self.c, self.w, self.layer = config, tensors, physical_layer
        if tensors['self_attn.indexer.weights_proj.weight'].dtype != torch.float32:
            raise ValueError('DSA head projection must retain FP32')
        self.moe = 'mlp.experts.gate_up_proj' in tensors
        if self.moe != (config.mlp_layer_types[physical_layer] == 'sparse'):
            raise ValueError('physical FFN type differs from frozen config')
        self.stages = {}

    def linear(self, x, name):
        return F.linear(x, self.w[name + '.weight'], self.w.get(name + '.bias'))

    def norm(self, x, name, eps=1e-6):
        return rms(x, self.w[name + '.weight'], eps)

    def keys(self, x, embedding):
        c = self.c; b, s, _ = x.shape; cos, sin = embedding
        latent, rope = self.linear(x, 'self_attn.kv_a_proj_with_mqa').split((c.kv_lora_rank, c.qk_rope_head_dim), -1)
        latent = self.norm(latent, 'self_attn.kv_a_layernorm').view(b, 1, s, c.kv_lora_rank)
        rope = rotate(rope.view(b, 1, s, c.qk_rope_head_dim), cos, sin, 1, True)
        index = self.linear(x, 'self_attn.indexer.wk')
        index = F.layer_norm(index, (c.index_head_dim,), self.w['self_attn.indexer.k_norm.weight'], self.w['self_attn.indexer.k_norm.bias'], 1e-6).unsqueeze(2)
        rot, plain = index.split((c.qk_rope_head_dim, c.index_head_dim - c.qk_rope_head_dim), -1)
        index = torch.cat((rotate(rot, cos, sin, 2), plain), -1).squeeze(2)
        return latent, rope, index

    def prefix(self, hidden):
        x = self.norm(hidden, 'input_layernorm', self.c.rms_norm_eps)
        positions = torch.arange(x.shape[1], device=x.device)[None].expand(x.shape[0], -1)
        return DecodeCache(self.layer, *self.keys(x, rotary(self.c, positions, x.dtype)))

    def attention(self, x, state, position):
        c = self.c; b, s, _ = x.shape
        if s != 1: raise ValueError('decode collector requires one real position at a time')
        positions = torch.full((b, 1), position, device=x.device, dtype=torch.int64)
        cos, sin = rotary(c, positions, x.dtype)
        qres = self.norm(self.linear(x, 'self_attn.q_a_proj'), 'self_attn.q_a_layernorm')
        q = self.linear(qres, 'self_attn.q_b_proj').view(b, s, c.num_attention_heads, c.qk_nope_head_dim + c.qk_rope_head_dim).transpose(1, 2)
        plain, rot = q.split((c.qk_nope_head_dim, c.qk_rope_head_dim), -1)
        query = torch.cat((plain, rotate(rot, cos, sin, 1, True)), -1)
        latent, krot, index = self.keys(x, (cos, sin))
        state.append(self.layer, position, latent, krot, index)
        expanded = self.linear(state.latent, 'self_attn.kv_b_proj').view(b, state.length, c.num_attention_heads, c.qk_nope_head_dim + c.v_head_dim).transpose(1, 2)
        key_plain, value = expanded.split((c.qk_nope_head_dim, c.v_head_dim), -1)
        key = torch.cat((key_plain, state.rope.expand(-1, c.num_attention_heads, -1, -1)), -1)
        iq = self.linear(qres, 'self_attn.indexer.wq_b').view(b, s, c.index_n_heads, c.index_head_dim)
        ir, ip = iq.split((c.qk_rope_head_dim, c.index_head_dim - c.qk_rope_head_dim), -1)
        iq = torch.cat((rotate(ir, cos, sin, 2), ip), -1)
        head_scores = (torch.matmul(iq.float(), state.index.transpose(-1, -2).float().unsqueeze(1)) * c.index_head_dim ** -.5).relu()
        head_weights = self.linear(x.float(), 'self_attn.indexer.weights_proj').float() * c.index_n_heads ** -.5
        scores = (head_weights.unsqueeze(-2) @ head_scores).squeeze(-2)
        indices = scores.topk(min(c.index_topk, state.length), -1).indices.to(torch.int32)
        mask = torch.zeros((b, 1, 1, state.length), device=x.device, dtype=x.dtype)
        excluded = torch.ones((b, 1, state.length), device=x.device, dtype=torch.bool).scatter(-1, indices.long(), False)
        mask.masked_fill_(excluded.unsqueeze(1), torch.finfo(x.dtype).min)
        scale = (c.qk_nope_head_dim + c.qk_rope_head_dim) ** -.5
        p = c.rope_parameters
        if p.get('mscale_all_dim'):
            m = 1. if p['factor'] <= 1 else 1. + .1 * p['mscale_all_dim'] * math.log(p['factor'])
            scale *= m * m
        y = F.scaled_dot_product_attention(query, key, value, mask, dropout_p=0., scale=scale)
        y = self.linear(y.transpose(1, 2).reshape(b, s, -1).contiguous(), 'self_attn.o_proj')
        self.stages.update(query=query, dsa_scores=scores, dsa_indices=indices, attention=y)
        return y

    def route(self, x):
        c = self.c; x = x.reshape(-1, c.hidden_size)
        logits = self.linear(x.float(), 'mlp.gate') if self.w['mlp.gate.weight'].dtype == torch.float32 else F.linear(x.float(), self.w['mlp.gate.weight'].float())
        scores = logits.sigmoid(); choice = scores + self.w['mlp.gate.e_score_correction_bias']
        groups = choice.view(-1, c.n_group, c.n_routed_experts // c.n_group).topk(2, -1)[0].sum(-1)
        chosen_groups = groups.topk(c.topk_group, -1, sorted=False).indices
        enabled = torch.zeros_like(groups).scatter(1, chosen_groups, 1).unsqueeze(-1).expand(-1, c.n_group, c.n_routed_experts // c.n_group).reshape_as(choice)
        indices = choice.masked_fill(~enabled.bool(), float('-inf')).topk(c.num_experts_per_tok, -1, sorted=False).indices
        weights = scores.gather(1, indices)
        if c.norm_topk_prob: weights = weights / (weights.sum(-1, keepdim=True) + 1e-20)
        weights = weights * c.routed_scaling_factor
        self.stages.update(router_logits=logits, router_indices=indices, router_weights=weights)
        return indices, weights

    def dense(self, x, prefix):
        gate = self.linear(x, prefix + '.gate_proj'); up = self.linear(x, prefix + '.up_proj')
        return self.linear(F.silu(gate) * up, prefix + '.down_proj')

    def ffn(self, x, fixed_route=None):
        if not self.moe: return self.dense(x, 'mlp')
        natural = self.route(x)
        indices, weights = natural if fixed_route is None else fixed_route
        if indices.shape != natural[0].shape or weights.shape != indices.shape:
            raise ValueError('bound route shape changed')
        flat = x.reshape(-1, self.c.hidden_size); result = torch.zeros_like(flat)
        # Preserve expert-major, route-slot-major accumulation from the BF16 definition.
        for expert in indices.unique(sorted=True):
            rank, token = torch.where((indices == expert).transpose(0, 1))
            gate, up = F.linear(flat[token], self.w['mlp.experts.gate_up_proj'][expert]).chunk(2, -1)
            y = F.linear(F.silu(gate) * up, self.w['mlp.experts.down_proj'][expert])
            result.index_add_(0, token, (y * weights[token, rank, None]).to(result.dtype))
        return result.view_as(x) + self.dense(x, 'mlp.shared_experts')

    def forward(self, hidden, state, position, fixed_route=None):
        self.stages = {'input': hidden}
        x = self.norm(hidden, 'input_layernorm', self.c.rms_norm_eps)
        residual = hidden + self.attention(x, state, position)
        x = self.norm(residual, 'post_attention_layernorm', self.c.rms_norm_eps)
        y = self.ffn(x, fixed_route)
        self.stages.update(ffn_input=x, ffn_output=y, output=residual + y)
        return self.stages['output']
