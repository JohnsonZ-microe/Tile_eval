"""Fail-closed semantic helpers for the frozen synthetic-layer adapters.

These helpers do not grant numerical or performance qualification.
"""
import copy
import torch
from torch.nn import functional as F


def minimax_layer_config(raw):
    d = copy.deepcopy(raw)
    count = d['num_hidden_layers']
    moe = d['moe_layer_freq']
    sparse = d['sparse_attention_config']['sparse_attention_freq']
    for label, values in [('moe_layer_freq', moe), ('sparse_attention_freq', sparse)]:
        if not isinstance(values, list) or len(values) != count or any(type(x) is not int or x not in (0, 1) for x in values):
            raise ValueError('invalid MiniMax ' + label)
    types = ['sparse' if x else 'dense' for x in moe]
    attention = ['minimax_m3_sparse' if x else 'full_attention' for x in sparse]
    for key, expected in [('mlp_layer_types', types), ('layer_types', attention)]:
        if key in d and d[key] != expected:
            raise ValueError('conflicting MiniMax ' + key)
        d[key] = expected
    d['model_type'] = 'minimax_m3_vl_text'
    # Compatibility metadata only; profiles and decoder construction use the list.
    d['first_k_dense_replace'] = next((i for i, x in enumerate(moe) if x), count)
    return d


def require_cache_api(family, cache_class):
    required = {
        'deepseek_v32': ('update_indexer',),
        'glm5_next_text': ('update_indexer', 'get_conv_state', 'get_recurrent_state', 'update_conv_state', 'update_recurrent_state'),
    }.get(family, ())
    missing = [x for x in required if not callable(getattr(cache_class, x, None))]
    if missing:
        raise ValueError('incompatible frozen cache dependency: ' + ', '.join(missing))


def glm_prefill_reserve(batch, context, hidden, heads, dim, chunk=64):
    """Conservative reserve including two large eager KDA intermediates.

    Execution splits ONLY batch (one full sequence at a time). This estimate is
    an admission bound, not a measurement of allocator high-water usage.
    """
    if min(batch, context, hidden, heads, dim, chunk) <= 0:
        raise ValueError('positive GLM geometry required')
    conv_elements = 3 * heads * dim * (context + 4)
    if conv_elements >= 2**31:
        raise ValueError('one complete sequence exceeds convolution index limit')
    kda = heads * ((context + chunk - 1) // chunk) * chunk * chunk * dim * 4
    prompt = batch * context * hidden * 2
    linear = context * (hidden + 12 * heads * dim) * 4
    states = batch * heads * dim * dim * 4 * 3
    return dict(batch_chunk=1, context_preserved=context, conv_elements=conv_elements,
                kda_single_intermediate_bytes=kda, estimated_peak_bytes=prompt + linear + 3*kda + states)


def glm_prefill_by_batch(attention, norm, prompt, cache_factory):
    """Preserve each complete prefix and batch order; merge independent states."""
    if prompt.ndim != 3 or min(prompt.shape) <= 0:
        raise ValueError('nonempty B/C/H prefix required')
    conv, recurrent = [], []
    for start in range(prompt.shape[0]):
        cache = cache_factory()
        attention(norm(prompt[start:start+1]), cache=cache)
        c, r = cache.get_conv_state(0), cache.get_recurrent_state(0)
        if c is None or r is None or not torch.isfinite(c).all() or not torch.isfinite(r).all():
            raise ValueError('missing or nonfinite GLM prefix state')
        conv.append(c.clone()); recurrent.append(r.clone())
    merged = cache_factory()
    merged.update_conv_state(torch.cat(conv, dim=0), 0, conv_kernel_size=attention.conv_kernel_size)
    merged.update_recurrent_state(torch.cat(recurrent, dim=0), 0)
    return merged


def independent_dense(mlp, x, family, cfg):
    """Tensor operations only: never invoke the tested MLP's forward/activation."""
    if family == 'minimax_m3_vl_text':
        gate, up = F.linear(x, mlp.gate_up_proj.weight).chunk(2, -1)
        gate = gate.clamp(max=cfg.swiglu_limit)
        up = up.clamp(-cfg.swiglu_limit, cfg.swiglu_limit)
        activation = (up + 1) * (gate * torch.sigmoid(gate * cfg.swiglu_alpha))
    else:
        gate, up = F.linear(x, mlp.gate_proj.weight), F.linear(x, mlp.up_proj.weight)
        if family == 'glm5_next_text':
            gate = gate.clamp(max=cfg.swiglu_limit)
            up = up.clamp(-cfg.swiglu_limit, cfg.swiglu_limit)
        activation = F.silu(gate) * up
    return F.linear(activation, mlp.down_proj.weight)
