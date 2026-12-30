"""Official weight-format scenarios; never infer BF16 through quantization."""
import copy
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'NPU_eval/af/model_sources'
FORMATS = {'fp4', 'fp8', 'fp8-f32', 'fp8-bf16', 'int4', 'bf16'}

def catalog():
    registry = json.loads((SOURCE/'expansion-registry.json').read_text(encoding='utf-8'))
    models = json.loads((ROOT/'NPU_eval/rev4/vendor/rram_npu/model/models.json').read_text(encoding='utf-8'))
    result = {}
    for key, source in registry.items():
        raw = (SOURCE/(key+'.json')).read_bytes()
        if hashlib.sha256(raw).hexdigest() != source['sha256']:
            raise ValueError('official config hash mismatch: '+key)
        c = json.loads(raw)
        t = c.get('text_config', c)
        quant = c.get('quantization_config', t.get('quantization_config'))
        dtype = t.get('dtype', t.get('torch_dtype', c.get('dtype', c.get('torch_dtype'))))
        active = models[key]['chip_formats']
        schemes = []
        reason = None
        if not quant and dtype == 'bfloat16':
            schemes.append(dict(format_config_id='official-bf16', label='官方 BF16 权重',
                                formats={k:'bf16' if v is not None else None for k,v in active.items()},
                                status='compatible', sources=[source], official_dtype=dtype))
        elif quant:
            reason = ('官方量化权重 '+str(quant.get('quant_method'))+'；需核实 FFN 各类权重的编码、scale 类型、分组与排除项，不能由配置 dtype 推断为 BF16。')
        else:
            reason = '冻结官方配置未明确未量化 BF16 权重；不自动转换 FP16 或猜测权重格式。'
        result[key] = dict(model=key, schemes=schemes, blocked_reason=reason,
                           official_config=source, quantization=quant, declared_dtype=dtype,
                           historical=dict(format_config_id='historical-project-default',formats=active,
                                           label='历史项目数制情景（非官方支持声明）'))
    extra=ROOT/'reports/npu-formats/20261119-official-sources'
    if (extra/'registry.json').exists():
        refs=json.loads((extra/'registry.json').read_text(encoding='utf-8'))
        headers=json.loads((extra/'headers.json').read_text(encoding='utf-8'))
        shared=json.loads((extra/'shared-headers.json').read_text(encoding='utf-8'))
        def checked(ref):
            raw=(extra/ref['file']).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=ref['sha256']:raise ValueError('format source hash mismatch')
            return raw
        mx=refs['gpt-oss-mxfp4'];text=checked(mx).decode()
        if 'BYTES_PER_BLOCK = 16' not in text or 'self._get_tensor(scales_name).to(torch.int32) - 127' not in text:
            raise ValueError('unexpected MXFP4 reference')
        for model in ('gpt-oss-20b','gpt-oss-120b'):
            result[model]['schemes'].append(dict(format_config_id='official-mxfp4',label='官方 MXFP4 · E2M1 + UE8M0 / 32',formats={k:'fp4' if v else None for k,v in models[model]['chip_formats'].items()},status='compatible',sources=[result[model]['official_config'],mx]))
            result[model]['blocked_reason']=None
        for model,ref in refs.items():
            if model not in result or ref.get('status')!='config_available':continue
            raw=checked(ref);config=json.loads(raw);q=config.get('quantization_config',config.get('text_config',{}).get('quantization_config',{}))
            base=json.loads((SOURCE/(model+'.json')).read_text(encoding='utf-8'));base=base.get('text_config',base)
            other=config.get('text_config',config)
            for field in ('hidden_size','intermediate_size','moe_intermediate_size','num_hidden_layers','num_experts','num_local_experts','n_routed_experts','shared_expert_intermediate_size'):
                if field in base and other.get(field)!=base[field]:raise ValueError('official variant architecture mismatch: '+model+'/'+field)
            excluded={'quantization_config','dtype','torch_dtype','transformers_version','_name_or_path','architectures'}
            differences={field:[base.get(field),other.get(field)] for field in set(base)|set(other) if field not in excluded and base.get(field)!=other.get(field)}
            explanations={}
            for field,values in differences.items():
                if model=='qwen3-coder-480b' and field=='max_window_layers' and base.get('use_sliding_window') is False and other.get('use_sliding_window') is False:
                    explanations[field]='Inactive: both releases disable sliding windows.'
                elif model=='qwen3-coder-480b' and field=='attention_bias' and values==[None,False]:
                    explanations[field]='Qwen3MoeConfig default attention_bias=False; explicit False is identical.'
                elif field=='bos_token_id':
                    explanations[field]='Fixed synthetic token IDs and 128 decode positions; BOS generation is outside this measurement contract.'
                else:raise ValueError('unverified operator-config difference: '+model+'/'+field)
            semantic_proof=dict(compared='all text config fields except explicit precision/version/model-class metadata',excluded_fields=sorted(excluded),differences=differences,explanations=explanations)
            entry=result[model];entry.setdefault('other_official_releases',[])
            if model not in headers or headers[model].get('status')!='header_available':
                entry['other_official_releases'].append(dict(source=ref,status='blocked',reason='官方量化策略非已核实的 tile 分组格式，或未完成 FFN scale 元数据核验；不从 FP8 名称推断兼容。'))
                continue
            if q.get('weight_block_size')!=[128,128]:raise ValueError('unexpected official FP8 block geometry')
            header=headers[model];checked(header)
            tensors=header['ffn_tensors'];scales={v['dtype'] for k,v in tensors.items() if 'scale' in k}
            if len(scales)!=1 or next(iter(scales)) not in ('F32','BF16'):raise ValueError('ambiguous FP8 scale dtype')
            fmt='fp8-f32' if scales=={'F32'} else 'fp8-bf16'
            mapping={k:fmt if v else None for k,v in models[model]['chip_formats'].items()}
            sources=[ref,{k:v for k,v in header.items() if k!='ffn_tensors'}]
            for name,value in tensors.items():
                if 'weight_scale_inv' in name:
                    weight=tensors.get(name.replace('_scale_inv',''))
                    if weight and (weight['dtype']!='F8_E4M3' or value['shape']!=[(d+127)//128 for d in weight['shape']]):
                        raise ValueError('FP8 weight/scale shape mismatch')
            if mapping.get('shared') and model in shared:
                proof=shared[model];checked(proof);sources.append({k:v for k,v in proof.items() if k!='scales'})
                if proof['dtype']=='BF16':mapping['shared']='bf16'
                elif proof['dtype']=='F8_E4M3' and {v['dtype'] for v in proof['scales'].values()}==scales:pass
                else:raise ValueError('unverified shared expert dtype')
            elif mapping.get('shared') and not any('shared_expert.' in k for k in tensors):
                raise ValueError('missing shared expert metadata')
            entry['schemes'].append(dict(format_config_id='official-'+fmt,label='官方 FP8 · '+('FP32' if fmt=='fp8-f32' else 'BF16')+' scale / 128'+('；shared BF16' if mapping.get('shared')=='bf16' else ''),formats=mapping,status='compatible',sources=sources,operator_config_equivalence=semantic_proof,mapping_note='128×128 block scale replicated per stored output column; K grouping remains 128, values and scale dtype unchanged. Tensor metadata sampled under uniform official quantization configuration; numerical quality not validated.'))
        base_headers=extra/'base-headers.json'
        if base_headers.exists():
            for model,proof in json.loads(base_headers.read_text(encoding='utf-8')).items():
                if proof['status']!='available':continue
                entry=result[model];q=entry['quantization']
                if q.get('weight_block_size')!=[128,128]:raise ValueError('unexpected base FP8 grouping')
                mapping={};sources=[entry['official_config']]
                for cls,fmt in models[model]['chip_formats'].items():
                    if fmt is None:mapping[cls]=None;continue
                    h=proof['classes'].get(cls)
                    if not h:raise ValueError('missing official weight category: '+model+'/'+cls)
                    checked(h);weight=h['weight'];scale=h['scale']
                    if weight['dtype']!='F8_E4M3' or scale['dtype']!='F32' or scale['shape']!=[(d+127)//128 for d in weight['shape']]:raise ValueError('base FP8 scale mapping mismatch')
                    mapping[cls]='fp8-f32';sources.append(h)
                entry['schemes'].append(dict(format_config_id='official-fp8-f32',label='官方 FP8 · FP32 scale / 128',formats=mapping,status='compatible',sources=sources,mapping_note='128×128 weight scales replicated per output column; K grouping and FP32 stored scale preserved. No official activation equivalence claim.'))
                entry['blocked_reason']=None
        model='deepseek-v4.1-flash'
        reference=ROOT/'reports/af-composition/20261118-expansion/official'/model/'inference/model.py'
        frozen=json.loads((reference.parents[1]/'sources.json').read_text(encoding='utf-8'))
        source=next(s for s in frozen['files'] if s['path']=='inference/model.py')
        if hashlib.sha256(reference.read_bytes()).hexdigest()!=source['sha256']:raise ValueError('DeepSeek reference mismatch')
        result[model]['schemes'].append(dict(format_config_id='official-fp4-fp8',label='官方 routed FP4 / shared FP8 · UE8M0 / 32',formats=dict(routed='fp4',shared='fp8',dense=None),status='compatible',sources=[result[model]['official_config'],source],mapping_note='Official Linear: routed E2M1/32 UE8M0; shared E4M3 32×32 UE8M0 replicated per column.'))
        result[model]['blocked_reason']=None
        model='kimi-k3';entry=result[model];quant=entry['quantization']
        weights=quant['config_groups']['group_0']['weights']
        if quant['format']!='mxfp4-pack-quantized' or weights['group_size']!=32 or weights['num_bits']!=4 or weights['scale_dtype']!='torch.uint8':raise ValueError('Kimi MXFP4 metadata mismatch')
        readme=ROOT/'reports/af-composition/20261118-expansion/official/kimi-k3/README.md'
        refs=json.loads((readme.parent/'sources.json').read_text(encoding='utf-8'))
        ref=next(s for s in refs['files'] if s['path']=='README.md')
        if hashlib.sha256(readme.read_bytes()).hexdigest()!=ref['sha256']:raise ValueError('Kimi model card hash mismatch')
        entry['schemes'].append(dict(format_config_id='official-mxfp4-bf16',label='官方 routed MXFP4 / shared、dense BF16',formats=dict(routed='fp4',shared='bf16',dense='bf16'),status='compatible',sources=[entry['official_config'],ref],mapping_note='Official compressed-tensors MXFP4 group 32; shared_experts and dense mlp projections excluded from quantization. Activations still use tile E4M3/32, not an equivalence claim for official MXFP8 execution.'))
        entry['blocked_reason']=None
    return dict(schema=1,spec='NPU-FORMATS-001 revision 1',models=result)

def apply_scheme(model, metadata, scheme_id, directory=None):
    entry = (directory or catalog())['models'][model]
    scheme = next((s for s in entry['schemes'] if s['format_config_id']==scheme_id and s['status']=='compatible'),None)
    if scheme is None:
        raise ValueError('unverified or unsupported official scheme: '+model+'/'+scheme_id)
    result = copy.deepcopy(metadata)
    result['chip_formats'] = copy.deepcopy(scheme['formats'])
    return result

if __name__ == '__main__':
    print(json.dumps(catalog(),ensure_ascii=False,indent=2))
