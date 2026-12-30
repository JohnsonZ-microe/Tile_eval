"""Explicit analytical GPU estimates; never accepted as measurement evidence."""
import math
from collections import Counter


def positive(value, name, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (value == 0 and not zero):
        raise ValueError('invalid ' + name)
    return value


def validate_config(config):
    for name in ('memory_bytes', 'bf16_dense_flops_s', 'fp32_flops_s', 'bandwidth_bytes_s'):
        positive(config['gpu'][name], name)
    for tier in config['tiers'].values():
        for name in ('compute_efficiency', 'bandwidth_efficiency'):
            if not 0 < positive(tier[name], name) <= 1:
                raise ValueError('efficiency exceeds one')
        positive(tier['launch_us'], 'launch_us', True)
    for name in ('host_copy_bytes_s', 'link_bytes_s_per_direction', 'workspace_bytes', 'decode_steps'):
        positive(config[name], name)
    positive(config['host_copy_setup_us'], 'host_copy_setup_us', True)


def operator(name, flops, byte_count, kernels=1, tensor=False):
    positive(flops, 'flops', True)
    positive(byte_count, 'bytes', True)
    if type(kernels) is not int or kernels < 1:
        raise ValueError('positive kernel count required')
    return dict(name=name, flops=flops, bytes=byte_count, kernels=kernels, tensor=tensor)


def gemm(name, batch, inner, output):
    return operator(name, 2*batch*inner*output, 2*(inner*output+batch*(inner+output)), tensor=True)


def price(operations, config, tier_name):
    tier, gpu = config['tiers'][tier_name], config['gpu']
    details = []
    for operation in operations:
        peak = gpu['bf16_dense_flops_s'] if operation['tensor'] else gpu['fp32_flops_s']
        compute = operation['flops']/(peak*tier['compute_efficiency'])*1000
        memory = operation['bytes']/(gpu['bandwidth_bytes_s']*tier['bandwidth_efficiency'])*1000
        details.append(dict(operation, compute_ms=compute, memory_ms=memory,
                            ms=max(compute, memory)+operation['kernels']*tier['launch_us']/1000,
                            bottleneck='memory' if memory >= compute else 'compute'))
    return dict(ms=sum(item['ms'] for item in details), operations=details)


def attention_operations(model, batch, length):
    hidden, query, kv = model['hidden'], model['heads']*model['head_dim'], model['kv_heads']*model['head_dim']
    operations = [operator('pre-attention RMSNorm', 8*batch*hidden, 4*batch*hidden+2*hidden),
                  gemm('QKV projection', batch, hidden, query+2*kv),
                  operator('RoPE and KV append', 6*batch*(query+kv), 4*batch*(query+kv)+4*batch*kv),
                  operator('fused QK/softmax/AV', 4*batch*query*length+5*batch*model['heads']*length,
                           4*batch*kv*length+4*batch*query, tensor=True),
                  gemm('attention output projection', batch, query, hidden),
                  operator('residual and pre-FFN RMSNorm', 10*batch*hidden, 8*batch*hidden+2*hidden)]
    if model['qk_norm']:
        operations.insert(2, operator('Q/K RMSNorm', 8*batch*(query+kv), 4*batch*(query+kv)))
    if model['attention_bias']:
        operations.append(operator('attention bias and sink adjustment', batch*(query*2+kv*2), 4*batch*(query*2+kv*2)))
    return operations


def ffn_operations(visit, batch, bias):
    hidden = visit['mapping']['hidden']
    selected = {}
    for work in visit['worklist']:
        selected.setdefault((work['cls'], work['expert']), set()).update(work['tokens'])
    dimensions = {item['cls']: item['inter'] for item in visit['mapping']['classes']}
    operations = []
    for (kind, expert), tokens in selected.items():
        count, inter = len(tokens), dimensions[kind]
        operations.extend([gemm(f'{kind}/{expert} gate-up', count, hidden, 2*inter),
                           operator(f'{kind}/{expert} activation', 20*count*inter, 6*count*inter),
                           gemm(f'{kind}/{expert} down', count, inter, hidden)])
        if bias:
            operations.append(operator(f'{kind}/{expert} bias', count*(2*inter+hidden), 2*(2*inter+hidden)*(count+1)))
    grouped = []
    for suffix in ('gate-up', 'activation', 'down', 'bias'):
        members = [item for item in operations if item['name'].endswith(suffix)]
        if members:
            grouped.append(operator('grouped FFN '+suffix, sum(item['flops'] for item in members),
                                    sum(item['bytes'] for item in members), tensor=suffix in ('gate-up', 'down')))
    if selected:
        grouped.append(operator('expert combine and route weighting', sum(len(tokens) for tokens in selected.values())*hidden*2,
                                sum(len(tokens) for tokens in selected.values())*hidden*4+2*batch*hidden))
    return grouped


def capacity_cards(required_bytes, config):
    usable = config['gpu']['memory_bytes']-config['workspace_bytes']
    positive(usable, 'per-card usable memory')
    return max(1, math.ceil(required_bytes/usable))


def memory_requirements(row, scenario, context, config, spec):
    model, batch = row['metadata'], row['batch']
    weight = model.get('total_params_B')
    if not isinstance(weight, (int, float)):
        return dict(status='unknown', reason='unknown total parameter count')
    full_weights = weight*1e9*2
    sizing = dict(gpu_cards_min=capacity_cards(full_weights, config),
                  card_count_basis='weights_only_lower_bound', gpu_weight_bytes=full_weights)
    removed = sum(visit['layer_count']*sum(
        3*visit['mapping']['hidden']*item['inter']*item['count']*2
        for item in visit['mapping']['classes']) for visit in scenario['visits'])
    if removed > full_weights:
        return dict(status='unknown', reason='FFN parameter count exceeds declared total; GPU card bound uses declared total only', **sizing)
    if spec is None:
        return dict(status='unknown', reason='attention/KV metadata not modeled; card count is a weights-only lower bound',
                    af_weight_bytes=full_weights-removed, **sizing)
    maximum = context+config['decode_steps']
    kv = 4*batch*spec['kv_heads']*spec['head_dim']*((spec['layers']-spec['sliding_layers'])*maximum+spec['sliding_layers']*min(maximum, spec['window'] or maximum))
    largest = max(item['inter'] for visit in scenario['visits'] for item in visit['mapping']['classes'])
    active = max(1, model.get('top_k') or 1)+model.get('n_shared', 0)
    activation = 2*batch*(8*spec['hidden']+3*largest*active+spec['vocab'])
    overhead = kv+activation+config['workspace_bytes']
    return dict(status='known', gpu_weight_bytes=full_weights, af_weight_bytes=full_weights-removed,
                gpu_cards_min=capacity_cards(full_weights+kv+activation, config),
                af_gpu_cards_min=capacity_cards(full_weights-removed+kv+activation, config),
                card_count_basis='modeled_capacity_lower_bound',
                kv_bytes=kv, activation_bytes=activation, workspace_bytes=config['workspace_bytes'],
                gpu_total_bytes=full_weights+overhead, af_total_bytes=full_weights-removed+overhead,
                gpu_fits=full_weights+overhead <= config['gpu']['memory_bytes'],
                af_fits=full_weights-removed+overhead <= config['gpu']['memory_bytes'])


def gpu_profile(row, scenario, context, config, tier_name):
    spec = config['models'].get(row['model'])
    capacity = memory_requirements(row, scenario, context, config, spec)
    if spec is None:
        return dict(status=capacity['status'], reason=capacity['reason'], capacity=capacity)
    model, batch = row['metadata'], row['batch']
    if spec['hidden'] != model['hidden'] or spec['layers'] != model['layers_moe']+model['layers_dense']:
        raise ValueError('GPU configuration differs from frozen NPU preset')
    if capacity['status'] != 'known':
        return dict(status='unknown', reason=capacity['reason'], capacity=capacity)
    if capacity['gpu_cards_min'] > 1 or capacity['af_gpu_cards_min'] > 1:
        return dict(status='multi_gpu_timing_pending', reason='Multi-GPU capacity sized; TP/EP/PP placement, replicated memory and inter-GPU communication latency not modeled', capacity=capacity)
    per_layer = []
    for step in range(config['decode_steps']):
        length = context+step+1
        full = price(attention_operations(spec, batch, length), config, tier_name)
        sliding = price(attention_operations(spec, batch, min(length, spec['window'] or length)), config, tier_name)
        per_layer.append(((spec['layers']-spec['sliding_layers'])*full['ms']+spec['sliding_layers']*sliding['ms'])/spec['layers'])
    attention_ms = sum(per_layer)/len(per_layer)
    common = [operator('embedding lookup', 0, batch*spec['hidden']*2),
              operator('final RMSNorm', 8*batch*spec['hidden'], 4*batch*spec['hidden']),
              gemm('LM head', batch, spec['hidden'], spec['vocab']),
              operator('greedy token selection', 3*batch*spec['vocab'], 4*batch*spec['vocab'])]
    endpoints = price(common, config, tier_name)
    visits = []
    for visit in scenario['visits']:
        retained = [operator('FFN residual', batch*spec['hidden'], 6*batch*spec['hidden'])]
        if visit['kind'] != 'dense':
            retained.extend([gemm('router projection', batch, spec['hidden'], model['n_routed']),
                             operator('router normalization/top-k and dispatch', 12*batch*model['n_routed'],
                                      8*batch*model['n_routed']+4*batch*spec['hidden'])])
        retained_cost = price(retained, config, tier_name)
        ffn = price(ffn_operations(visit, batch, scenario['bias']), config, tier_name)
        chips = visit['mapping']['chip_count']
        conversion = price([operator('X FP8 pack/amax/scales', batch*spec['hidden']*8, batch*spec['hidden']*3),
                            operator('Y unpack / EP combine', batch*spec['hidden']*max(1,chips),
                                     batch*spec['hidden']*(4*chips+2))], config, tier_name)
        input_bytes = batch*(spec['hidden']+spec['hidden']//32+visit['mapping']['header_bytes'])
        output_bytes = batch*spec['hidden']*(4 if chips>1 else 2)*chips
        host_ms = (input_bytes+output_bytes)/config['host_copy_bytes_s']*1000+2*config['host_copy_setup_us']/1000
        visits.append(dict(kind=visit['kind'], layer_count=visit['layer_count'],
                           retained_ms=attention_ms+retained_cost['ms'], ffn_ms=ffn['ms'],
                           conversion_ms=conversion['ms'], host_copy_ms=host_ms,
                           ffn_operations=ffn['operations'], retained_operations=retained_cost['operations'],
                           conversion_operations=conversion['operations']))
    return dict(status='estimated', capacity=capacity, endpoints=endpoints, visits=visits,
                attention_mean_ms_per_layer=attention_ms,
                attention_example=price(attention_operations(spec,batch,context+1),config,tier_name),
                gpu_ms=endpoints['ms']+sum((visit['retained_ms']+visit['ffn_ms'])*visit['layer_count'] for visit in visits))


def compose_estimate(profile, transports, control_us):
    from scheduler import Graph
    positive(control_us, 'control_us', True)
    if profile['status'] != 'estimated' or len(transports) != len(profile['visits']):
        raise ValueError('incomplete estimate')
    graph = Graph()
    tail = graph.add('endpoints', 'gpu_retained', profile['endpoints']['ms'], resource='gpu')
    for index, (visit, transport) in enumerate(zip(profile['visits'], transports)):
        for layer in range(visit['layer_count']):
            prefix = f'{index}-{layer}-'
            tail = graph.add(prefix+'retained','gpu_retained',visit['retained_ms'],[tail],'gpu')
            tail = graph.add(prefix+'conversion','conversion',visit['conversion_ms'],[tail],'gpu')
            tail = graph.add(prefix+'copies','host_copy',visit['host_copy_ms'],[tail],'host_copy')
            tail = graph.add(prefix+'control','control',control_us/1000,[tail],'control')
            origin = graph.by_id[tail]['end_ms']
            for node in transport['nodes']:
                graph.add(prefix+node['id'],node['category'],node['duration_ms'],
                          [prefix+parent for parent in node['deps']] or [tail],
                          node['resource'],origin+node['start_ms'])
            tail = graph.add(prefix+'join','synchronization_wait',0,[prefix+node['id'] for node in transport['nodes']])
    result = graph.result()
    return dict(gpu_ms=profile['gpu_ms'],af_ms=result['duration_ms'],speedup=profile['gpu_ms']/result['duration_ms'],
                critical_breakdown_ms=result['critical_breakdown_ms'],
                decomposition='serial layer visits; endpoint and before/after conversion costs aggregated only because no cross-visit overlap is assumed')
