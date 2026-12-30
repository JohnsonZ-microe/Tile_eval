#!/usr/bin/env python3
"""Analytical throughput model for the FFN-only RRAM decode accelerator.

One chip holds one DeepSeek-V4.1-Flash MoE layer (routed + shared experts).
Every expert is striped across all RRAM tiles, so each tile reads 1/T of
every active expert and all tiles work on the same expert at the same time.

Per decode step the chip receives a micro-batch of B tokens (with router
decisions from the attention side), streams the weights of every active
expert once per ceil(n_e / R) token pass, and returns B output vectors.

System mappings compared (N chips, L layers, ~1 layer of weights per chip):
  pipeline : chip i holds layer i. A micro-batch of B tokens visits the chips in
             sequence; L micro-batches are in flight to keep every chip busy.
  ep       : every layer's experts are spread over all N chips (wide expert
             parallelism). A micro-batch visits all chips at every layer; two
             micro-batches ping-pong so attention overlaps FFN.
Both read each weight once per micro-batch pass, so throughput per chip is set by
tokens-per-expert reuse; per-user speed is set by how many chips' bandwidth serve
one layer step.

Other models: --model <key> loads a preset from model/models.json and --wdtype picks
the stored weight format (formats: WFORMATS below; docs/model_support.md). The default
(DeepSeek-V4.1-Flash) stores routed experts in FP4 and the shared expert in FP8.
Use --shared-wdtype fp4 --overhead 64 --rram-lat 1 --step-edge 0 for the original output.

Usage:  python3 model/ffn_perf.py [--freq 1e9] [--seed 1] [--model glm-4.5 --wdtype fp4]
"""
import argparse
from functools import lru_cache
import json
import math
import os
import random

# ---- model (DeepSeek-V4.1-Flash config) ----
HIDDEN = 5120
INTER = 2304
N_ROUTED = 384
TOP_K = 6
N_SHARED = 1
N_LAYERS = 40
W_PER_EXPERT = 3 * HIDDEN * INTER          # gate + up + down

SHARED_INTER = INTER                       # shared-expert intermediate size
SH_HIDDEN = HIDDEN                         # shared-expert hidden size (differs only for latent MoE)

# ---- storage format ----
# name: (weight bits, scale bits, k values per scale). One RRAM word = 32 k x (32 / w_bits)
# columns; scales are kept per column per scale block and packed into separate scale words.
WFORMATS = {
    "fp4":      (4, 8, 32),     # E2M1 + UE8M0 per 32 k: V4.1 routed experts, MXFP4 (gpt-oss)
    "fp8":      (8, 8, 32),     # E4M3 + UE8M0 per 32 k: V4.1 shared-expert reference (32x32 E8M0)
    "fp8-f32":  (8, 32, 128),   # E4M3 + FP32 per 128 k: 128x128 / per-channel FP8 (DeepSeek V3, GLM, Qwen)
    "fp8-bf16": (8, 16, 128),   # E4M3 + BF16 per 128 k: Qwen FP8 releases with BF16 scales
    "int4":     (4, 16, 32),    # INT4 + BF16 per 32 k: Kimi K2-Thinking+ (needs INT4 decode in the MAC cell)
    "bf16":     (16, 0, 32),    # unscaled BF16 (reference weights, no quantization)
}
W_BITS = 4                                 # FP4 payload
SCALE_BITS_PER_W = 8 / 32                  # one 8-bit scale per 32 weights
SH_W_BITS, SH_SCALE_BITS_PER_W = 8, 8 / 32   # shared-expert FP8 (M7)
H_MAX_INTER = 2304                         # largest I one expert pass may have (h buffer, architecture §6)

# ---- chip ----
TILES = 64
PORT_BITS = 1024
RRAM_BYTES = 10e9
K_BLOCK = 32                               # k rows per RRAM word
H_LAT = 27                                 # L_up 11 + L_down 12 + quantizer ~4 cycles (data_bus.md §7.4)
BUS_FLOOR = False                          # True: pass cycles >= floor_cycles() (model_fit.py)
OVERHEAD = 16                              # M17 assumed: 2*(MAC fill 4 + drain 4)
STEP_EDGE = 0                              # M17 assumed warm visit boundary
COLD_START = 121                           # first-class cold CTRL/context/CMD startup
SWEEP_OVERHEAD = 8                         # M17 assumed extra D fill 4 + drain 4
BIAS_EN = False
BIAS_WORDS = SH_BIAS_WORDS = 0
D_SWEEPS = SH_D_SWEEPS = 1


class ScalePerWeight(float):
    """Numeric scale cost with the block size retained for physical word counts."""

    def __new__(cls, bits, block):
        value = super().__new__(cls, bits / block)
        value.bits, value.block = bits, block
        return value


class TimingCost(float):
    """Effective per-pass cost; preserve profile and RRAM latency on imports."""
    def __new__(cls, value, profile, rram_lat=1):
        result = super().__new__(cls, value)
        result.profile, result.rram_lat = profile, rram_lat
        return result


