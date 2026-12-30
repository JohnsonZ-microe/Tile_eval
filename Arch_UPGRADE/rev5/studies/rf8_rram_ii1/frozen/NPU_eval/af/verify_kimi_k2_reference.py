"""Compare frozen official Kimi K2 operators with the installed DeepSeek adapter.

AST extraction preserves the selected official definitions verbatim while
avoiding unrelated legacy model-wrapper imports. This is a small-shape numeric
semantic check, not a timing measurement or checkpoint-quality evaluation.
"""
import argparse,ast,hashlib,json,math,types,warnings
from pathlib import Path
import torch
from torch import nn
import torch.nn.functional as F
from transformers.activations import ACT2FN
from transformers.models.deepseek_v3 import modeling_deepseek_v3 as ref
from transformers.models.deepseek_v3.configuration_deepseek_v3 import DeepseekV3Config

p=argparse.ArgumentParser();p.add_argument('--official',type=Path,required=True);p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
tree=ast.parse(a.official.read_text());names={'DeepseekV3RMSNorm','DeepseekV3RotaryEmbedding','DeepseekV3LinearScalingRotaryEmbedding','DeepseekV3DynamicNTKScalingRotaryEmbedding','DeepseekV3YarnRotaryEmbedding','DeepseekV3Attention','DeepseekV3MLP','MoEGate'}
nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.lineno<861 or isinstance(n,ast.ClassDef) and n.name in names]
module=ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)]+nodes,type_ignores=[])
ns=dict(torch=torch,nn=nn,F=F,math=math,warnings=warnings,ACT2FN=ACT2FN,logger=types.SimpleNamespace(warning_once=lambda *x:None))
exec(compile(ast.fix_missing_locations(module),str(a.official),'exec'),ns)
d=json.loads(a.config.read_text());d.update(hidden_size=32,num_attention_heads=2,num_key_value_heads=2,q_lora_rank=8,kv_lora_rank=8,qk_nope_head_dim=8,qk_rope_head_dim=8,v_head_dim=8,intermediate_size=24,moe_intermediate_size=16,n_routed_experts=8,n_group=2,topk_group=1,num_experts_per_tok=2,max_position_embeddings=16384)
cfg=DeepseekV3Config(**d);cfg._attn_implementation='eager'
oldcfg=types.SimpleNamespace(**d);oldcfg.attention_dropout=0.
torch.manual_seed(817);torch.set_num_threads(4);torch.set_grad_enabled(False)
old=ns['DeepseekV3Attention'](oldcfg,0).eval();new=ref.DeepseekV3Attention(cfg,0).eval()
state={k:v for k,v in old.state_dict().items() if not k.startswith('rotary_emb.')};new.load_state_dict(state,strict=True)
rotary=ref.DeepseekV3RotaryEmbedding(cfg)
checks=[]
for length in (1,17,129):
 x=torch.randn(2,length,32);pos=torch.arange(length).unsqueeze(0).expand(2,-1)
 mask=torch.full((2,1,length,length),torch.finfo(x.dtype).min).triu(1)
 y=old(x,attention_mask=mask,position_ids=pos)[0]
 z=new(x,position_embeddings=rotary(x,pos),attention_mask=mask)[0]
 torch.testing.assert_close(y,z,rtol=2e-4,atol=2e-5)
 checks.append(dict(operator='MLA+RoPE',length=length,max_abs=float((y-z).abs().max())))
oldmlp=ns['DeepseekV3MLP'](oldcfg,intermediate_size=24);newmlp=ref.DeepseekV3MLP(cfg,intermediate_size=24)
newmlp.load_state_dict(oldmlp.state_dict());x=torch.randn(2,5,32)
torch.testing.assert_close(oldmlp(x),newmlp(x),rtol=1e-6,atol=1e-7)
checks.append(dict(operator='SwiGLU',passed=True))
oldgate=ns['MoEGate'](oldcfg).eval();newmoe=ref.DeepseekV3MoE(cfg).eval()
oldgate.e_score_correction_bias.zero_()
newmoe.gate.weight.copy_(oldgate.weight);newmoe.gate.e_score_correction_bias.copy_(oldgate.e_score_correction_bias)
oi,ow=oldgate(x);ni,nw=newmoe.route_tokens_to_experts(newmoe.gate(x.reshape(-1,32)))
torch.testing.assert_close(oi,ni,rtol=0,atol=0);torch.testing.assert_close(ow,nw,rtol=1e-6,atol=1e-7)
checks.append(dict(operator='grouped sigmoid router',passed=True))
result=dict(status='passed',checks=checks,config_sha256=hashlib.sha256(a.config.read_bytes()).hexdigest(),official_sha256=hashlib.sha256(a.official.read_bytes()).hexdigest(),scope='small-shape MLA/RoPE and expert MLP; fixed-route worklists separately checked by collector')
with a.output.open('x') as f:json.dump(result,f,indent=2)
print(json.dumps(result))
