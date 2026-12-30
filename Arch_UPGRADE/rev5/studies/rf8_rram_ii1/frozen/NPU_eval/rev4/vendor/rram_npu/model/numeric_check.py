#!/usr/bin/env python3
"""Small stdlib numerical oracles for data_bus v0.8 WPLACE/VACC contracts.

These check placement, UE8M0/E4M3 quantization, casts and bias ordering.
They do not prove kernel bit parity or model quality. Weight fixtures are
decoded values with non-unit activation and 128-k weight scales.
M18 scales every 32-k partial before final RF addition. Each 32-k partial is the exact
sum of exact products with one RNE to FP32 (arith_cells P5-2(b)); partials add in k-block order.
stored_word_check() adds the stored-word golden path (model/stored_word.py):
x record -> stored RRAM words -> decode -> GU -> ACT -> h -> D -> FP32 y -> output,
all six formats, generic mechanisms and two-chip EP, against hand values.
"""
import argparse
import bisect
import json
import math
import struct
from fractions import Fraction

from stored_word import dot_exact


def fp32(x):
    return struct.unpack('<f', struct.pack('<f', x))[0]


def bf16(x):
    bits = struct.unpack('<I', struct.pack('<f', x))[0]
    bits = (bits + 0x7fff + ((bits >> 16) & 1)) & 0xffff0000
    return struct.unpack('<f', struct.pack('<I', bits))[0]


def reference_bf16(x):
    bits = struct.unpack('<I', struct.pack('<f', x))[0]
    high, low = divmod(bits, 65536)
    if low > 32768 or (low == 32768 and high % 2):
        high += 1
    return struct.unpack('<f', struct.pack('<I', (high & 65535) << 16))[0]


def e4m3_value(code):
    exponent, mantissa = divmod(code, 8)
    if exponent == 0:
        return mantissa * 2.0**-9
    return (1 + mantissa/8) * 2.0**(exponent-7)


FP8_VALUES = [e4m3_value(code) for code in range(127)]


def e4m3(x):
    magnitude = min(abs(x), 448.0)
    code = min(range(127), key=lambda c: (abs(FP8_VALUES[c]-magnitude), c % 2))
    return math.copysign(FP8_VALUES[code], x)


def reference_e4m3(x):
    magnitude = min(abs(x), 448.0)
    right = bisect.bisect_left(FP8_VALUES, magnitude)
    if right == 0:
        value = 0.0
    elif right == len(FP8_VALUES):
        value = 448.0
    else:
        left = right-1
        distance_left = magnitude-FP8_VALUES[left]
        distance_right = FP8_VALUES[right]-magnitude
        index = left if distance_left < distance_right else right
        if distance_left == distance_right:
            index = left if left % 2 == 0 else right
        value = FP8_VALUES[index]
    return math.copysign(value, x)


def quantize(values, reference=False):
    """Per-32 BF16 inputs -> E4M3 values and power-of-two UE8M0 scales."""
    convert = reference_e4m3 if reference else e4m3
    result = []
    for first in range(0, len(values), 32):
        block = values[first:first+32]
        ratio = fp32(max(max(abs(x) for x in block), fp32(1e-4))/448.0)
        if reference:
            exponent = math.ceil(math.log2(ratio))
        else:
            mantissa, exponent = math.frexp(ratio)
            exponent -= int(mantissa == 0.5)
        assert -127 <= exponent <= 127
        scale = 2.0**exponent
        result.extend((convert(fp32(x/scale)), scale) for x in block)
    return result


def activation(g, u, params):
    # Class ACT fields are FP32 registers, including finite clamp bounds.
    params = {key: fp32(value) for key, value in params.items()}
    def softclip(x, beta):
        return fp32(beta*fp32(math.tanh(fp32(x/beta)))) if beta else x
    g = softclip(min(max(g, params['g_lo']), params['g_hi']), params['beta_g'])
    u = fp32(softclip(min(max(u, params['u_lo']), params['u_hi']), params['beta_u'])
             + params['u_off'])
    z = fp32(params['alpha']*g)
    if z >= 0:
        sigmoid = fp32(1/(1+math.exp(-z)))
    else:
        ez = math.exp(z)
        sigmoid = fp32(ez/(1+ez))
    return fp32(fp32(g*sigmoid)*u)


ACT = dict(alpha=1.0, g_lo=-math.inf, g_hi=math.inf,
           u_lo=-math.inf, u_hi=math.inf, u_off=0.0, beta_g=0.0, beta_u=0.0)
V41_ACT = dict(ACT, g_hi=10.0, u_lo=-10.0, u_hi=10.0)
GPT_OSS_ACT = dict(ACT, alpha=1.702, g_hi=7.0, u_lo=-7.0, u_hi=7.0, u_off=1.0)