def timing_profile(overhead, profile="auto"):
    if profile == "overlapped":
        profile = "overlap"
    if profile == "auto":
        return getattr(overhead, "profile", "legacy" if overhead in (64, 65) else "overlap")
    if profile not in ("legacy", "overlap"):
        raise ValueError("timing profile must be auto, legacy or overlap")
    return profile


resolve_timing_profile = timing_profile


def effective_overhead(overhead=OVERHEAD, rram_lat=1, timing_profile="auto"):
    """Resolve the CLI pass assumption exactly once.

    auto selects legacy for raw 64: returned cost is 64+RRAM_LAT. Explicit
    legacy does the same for another raw overhead. The accepted overlap
    profile returns 16 unchanged at RRAM_LAT=1; prefetch hides that latency.
    Imported callers pass the returned tagged value into simulate/EP.
    A plain numeric simulate cost remains already effective, as in the old API.
    M19 provisions RRAM_LAT+1 words; latency 1/2/4 is hidden by queue
    depth and the assumed four-cycle MAC fill. Larger latency is unsupported.
    """
    if not 1 <= rram_lat <= 4:
        raise ValueError("RRAM latency must be 1..4 (assumed MAC fill)")
    if timing_profile == "auto" and not isinstance(overhead, TimingCost):
        profile = "legacy" if overhead == 64 else "overlap"
    else:
        profile = resolve_timing_profile(overhead, timing_profile)
    if isinstance(overhead, TimingCost):
        if overhead.profile == profile and overhead.rram_lat == rram_lat:
            return overhead
        raise ValueError("an effective timing cost cannot be resolved twice with different parameters")
    return TimingCost(overhead + rram_lat if profile == "legacy" else overhead, profile, rram_lat)


