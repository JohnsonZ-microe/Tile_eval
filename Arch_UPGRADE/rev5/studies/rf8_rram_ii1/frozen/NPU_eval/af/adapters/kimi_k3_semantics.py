"""Kimi K3 bound-route FFN candidate, not a complete AF model adapter.

Keeps SiTU and latent-space reduction explicit. Requires a separately reviewed
transport mapping before it may be used for AF performance composition.
"""
import torch
from torch.nn import functional as F

def situ(gate,up,beta,linear_beta):
    gate,up=gate.float(),up.float()
    if beta<=0 or (linear_beta is not None and linear_beta<=0):raise ValueError('invalid SiTU parameters')
    a=beta*torch.tanh(gate/beta)*torch.sigmoid(gate)
    if linear_beta is not None:up=linear_beta*torch.tanh(up/linear_beta)
    return a*up

def dense(mlp,x,cfg,routed=False):
    if cfg.hidden_act!='situ':raise ValueError('Kimi K3 SiTU contract required')
    gate,up,down=(mlp.w1,mlp.w3,mlp.w2) if routed else (mlp.gate_proj,mlp.up_proj,mlp.down_proj)
    g,u=F.linear(x,gate.weight),F.linear(x,up.weight)
    a=situ(g,u,cfg.activation_situ_beta,cfg.activation_situ_linear_beta).to(x.dtype)
    return F.linear(a,down.weight)

def bound_moe(mlp,x,routes,weights):
    cfg=mlp.config;flat=x.reshape(-1,x.shape[-1]);tokens=flat.shape[0]
    if routes.shape!=weights.shape or routes.shape!=(tokens,cfg.num_experts_per_token):raise ValueError('route shape mismatch')
    if routes.dtype!=torch.long or (routes<0).any() or (routes>=cfg.num_experts).any():raise ValueError('invalid expert identity')
    if not torch.isfinite(weights).all():raise ValueError('nonfinite route weight')
    if any(len(set(row.tolist()))!=len(row) for row in routes):raise ValueError('duplicate expert route')
    latent=F.linear(flat,mlp.routed_expert_down_proj.weight) if mlp.use_latent_moe else flat
    values=torch.empty((*routes.shape,latent.shape[-1]),device=x.device,dtype=x.dtype)
    for expert in range(cfg.num_experts):
        token,rank=torch.where(routes==expert)
        if len(token):values[token,rank]=dense(mlp.experts[expert],latent[token],cfg,routed=True)
    y=(values.to(weights.dtype)*weights.unsqueeze(-1)).sum(1).to(x.dtype)
    if mlp.use_latent_moe:
        if mlp.latent_moe_use_norm:
            norm=mlp.routed_expert_norm;f=y.float()
            y=(f*torch.rsqrt(f.square().mean(-1,keepdim=True)+norm.variance_epsilon)).to(y.dtype)*norm.weight
        y=F.linear(y,mlp.routed_expert_up_proj.weight)
    y=y.reshape_as(x)
    if cfg.num_shared_experts is not None:y=y+dense(mlp.shared_experts,x,cfg)
    return y