def scaled_projection(row, quantized, weight_scales=None):
    """M18: one weight scale per 128 k, applied to each 32-k partial.

    No 128-k block bank exists. The activation scale is per 32 k. Scaling a
    complete 128-k sum is algebraically equal but can round differently.
    """
    scales = weight_scales or [1.0] * ((len(row) + 127) // 128)
    assert len(scales) == (len(row) + 127) // 128
    total = 0.0
    for first in range(0, len(row), 32):
        last = min(first + 32, len(row))
        partial = dot_exact(row[first:last], [q[0] for q in quantized[first:last]])
        partial = fp32(partial * quantized[first][1])
        partial = fp32(partial * fp32(scales[first // 128]))
        total = fp32(total + partial)
    return total


def block_sum_projection(row, quantized, weight_scales):
    """Former M7 order, retained only as an independent numerical comparison."""
    total = 0.0
    for block in range(0, len(row), 128):
        block_sum = 0.0
        for first in range(block, min(block + 128, len(row)), 32):
            last = min(first + 32, len(row))
            partial = dot_exact(row[first:last], [q[0] for q in quantized[first:last]])
            block_sum = fp32(block_sum + fp32(partial * quantized[first][1]))
        total = fp32(total + fp32(block_sum * fp32(weight_scales[block // 128])))
    return total


def combine_experts(experts, placement, vacc):
    """Accumulate distinct expert visits in the FP32 y bank.

    VACC_FP32 only selects the per-chunk cast inside tile_visit; the
    cross-expert running sum is FP32 in both modes (data_bus.md section 9.3).
    """
    total = [0.0] * len(experts[0]['bias'])
    for expert in experts:
        values = tile_visit(expert['chunks'], expert['matrices'], expert['weight'],
                            expert['bias'], placement, vacc, expert.get('params', ACT),
                            expert.get('scales'))
        for index, value in enumerate(values):
            total[index] = fp32(total[index] + value)
    return total


def tile_visit(chunks, matrices, weight, down_bias, placement, vacc, params=ACT,
               weight_scales=None):
    y = [0.0]*len(down_bias)
    for chunk, (g, u, gate_bias, up_bias) in enumerate(chunks):
        h = []
        for column in range(len(g)):
            gate = bf16(fp32(g[column]+gate_bias[column]))
            up = bf16(fp32(u[column]+up_bias[column]))
            value = activation(gate, up, params)
            if placement == 'h':
                value = fp32(weight*value)
            h.append(bf16(value))
        quantized = quantize(h)
        for output, row in enumerate(matrices[chunk]):
            scales = weight_scales[chunk][output] if weight_scales else None
            d = scaled_projection(row, quantized, scales)
            bias = down_bias[output] if chunk == 0 else 0.0
            if placement == 'h':
                value = fp32(d+fp32(weight*bias))
                term = value if vacc else bf16(value)
            else:
                value = fp32(d+bias)
                term = fp32(weight*(value if vacc else bf16(value)))
            y[output] = fp32(y[output]+term)
    return y


def mode_reference(chunks, matrices, weight, down_bias, placement, vacc, params=ACT,
                   weight_scales=None):
    """Build all chunk projections first, then evaluate each mode's equation."""
    projections = []
    for index, data in enumerate(chunks):
        g, u, gate_bias, up_bias = data
        hidden = [activation(reference_bf16(fp32(a+b)), reference_bf16(fp32(c+d)), params)
                  for a, b, c, d in zip(g, gate_bias, u, up_bias)]
        placed = [fp32(weight*x) for x in hidden] if placement == 'h' else hidden
        q = quantize([reference_bf16(x) for x in placed], reference=True)
        outputs = []
        for output_index, row in enumerate(matrices[index]):
            # Products in these fixtures are exact binary values; reduce in
            # FP32 to state the reference's operation order, not kernel parity.
            partials = []
            for first in range(0, len(row), 32):
                accumulator = 0.0
                for k in range(first, min(first+32, len(row))):
                    accumulator = fp32(accumulator+fp32(row[k]*q[k][0]))
                activation_scaled = fp32(accumulator*q[first][1])
                wscale = weight_scales[index][output_index][first // 128] if weight_scales else 1.0
                partials.append(fp32(activation_scaled*fp32(wscale)))
            accumulator = 0.0
            for value in partials:
                accumulator = fp32(accumulator+value)
            outputs.append(accumulator)
        projections.append(outputs)
    terms = []
    for index, projection in enumerate(projections):
        bias = down_bias if index == 0 else [0.0]*len(down_bias)
        if placement == 'h':
            expert = [fp32(a+fp32(weight*b)) for a, b in zip(projection, bias)]
            terms.append(expert if vacc else [reference_bf16(x) for x in expert])
        else:
            expert = [fp32(a+b) for a, b in zip(projection, bias)]
            rounded = expert if vacc else [reference_bf16(x) for x in expert]
            terms.append([fp32(weight*x) for x in rounded])
    output = [0.0]*len(down_bias)
    for term in terms:
        output = [fp32(a+b) for a, b in zip(output, term)]
    total = [0.0]*len(down_bias)
    for projection in projections:
        total = [fp32(a+b) for a, b in zip(total, projection)]
    if placement == 'h':
        full_fp32 = [fp32(a+fp32(weight*b)) for a, b in zip(total, down_bias)]
        full_bf16 = [reference_bf16(x) for x in full_fp32]
    else:
        before_weight = [fp32(a+b) for a, b in zip(total, down_bias)]
        full_fp32 = [fp32(weight*x) for x in before_weight]
        full_bf16 = [fp32(weight*reference_bf16(x)) for x in before_weight]
    return output, full_fp32, full_bf16


def fixture(count, bias, cancellation=False):
    chunks, matrices = [], []
    for index in range(count):
        if cancellation:
            g = [64.0]*64
            u = [1024.0 if index == 0 else -1024.0, 4.0 if index == 0 else 0.0]+[0.0]*62
            rows = [[1.0, 1.0]+[0.0]*62, [1.0, 0.5]+[0.0]*62]
        else:
            g = [bf16((k % 7-3)/4) for k in range(64)]
            u = [bf16((k % 11-5)/2*(1 if index == 0 else -0.75)) for k in range(64)]
            rows = [[(0.5, 1.0, -1.5, 2.0)[k % 4] for k in range(64)],
                    [(1.0, -0.5, 3.0, -2.0)[k % 4] for k in range(64)]]
        gb = [bf16(0.125*(k % 3-1)) if bias else 0.0 for k in range(len(g))]
        ub = [bf16(0.25*(k % 5-2)) if bias else 0.0 for k in range(len(g))]
        chunks.append((g, u, gb, ub))
        matrices.append(rows)
    down_bias = [bf16(3.3), bf16(-1.7)] if bias else [0.0, 0.0]
    return chunks, matrices, down_bias


def check():
    assert activation(-1000.0, 1.0, ACT) == 0.0
    assert activation(1000.0, 1.0, ACT) == 1000.0
    assert quantize([56.0] + [0.0]*31)[0] == (448.0, 0.125)
    assert quantize([448.0] + [0.0]*31)[0] == (448.0, 1.0)
    assert quantize([896.0] + [0.0]*31)[0] == (448.0, 2.0)
    # Four 32-k blocks share one 128-k weight scale. Hand value: 128*1/4=32.
    assert scaled_projection([1.0]*128, [(128.0, 1/128)]*128, [0.25]) == 32.0
    # A second 128-k block has another scale: 32+128*2=288.
    assert scaled_projection([1.0]*256, [(128.0, 1/128)]*256, [0.25, 2.0]) == 288.0
    # Valid decoded unit weights and E4M3=128, with legal per-32 UE8M0
    # scales. The four activation-scaled partials are [2^24,1,-2^24,1].
    # Scale-before-add gives 0.8; old 128-k sum-before-scale gives 0.3.
    rounding_row = [0.0]*128
    rounding_q = [(0.0, 1.0)]*128
    for index, sign, scale in ((0,1.0,2**17),(32,1.0,1/128),
                                (64,-1.0,2**17),(96,1.0,1/128)):
        rounding_row[index] = sign
        rounding_q[index] = (128.0, scale)
    scaled_before_add = scaled_projection(rounding_row, rounding_q, [0.3])
    assert scaled_before_add == fp32(0.8)
    old_block_sum = fp32(fp32(fp32(2**24+1.0)-2**24)+1.0)
    assert fp32(old_block_sum*fp32(0.3)) == fp32(0.3)
    assert scaled_before_add != fp32(old_block_sum*fp32(0.3))
    assert block_sum_projection(rounding_row, rounding_q, [0.3]) == fp32(0.3)
    # Deterministic valid E4M3/UE8M0 activation and non-unit weight fixtures.
    import random
    rng = random.Random(18)
    differences, largest, relative_max, ulp_max = 0, 0.0, 0.0, 0.0
    for _ in range(300):
        row = [rng.choice((-1.0, -0.5, 0.5, 1.0)) for _ in range(256)]
        quantized = []
        for block in range(8):
            scale = 2.0 ** rng.randrange(-8, 9)
            quantized.extend((reference_e4m3(rng.uniform(-400, 400)), scale) for _ in range(32))
        scales = [fp32(rng.uniform(0.1, 2.0)) for _ in range(2)]
        current = scaled_projection(row, quantized, scales)
        former = block_sum_projection(row, quantized, scales)
        differences += current != former
        delta = abs(current - former)
        magnitude = max(abs(current), abs(former))
        relative = delta / magnitude if magnitude else 0.0
        # FP32 spacing at the larger output magnitude, including subnormals.
        spacing = max(2.0**-149, 2.0**(math.frexp(magnitude)[1]-24)) if magnitude else 2.0**-149
        largest = max(largest, delta)
        relative_max = max(relative_max, relative)
        ulp_max = max(ulp_max, delta / spacing)
    rounding_comparison = dict(cases=300, differing_cases=differences,
        maximum_absolute_difference=largest, maximum_relative_difference=relative_max,
        maximum_ulp_scaled_difference=ulp_max,
        relative_metric='abs(new-old)/max(abs(new),abs(old)); both zero gives 0',
        ulp_metric='abs(new-old)/FP32 spacing at max output magnitude; minimum spacing 2^-149',
        cancellation_scale_before_add=scaled_before_add,
        cancellation_block_sum_then_scale=fp32(0.3))
    assert differences > 0
    assert bf16(activation(0.7890625, -0.1416015625, GPT_OSS_ACT)) == 0.5390625
    assert bf16(1.00390625) == 1.0
    assert bf16(1.01171875) == 1.015625
    for x in [0.0, -0.0, 2**-10, 1.0625, 1.1875, 432.0, 999.0, -999.0]:
        assert e4m3(x) == reference_e4m3(x)
    assert e4m3(1.0625) == 1.0 and e4m3(1.1875) == 1.25
    assert e4m3(432.0) == 448.0 and e4m3(999.0) == 448.0
    rows = []
    for cancellation in (False, True):
        for chunks_n in (1, 2):
            for bias in (False, True):
                chunks, matrices, bd = fixture(chunks_n, bias, cancellation)
                weight = 1.0 if cancellation else 0.375
                params = GPT_OSS_ACT if bias and not cancellation else ACT
                for placement in ('h', 'y'):
                    for vacc in (0, 1):
                        observed = tile_visit(chunks, matrices, weight, bd, placement, vacc, params)
                        expected, unsplit_fp32, unsplit_bf16 = mode_reference(
                            chunks, matrices, weight, bd, placement, vacc, params)
                        assert observed == expected, (placement, vacc, chunks_n, bias, observed, expected)
                        if chunks_n == 1:
                            unsplit = unsplit_fp32 if vacc else unsplit_bf16
                            assert observed == unsplit, ('unsplit equivalence', placement, vacc, observed, unsplit)
                        if cancellation and chunks_n == 2 and not bias and vacc:
                            assert observed == unsplit_fp32, ('split FP32 equivalence', observed, unsplit_fp32)
                        rows.append(dict(fixture='cancellation' if cancellation else 'normal',
                                         chunks=chunks_n, bias=bias, wplace=placement, vacc_fp32=vacc,
                                         output=observed, mode_reference=expected,
                                         difference_from_unsplit_fp32=[fp32(a-b) for a, b in zip(observed, unsplit_fp32)],
                                         difference_from_unsplit_bf16=[fp32(a-b) for a, b in zip(observed, unsplit_bf16)]))
    # Clamp preset and multiple routed experts, with independently chosen
    # hand values. clamp(g=32,u=20)->h=100 after BF16, E4M3 decode=96.
    # Expert outputs 49 and 24.5 include routing-scaled bias.
    clamp_chunks = [([32.0]*32, [20.0]*32, [0.0]*32, [0.0]*32)]
    clamp_matrices = [[[1.0] + [0.0]*31]]
    expert_outputs = []
    for expert_weight, golden in ((0.5, [49.0]), (0.25, [24.5])):
        for placement in ('h', 'y'):
            for vacc in (0, 1):
                observed = tile_visit(clamp_chunks, clamp_matrices, expert_weight,
                                      [2.0], placement, vacc, V41_ACT)
                assert observed == golden, ('V4.1 clamp golden', placement, vacc, observed)
                expected, full32, full16 = mode_reference(clamp_chunks, clamp_matrices,
                    expert_weight, [2.0], placement, vacc, V41_ACT)
                assert observed == expected == (full32 if vacc else full16)
                rows.append(dict(fixture='V4.1 clamp golden', chunks=1, bias=True,
                                 wplace=placement, vacc_fp32=vacc, output=observed))
        expert_outputs.append(observed)
    combined = [fp32(expert_outputs[0][0] + expert_outputs[1][0])]
    assert combined == [73.5], 'multi-expert FP32 combine golden'
    # End-to-end non-unit weight scales, with exact hand values: h=1,
    # dot=128 * scale=1/4 gives 32. Routing=1/2 at y gives 16.
    scaled_chunks = [([32.0]*128, [1/32]*128, [0.0]*128, [0.0]*128)]
    scaled_matrices = [[[1.0]*128]]
    for placement in ('h', 'y'):
        for vacc in (0, 1):
            observed = tile_visit(scaled_chunks, scaled_matrices, 0.5, [0.0],
                                  placement, vacc, ACT, [[[0.25]]])
            expected, full32, full16 = mode_reference(scaled_chunks, scaled_matrices,
                0.5, [0.0], placement, vacc, ACT, [[[0.25]]])
            assert observed == expected == [16.0]
            assert observed == (full32 if vacc else full16)
            rows.append(dict(fixture='non-unit 128-k weight scale', chunks=1, bias=False,
                             wplace=placement, vacc_fp32=vacc, output=observed))
    chunks, matrices, bd = fixture(2, False, True)
    narrow = tile_visit(chunks, matrices, 1.0, bd, 'h', 0)
    wide = tile_visit(chunks, matrices, 1.0, bd, 'h', 1)
    assert narrow[0] == 0.0 and wide[0] == 256.0
    multi = [dict(chunks=clamp_chunks, matrices=clamp_matrices, weight=0.5,
                  bias=[2.0], params=V41_ACT),
             dict(chunks=chunks, matrices=[[matrix[0]] for matrix in matrices], weight=1.0, bias=bd[:1]),
             dict(chunks=scaled_chunks, matrices=scaled_matrices, weight=0.5,
                  bias=[0.0], scales=[[[0.25]]])]
    multi_cases = []
    for placement in ('h', 'y'):
        for vacc in (0, 1):
            observed = combine_experts(multi, placement, vacc)
            expected = [0.0]
            for expert in multi:
                value = mode_reference(expert['chunks'], expert['matrices'], expert['weight'],
                    expert['bias'], placement, vacc, expert.get('params', ACT), expert.get('scales'))[0]
                expected[0] = fp32(expected[0] + value[0])
            assert observed == expected
            assert observed == ([321.0] if vacc else [65.0])
            multi_cases.append(dict(wplace=placement, vacc_fp32=vacc, output=observed))
    # R1 regression: expert outputs 256, 1, -256 (bias only, h = 0). The FP32
    # y bank keeps the 1; a BF16 running sum would lose it (256+1 -> 256).
    zero_chunks = [([0.0]*32, [0.0]*32, [0.0]*32, [0.0]*32)]
    zero_matrices = [[[0.0]*32]]
    cancel = [dict(chunks=zero_chunks, matrices=zero_matrices, weight=1.0, bias=[b])
              for b in (256.0, 1.0, -256.0)]
    for placement in ('h', 'y'):
        for vacc in (0, 1):
            observed = combine_experts(cancel, placement, vacc)
            assert observed == [1.0], ('R1 FP32 cross-expert combine', placement, vacc, observed)
            multi_cases.append(dict(wplace=placement, vacc_fp32=vacc, output=observed,
                                    fixture='[256, 1, -256] cancellation'))
    # These values expose moving bias outside its specified cast, or rounding
    # after routing multiplication instead of before it for WPLACE=y.
    assert bf16(65792.0+256.0) != fp32(bf16(65792.0)+256.0)
    assert fp32(0.375*bf16(65792.0)) != bf16(fp32(0.375*65792.0))
    stored = stored_word_check()
    return dict(checks='PASS', cases=len(rows), stored_word=stored, cancellation_vacc0=narrow,
                cancellation_vacc1=wide, multi_expert_combine=multi_cases, results=rows,
                m18_rounding_comparison=rounding_comparison,
                numeric_note='M18: 32-k partials scaled before final RF add; 128-k sum-then-scale may round differently',
                scope='per-mode numerical contract; no reference-kernel bit-parity claim')


# ---- Stored-word golden path (R4/R5): stored words -> decode -> GU -> ACT -> h -> D -> y ----

def stored_expert_visit(areas, region, local_expert, x_act, weight, placement, vacc, params, y):
    """One logical expert (all VSPLIT chunks) on every tile of one chip; adds into y[tile][col]."""
    import stored_word as sw
    r = region
    for chunk in range(r.vsplit):
        base = r.base(local_expert, chunk)
        h_all, down_bias = [], []
        for area in areas:
            gu = sw.stream_project(area, base, r.fmt, r.hidden, 2 * r.c_i, 'GU', x_act)
            if r.bias_en:
                gb, ub, db = sw.unpack_bias(area.burst(base + r.bias_offset, r.bias_words), r.c_i, r.h_cols)
                assert chunk == 0 or not any(db), 'down bias is stored only in virtual expert 0'
            else:
                gb, ub, db = [0.0] * r.c_i, [0.0] * r.c_i, [0.0] * r.h_cols
            for c in range(r.c_i):
                value = activation(bf16(fp32(gu[c] + gb[c])), bf16(fp32(gu[r.c_i + c] + ub[c])), params)
                h_all.append(bf16(fp32(weight * value) if placement == 'h' else value))
            down_bias.append(db)
        h_act = quantize(h_all[:r.inter_v])        # H flits in h-index order; tile quantizer per 32
        for t, area in enumerate(areas):
            d = sw.stream_project(area, base + r.gu_words, r.fmt, r.inter_v, r.h_cols, 'D', h_act)
            for col in range(r.h_cols):
                bias = down_bias[t][col] if chunk == 0 else 0.0     # CMD first = 1 only
                if placement == 'h':
                    value = fp32(d[col] + fp32(weight * bias))
                    term = value if vacc else bf16(value)
                else:
                    value = fp32(d[col] + bias)
                    term = fp32(weight * (value if vacc else bf16(value)))
                y[t][col] = fp32(y[t][col] + term)


def stored_visit(chip, records, visit):
    """Golden visit on one chip from packed token records; returns per-token output values.

    chip: areas, routed/shared ClassRegion (either may be None), epmap (EP only), chip id.
    visit: hidden, topk, gate_en, placement, vacc, params, shared_params, out_bytes (2 or 4),
    shared_mask (EP: bit per token, checked against the M14 rule).
    """
    import stored_word as sw
    entry_count = visit['topk'] + int(visit.get('gate_en', False))
    lanes = len(records)
    acts = sw.tile_unpack(sw.bus_flits(records, visit['hidden']), visit['hidden'], lanes)
    outputs = []
    for lane, record in enumerate(records):
        _, _, entries = sw.unpack_record(record, visit['hidden'], entry_count)
        assert len(entries) == entry_count, 'routed entries plus optional scalar gate entry'
        if chip.get('epmap'):
            local, shared_w = sw.ep_dispatch(entries, chip['epmap'], chip['id'], visit['topk'],
                                             visit.get('gate_en', False))
            assert bool((visit['shared_mask'] >> lane) & 1) == (shared_w is not None), 'shared_token_mask'
        else:
            local = entries[:visit['topk']]
            shared_w = (entries[visit['topk']][1] if visit.get('gate_en') else 1.0) if chip.get('shared') else None
        r0 = chip['routed'] or chip['shared']
        y = [[0.0] * r0.h_cols for _ in chip['areas']]
        for local_id, w in local:
            stored_expert_visit(chip['areas'], chip['routed'], local_id, acts[lane], w,
                                visit['placement'], visit['vacc'], visit.get('params', ACT), y)
        if shared_w is not None:
            stored_expert_visit(chip['areas'], chip['shared'], 0, acts[lane], shared_w, visit['placement'],
                                visit['vacc'], visit.get('shared_params', visit.get('params', ACT)), y)
        flat = [y[t][c] for t in range(len(y)) for c in range(r0.h_cols)][:visit['hidden']]
        outputs.append(flat if visit.get('out_bytes', 2) == 4 else [bf16(v) for v in flat])
    return outputs


def make_record(x_bf16, entries, entry_count):
    """GPU side: per-32 UE8M0/E4M3 quantization of BF16 x, then the packed token record."""
    import stored_word as sw
    q = quantize(x_bf16)
    x_codes = [sw.encode('e4m3', v) for v, _ in q]
    scale_codes = [sw.encode('ue8m0', q[i][1]) for i in range(0, len(q), 32)]
    return sw.pack_record(x_codes, scale_codes, entries, entry_count)


def _zeros(rows, cols):
    return [[0.0] * cols for _ in range(rows)]


def _ones(rows, cols):
    return [[1.0] * cols for _ in range(rows)]


def stored_word_check():
    """Tiny stored-word fixtures; every expected value is a hand constant unless noted."""
    import random
    import ffn_perf as ffn
    import stored_word as sw
    out = {}
    # -- logical format table matches the performance model's format bits.
    for fmt, (_, wbits, _, sbits, block) in sw.FORMATS.items():
        assert ffn.WFORMATS[fmt] == (wbits, sbits, block or 32), fmt
    assert [sw.mode_fields(f) for f in sw.WFMT_ENUM] == [(0, 0, 0), (1, 0, 0), (2, 2, 1), (3, 1, 1),
                                                       (4, 1, 0), (5, 3, 0)]
    # -- stored word counts equal the independent ffn_perf.matrix_words formula.
    count_cases = 0
    for fmt, (_, wbits, _, sbits, block) in sw.FORMATS.items():
        for k in (32, 64, 160, 1440, 5120):
            for cols in (2, 4, 9, 36, 68, 72, 92, 100, 112, 128):
                for phase in ('GU', 'D'):
                    expected = sum(ffn.matrix_words(k, cols, wbits, sbits / block if sbits else 0, block))
                    assert len(sw.matrix_stream(fmt, k, cols, phase)) == expected, (fmt, k, cols, phase)
                    count_cases += 1
    assert sw.bias_words(23, 45) == ffn.bias_words(2880, 1440) == 2      # gpt-oss VSPLIT 2: 182 B
    # Hand layout patterns: FP4 1+16 group across rows; D sweep boundary scale words.
    pattern = lambda fmt, k, c, ph: ''.join(i[0] for i in sw.matrix_stream(fmt, k, c, ph))
    assert pattern('fp4', 64, 72, 'GU') == 'S' + 'W' * 16 + 'S' + 'W' * 2
    assert pattern('fp4', 64, 100, 'D') == 'S' + 'W' * 16 + 'S' + 'W' * 10
    assert pattern('fp8-f32', 128, 100, 'D') == ('S' + 'W' * 8 + 'S' + 'W' * 56 +
                                                 'S' + 'W' * 8 + 'S' + 'W' * 28)

    # -- one decode + scale-addressing fixture per format (hand values and raw codes).
    def fixture_words(fmt, k, cols, weights, scales, act):
        area = sw.RramArea(lat=2)
        area.write(100, sw.pack_matrix(fmt, k, cols, 'GU', weights, scales))
        return area, sw.stream_project(area, 100, fmt, k, cols, 'GU', act)

    formats = {}
    # fp4: k 64, 8 columns. col0 = (31*0.5 + 0.5*-4)*2^-1*2 + 32*6*1*0.25 = 61.5; col7 = -1.5*-4*2^-1*2^-3.
    w = _zeros(64, 8)
    for r in range(32):
        w[r][0], w[32 + r][0] = 0.5, 6.0
    w[5][7] = -1.5
    s = _ones(2, 8); s[0][0], s[1][0], s[0][7] = 2.0, 0.25, 0.125
    act = [(1.0, 0.5)] * 32 + [(1.0, 1.0)] * 32; act[5] = (-4.0, 0.5)
    area, y = fixture_words('fp4', 64, 8, w, s, act)
    assert y == [61.5, 0, 0, 0, 0, 0, 0, 0.375]
    words = area.words
    assert pattern('fp4', 64, 8, 'GU') == 'SWW' and sorted(words) == [100, 101, 102]
    assert [sw.get_field(words[100], i, 8) for i in (0, 1, 7, 8)] == [128, 127, 124, 125]
    assert [sw.get_field(words[101], i, 4) for i in (0, 229)] == [1, 11]
    assert sw.get_field(words[102], 0, 4) == 7
    formats['fp4'] = y
    # fp8: k 32, 8 columns (2 words). col5 = (448 - 2^-9*256)*2^-8 = 447.5/256.
    w = _zeros(32, 8); w[0][5], w[1][5] = 448.0, -2.0 ** -9
    s = _ones(1, 8); s[0][5] = 2.0 ** -8
    act = [(1.0, 1.0)] * 32; act[1] = (256.0, 1.0)
    area, y = fixture_words('fp8', 32, 8, w, s, act)
    assert y == [0, 0, 0, 0, 0, 1.748046875, 0, 0] and pattern('fp8', 32, 8, 'GU') == 'SWW'
    assert [sw.get_field(area.words[102], i, 8) for i in (32, 33)] == [0x7E, 0x81]
    assert sw.get_field(area.words[100], 5, 8) == 119
    formats['fp8'] = y
    # fp8-f32: k 160 (128-k block + partial block); FP32 scale applied per 32-k partial (M18).
    w = _zeros(160, 4); w[0][2], w[40][2], w[140][2] = 1.0, 2.0, -3.0
    s = _ones(2, 4); s[0][2], s[1][2] = fp32(0.3), 1.5
    act = [(1.0, 1.0)] * 32 + [(1.0, 0.5)] * 32 + [(1.0, 1.0)] * 64 + [(1.0, 4.0)] * 32
    area, y = fixture_words('fp8-f32', 160, 4, w, s, act)
    assert pattern('fp8-f32', 160, 4, 'GU') == 'SWWWWSW'
    assert y[2] == fp32(fp32(fp32(0.3) + fp32(0.3)) - 18.0) and y[0] == y[1] == y[3] == 0
    assert sw.get_field(area.words[100], 2, 32) == 0x3E99999A and sw.get_field(area.words[105], 2, 32) == 0x3FC00000
    formats['fp8-f32'] = y
    # fp8-bf16: k 32, 68 columns = two 64-column scale sets; second scale word sits before word 16.
    w = _zeros(32, 68); w[0][0], w[3][65] = 0.5, -2.0
    s = _ones(1, 68); s[0][0], s[0][65] = 0.375, 3.0
    act = [(1.0, 0.25)] * 32; act[3] = (8.0, 0.25)
    area, y = fixture_words('fp8-bf16', 32, 68, w, s, act)
    assert pattern('fp8-bf16', 32, 68, 'GU') == 'S' + 'W' * 16 + 'SW'
    assert y[0] == 0.046875 and y[65] == -12.0 and sum(abs(v) for v in y) == 12.046875
    assert sw.get_field(area.words[100], 0, 16) == 0x3EC0 and sw.get_field(area.words[117], 1, 16) == 0x4040
    assert sw.get_field(area.words[118], 35, 8) == 0xC0
    formats['fp8-bf16'] = [y[0], y[65]]
    # int4: k 32, 16 columns; col9 = (-8 + 7*2 - 1 + 3) * BF16 0.1015625.
    w = _zeros(32, 16)
    for r, v in enumerate((-8.0, 7.0, -1.0, 3.0)):
        w[r][9] = v
    s = _ones(1, 16); s[0][9] = 0.1015625
    act = [(1.0, 1.0)] * 32; act[1] = (2.0, 1.0)
    area, y = fixture_words('int4', 32, 16, w, s, act)
    assert pattern('int4', 32, 16, 'GU') == 'SWW' and y[9] == 0.8125 and sum(abs(v) for v in y) == 0.8125
    assert [sw.get_field(area.words[102], i, 4) for i in (32, 33, 34)] == [8, 7, 15]
    assert sw.get_field(area.words[100], 9, 16) == 0x3DD0
    formats['int4'] = y[9]
    # bf16: k 32, 2 columns, no scale word. col1 = 1.0078125*3*2; col0 = -0.5*1*2.
    w = _zeros(32, 2); w[0][0], w[31][1] = -0.5, 1.0078125
    act = [(1.0, 2.0)] * 32; act[31] = (3.0, 2.0)
    area, y = fixture_words('bf16', 32, 2, w, None, act)
    assert pattern('bf16', 32, 2, 'GU') == 'W' and y == [-1.0, 6.046875]
    assert sw.get_field(area.words[100], 0, 16) == 0xBF00 and sw.get_field(area.words[100], 63, 16) == 0x3F81
    formats['bf16'] = y
    # Randomized word path vs a float-domain reference (decoded weights, separate loops).
    rng = random.Random(4)
    values = {'e2m1': [0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0], 'e4m3': [0.0, 0.125, 0.875, 3.25, 40.0, 448.0],
              'int4': [float(v) for v in range(-8, 8)], 'bf16': [0.0, 0.5, 1.0078125, 3.25, 0.1015625]}
    for fmt, (wkind, _, skind, _, block) in sw.FORMATS.items():
        for k, cols in ((96, 9), (160, 36), (64, 100)):
            sign = (1,) if wkind == 'int4' else (1, -1)
            w = [[rng.choice(values[wkind]) * rng.choice(sign) for _ in range(cols)] for _ in range(k)]
            nb = -(-k // (block or 32))
            pick = {'ue8m0': lambda: 2.0 ** rng.randrange(-4, 5), 'bf16': lambda: bf16(rng.uniform(0.1, 2)),
                    'fp32': lambda: fp32(rng.uniform(0.1, 2)), 'none': lambda: 1.0}[skind]
            s = None if skind == 'none' else [[pick() for _ in range(cols)] for _ in range(nb)]
            act = [(reference_e4m3(rng.uniform(-400, 400)), 2.0 ** (kb - 3)) for kb in range(-(-k // 32))
                   for _ in range(32)][:k]
            phase = 'D' if cols > 80 else 'GU'
            area = sw.RramArea(lat=1)
            area.write(0, sw.pack_matrix(fmt, k, cols, phase, w, s))
            got = sw.stream_project(area, 0, fmt, k, cols, phase, act)
            for c in range(cols):
                total = 0.0
                for first in range(0, k, 32):
                    exact = Fraction(0)
                    for r in range(first, min(first + 32, k)):
                        exact += Fraction(w[r][c]) * Fraction(act[r][0])
                    acc = sw.fp32_rne(exact)  # P5-2(b): one RNE of the exact sum
                    scale = 1.0 if s is None else s[first // (block or 32)][c]
                    acc = fp32(acc * act[first][1]) if skind != 'ue8m0' else acc * act[first][1]
                    total = fp32(total + fp32(acc * scale))
                assert got[c] == total, (fmt, k, cols, c)
            assert all(n == 1 for n in area.reads.values()), 'each stored word is read once'
    out['formats'] = formats

    # -- input branch: x -> per-32 UE8M0/E4M3 -> record -> X/XS flits -> tile unpack (H = 80).
    x = [0.0] * 80
    x[0], x[1], x[64], x[79] = 3.0, -1.0, bf16(0.1), 1000.0
    entries = [(5, 0.5), (2, 0.25), (7, 1.5)]
    record = make_record(x, entries, 3)
    assert len(record) == 115 and record[0:2] == b'\x7c\xf0' and record[64] == 0x0D and record[79] == 0x78
    assert record[2:64] == bytes(62) and record[65:79] == bytes(14)
    assert record[80:83] == bytes([120, 105, 129])
    assert record[83:95] == bytes.fromhex('0500003f0200803e0700c03f')
    assert record[95:] == bytes.fromhex('ffff0000') * 5
    assert sw.unpack_record(record, 80, 3)[2] == entries
    assert [sw.header_bytes(n) for n in (0, 1, 8, 9, 16, 17)] == [32, 32, 32, 64, 64, 96]
    assert 5120 + 160 + sw.header_bytes(6) == 5312 and 5120 + 160 + sw.header_bytes(9) == 5344
    second = make_record([1.0] * 80, [], 3)
    flits = sw.bus_flits([record, second], 80)
    assert [(f[0], f[1], f[2]) for f in flits] == [('XS', 0, 0), ('XS', 0, 1), ('X', 0, 0), ('X', 0, 1),
                                                   ('X', 1, 0), ('X', 1, 1)]
    assert flits[0][3] == bytes([120, 105, 129]) + bytes(61) and flits[4][3][16:] == bytes(48)
    lanes = sw.tile_unpack(flits, 80, 2)
    dequant = [v * sc for v, sc in lanes[0]]
    assert dequant[0] == 3.0 and dequant[1] == -1.0 and dequant[64] == 0.1015625 and dequant[79] == 1024.0
    assert sum(1 for v in dequant if v) == 4 and lanes[0] == quantize(x, reference=True)
    out['input_record'] = dict(bytes=len(record), scale_codes=[120, 105, 129], dequant_nonzero=[3.0, -1.0, 0.1015625, 1024.0])

    # -- main path (V4.1 order: WPLACE h, VACC 0, v 1, clamp ACT), 2 tiles, H 64, I_v 64, FP4.
    def main_path(lat):
        areas = [sw.RramArea(lat) for _ in range(2)]
        reg = sw.ClassRegion('fp4', 64, 64, 1, 2, 2, rram_base=16)
        g0, u0, d0 = _zeros(64, 64), _zeros(64, 64), _zeros(64, 64)
        g0[0][0], u0[0][0] = 4.0, 6.0                        # h[0]: g 12, u 18 -> both clamp to 10
        g0[0][33], g0[32][33], u0[0][33], u0[1][33] = 4.0, 6.0, 2.0, 1.5   # h[33]: g 16.875, u 6 - 1.5
        d0[0][0], d0[33][0], d0[0][34], d0[33][34] = 1.5, -0.5, 6.0, 0.5
        sc_g, sc_u, sc_d = _ones(2, 64), _ones(2, 64), _ones(2, 64)
        sc_g[1][33], sc_d[1][0], sc_d[1][34] = 8.0, 2.0, 0.25
        sw.program_expert(areas, reg, 0, 0, g0, u0, d0, (sc_g, sc_u, sc_d))
        g1, u1, d1 = _zeros(64, 64), _zeros(64, 64), _zeros(64, 64)
        g1[0][5], u1[0][5], d1[5][34], d1[5][0] = 4.0, 6.0, 0.5, -1.0
        sd1 = _ones(2, 64); sd1[0][34], sd1[0][0] = 0.25, 2.0 ** -5
        sw.program_expert(areas, reg, 1, 0, g1, u1, d1, (_ones(2, 64), _ones(2, 64), sd1))
        assert reg.expert_stride == 17 + 9 and reg.base(1, 0) == 16 + 26     # GU 1S+16W, D 1S+8W
        x = [0.0] * 64
        x[0], x[1], x[32] = 3.0, -1.0, bf16(0.1)
        rec = make_record(x, [(0, 0.5), (1, 0.25)], 2)
        chip = dict(areas=areas, routed=reg, shared=None, id=0)
        visit = dict(hidden=64, topk=2, placement='h', vacc=0, params=V41_ACT)
        return stored_visit(chip, [rec], visit)[0], sum(a.cycles for a in areas)
    y1, cycles1 = main_path(1)
    y4, cycles4 = main_path(4)
    # Hand: e0 h[0]=BF16(0.5*10*sig(10)*10)=50, h[33]=22.5 -> FP8 48/22 -> y0=72-22=50, y34=BF16(290.75)=290;
    # e1 h[5]=25 -> FP8 24 -> y34 += 3, y0 += -0.75; FP32 combine 49.25 / 293; final BF16 49.25 / 292.
    assert y1 == y4 and y1[0] == 49.25 and y1[34] == 292.0 and sum(1 for v in y1 if v) == 2
    # Each burst adds RRAM_LAT cycles: 2 tiles x 2 experts x (GU + D) bursts x 3 extra cycles.
    assert cycles4 - cycles1 == 3 * 2 * 2 * 2, (cycles1, cycles4)
    out['main_path'] = dict(y0=y1[0], y34=y1[34], rram_lat_cycles={1: cycles1, 4: cycles4})

    # -- mechanism: two-chunk bias tied to stored addressing; nonzero down bias only in virtual expert 0.
    def bias_chip(placement, vacc):
        areas = [sw.RramArea(1) for _ in range(2)]
        reg = sw.ClassRegion('fp4', 64, 64, 2, 1, 2, rram_base=8, bias_en=True)
        # Hand: GU 1 S + 16 W, D 1 S + 8 W; bias 2*(2*32+32) = 192 B -> 2 words.
        assert reg.bias_words == 2 and reg.bias_offset == 17 + 9 and reg.expert_stride == 28
        for chunk, (ub, dw, ds, db) in enumerate(((0.5, 1.5, 0.25, 2.0), (0.25, 1.0, 0.5, None))):
            d = _zeros(64, 64); d[0][0] = dw
            sd = _ones(2, 64); sd[0][0] = ds
            gate_b, up_b = [0.0] * 64, [0.0] * 64
            gate_b[0], up_b[0] = 32.0, ub
            sw.program_expert(areas, reg, 0, chunk, _zeros(64, 64), _zeros(64, 64), d,
                              (_ones(2, 64), _ones(2, 64), sd), gate_b, up_b,
                              [db] + [0.0] * 63 if db else None)
        tail0 = sw.unpack_bias(areas[0].burst(8 + 26, 2), 32, 32)
        tail1 = sw.unpack_bias(areas[0].burst(8 + 28 + 26, 2), 32, 32)
        assert tail0[0][0] == 32.0 and tail0[1][0] == 0.5 and tail0[2][0] == 2.0 and not any(tail1[2])
        chip = dict(areas=areas, routed=reg, shared=None, id=0)
        rec = make_record([0.0] * 64, [(0, 0.5)], 1)
        return stored_visit(chip, [rec], dict(hidden=64, topk=1, placement=placement, vacc=vacc))[0]
    for placement in ('h', 'y'):
        for vacc in (0, 1):
            # Hand: chunk0 h = 32*0.5 = 16 -> D 6 (+ bias 2); chunk1 h = 8 -> D 4; w 0.5 -> 4 + 2 = 6.
            yb = bias_chip(placement, vacc)
            assert yb[0] == 6.0 and sum(1 for v in yb if v) == 1, (placement, vacc, yb[0])
    # Randomized two-chunk bias case vs mode_reference (separate float path), all four modes.
    def float_gu(x_act, gate, up, sg, su, cols):
        res = []
        for m, sc in ((gate, sg), (up, su)):
            col_out = []
            for c in cols:
                total = 0.0
                for first in range(0, len(x_act), 32):
                    acc = 0.0
                    for r in range(first, min(first + 32, len(x_act))):
                        acc = fp32(acc + fp32(m[r][c] * x_act[r][0]))
                    total = fp32(total + fp32(acc * x_act[first][1] * sc[first // 32][c]))
                col_out.append(total)
            res.append(col_out)
        return res
    rng = random.Random(7)
    fp4v = [0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0]
    rand = lambda r, c: [[rng.choice(fp4v) * rng.choice((1, -1)) for _ in range(c)] for _ in range(r)]
    pw = lambda r, c: [[2.0 ** rng.randrange(-5, 1) for _ in range(c)] for _ in range(r)]
    H, IV = 64, 64
    data = [(rand(H, IV), rand(H, IV), rand(IV, H), pw(2, IV), pw(2, IV), pw(2, H),
             [bf16(rng.uniform(-1, 1)) for _ in range(IV)], [bf16(rng.uniform(-1, 1)) for _ in range(IV)])
            for _ in range(2)]
    down_bias = [bf16(rng.uniform(-4, 4)) for _ in range(H)]
    x = [bf16(rng.uniform(-3, 3)) for _ in range(H)]
    x_act = quantize(x)
    random_cases = 0
    for placement in ('h', 'y'):
        for vacc in (0, 1):
            areas = [sw.RramArea(1) for _ in range(2)]
            reg = sw.ClassRegion('fp4', H, IV, 2, 1, 2, bias_en=True)
            chunks, matrices = [], []
            for chunk, (g, u, d, sg, su, sd, gb, ub) in enumerate(data):
                sw.program_expert(areas, reg, 0, chunk, g, u, d, (sg, su, sd), gb, ub,
                                  down_bias if chunk == 0 else None)
                gg, uu = float_gu(x_act, g, u, sg, su, range(IV))
                chunks.append((gg, uu, gb, ub))
                matrices.append([[d[k][c] * sd[k // 32][c] for k in range(IV)] for c in range(H)])
            chip = dict(areas=areas, routed=reg, shared=None, id=0)
            rec = make_record(x, [(0, 0.375)], 1)
            got = stored_visit(chip, [rec], dict(hidden=H, topk=1, placement=placement, vacc=vacc,
                                                 out_bytes=4, params=GPT_OSS_ACT))[0]
            expected = mode_reference(chunks, matrices, bf16(0.375), down_bias, placement, vacc, GPT_OSS_ACT)[0]
            assert got == expected, (placement, vacc)
            random_cases += 1

    # -- mechanism: WPLACE y with a scalar shared gate (BF16 0.30078125 from the gate entry).
    areas = [sw.RramArea(1) for _ in range(2)]
    routed = sw.ClassRegion('fp4', 64, 64, 1, 1, 2, rram_base=0)
    shared = sw.ClassRegion('fp8', 64, 64, 1, 1, 2, rram_base=routed.class_words)
    for reg, dw, ds in ((routed, 3.0, 0.125), (shared, 1.5, 0.25)):
        g, u, d = _zeros(64, 64), _zeros(64, 64), _zeros(64, 64)
        g[0][0], u[0][0], d[0][0] = 4.0, 0.5, dw
        sg, sd = _ones(2, 64), _ones(2, 64)
        sg[0][0], sd[0][0] = 8.0, ds
        sw.program_expert(areas, reg, 0, 0, g, u, d, (sg, _ones(2, 64), sd))
    x = [0.0] * 64; x[0] = 1.0
    rec = make_record(x, [(0, 0.5), (0xFFFE, bf16(0.3))], 2)
    chip = dict(areas=areas, routed=routed, shared=shared, id=0)
    gate_out = {}
    for placement in ('y', 'h'):
        yv = stored_visit(chip, [rec], dict(hidden=64, topk=1, gate_en=True, placement=placement, vacc=1))[0]
        gate_out[placement] = yv[0]
    # Hand: g = 32 (sigmoid = 1 in FP32), u = 0.5 -> h = 16 -> FP8 16.
    # y mode: 0.5*(16*3/8) + 0.30078125*(16*1.5/4) = 3 + 1.8046875 -> BF16 4.8125.
    # h mode: routed BF16(0.5*16) = 8 -> 3; shared h = 4.8125 -> FP8 5 -> 1.875; 4.875.
    assert gate_out == {'y': 4.8125, 'h': 4.875}, gate_out

    # -- mechanism: segmented output (wide H), D sweeps 80/remainder and 64/remainder, boundary words read once.
    hact = [(2.0, 1.0)] * 128
    for fmt, k, setw, expect in (('fp4', 64, ((40, 79, 1.5, 4.0), (40, 80, -3.0, 0.5), (0, 99, 6.0, 1.0)),
                                  {79: 12.0, 80: -3.0, 99: 12.0}),
                                 ('fp8-f32', 128, ((0, 63, 1.0, fp32(0.3)), (127, 64, -2.0, 1.5)),
                                  {63: fp32(2.0 * fp32(0.3)), 64: -6.0})):
        w, s = _zeros(k, 100), _ones(-(-k // sw.FORMATS[fmt][4]), 100)
        for r, c, v, sc in setw:
            w[r][c] = v
            s[r // sw.FORMATS[fmt][4]][c] = sc
        area = sw.RramArea(1)
        area.write(0, sw.pack_matrix(fmt, k, 100, 'D', w, s))
        yd = sw.stream_project(area, 0, fmt, k, 100, 'D', hact[:k])
        assert {c: v for c, v in enumerate(yd) if v} == expect, (fmt, yd)
        assert all(n == 1 for n in area.reads.values()) and len(area.reads) == len(sw.matrix_stream(fmt, k, 100, 'D'))
    assert sw.sweep_widths('fp4', 100, 'D') == [80, 20] and sw.sweep_widths('fp8-bf16', 100, 'D') == [64, 36]
    assert sw.egress_segments(112, 2) == [(0, 80), (80, 112)]                     # H 7168 BF16: 80/32
    assert sw.egress_segments(128, 4) == [(0, 40), (40, 80), (80, 120), (120, 128)]  # H 8192 FP32
    assert sw.egress_offset(1, 100, 80, 2) == 360
    # Assemble a 2-tile, H = 199 output (C = 100; tile 1 col 99 is padding and is dropped).
    for e in (2, 4):
        ytiles = [[float(t * 100 + c) for c in range(100)] for t in range(2)]
        dest = {}
        for start, end in sw.egress_segments(100, e):
            for t in range(2):
                for c in range(start, end):
                    off = sw.egress_offset(t, 100, c, e)
                    if off < 199 * e:
                        assert off not in dest
                        dest[off] = ytiles[t][c]
        assert sorted(dest) == list(range(0, 199 * e, e)) and [dest[o] for o in sorted(dest)] == list(map(float, range(199)))

    # -- mechanism: separate routed/shared visits (M12), separate chips, regions and outputs.
    rchip_areas, schip_areas = [sw.RramArea(1) for _ in range(2)], [sw.RramArea(1) for _ in range(2)]
    rreg = sw.ClassRegion('fp4', 64, 64, 1, 2, 2)
    sreg = sw.ClassRegion('fp4', 96, 64, 2, 1, 2)
    g, u, d = _zeros(64, 64), _zeros(64, 64), _zeros(64, 64)
    g[0][0], u[0][0], d[0][3] = 4.0, 0.5, 1.5
    sg, sd = _ones(2, 64), _ones(2, 64); sg[0][0], sd[0][3] = 8.0, 0.25
    sw.program_expert(rchip_areas, rreg, 1, 0, g, u, d, (sg, _ones(2, 64), sd))
    for chunk, (us, dw, ds) in enumerate(((1.0, 1.5, 0.25), (0.5, 1.0, 0.5))):
        g, u, d = _zeros(96, 64), _zeros(96, 64), _zeros(64, 96)
        g[0][0], u[0][0], d[0][0] = 4.0, 0.5, dw
        sg, su, sd = _ones(3, 64), _ones(3, 64), _ones(2, 96)
        sg[0][0], su[0][0], sd[0][0] = 8.0, us, ds
        sw.program_expert(schip_areas, sreg, 0, chunk, g, u, d, (sg, su, sd))
    x_lat, x_full = [0.0] * 64, [0.0] * 96
    x_lat[0] = x_full[0] = 1.0
    r_rec, s_rec = make_record(x_lat, [(1, 0.5)], 1), make_record(x_full, [], 0)
    assert len(s_rec) == 96 + 3 + 32 and s_rec[-32:] == bytes.fromhex('ffff0000') * 8
    y_lat = stored_visit(dict(areas=rchip_areas, routed=rreg, shared=None, id=0), [r_rec],
                         dict(hidden=64, topk=1, placement='h', vacc=0))[0]
    y_shared = stored_visit(dict(areas=schip_areas, routed=None, shared=sreg, id=0), [s_rec],
                            dict(hidden=96, topk=0, placement='h', vacc=0))[0]
    # Hand: routed h = BF16(0.5*16) = 8 -> 8*1.5/4 = 3 at y_lat[3]; shared chunks 16*1.5/4 + 8*1/2 = 10.
    assert len(y_lat) == 64 and len(y_shared) == 96
    assert {i: v for i, v in enumerate(y_lat) if v} == {3: 3.0} and {i: v for i, v in enumerate(y_shared) if v} == {0: 10.0}

    # -- two-chip EP: stride-2 recipes, M14 shared ownership, BF16/FP32 partials, GPU FP32 reduction.
    epmap = sw.EpMap([(0, 0, 4, 2, 0, 0, 1, 0), (0, 1, 4, 2, 1, 0, 1, 0)], 8)
    assert [epmap.lookup(gid) for gid in (5, 2, 7, 4, 6)] == [(1, 2), (0, 1), (1, 3), (0, 2), (0, 3)]
    for bad in ([(0, 0, 4, 3, 0, 0, 1, 0), (0, 1, 4, 2, 1, 0, 1, 0)], [(0, 0, 4, 2, 0, 0, 1, 0)]):
        try:
            sw.EpMap(bad, 8)
            raise AssertionError('illegal EP map accepted')
        except AssertionError as error:
            if 'accepted' in str(error):
                raise
    down = {2: 4.0, 4: 8.0, 5: 512.0, 6: 16.0, 7: 8.0}
    tokens = [[(5, 0.5), (2, 0.25), (7, 0.125)], [(2, 0.5), (4, 0.25), (7, 0.125)]]
    records = [make_record([0.0] * 64, entries, 3) for entries in tokens]
    masks = {0: 0b10, 1: 0b01}          # token 0 shared on chip 1 (owner of 5); token 1 on chip 0
    ep = {}
    for fmt_bytes in (2, 4):
        partials = {}
        for chip_id in (0, 1):
            areas = [sw.RramArea(1) for _ in range(2)]
            reg = sw.ClassRegion('fp4', 64, 64, 1, 4, 2, bias_en=True)
            sreg = sw.ClassRegion('fp4', 64, 64, 1, 1, 2, rram_base=reg.class_words, bias_en=True)
            for local in range(4):
                gid = 2 * local + chip_id
                sw.program_expert(areas, reg, local, 0, _zeros(64, 64), _zeros(64, 64), _zeros(64, 64),
                                  (_ones(2, 64),) * 3, None, None, [down.get(gid, 0.0)] + [0.0] * 63)
            sw.program_expert(areas, sreg, 0, 0, _zeros(64, 64), _zeros(64, 64), _zeros(64, 64),
                              (_ones(2, 64),) * 3, None, None, [0.5] + [0.0] * 63)
            chip = dict(areas=areas, routed=reg, shared=sreg, epmap=epmap, id=chip_id)
            send = [n for n, ent in enumerate(tokens) if any(epmap.lookup(g)[0] == chip_id for g, _ in ent)
                    or epmap.lookup(ent[0][0])[0] == chip_id]
            if chip_id == 1:
                try:
                    sw.ep_dispatch([(2, 0.5), (4, 0.25), (6, 0.125)], epmap, 1, 3, False)
                    raise AssertionError('chip 1 accepted a record with no work')
                except ValueError:
                    pass
            mask = sum(((masks[chip_id] >> n) & 1) << i for i, n in enumerate(send))
            res = stored_visit(chip, [records[n] for n in send],
                               dict(hidden=64, topk=3, placement='h', vacc=0, out_bytes=fmt_bytes, shared_mask=mask))
            partials[chip_id] = dict(zip(send, res))
        gpu = []
        for n in range(2):
            total = [0.0] * 64
            for chip_id in (0, 1):
                for i, v in enumerate(partials[chip_id].get(n, [0.0] * 64)):
                    total[i] = fp32(total[i] + v)
            gpu.append([bf16(v) for v in total])
        assert partials[0][1][0] == 4.5 and partials[1][1][0] == 1.0
        ep[fmt_bytes] = dict(token0_partials=[partials[0][0][0], partials[1][0][0]], token0=gpu[0][0],
                             token1=gpu[1][0])
    # Hand: token 0 chip0 = 0.25*4 = 1; chip1 = 0.5*512 + 0.125*8 + shared 0.5 = 257.5.
    # FP32 partials: 258.5 -> BF16 258. BF16 partials: 1 + BF16(257.5)=258 -> 259 -> BF16 260 (tie to even).
    # Token 1: rank-0 id 2 is on chip 0, which adds the shared 0.5 once: chip0 2 + 2 + 0.5, chip1 1 -> 5.5.
    assert ep[4] == dict(token0_partials=[1.0, 257.5], token0=258.0, token1=5.5), ep[4]
    assert ep[2] == dict(token0_partials=[1.0, 258.0], token0=260.0, token1=5.5), ep[2]
    out.update(word_count_cases=count_cases, random_format_cases=3 * len(sw.FORMATS), bias_random_modes=random_cases,
               shared_gate=gate_out, m12_visits=dict(y_lat_3=3.0, y_shared_0=10.0),
               ep=dict(fp32_partials=ep[4], bf16_partials=ep[2]))
    out['reference_differences'] = REFERENCE_DIFFERENCES
    out['conventions'] = ('bit i*w little-endian element order; tile-major GU/h/output columns; '
                          'scalar gate entry at index TOPK (id ignored) - not stated in the specs')
    return out


REFERENCE_DIFFERENCES = [
    'M5: routing weight is BF16 in the 4 B header; the V4.1 reference weight is FP32',
    'VACC_FP32=0 with v>1 rounds each virtual chunk to BF16; the unsplit reference rounds the expert once',
    'VACC_FP32=1 adds chunks directly to FP32 y; a reference rounding the expert output to BF16 differs',
    'WPLACE=h on bias-free models quantizes w*h to FP8, not h (y-weighted references)',
    'M18: 128-k BF16/FP32 weight scales multiply each 32-k partial before the FP32 add',
    'per-32 UE8M0 activation scales vs 1x128 FP32 activation scales (GLM, Qwen, MiniMax-M2, DeepSeek-V3.2)',
    'FP8 activations vs BF16-activation references (gpt-oss, Kimi); no BF16 x mode (M10)',
    'cross-expert FP32 add order follows the hub worklist/pass order (and shared-expert position), not reference order',
    'MAC 32-k partial is the exact product sum with one RNE (P5-2(b)); partials add in fixed k-block order; kernel order unverified',
    'EP PARTIAL_Y_FMT=BF16 rounds each chip partial before GPU FP32 reduction; order across chips is the GPU order',
    'M14: shared work runs on the rank-0 owner chip, so its FP32 add joins that chip partial only',
    'weight conversion to a narrower class format (FP8->FP4, BF16->FP8/FP4) is unvalidated',
]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    result = check()
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print('PASS: %d per-mode cases (placement, VACC, chunks, bias, cancellation).' % result['cases'])
        print('Cancellation: VACC0 %s; VACC1 %s.' % (result['cancellation_vacc0'], result['cancellation_vacc1']))
        print('Per-case unsplit FP32/BF16 differences are reported with --json.')
        comparison = result['m18_rounding_comparison']
        print('M18: %d/%d fixtures differ; max abs %.6g, relative %.6g, ULP-scaled %.6g.' % (
            comparison['differing_cases'], comparison['cases'], comparison['maximum_absolute_difference'],
            comparison['maximum_relative_difference'], comparison['maximum_ulp_scaled_difference']))
        print('M18 cancellation: old %.6g -> new %.6g (separate hand fixture).' % (
            comparison['cancellation_block_sum_then_scale'], comparison['cancellation_scale_before_add']))
        st = result['stored_word']
        print('PASS stored-word: %d word-count cases vs matrix_words; 6 format fixtures; input record %d B; '
              'main path y0=%s y34=%s (RRAM_LAT 1/4 equal).' % (st['word_count_cases'], st['input_record']['bytes'],
              st['main_path']['y0'], st['main_path']['y34']))
        print('PASS mechanisms: two-chunk bias (hand + %d random modes), shared gate %s, wide-H sweeps/segments, '
              'M12 visits, EP FP32 %s / BF16 %s.' % (st['bias_random_modes'], st['shared_gate'],
              st['ep']['fp32_partials']['token0'], st['ep']['bf16_partials']['token0']))
        print('Reference differences listed (--json reference_differences): %d.' % len(st['reference_differences']))
        print(result['scope'])


if __name__ == '__main__':
    main()