def bias_words(hidden, inter, bias_en=True):
    """Stored tail words for one virtual expert, where inter is I_v.

    Only actual True enables bias. False, null and UNVERIFIED never do.
    """
    return cdiv(2 * (2 * cdiv(inter, TILES) + cdiv(hidden, TILES)), PORT_BITS // 8) if bias_en is True else 0


def d_sweeps(hidden):
    return cdiv(cdiv(hidden, TILES), 80)


def bias_phase_words(hidden, inter, bias_en=True):
    """Raw-word indices for phase-local bias reads of the unchanged packed tail.

    GU consumes gate/up bytes first. D rereads the boundary word if its bias
    starts within it. Each phase compacts only its <=256 B of selected data.
    """
    if bias_en is not True:
        return (), ()
    gu_bytes = 4 * cdiv(inter, TILES)
    d_bytes = 2 * cdiv(hidden, TILES)
    word_bytes = PORT_BITS // 8
    return (tuple(range(cdiv(gu_bytes, word_bytes))),
            tuple(range(gu_bytes // word_bytes, cdiv(gu_bytes + d_bytes, word_bytes))))


def bias_read_words(hidden, inter, bias_en=True):
    return sum(len(words) for words in bias_phase_words(hidden, inter, bias_en))


@lru_cache(maxsize=256)
def _read_queue_extra(words, latency, fill=4, depth=None):
    """Finite read queue: consume old owner, then allocate on the same edge.

    M19 provisions latency+1 raw words. Returns are visible before consuming;
    newly issued reads cannot be consumed on that edge. Default latencies
    1/2/4 are covered by the assumed four-cycle MAC fill. Larger startup
    latency, or an explicit undersized queue, is charged as an exposed wait.
    """
    if words <= 0:
        return 0
    if latency < 1 or fill < 0:
        raise ValueError("positive synchronous read latency and nonnegative fill required")
    depth = latency + 1 if depth is None else depth
    if depth < 1:
        raise ValueError("positive read queue depth required")
    pending, ready = [], 0
    issued = consumed = cycle = 0
    while consumed < words:
        done = sum(t <= cycle for t in pending)
        pending = [t for t in pending if t > cycle]
        ready += done
        if cycle >= fill and ready:
            ready -= 1
            consumed += 1
        if issued < words and len(pending) + ready < depth:
            pending.append(cycle + latency)
            issued += 1
        assert len(pending) + ready <= depth
        cycle += 1
    return max(0, cycle - fill - words)


def pass_compute_cycles(hidden, inter, w_bits, scale_ratio, reuse,
                        overhead=OVERHEAD, bias_en=False, bus_floor=None,
                        timing_profile="auto"):
    """Full real-expert pass timing; words/capacity stay separate from costs.

    Includes virtual expansion, pre-GU bias reads, extra D sweeps, and optional
    analytical bus/h-arrival floors. Format block metadata survives configure.
    Detailed visit/context/egress dependencies use pass_sched_sim.estimate_service.
    """
    iv, virtual = vinter(inter), vsplit(inter)
    gu, d = pass_words(hidden, iv, w_bits, scale_ratio)
    bias = bias_read_words(hidden, iv, bias_en)
    words = gu + d + bias
    use_floor = BUS_FLOOR if bus_floor is None else bus_floor
    if use_floor:
        words = max(words, bus_cycles(reuse, hidden, inter),
                    gu + bias + reuse * 2 * iv / 64 + H_LAT)
    extra = (d_sweeps(hidden) - 1) * SWEEP_OVERHEAD
    if resolve_timing_profile(overhead, timing_profile) == "overlap":
        latency = getattr(overhead, "rram_lat", 1)
        gu_bias, d_bias = bias_phase_words(hidden, iv, bias_en)
        extra += _read_queue_extra(gu + len(gu_bias), latency) + _read_queue_extra(d + len(d_bias), latency)
    return virtual * (words + float(overhead) + extra)


def cdiv(a, b):
    return -(-a // b)


def weights_per_cycle():
    """Weights delivered per tile per cycle (payload + scales share the port)."""
    return PORT_BITS / (W_BITS + SCALE_BITS_PER_W)


def expert_bytes():
    return W_PER_EXPERT * (W_BITS + SCALE_BITS_PER_W) / 8 + VSPLIT * BIAS_WORDS * TILES * PORT_BITS / 8


def matrix_words(k, cols_per_tile, w_bits, scale_bits_per_w, scale_block=None):
    """Physical weight and scale words, including stored zero scales for padding.

    32-k formats pack scales across successive rows (the legacy FP4 layout).
    128-k formats start a new scale group at every four-row block. A partial
    block still stores all its column scales. Raw ratios default to 32 k;
    pass scale_block=128 or a ScalePerWeight value for a 128-k format.
    """
    cols_per_word = PORT_BITS // K_BLOCK // w_bits
    stored_cols = cdiv(cols_per_tile, cols_per_word) * cols_per_word
    w = cdiv(k, K_BLOCK) * (stored_cols // cols_per_word)
    block = scale_block or getattr(scale_bits_per_w, "block", K_BLOCK)
    bits = scale_bits_per_w * block
    if block == 128:
        s = cdiv(k, block) * math.ceil(stored_cols * bits / PORT_BITS)
    else:
        s = math.ceil(cdiv(k, block) * stored_cols * bits / PORT_BITS)
    return w, s


def pass_words(hidden, inter, w_bits, scale_bits_per_w, scale_block=None):
    """(GU words, D words) per tile for one pass of one expert with intermediate size `inter`.

    GU: k = hidden, 2 x ceil(inter/64) columns per tile (gate and up of a column on the same tile).
    D:  k = inter (h all-gathered), ceil(hidden/64) output columns per tile.
    Padding to the 32-k / columns-per-word grid is included."""
    gu = sum(matrix_words(hidden, 2 * cdiv(inter, TILES), w_bits, scale_bits_per_w, scale_block))
    d = sum(matrix_words(inter, cdiv(hidden, TILES), w_bits, scale_bits_per_w, scale_block))
    return gu, d


def vsplit(inter):
    """Virtual experts per expert: I is cut along I into chunks of <= H_MAX_INTER (exact, y accumulates)."""
    return cdiv(inter, H_MAX_INTER)


def vinter(inter):
    """Intermediate size of one virtual expert: I / vsplit, rounded up to the 64-tile grid."""
    return cdiv(cdiv(inter, vsplit(inter)), TILES) * TILES


def pass_cycles(inter, w_bits, scale_bits_per_w, hidden=None, scale_block=None):
    """(cycles per virtual-expert pass, virtual experts per expert)."""
    return sum(pass_words(hidden or HIDDEN, vinter(inter), w_bits, scale_bits_per_w, scale_block)), vsplit(inter)


def bus_cycles(reuse, hidden, inter):
    """Down-tree cycles one pass needs at n_tok = reuse: x (FP8 + UE8M0 flits), BF16 h, two phase CMD flits
    over the 64 B/cycle broadcast tree (docs/data_bus.md §4.1)."""
    x = (cdiv(hidden, 64) + cdiv(hidden // 32, 64)) * 64
    return (reuse * (x + 2 * vinter(inter)) + 128) / 64


def floor_cycles(reuse, hidden, inter, w_bits, scale_bits_per_w, scale_block=None):
    """Pass cycles with the bus floor: max(GU + D, down-tree bytes / 64, GU + h(p+1) arrival), where
    h(p+1) must reach the tiles inside D(p): BF16 h bytes / 64 + H_LAT (L_up + L_down + quantizer)."""
    gu, d = pass_words(hidden, vinter(inter), w_bits, scale_bits_per_w, scale_block)
    return max(gu + d, bus_cycles(reuse, hidden, inter), gu + reuse * 2 * vinter(inter) / 64 + H_LAT)


def resolve_formats(m, routed=None, shared=None, dense=None):
    """Resolve overrides against the whole preset, even on a derived layer/visit.

    chip_formats is retained unchanged by layer_presets and visit_presets.
    A missing format mapping on an older external preset falls back to FP4
    for its existing classes. A null/missing class inside a mapping is absent.
    """
    defaults = m.get("chip_formats")
    if defaults is None:
        defaults = {"routed": "fp4" if m.get("n_routed") else None,
                    "shared": "fp4" if m.get("n_shared") else None,
                    "dense": "fp4" if m.get("layers_dense") else None}
    result = {}
    for name, override in (("routed", routed), ("shared", shared), ("dense", dense)):
        default = defaults.get(name)
        if default is None and override is not None:
            raise ValueError(f"{name} weight format given for an absent class")
        value = override if override is not None else default
        if value is not None and value not in WFORMATS:
            raise ValueError(f"unknown {name} weight format: {value}")
        result[name] = value
    return result


def visit_presets(m):
    """Independent MoE chip visits, each retaining the whole-model formats.

    M12 latent MoE has one routed visit and one fused shared visit. The shared
    visit stays in the shared weight class; its scheduling is always-on.
    Dense layers are returned separately by layer_presets.
    """
    if not m.get("expert_proj_dim"):
        return [("moe", m)]
    routed = dict(m, hidden=m["expert_proj_dim"], expert_proj_dim=None,
                  n_shared=0, shared_inter=None, shared_gate="none",
                  _visit_class="routed")
    shared = dict(m, expert_proj_dim=None, n_routed=0, top_k=0, n_shared=1,
                  moe_inter=None, shared_inter=m["n_shared"] * m["shared_inter"],
                  shared_gate="none", _visit_class="shared")
    return [("routed", routed), ("shared", shared)]


def layer_presets(m):
    """Dense-first (kind, layer count, preset) sequence with distinct visit work.

    Two latent visit entries refer to the same MoE layer count. Their compute
    demands and link traffic are separate; a layer-level t_other is charged
    once by the system caller.
    """
    result = []
    if m.get("layers_dense"):
        dense = dict(m, n_routed=0, n_shared=0, top_k=0, layers_moe=0,
                     shared_inter=None, shared_gate="none", expert_proj_dim=None,
                     _visit_class="dense")
        result.append(("dense", m["layers_dense"], dense))
    if m.get("layers_moe"):
        result.extend((kind, m["layers_moe"], visit) for kind, visit in visit_presets(m))
    return result


def configure(m, routed=None, shared=None, dense=None, *, wdtype=None, shared_wdtype=None):
    """Configure one layer/visit from per-class defaults and explicit overrides.

    routed/shared/dense override only their own class. wdtype/shared_wdtype
    are compatibility aliases. For a whole latent preset, select its routed
    visit; callers use visit_presets() to configure the shared visit separately.
    """
    global HIDDEN, INTER, N_ROUTED, TOP_K, N_SHARED, N_LAYERS, W_PER_EXPERT, SHARED_INTER
    global W_BITS, SCALE_BITS_PER_W, SH_W_BITS, SH_SCALE_BITS_PER_W, IN_BYTES, OUT_BYTES
    global PASS, VSPLIT, SH_PASS, SH_VSPLIT, SH_HIDDEN, FORMATS, ACTIVE_CLASS
    global BIAS_EN, BIAS_WORDS, SH_BIAS_WORDS, D_SWEEPS, SH_D_SWEEPS
    if wdtype is not None:
        if routed is not None and routed != wdtype:
            raise ValueError("conflicting routed and wdtype overrides")
        routed = wdtype
    if shared_wdtype is not None:
        if shared is not None and shared != shared_wdtype:
            raise ValueError("conflicting shared and shared_wdtype overrides")
        shared = shared_wdtype
    FORMATS = resolve_formats(m, routed, shared, dense)
    if m.get("expert_proj_dim"):
        m = visit_presets(m)[0][1]
    ACTIVE_CLASS = m.get("_visit_class", "routed" if m["n_routed"] else "dense")
    HIDDEN = SH_HIDDEN = m["hidden"]
    if m["n_routed"]:
        INTER, N_ROUTED, TOP_K = m["moe_inter"], m["n_routed"], m["top_k"]
        N_SHARED = m["n_shared"] or 0
        SHARED_INTER = m["shared_inter"] or INTER
        primary_fmt = FORMATS["routed"]
        shared_fmt = FORMATS["shared"] or primary_fmt
    else:
        INTER = m["shared_inter"] if ACTIVE_CLASS == "shared" else m["dense_inter"]
        N_ROUTED, TOP_K, N_SHARED = 0, 0, 1
        SHARED_INTER = INTER
        primary_fmt = shared_fmt = FORMATS[ACTIVE_CLASS]
    if primary_fmt is None:
        raise ValueError(f"active {ACTIVE_CLASS} class has no weight format")
    N_LAYERS = m["layers_moe"] or m["layers_dense"]
    W_PER_EXPERT = 3 * HIDDEN * INTER
    wb, sb, blk = WFORMATS[primary_fmt]
    W_BITS, SCALE_BITS_PER_W = wb, ScalePerWeight(sb, blk)
    wb, sb, blk = WFORMATS[shared_fmt]
    SH_W_BITS, SH_SCALE_BITS_PER_W = wb, ScalePerWeight(sb, blk)
    IN_BYTES = HIDDEN + cdiv(HIDDEN, 32) + route_hdr_bytes(TOP_K, m.get("shared_gate") not in (None, "none"))
    OUT_BYTES = HIDDEN * 2
    PASS, VSPLIT = pass_cycles(INTER, W_BITS, SCALE_BITS_PER_W)
    SH_PASS, SH_VSPLIT = pass_cycles(SHARED_INTER, SH_W_BITS, SH_SCALE_BITS_PER_W, SH_HIDDEN)
    BIAS_EN = m.get("expert_bias") is True
    BIAS_WORDS = bias_words(HIDDEN, vinter(INTER), BIAS_EN)
    SH_BIAS_WORDS = bias_words(SH_HIDDEN, vinter(SHARED_INTER), BIAS_EN)
    D_SWEEPS, SH_D_SWEEPS = d_sweeps(HIDDEN), d_sweeps(SH_HIDDEN)


def route_hdr_bytes(top_k, shared_gate=False):
    """Routing header: 4 B per entry (16-bit expert id + BF16 weight), padded to 32 B."""
    return 32 * max(1, cdiv(4 * (top_k + shared_gate), 32))


def load_models(path=None):
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "models.json")
    with open(path) as f:
        return {k: v for k, v in json.load(f).items() if not k.startswith("_")}


def layer_bytes():
    """RRAM bytes of one MoE layer (routed + shared), including grid padding."""
    words = N_ROUTED * VSPLIT * (PASS + BIAS_WORDS) + N_SHARED * SH_VSPLIT * (SH_PASS + SH_BIAS_WORDS)
    return words * TILES * PORT_BITS / 8


def route(batch, rng):
    """Uniform top-k routing; returns tokens-per-expert counts for active experts."""
    counts = {}
    for _ in range(batch):
        for e in rng.sample(range(N_ROUTED), TOP_K):
            counts[e] = counts.get(e, 0) + 1
    return list(counts.values())


def step_cycles(counts, batch, reuse, overhead=OVERHEAD, step_edge=STEP_EDGE,
                cold_start=False, timing_profile="auto", ranked_ids=None, ep_enabled=False):
    """Compute service cycles for one visit; defaults describe a warm stream.

    overhead is already effective (use effective_overhead on raw CLI values).
    Bias and D sweep costs apply with either BUS_FLOOR setting. Cold startup
    is optional and charged once per standalone visit, never per pass.
    """
    passes = sum(math.ceil(n / reuse) for n in counts)
    shared = N_SHARED * math.ceil(batch / reuse)
    pc = pass_compute_cycles(HIDDEN, INTER, W_BITS, SCALE_BITS_PER_W, reuse, overhead, BIAS_EN,
                             timing_profile=timing_profile)
    sc = pass_compute_cycles(SH_HIDDEN, SHARED_INTER, SH_W_BITS, SH_SCALE_BITS_PER_W, reuse, overhead, BIAS_EN,
                             timing_profile=timing_profile)
    edge = step_edge + (COLD_START if cold_start else 0)
    if ep_enabled and ranked_ids is None:
        raise ValueError('EP step requires all ranked global ID occurrences (ranked_ids)')
    if ranked_ids is None:
        ranked_ids = [expert for expert, count in enumerate(counts) for _ in range(count)]
    prep = worklist_prep_cost(ranked_ids, ep_enabled,
        legacy=resolve_timing_profile(overhead, timing_profile) == 'legacy')
    return passes * pc + shared * sc + edge + prep['worklist_prep_cycles'], len(counts) + N_SHARED


def simulate(batch, reuse, freq, overhead, trials, rng, step_edge=STEP_EDGE,
             cold_start=False, timing_profile="auto"):
    cyc = act = 0.0
    for _ in range(trials):
        c, a = step_cycles(route(batch, rng), batch, reuse, overhead, step_edge, cold_start, timing_profile)
        cyc += c
        act += a
    return cyc / trials / freq, act / trials


# ---- chip link (PCIe) ----
IN_BYTES = HIDDEN + HIDDEN // 32 + 32   # FP8 x + per-32 UE8M0 scales + routing header
OUT_BYTES = HIDDEN * 2                       # BF16 y, after on-chip combine per token
FORMATS = {"routed": "fp4", "shared": "fp8", "dense": None}
ACTIVE_CLASS = "routed"
SCALE_BITS_PER_W = ScalePerWeight(8, 32)
SH_SCALE_BITS_PER_W = ScalePerWeight(8, 32)
PASS, VSPLIT = pass_cycles(INTER, W_BITS, SCALE_BITS_PER_W)            # 2295 cycles, 1
SH_PASS, SH_VSPLIT = pass_cycles(SHARED_INTER, SH_W_BITS, SH_SCALE_BITS_PER_W)
PCIE_LANE_GBPS = {3: 8 * 128 / 130 / 8, 4: 16 * 128 / 130 / 8, 5: 32 * 128 / 130 / 8}


def link_bw(gen, lanes, eff):
    """Useful bytes/s per direction (eff covers TLP/DLLP/DMA overhead)."""
    return PCIE_LANE_GBPS[gen] * 1e9 * lanes * eff


def ep_expert_range(expert_count, chips, chip):
    """Balanced contiguous range, with larger ranges on the first chips."""
    if expert_count < 1 or chips < 1 or not 0 <= chip < chips:
        raise ValueError('invalid expert range configuration')
    quotient, remainder = divmod(expert_count, chips)
    first = chip * quotient + min(chip, remainder)
    return first, first + quotient + int(chip < remainder)


def ep_owner(expert, expert_count, chips):
    if expert_count < 1 or chips < 1 or not 0 <= expert < expert_count:
        raise ValueError('invalid expert ID or chip count')
    quotient, remainder = divmod(expert_count, chips)
    threshold = remainder * (quotient + 1)
    if expert < threshold:
        return expert // (quotient + 1)
    return remainder + (expert - threshold) // quotient


def worklist_prep_cost(ranked_ids, ep_enabled=False, legacy=False):
    """M23/U10: charge direct-index dedup and parallel recipe matches in full.

    The stream includes every valid ranked routed occurrence, including
    duplicates and remote IDs. Dense/shared-only streams are empty. One
    edge clears valid bits; forwarded table updates accept one occurrence
    per cycle. EP compares all active recipes in one cycle per distinct ID.
    The legacy timing profile retains its original preparation assumption.
    """
    occurrences = list(ranked_ids)
    if any(not isinstance(e, int) or not 0 <= e < 1024 for e in occurrences):
        raise ValueError('ranked global IDs must fit N_GLOBAL <= 1024')
    ids = sorted(set(occurrences))
    dedup = 1 + len(occurrences) if occurrences and not legacy else 0
    lookup = len(ids) if ep_enabled and not legacy else 0
    return dict(ranked_id_occurrences=len(occurrences), distinct_expert_ids=ids,
                distinct_expert_count=len(ids), dedup_cycles=dedup,
                ep_lookup_cycles=lookup, worklist_prep_cycles=dedup + lookup)


def ep_layer_time(batch, reuse, freq, overhead, n_chips, trials, rng, link=None,
                  step_edge=STEP_EDGE, cold_start=False, timing_profile="auto",
                  return_prep=False):
    """Layer step time under wide EP: slowest chip sets the pace.

    Modern routed experts occupy balanced contiguous ID ranges (stride 1).
    The legacy timing profile retains its original random round-robin map.
    Each delivered header contributes all ranked IDs, including remote IDs,
    to its chip's direct-index dedup and parallel recipe matches. The shared
    expert is replicated on every chip and computed on the token's first routed
    chip. With `link` (bytes/s per direction), a chip's step is the max of its
    compute time and its link time (double-buffered across micro-batches).
    Returns (step seconds, mean tokens touching a chip).
    """
    per_pass = pass_compute_cycles(HIDDEN, INTER, W_BITS, SCALE_BITS_PER_W, reuse, overhead, BIAS_EN,
                                   timing_profile=timing_profile)
    sh_pass = pass_compute_cycles(SH_HIDDEN, SHARED_INTER, SH_W_BITS, SH_SCALE_BITS_PER_W, reuse, overhead, BIAS_EN,
                                  timing_profile=timing_profile)
    edge = step_edge + (COLD_START if cold_start else 0)
    total = touch_sum = 0.0
    dedup_sum = lookup_sum = prep_sum = 0.0
    for _ in range(trials):
        legacy = resolve_timing_profile(overhead, timing_profile) == 'legacy'
        if legacy:
            perm = list(range(N_ROUTED))
            rng.shuffle(perm)
            home = {e: i % n_chips for i, e in enumerate(perm)}
        else:
            home = {e: ep_owner(e, N_ROUTED, n_chips) for e in range(N_ROUTED)}
        counts = {}
        touch = [0] * n_chips
        shared = [0] * n_chips
        ranked_ids = [[] for _ in range(n_chips)]
        for _ in range(batch):
            experts = rng.sample(range(N_ROUTED), TOP_K)
            for e in experts:
                counts[e] = counts.get(e, 0) + 1
            chips = {home[e] for e in experts} or {0}
            for c in chips:
                touch[c] += 1
                ranked_ids[c].extend(experts)
            shared[home[experts[0]] if experts else 0] += N_SHARED
        load = [0.0] * n_chips
        for e, n in counts.items():
            load[home[e]] += math.ceil(n / reuse) * per_pass
        worst = 0.0
        for c in range(n_chips):
            prep = worklist_prep_cost(ranked_ids[c], ep_enabled=True, legacy=legacy)
            dedup_sum += prep['dedup_cycles'] / n_chips
            lookup_sum += prep['ep_lookup_cycles'] / n_chips
            prep_sum += prep['worklist_prep_cycles'] / n_chips
            t = (load[c] + math.ceil(shared[c] / reuse) * sh_pass + edge + prep['worklist_prep_cycles']) / freq
            if link:
                t = max(t, touch[c] * max(IN_BYTES, OUT_BYTES) / link)
            worst = max(worst, t)
        total += worst
        touch_sum += sum(touch) / n_chips
    result = total / trials, touch_sum / trials
    if return_prep:
        return result + (dict(mean_dedup_cycles_per_chip=dedup_sum/trials,
            mean_ep_lookup_cycles_per_chip=lookup_sum/trials,
            mean_worklist_prep_cycles_per_chip=prep_sum/trials),)
    return result


def pipeline_layer_time(batch, reuse, args, rng, link=None):
    t, _ = simulate(batch, reuse, args.freq, args.overhead, args.trials, rng, args.step_edge, args.cold_start, args.timing_profile)
    if link:
        t = max(t, batch * max(IN_BYTES, OUT_BYTES) / link)
    return t


def concurrent_requests(sys_tps, latency):
    """Little's law: requests in flight = system tok/s x per-token latency."""
    return sys_tps * latency


def check_concurrency():
    """R3 regression: concurrency includes t_other, not just B per stage."""
    b, t, t_other = 32, 400e-6, 100e-6
    lat = N_LAYERS * (t + t_other)
    pipe = concurrent_requests(b / t, lat)
    ep = concurrent_requests(b / (N_LAYERS * t), lat)
    assert abs(pipe - N_LAYERS * b * (1 + t_other / t)) < 1e-9 * pipe   # 1600, not 1280
    assert abs(ep - b * (1 + t_other / t)) < 1e-9 * ep                  # 40, not 2*B
    print("PASS: concurrent requests = system tok/s x per-token latency")


def system_table(reuse, args, rng, link=None, label="no link limit"):
    n = args.chips
    print(f"System, {n} chips, R={reuse}, t_other={args.t_other*1e6:.0f} us/layer, {label}")
    print("  mode       B   t_layer(us)  sys tok/s  user tok/s  concurrent reqs")
    for b in (8, 32, 128, 256, 512, 1024):
        t = pipeline_layer_time(b, reuse, args, rng, link)
        sys_tps = b / t
        user = 1 / (N_LAYERS * (t + args.t_other))
        print(f"  pipeline {b:5d}  {t*1e6:10.1f}  {sys_tps/1e3:8.1f}k  "
              f"{user:10.1f}  {concurrent_requests(sys_tps, 1 / user):15.0f}")
    for b in (8, 32, 128, 256, 512, 1024):
        report_prep = resolve_timing_profile(args.overhead, args.timing_profile) != 'legacy'
        ep = ep_layer_time(b, reuse, args.freq, args.overhead, n, args.trials, rng, link,
            args.step_edge, args.cold_start, args.timing_profile, return_prep=report_prep)
        t = ep[0]
        sys_tps = b / (N_LAYERS * t)
        user = 1 / (N_LAYERS * (t + args.t_other))
        print(f"  ep       {b:5d}  {t*1e6:10.1f}  {sys_tps/1e3:8.1f}k  "
              f"{user:10.1f}  {concurrent_requests(sys_tps, 1 / user):15.0f}")
        if report_prep:
            prep = ep[2]
            print('    EP preparation mean/chip: dedup=%.1f match=%.1f total=%.1f cycles' % (
                prep['mean_dedup_cycles_per_chip'], prep['mean_ep_lookup_cycles_per_chip'],
                prep['mean_worklist_prep_cycles_per_chip']))
    print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--freq", type=float, default=1e9)
    ap.add_argument("--overhead", type=float, default=OVERHEAD,
                    help="fixed cycles per expert pass (MAC pipeline fill/drain, all-gather sync)")
    ap.add_argument("--rram-lat", type=int, default=1,
                    help="RRAM read latency; queue depth is latency+1 (M19)")
    ap.add_argument("--step-edge", type=float, default=STEP_EDGE, help="unhidden warm visit boundary cycles")
    ap.add_argument("--cold-start", action="store_true", help="add one 121-cycle context startup per standalone visit")
    ap.add_argument("--timing-profile", choices=("auto", "legacy", "overlap"), default="auto",
                    help="auto: explicit 64 uses legacy overhead+latency; otherwise overlap")
    ap.add_argument("--t-other", type=float, default=100e-6,
                    help="per-layer non-FFN latency: attention + 2 link hops (s)")
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--chips", type=int, default=None, help="chips for the EP rows (default: layers)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--pcie-gen", type=int, default=3)
    ap.add_argument("--link-eff", type=float, default=0.8,
                    help="useful fraction of raw PCIe bandwidth")
    ap.add_argument("--model", default=None,
                    help="preset key in model/models.json (default: built-in DeepSeek-V4.1-Flash)")
    ap.add_argument("--wdtype", default=None, choices=sorted(WFORMATS),
                    help="stored weight format of the routed experts")
    ap.add_argument("--shared-wdtype", default=None, choices=sorted(WFORMATS),
                    help="stored format of the shared expert (default: chip_formats.shared)")
    ap.add_argument("--dense-wdtype", default=None, choices=sorted(WFORMATS),
                    help="stored format of dense layers (default: chip_formats.dense)")
    ap.add_argument("--check", action="store_true", help="run regression checks and exit")
    args = ap.parse_args()
    if args.check:
        check_concurrency()
        return
    if not 1 <= args.rram_lat <= 4:
        ap.error('RRAM latency must be 1..4 (assumed MAC fill)')
    model_key = args.model or "deepseek-v4.1-flash"
    models = load_models()
    if model_key not in models:
        ap.error(f"unknown model: {model_key}")
    m = models[model_key]
    try:
        configure(m, args.wdtype, args.shared_wdtype, args.dense_wdtype)
    except ValueError as exc:
        ap.error(str(exc))
    visits = visit_presets(m)
    if len(visits) > 1:
        # Print both service demands; GPU projection/RMSNorm time is unmodelled.
        for name, visit in visits:
            print(f"=== {model_key} {name} visit (GPU projections/RMSNorm excluded) ===")
            configure(visit, args.wdtype, args.shared_wdtype, args.dense_wdtype)
            print_config(model_key)
            run_tables(args)
        return
    if args.model or args.wdtype or args.shared_wdtype or args.dense_wdtype:
        print_config(model_key)
    run_tables(args)


def print_config(model_key):
    primary = FORMATS[ACTIVE_CLASS]
    sh_fmt = FORMATS["shared"] or primary
    print(f"model {model_key}: H {HIDDEN}, I {INTER} (x{VSPLIT} virtual), "
          f"{N_ROUTED} routed top-{TOP_K} + {N_SHARED} shared (I {SHARED_INTER}), {N_LAYERS} layers, "
          f"weights {primary}/{sh_fmt}, pass {PASS}/{SH_PASS} cycles")


def run_tables(args):
    args = argparse.Namespace(**vars(args))
    if args.chips is None:
        args.chips = N_LAYERS
    args.overhead = effective_overhead(args.overhead, args.rram_lat, args.timing_profile)
    if timing_profile(args.overhead, args.timing_profile) != "legacy":
        print(f"timing overlap: overhead {float(args.overhead):g} cycles/pass, warm edge {args.step_edge:g}, "
              f"cold startup {COLD_START if args.cold_start else 0} cycles; "
              f"RRAM_LAT={args.rram_lat}, prefetch={args.rram_lat + 1} words (M19)")
        print("Hardware operating points require R=4 and B<=64; other rows are analytical sizing.")
    rng = random.Random(args.seed)

    wpc = weights_per_cycle()
    bw = TILES * PORT_BITS / 8 * args.freq
    layer_gb = layer_bytes() / 1e9
    print(f"freq {args.freq/1e9:.2f} GHz  RRAM BW {bw/1e12:.2f} TB/s  "
          f"weights/tile/cycle {wpc:.0f}  expert {expert_bytes()/1e6:.1f} MB  "
          f"FFN layer {layer_gb:.2f} GB of {RRAM_BYTES/1e9:.0f} GB")
    print(f"FFN MACs/token {(TOP_K * INTER * HIDDEN + N_SHARED * SHARED_INTER * SH_HIDDEN) * 3 / 1e6:.0f} M  "
          f"link payload/token/dir {HIDDEN * 2 / 1e3:.1f} KB (BF16)\n")

    batches = [1, 8, 16, 32, 64, 128, 256, 512, 1024]
    for reuse in (1, 2, 4, 8, 16):
        macs = TILES * wpc * reuse
        print(f"R={reuse:2d}  MAC array {macs/1e3:5.1f}k MAC/cycle = "
              f"{2 * macs * args.freq / 1e12:5.1f} TOPS")
        print("     B  experts  t_ffn(us)  chip tok/s  user tok/s(FFN only)  "
              "user tok/s(+t_other)  link GB/s/dir")
        for b in batches:
            t, act = simulate(b, reuse, args.freq, args.overhead, args.trials, rng, args.step_edge, args.cold_start, args.timing_profile)
            tps = b / t
            user_ffn = 1 / (N_LAYERS * t)
            user_all = 1 / (N_LAYERS * (t + args.t_other))
            print(f"  {b:5d}  {act:7.1f}  {t*1e6:9.1f}  {tps/1e3:9.1f}k  "
                  f"{user_ffn:20.1f}  {user_all:20.1f}  {tps*HIDDEN*2/1e9:13.2f}")
        print()

    for reuse in (4, 8):
        system_table(reuse, args, rng)
    for lanes in (1, 4, 8, 16):
        bw = link_bw(args.pcie_gen, lanes, args.link_eff)
        system_table(4, args, rng, bw,
                     f"PCIe Gen{args.pcie_gen} x{lanes} ({bw/1e9:.2f} GB/s/dir useful)")


if __name__ == "__main__":
    main()
