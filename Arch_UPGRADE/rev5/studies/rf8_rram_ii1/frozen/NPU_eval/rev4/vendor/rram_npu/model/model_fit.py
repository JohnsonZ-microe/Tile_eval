#!/usr/bin/env python3
"""FFN capacity, admission, deployment packing and independent service model.

Capacity checks common area-0 bounds, metadata and visit depth. Service uses
warm execution contexts and the independent phase/context/egress scheduler.
Packing includes cyclic two-context reload costs. All code uses Python stdlib.

Run --help for class overrides, format comparisons and deployment objectives.
"""
import argparse
import copy
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import random
import shlex

import ffn_perf as ffn
import metadata_check as metadata

BUS_B = 64
YACC_B = 40960
INGRESS_B = 2 * 64 * 5312
B_MAX = 64
WORDS_PER_AREA = int(ffn.RRAM_BYTES) // ffn.TILES // (ffn.PORT_BITS // 8)
COMMON_PAYLOAD_WORDS = WORDS_PER_AREA - 512
COMMON_PAYLOAD_BYTES = COMMON_PAYLOAD_WORDS * ffn.TILES * (ffn.PORT_BITS // 8)

_FINAL_VISIT_CACHE = {}
_FINAL_CACHE_PATH = None
_SERVICE_SOURCE_HASH_CACHE = None
FINAL_VISIT_LATENCY_SCOPE = ("warm-context completion lower bound: host ingress serialization + admitted compute + "
                             "final output DMA; full worklist preparation charged without overlap; "
                             "visited contexts resident; excludes packed-visit context reloads")
FINAL_CONTEXT_POLICY = {
    "completion": "visited contexts resident; packed cyclic context reloads excluded",
    "packing_occupancy": "actual cyclic two-context reload costs included",
}


def service_source_hash():
    """Memoize SHA-256 while source file identities remain unchanged."""
    global _SERVICE_SOURCE_HASH_CACHE
    source = Path(__file__).resolve().parent
    names = ("model_fit.py", "ffn_perf.py", "metadata_check.py",
             "pass_sched_sim.py", "up_tree_sim.py", "models.json")
    paths = [source / name for name in names]
    identities = []
    for path in paths:
        stat = path.stat()
        identities.append((str(path), stat.st_ino, stat.st_size,
                           stat.st_mtime_ns, stat.st_ctime_ns))
    identity = tuple(identities)
    if _SERVICE_SOURCE_HASH_CACHE and _SERVICE_SOURCE_HASH_CACHE[0] == identity:
        return _SERVICE_SOURCE_HASH_CACHE[1]
    digest = hashlib.sha256()
    for name, path in zip(names, paths):
        digest.update(name.encode())
        digest.update(path.read_bytes())
    result = digest.hexdigest()
    _SERVICE_SOURCE_HASH_CACHE = (identity, result)
    return result


def record_limits(hidden, header_bytes):
    """B1 bank header is control state; records use the full 339968 B bank."""
    if hidden <= 0 or hidden > 8192 or hidden % 32:
        raise ValueError("H must be 32-aligned in 32..8192")
    if header_bytes not in (32, 64, 96):
        raise ValueError("routing header must be 32, 64 or 96 B")
    cols = ffn.cdiv(hidden, ffn.TILES)
    record = hidden + hidden // 32 + header_bytes
    yacc_limit = YACC_B // (2 * cols * 4)
    ingress_limit = INGRESS_B // (2 * record)
    return dict(hidden=hidden, header_bytes=header_bytes, record_bytes=record,
                y_columns=cols, yacc_limit=yacc_limit, ingress_limit=ingress_limit,
                b_max=min(B_MAX, yacc_limit, ingress_limit))

def admit_batch(hidden, header_bytes, batch):
    """Return B_max; reject before work or buffer use when the batch cannot fit."""
    limits = record_limits(hidden, header_bytes)
    if type(batch) is not int or not 1 <= batch <= limits["b_max"]:
        raise ValueError(f"BATCH_LIMIT: B={batch} outside 1..{limits['b_max']} "
                         f"for H={hidden}, header={header_bytes} B")
    return limits["b_max"]

def x_bus_bytes(h):
    """Down-tree bytes per token for x: FP8 X flits + UE8M0 XS flits, 64 B each."""
    return (ffn.cdiv(h, BUS_B) + ffn.cdiv(h // 32, BUS_B)) * BUS_B

def format_label(m, routed=None, shared=None, dense=None):
    """Actual whole-preset formats, also retained in per-kind configure calls."""
    ffn.configure(m, routed, shared, dense)
    return ",".join(f"{cls[0]}={fmt}" for cls, fmt in ffn.FORMATS.items() if fmt is not None)

def fit_row(m, wdtype, reuse, shared=None, dense=None, partial_y="bf16", ep_partial=False):
    ffn.configure(m, wdtype, shared, dense)
    h, iv = ffn.HIDDEN, ffn.vinter(ffn.INTER)
    gu, d = ffn.pass_words(h, iv, ffn.W_BITS, ffn.SCALE_BITS_PER_W)
    x_bpc = reuse * x_bus_bytes(h) / gu
    h_burst = reuse * iv * 2 / BUS_B + ffn.H_LAT    # BF16 h all-gather: down-tree bytes + fixed latency
    cols = ffn.cdiv(h, ffn.TILES)
    rec = ffn.IN_BYTES
    b_fit = record_limits(h, rec - h - h // 32)["b_max"]
    element = 4 if ep_partial and partial_y == "fp32" else 2
    return dict(h=h, iv=iv, v=ffn.VSPLIT, gu=gu, d=d, x_bpc=x_bpc, h_burst=h_burst, cols=cols,
                rec=rec, hdr=rec - h - h // 32, egress=element * h, b_fit=b_fit,
                hbuf=2 * reuse * (iv + iv // 32))

def annotate_final_visit(result):
    result["latency_scope"] = FINAL_VISIT_LATENCY_SCOPE
    result["latency_bound"] = "warm-context lower bound"
    result["context_policy"] = dict(FINAL_CONTEXT_POLICY)
    return result

def save_service_cache():
    if _FINAL_CACHE_PATH:
        temporary = _FINAL_CACHE_PATH + ".tmp"
        with open(temporary, "w") as stream:
            json.dump(_FINAL_VISIT_CACHE, stream, separators=(",", ":"))
        os.replace(temporary, _FINAL_CACHE_PATH)

def context_extra(rows):
    """Cyclic two-context residency, with worklist-derived exposed reload costs."""
    cache = []
    extra = 0.0
    for cycle in range(3):
        current = 0.0
        for row in rows:
            keys = [tuple(key) for key in row.get("context_keys", [])]
            resident = sorted(key[1] for key in keys if key in cache)
            profile = row.get("reload_profile", {})
            current += profile.get(",".join(resident), 0.0)
            for key in keys:
                if key in cache:
                    cache.remove(key)
                cache.append(key)
                cache = cache[-2:]
        extra = current
    return extra

def formats(m, policy):
    """Uniform comparisons set every *present* class; native uses P0 defaults."""
    if policy == "native":
        return (None, None, None)
    return tuple(policy if m["chip_formats"].get(c) is not None else None
                 for c in ("routed", "shared", "dense"))

def segments(rows, slot_limit=None, strict=False):
    """All capacity-valid contiguous chip segments and their service/class cost."""
    out = [[] for _ in range(len(rows) + 1)]
    for end in range(1, len(rows) + 1):
        cap = svc = changes = 0
        slot_classes, recipes = [], set()
        for start in range(end - 1, -1, -1):
            if slot_limit is not None and end - start > slot_limit:
                break
            cap += rows[start]["bytes"]
            svc += rows[start]["service_s"]
            if strict:
                slot_classes = rows[start]["slot_classes"] + slot_classes
                recipes.update(rows[start].get("recipe_keys", []))
            if start < end - 1 and rows[start]["class"] != rows[start + 1]["class"]:
                changes += 1
            if cap > (COMMON_PAYLOAD_BYTES if strict else ffn.RRAM_BYTES):
                break
            if strict:
                try:
                    metadata.metadata_size(slot_classes, len(recipes), slot_limit)
                except ValueError:
                    break
            out[end].append((start, svc + (context_extra(rows[start:end]) if strict else 0.0), changes, cap))
    return out

def pack_frontier(rows, service_floor=0.0, slot_limit=None, strict=False, counts=None):
    """Contiguous DP: at each fixed chip count minimise max service, then changes.

    First optimise the bottleneck alone. A second DP minimises class changes
    within that fixed bottleneck. Keeping one lexicographic prefix state would
    lose prefixes whose larger bottleneck is later masked by another chip.
    """
    if not rows:
        return []
    segs = segments(rows, slot_limit, strict)
    n = len(rows)
    costs = [[math.inf] * (n + 1) for _ in range(n + 1)]
    costs[0][0] = 0.0
    for count in range(1, n + 1):
        for end in range(count, n + 1):
            costs[count][end] = min((max(costs[count - 1][start], svc)
                                    for start, svc, _, _ in segs[end] if start >= count - 1),
                                   default=math.inf)
    frontier = []
    for count in range(1, n + 1):
        row_limit = costs[count][n]
        if not math.isfinite(row_limit):
            continue
        if counts is not None and count not in counts:
            continue
        # A dedicated EP chip can mask all packed-region bottlenecks. Tie
        # breaking must then allow every row partition below that global floor.
        limit = max(row_limit, service_floor)
        changes = [[math.inf] * (n + 1) for _ in range(count + 1)]
        prev = {}
        changes[0][0] = 0
        for k in range(1, count + 1):
            for end in range(k, n + 1):
                for start, svc, ch, cap in segs[end]:
                    if svc > limit + 1e-15 or not math.isfinite(changes[k - 1][start]):
                        continue
                    candidate = changes[k - 1][start] + ch
                    if candidate < changes[k][end]:
                        changes[k][end] = candidate
                        prev[(k, end)] = (start, svc, cap, ch)
        bins = []
        end = n
        for k in range(count, 0, -1):
            start, svc, cap, ch = prev[(k, end)]
            bins.append(dict(first_layer=start, end_layer=end, capacity_bytes=cap,
                             service_s=svc, class_changes=ch))
            end = start
        frontier.append(dict(chips=count, max_service_s=limit,
                             class_changes=changes[count][n], bins=list(reversed(bins))))
    return frontier

def class_region(hidden, inter, wdtype, bias_en=False):
    wb, sb, block = ffn.WFORMATS[wdtype]
    iv, split = ffn.vinter(inter), ffn.vsplit(inter)
    gu, down = ffn.pass_words(hidden, iv, wb, ffn.ScalePerWeight(sb, block))
    bias = math.ceil(2 * (2 * ffn.cdiv(iv, 64) + ffn.cdiv(hidden, 64)) / 128) if bias_en else 0
    effective = ffn.effective_overhead(ffn.OVERHEAD)
    no_bus = ffn.pass_compute_cycles(hidden, inter, wb, ffn.ScalePerWeight(sb, block), 4,
                                     effective, bias_en, bus_floor=False) / split
    with_bus = ffn.pass_compute_cycles(hidden, inter, wb, ffn.ScalePerWeight(sb, block), 4,
                                       effective, bias_en, bus_floor=True) / split
    return dict(hidden=hidden, inter=inter, iv=iv, vsplit=split, wdtype=wdtype,
                gu_words=gu, d_words=down, bias_words=bias,
                bias_read_words=ffn.bias_read_words(hidden, iv, bias_en),
                expert_words=split * (gu + down + bias), bias_en=bool(bias_en),
                d_sweeps=ffn.d_sweeps(hidden), sweep_extra_cycles=(ffn.d_sweeps(hidden)-1)*ffn.SWEEP_OVERHEAD,
                pass_cycles_no_bus=no_bus, pass_cycles_bus_floor=with_bus,
                pass_efficiency=(gu + down) / no_bus)

def final_shape(preset, overrides, args):
    ffn.configure(preset, *overrides)
    if not 0 <= ffn.N_ROUTED <= 1024:
        raise ValueError("N_GLOBAL must be 0..1024 for the direct-index dedup table")
    result = dict(hidden=ffn.HIDDEN, experts=ffn.N_ROUTED, top_k=ffn.TOP_K,
                  shared_count=ffn.N_SHARED, record_bytes=ffn.IN_BYTES,
                  header_bytes=ffn.IN_BYTES - ffn.HIDDEN - ffn.HIDDEN // 32,
                  active_class=ffn.ACTIVE_CLASS, formats=dict(ffn.FORMATS),
                  bias_en=preset.get("expert_bias") is True)
    result["b_max"] = admit_batch(result["hidden"], result["header_bytes"], args.batch)
    if ffn.N_ROUTED:
        result["routed"] = class_region(ffn.HIDDEN, ffn.INTER, ffn.FORMATS["routed"], result["bias_en"])
        if ffn.N_SHARED:
            result["shared"] = class_region(ffn.SH_HIDDEN, ffn.SHARED_INTER,
                                             ffn.FORMATS["shared"], result["bias_en"])
    else:
        result["shared"] = class_region(ffn.HIDDEN, ffn.INTER,
                                         ffn.FORMATS[ffn.ACTIVE_CLASS], result["bias_en"])
    primary = result.get("routed", result.get("shared"))
    result["x_bytes_per_cycle_r4"] = 4 * x_bus_bytes(result["hidden"]) / primary["gu_words"]
    result["h_arrival_cycles_r4"] = 4 * primary["iv"] * 2 / 64 + ffn.H_LAT
    flags = []
    if result["x_bytes_per_cycle_r4"] > 64:
        flags.append("x>bus")
    elif result["x_bytes_per_cycle_r4"] > 51.2:
        flags.append("x~bus")
    if result["h_arrival_cycles_r4"] > primary["d_words"]:
        flags.append("h>D")
    if result["b_max"] < 64:
        flags.append("buf")
    if result["header_bytes"] > 32:
        flags.append("hdr")
    if result["bias_en"]:
        flags.append("bias")
    if preset.get("expert_bias") == "UNVERIFIED":
        flags.append("bias:UNVERIFIED")
    if preset.get("act") not in ("swiglu", "swiglu_clamp", "gptoss_glu", "swigluoai"):
        flags.append("act:" + preset.get("act", "unknown"))
    result["flags"] = flags
    return result

def final_capacity(shape, chips, placement="replicate"):
    shared = shape.get("shared")
    if shared and placement == "shard" and chips > 1:
        shared = class_region(shared["hidden"], ffn.cdiv(ffn.cdiv(shared["inter"], chips), 64) * 64,
                              shared["wdtype"], shared["bias_en"])
    regions = []
    for chip in range(chips):
        local = []
        if shape["experts"]:
            first, end = ffn.ep_expert_range(shape["experts"], chips, chip)
            count = end - first
            local.append(dict(weight_class="routed", local_experts=count,
                              words=count * shape["routed"]["expert_words"]))
        if shared:
            count = shape["shared_count"]
            cls = "shared" if shape["experts"] else shape["active_class"]
            local.append(dict(weight_class=cls, local_experts=count,
                              words=count * shared["expert_words"]))
        regions.append(local)
    return regions, shared

def final_required_chips(shape, placement="replicate"):
    words = shape["experts"] * shape.get("routed", {}).get("expert_words", 0)
    words += shape["shared_count"] * shape.get("shared", {}).get("expert_words", 0)
    chips = max(1, math.ceil(words / COMMON_PAYLOAD_WORDS))
    while True:
        regions, _ = final_capacity(shape, chips, placement)
        if all(sum(r["words"] for r in local) <= COMMON_PAYLOAD_WORDS for local in regions):
            return chips
        if not shape["experts"] and placement == "replicate":
            raise ValueError("always-on region exceeds common per-area capacity")
        chips += 1

def final_visit(shape, chips, placement, args):
    """Final service uses the independent approved scheduler and actual local work."""
    import pass_sched_sim as scheduler
    pipeline = scheduler.Pipeline(freq=args.freq, link_gbs=args.link / 1e9, rram_lat=args.rram_lat)
    regions, shared = final_capacity(shape, chips, placement)
    dtype = args.partial_y if chips > 1 else "bf16"
    cache_key = json.dumps((service_source_hash(), shape, chips, "replicate" if chips == 1 else placement, args.batch,
                            args.freq, args.link, args.rram_lat, args.step_edge, args.trials, args.seed, dtype),
                           sort_keys=True)
    cache_key = hashlib.sha256(cache_key.encode()).hexdigest()
    if cache_key in _FINAL_VISIT_CACHE:
        cached = copy.deepcopy(_FINAL_VISIT_CACHE[cache_key])
        cached["placement"] = placement
        return annotate_final_visit(cached)
    rng = random.Random(args.seed)
    totals = [dict(compute_s=0.0, link_s=0.0, service_s=0.0, capture_s=0.0, dma_s=0.0, visit_completion_s=0.0,
                   touch_tokens=0.0, input_bytes=0.0, output_bytes=0.0,
                   passes=0.0, bias_reads=0.0, ranked_id_occurrences=0.0,
                   distinct_expert_count=0.0, dedup_cycles=0.0,
                   ep_lookup_cycles=0.0, worklist_prep_cycles=0.0,
                   context_keys=[], reload_profile={}) for _ in range(chips)]
    latency = 0.0
    completion_trials = []
    for trial in range(args.trials):
        expert_tokens = {}
        token_experts = []
        touch, shared_tokens = [set() for _ in range(chips)], [set() for _ in range(chips)]
        for token in range(args.batch):
            experts = rng.sample(range(shape["experts"]), shape["top_k"]) if shape["experts"] else []
            token_experts.append(experts)
            homes = {ffn.ep_owner(expert, shape["experts"], chips) for expert in experts} or {0}
            for expert in experts:
                expert_tokens.setdefault(expert, []).append(token)
            if shared:
                if placement == "shard" and chips > 1:
                    homes = set(range(chips))
                    for owner in homes:
                        shared_tokens[owner].add(token)
                else:
                    owner = ffn.ep_owner(experts[0], shape["experts"], chips) if experts else 0
                    shared_tokens[owner].add(token)
            for owner in homes:
                touch[owner].add(token)
        demands, completion_latencies = [], []
        for chip in range(chips):
            token_ids = sorted(touch[chip])
            ranked_ids = [expert for token in token_ids for expert in token_experts[token]]
            remap = {token: slot for slot, token in enumerate(token_ids)}
            specs = []
            for expert, tokens in sorted(expert_tokens.items()):
                if ffn.ep_owner(expert, shape["experts"], chips) != chip:
                    continue
                region = shape["routed"]
                specs.append(dict(region, **{"class": "routed"}, expert=expert, visit=0,
                                  tokens=[remap[token] for token in tokens]))
            if shared and shared_tokens[chip]:
                cls = "shared" if shape["experts"] else shape["active_class"]
                for expert in range(shape["shared_count"]):
                    specs.append(dict(shared, **{"class": cls}, expert=expert, visit=0,
                                      tokens=[remap[token] for token in sorted(shared_tokens[chip])]))
            if specs:
                estimate = scheduler.estimate_service(specs, len(token_ids), pipeline,
                                                       partial_y=dtype, ep_partial=chips > 1,
                                                       cold_start=False, step_edge=args.step_edge,
                                                       ranked_ids=ranked_ids)
            else:
                estimate = dict(compute_cycles=0, capture_cycles=0, final_dma=0, occupancy_cycles=0,
                                passes=0, contexts=[])
            input_bytes = len(token_ids) * shape["record_bytes"]
            output_bytes = len(token_ids) * shape["hidden"] * (4 if dtype == "fp32" else 2)
            link_s = max(input_bytes, output_bytes) / args.link
            service_s = max(estimate["occupancy_cycles"] / args.freq, link_s)
            demands.append(service_s)
            completion_latencies.append(input_bytes / args.link + estimate["final_dma"] / args.freq)
            metric = totals[chip]
            for key in ("ranked_id_occurrences", "distinct_expert_count", "dedup_cycles",
                        "ep_lookup_cycles", "worklist_prep_cycles"):
                metric[key] += estimate.get(key, 0) / args.trials
            for key, value in (("compute_s", estimate["compute_cycles"] / args.freq),
                               ("capture_s", estimate["capture_cycles"] / args.freq),
                               ("dma_s", estimate["final_dma"] / args.freq),
                               ("visit_completion_s", completion_latencies[-1]),
                               ("service_s", service_s), ("link_s", link_s),
                               ("input_bytes", input_bytes), ("output_bytes", output_bytes),
                               ("touch_tokens", len(token_ids)), ("passes", estimate["passes"])):
                metric[key] += value / args.trials
            metric["bias_reads"] += sum(math.ceil(len(spec["tokens"]) / 4) * spec["vsplit"] *
                                         ffn.bias_read_words(spec["hidden"], spec["iv"], spec["bias_en"])
                                         for spec in specs) / args.trials
            for key in estimate["contexts"]:
                if list(key) not in metric["context_keys"]:
                    metric["context_keys"].append(list(key))
            if specs:
                desired = estimate["contexts"]
                for count in range(len(desired)):
                    for subset in itertools.combinations(desired, count):
                        name = ",".join(sorted(key[1] for key in subset))
                        reload = scheduler.estimate_service(specs, len(token_ids), pipeline,
                                                              partial_y=dtype, ep_partial=chips > 1,
                                                              contexts=list(subset), step_edge=args.step_edge,
                                                              ranked_ids=ranked_ids)
                        actual = max(reload["occupancy_cycles"] / args.freq, link_s)
                        metric["reload_profile"][name] = metric["reload_profile"].get(name, 0.0) + (actual - service_s) / args.trials
        completion_trials.append(completion_latencies)
        latency += max(completion_latencies) / args.trials
    for chip, metric in enumerate(totals):
        metric.update(chip=chip, regions=regions[chip],
                      capacity_bytes=sum(r["words"] for r in regions[chip]) * 8192,
                      touch_probability=metric["touch_tokens"] / args.batch,
                      context_miss_s=scheduler.context_miss_cost(pipeline) / args.freq)
    result = dict(chips=chips, placement=placement, output_dtype=dtype,
                output_bytes_per_token=shape["hidden"] * (4 if dtype == "fp32" else 2),
                latency_s=latency, completion_trials_s=completion_trials,
                latency_scope=FINAL_VISIT_LATENCY_SCOPE,
                max_service_s=max(m["service_s"] for m in totals),
                per_chip=totals, b_max=shape["b_max"],
                aggregate_input_bytes=sum(m["input_bytes"] for m in totals),
                aggregate_output_bytes=sum(m["output_bytes"] for m in totals),
                host_to_gpu_partial_bytes=sum(m["output_bytes"] for m in totals),
                gpu_reduction_dtype="fp32", gpu_projection_rmsnorm_cost="unmodelled")
    annotate_final_visit(result)
    _FINAL_VISIT_CACHE[cache_key] = copy.deepcopy(result)
    save_service_cache()
    return result

def install_chip(rows, depth, chip_id=0):
    """Compile a minimal admitted per-chip region/slot/recipe manifest."""
    slots, regions, recipe_keys = [], [], set()
    base = 0
    for row in rows:
        for visit_entry in row["visits"]:
            slot = len(slots)
            owned = []
            for region in visit_entry["regions"]:
                entry = dict(region, slot=slot, base_word=base)
                regions.append(entry)
                owned.append(len(regions) - 1)
                base += region["words"]
            slots.append(dict(logical_layer=visit_entry["logical_layer"], kind=visit_entry["kind"],
                              regions=owned, b_max=visit_entry["b_max"],
                              n_global=visit_entry["n_global"],
                              header_bytes=visit_entry["header_bytes"], record_bytes=visit_entry["record_bytes"]))
        recipe_keys.update(row.get("recipe_keys", []))
    metadata_bytes = metadata.metadata_size([len(s["regions"]) for s in slots], len(recipe_keys), depth)
    metadata.validate_regions([(r["base_word"], r["words"]) for r in regions], WORDS_PER_AREA)
    maps = {group: index for index, group in enumerate(sorted({key[0] for key in recipe_keys}))}
    recipes = [dict(map_id=maps[key[0]], global_first=key[1], count=key[2], global_stride=key[3],
                    owner_chip=key[4], local_first=key[5], local_stride=key[6], flags=key[7])
               for key in sorted(recipe_keys)]
    recipe_records = [tuple(recipe[key] for key in ("map_id", "global_first", "count", "global_stride",
                                                   "owner_chip", "local_first", "local_stride"))
                      for recipe in recipes]
    for slot in slots:
        slot["class_mask"] = sum({{"routed": 1, "shared": 2, "dense": 4}[regions[index]["weight_class"]]
                                  for index in slot["regions"]})
        slot["map_id"] = maps.get(slot["logical_layer"], 0xffff) if slot["class_mask"] & 1 else 0xffff
        metadata.validate_class_config("ordinary" if slot["kind"] == "moe" else slot["kind"],
                                       slot["class_mask"], len(recipes), maps.values(), [slot["map_id"]],
                                       n_global=slot["n_global"],
                                       recipes=recipe_records if slot["map_id"] != 0xffff else None)
    return dict(chip=chip_id, slots=slots, regions=regions, recipe_count=len(recipe_keys),
                recipes=recipes,
                metadata_bytes=metadata_bytes, words_per_area=base,
                capacity_bytes=base * 8192, common_payload_limit_bytes=COMMON_PAYLOAD_BYTES,
                service_s=sum(row["service_s"] for row in rows) + context_extra(rows),
                context_reload_s=context_extra(rows),
                compute_s=sum(row["compute_s"] for row in rows),
                link_s=sum(row["link_s"] for row in rows),
                input_bytes=sum(row["input_bytes"] for row in rows),
                output_bytes=sum(row["output_bytes"] for row in rows))

def visit_row(shape, local_regions, metrics, layer, kind, recipe_keys=()):
    classes = len(local_regions)
    return dict(bytes=sum(r["words"] for r in local_regions) * 8192,
                service_s=metrics["service_s"], compute_s=metrics["compute_s"],
                link_s=metrics["link_s"], input_bytes=metrics["input_bytes"], output_bytes=metrics["output_bytes"],
                **{"class": kind}, slot_classes=[classes], recipe_keys=list(recipe_keys),
                context_keys=[[(layer * 3 + {"dense": 0, "moe": 1, "routed": 1, "shared": 2}[kind])] + key[1:]
                              for key in metrics.get("context_keys", [])],
                reload_profile=metrics.get("reload_profile", {}),
                visits=[dict(logical_layer=layer, kind=kind, regions=local_regions,
                             n_global=max(1, shape["experts"] or shape["shared_count"]),
                             b_max=shape["b_max"], header_bytes=shape["header_bytes"], record_bytes=shape["record_bytes"])])

def final_pack(rows, dedicated, args):
    """Min-chip and explicit-budget/target DP selections, with admitted manifests."""
    floor = max([0.0] + [c["service_s"] for c in dedicated])
    frontier = pack_frontier(rows, floor, args.layer_slots, strict=True) if rows else []
    fixed = len(dedicated)
    if not frontier:
        frontier = [dict(chips=0, max_service_s=floor, class_changes=0, bins=[])]
    for point in frontier:
        point["chips"] += fixed
    minimum = frontier[0]
    mode = args.packing_mode
    if mode == "min-chips":
        selected = minimum
        budget = None
    elif args.chip_budget is not None:
        budget = args.chip_budget
        candidates = [point for point in frontier if point["chips"] <= budget]
        if not candidates:
            raise ValueError(f"chip budget {budget} is below admitted minimum {minimum['chips']}")
        selected = min(candidates, key=lambda point: (point["max_service_s"], point["chips"], point["class_changes"]))
    elif args.occupancy_target_us is not None:
        budget = None
        candidates = [point for point in frontier if point["max_service_s"] <= args.occupancy_target_us * 1e-6]
        if not candidates:
            raise ValueError("occupancy target is below the feasible service floor")
        selected = candidates[0]
    else:
        raise ValueError("occupancy mode requires --chip-budget or --occupancy-target-us")
    chips = list(dedicated)
    for segment in selected["bins"]:
        chips.append(install_chip(rows[segment["first_layer"]:segment["end_layer"]], args.layer_slots, len(chips)))
    for i, chip in enumerate(chips):
        chip["chip"] = i
    assert len(chips) == selected["chips"]
    maximum = max([0.0] + [chip["service_s"] for chip in chips])
    assert math.isclose(maximum, selected["max_service_s"], abs_tol=1e-12)
    compact = [{k: point[k] for k in ("chips", "max_service_s", "class_changes")} for point in frontier]
    return dict(mode=mode, explicit_chip_budget=budget, occupancy_target_us=args.occupancy_target_us,
                class_changes_definition="fewest class changes (between-visit/layer-kind transitions in variable contiguous partitions; M16); fixed dedicated EP groups, internal work and geometry excluded",
                selected_chips=len(chips), max_service_s=maximum,
                minimum_chips=minimum["chips"], minimum_service_s=minimum["max_service_s"],
                class_changes=selected["class_changes"], per_chip=chips, frontier=compact,
                max_slots_per_chip=max([0] + [len(c["slots"]) for c in chips]),
                max_metadata_bytes=max([0] + [c["metadata_bytes"] for c in chips]))

def ep_recipes(shape, chips, layer, first_chip):
    if chips == 1:
        return []
    recipes = []
    for chip in range(chips):
        first, end = ffn.ep_expert_range(shape["experts"], chips, chip)
        recipes.append((layer, first, end - first, 1, first_chip + chip, 0, 1, 0))
    return recipes

def final_case(model, overrides, args, placement="replicate", k3_placement="disjoint"):
    """Compile all visit demands and unique weight regions before deployment DP."""
    kinds = ffn.layer_presets(model)
    shapes = {kind: final_shape(preset, overrides, args) for kind, _, preset in kinds}
    rows, dedicated, visits = [], [], []
    total_latency = 0.0
    main_latency = 0.0
    unique_main_words = 0
    if not model.get("expert_proj_dim"):
        layer = 0
        for kind, count, _ in kinds:
            shape = shapes[kind]
            chips = final_required_chips(shape, placement)
            result = final_visit(shape, chips, placement, args)
            visits.append(dict(kind=kind, count=count, shape=shape, result=result))
            main_latency = result["latency_s"]
            total_latency += count * (main_latency + args.t_other)
            unique_main_words = shape["experts"] * shape.get("routed", {}).get("expert_words", 0)
            unique_main_words += shape["shared_count"] * shape.get("shared", {}).get("expert_words", 0)
            for _ in range(count):
                if chips == 1:
                    metric = result["per_chip"][0]
                    rows.append(visit_row(shape, metric["regions"], metric, layer, kind))
                else:
                    recipes = ep_recipes(shape, chips, layer, len(dedicated))
                    for metric in result["per_chip"]:
                        row = visit_row(shape, metric["regions"], metric, layer, kind, recipes)
                        dedicated.append(install_chip([row], args.layer_slots, len(dedicated)))
                layer += 1
    else:
        dense, routed, shared = shapes["dense"], shapes["routed"], shapes["shared"]
        dense_result = final_visit(dense, 1, "replicate", args)
        shared_result = final_visit(shared, 1, "replicate", args)
        chips = final_required_chips(routed)
        if k3_placement == "colocated":
            while True:
                local, _ = final_capacity(routed, chips)
                if sum(region["words"] for region in local[0]) + shared["shared"]["expert_words"] <= COMMON_PAYLOAD_WORDS:
                    break
                chips += 1
        routed_result = final_visit(routed, chips, "replicate", args)
        visits = [dict(kind=k, count=model["layers_dense"] if k == "dense" else model["layers_moe"],
                       shape=s, result=r) for k, s, r in (("dense", dense, dense_result),
                                                         ("routed", routed, routed_result),
                                                         ("shared", shared, shared_result))]
        completions = []
        for routed_completion, shared_completion in zip(routed_result["completion_trials_s"],
                                                         shared_result["completion_trials_s"]):
            if k3_placement == "colocated":
                combined = list(routed_completion)
                combined[0] += shared_completion[0]
                completions.append(max(combined))
            else:
                completions.append(max(max(routed_completion), shared_completion[0]))
        main_latency = sum(completions) / len(completions)
        total_latency = model["layers_dense"] * (dense_result["latency_s"] + args.t_other)
        total_latency += model["layers_moe"] * (main_latency + args.t_other)
        unique_main_words = routed["experts"] * routed["routed"]["expert_words"] + shared["shared"]["expert_words"]
        for layer in range(model["layers_dense"]):
            metric = dense_result["per_chip"][0]
            rows.append(visit_row(dense, metric["regions"], metric, layer, "dense"))
        for layer in range(model["layers_dense"], model["layers_dense"] + model["layers_moe"]):
            recipes = ep_recipes(routed, chips, layer, len(dedicated))
            for local, metric in enumerate(routed_result["per_chip"]):
                owned = [visit_row(routed, metric["regions"], metric, layer, "routed", recipes)]
                if k3_placement == "colocated" and local == 0:
                    sh_metric = shared_result["per_chip"][0]
                    owned.append(visit_row(shared, sh_metric["regions"], sh_metric, layer, "shared"))
                dedicated.append(install_chip(owned, args.layer_slots, len(dedicated)))
            if k3_placement == "disjoint":
                metric = shared_result["per_chip"][0]
                rows.append(visit_row(shared, metric["regions"], metric, layer, "shared"))
    for visit_entry in visits:
        traffic = visit_entry["result"]
        traffic.update(host_input_from_gpu_bytes=traffic["aggregate_input_bytes"],
                       host_partial_from_chip_bytes=traffic["aggregate_output_bytes"],
                       host_partial_to_gpu_bytes=traffic["aggregate_output_bytes"],
                       gpu_reduction_read_bytes=traffic["aggregate_output_bytes"] if traffic["chips"] > 1 else 0,
                       gpu_reduction_write_fp32_bytes=(args.batch * visit_entry["shape"]["hidden"] * 4
                                                       if traffic["chips"] > 1 else 0))
    packing = final_pack(rows, dedicated, args)
    result = dict(model=model["name"], formats=ffn.resolve_formats(model, *overrides),
                  shared_placement=placement, k3_placement=k3_placement if model.get("expert_proj_dim") else None,
                  partial_y=args.partial_y, layer_slots=args.layer_slots, batch=args.batch,
                  main_layer_weight_bytes=unique_main_words * 8192,
                  main_layer_latency_s=main_latency, user_latency_s=total_latency,
                  user_tps=1 / total_latency, t_other_charges=(model["layers_dense"] + model["layers_moe"]),
                  visits=visits, packing=packing,
                  latency_scope=FINAL_VISIT_LATENCY_SCOPE + "; t_other placeholder once/logical layer",
                  latency_bound="warm-context lower bound under placeholder GPU cost",
                  user_tps_bound="upper bound under placeholder GPU cost",
                  context_policy=dict(FINAL_CONTEXT_POLICY),
                  timing_model="approved independent recurring phase/context/bank/egress recurrence; bounded, not RTL proof",
                  cold_start_cycles=ffn.COLD_START, cold_start_in_recurring_service=False,
                  cold_start_scope="first isolated class; additional exposed class/context misses depend on the worklist",
                  placement_family="minimum-capacity dedicated EP groups; no neighboring visits in EP residual space; extra-chip objective only packs ordinary/shared-pool visits",
                  gpu_projection_rmsnorm_cost="unmodelled" if model.get("expert_proj_dim") else None)
    if getattr(args, "comparison_budget_multiplier", None) is not None:
        comparison_args = copy.copy(args)
        comparison_args.packing_mode = "occupancy"
        comparison_args.chip_budget = math.ceil(packing["minimum_chips"] * args.comparison_budget_multiplier)
        comparison_args.occupancy_target_us = None
        result["budget_comparison"] = final_pack(rows, dedicated, comparison_args)
        result["comparison_budget_multiplier"] = args.comparison_budget_multiplier
    return result

def final_summary(results, command):
    lines = ["# Final generic-model fit", "", f"Run: `{command}`", "",
             "Completion latency is a warm-context lower bound: host ingress serialization, admitted compute and "
             "final output DMA with visited contexts resident. Packed cyclic context reloads are excluded "
             "from completion latency and included in packing occupancy. User tok/s is an upper bound "
             "under the placeholder GPU cost. "
             "For colocated K3, routed and shared completions sum on chip 0 before the per-trial chip maximum. "
             "Occupancy is recurring per-chip service; "
             "reused chips sum visit demands. Ordinary output is BF16; EP output is register-selectable. "
             "The GPU reduces in FP32. t_other is a 100 us/default placeholder charged once per logical layer; "
             "full generic GPU/end-to-end cost is unfinished. GPU projections/RMSNorm are unmodelled.",
             "Every routed step charges its full delivered ranked-ID stream: dedup is 1 + N cycles "
             "when N > 0, including duplicate and remote IDs; EP adds U cycles for U distinct IDs. "
             "Dense/shared-only steps bypass preparation. These costs have no overlap credit.",
             "Common class regions fit the area-0 bound, including its 512-word metadata reservation. "
             "Slot depth, serialized class metadata and EP recipes are checked for every chip. "
             "Budget comparisons are report scenarios with the explicit budget printed, not a chosen deployment.", "",
             "Optimality is within the supported placement family: oversized layers keep minimum-capacity dedicated "
             "EP groups, whose unused capacity cannot pack neighboring visits. Extra-chip budgets/targets "
             "optimize ordinary/shared-pool packing; they do not increase EP c.", "",
             "Tie-break: fewest class changes (between-visit/layer-kind transitions in variable contiguous partitions; M16). "
             "Fixed dedicated EP groups, internal routed/shared work and geometry changes are excluded. Actual two-context reload costs are "
             "charged in the primary service cost.", "",
             "| Model / formats | partial / slots / K3 | GB/main layer | min chips | selected chips | warm-context layer completion LB us | "
             "max chip service us | user tok/s UB (placeholder GPU) | comparison budget / chips / service us |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for key, result in results.items():
        p = result["packing"]
        comp = result.get("budget_comparison")
        budget = (f"{comp['explicit_chip_budget']} / {comp['selected_chips']} / {comp['max_service_s']*1e6:.2f}"
                  if comp else "—")
        formats_label = ",".join(f"{c[0]}={v}" for c, v in result["formats"].items() if v is not None)
        lines.append(f"| {key.split('|')[0]} {formats_label} | {result['partial_y']} / {result['layer_slots']} / "
                     f"{result['k3_placement'] or 'ordinary'} | {result['main_layer_weight_bytes']/1e9:.3f} | "
                     f"{p['minimum_chips']} | {p['selected_chips']} | {result['main_layer_latency_s']*1e6:.2f} | "
                     f"{p['max_service_s']*1e6:.2f} | {result['user_tps']:.2f} | {budget} |")
    return "\n".join(lines) + "\n"

def main():
    global _FINAL_CACHE_PATH
    import sys
    ap = argparse.ArgumentParser(description="Final admitted generic-model packing and independent service estimates")
    ap.add_argument("--models", "--model", default=None)
    ap.add_argument("--wdtype", default=None, help="comma list; overrides each present routed class; absent classes stay absent")
    ap.add_argument("--uniform-formats", default=None, help="comma list native/fp4/fp8/etc for all present classes")
    ap.add_argument("--shared-wdtype", choices=sorted(ffn.WFORMATS))
    ap.add_argument("--dense-wdtype", choices=sorted(ffn.WFORMATS))
    ap.add_argument("--packing-mode", choices=("min-chips", "occupancy"), default="min-chips")
    target = ap.add_mutually_exclusive_group()
    target.add_argument("--chip-budget", type=int)
    target.add_argument("--occupancy-target-us", type=float)
    ap.add_argument("--layer-slots", "--active-slots", type=int, choices=(64, 128), default=64)
    ap.add_argument("--partial-y", choices=("bf16", "fp32"), default="bf16")
    ap.add_argument("--k3-placement", choices=("colocated", "disjoint", "both"), default="both")
    ap.add_argument("--shared-comparison", action="store_true", help="report sharded alternative; replicated is the accepted deployment")
    ap.add_argument("--matrix", action="store_true", help="both precisions and depths, both K3 placements")
    ap.add_argument("--comparison-budget-multiplier", type=float, default=None)
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--reuse", type=int, default=4)
    ap.add_argument("--freq", type=float, default=1e9)
    ap.add_argument("--overhead", type=float, default=ffn.OVERHEAD)
    ap.add_argument("--rram-lat", type=int, default=1)
    ap.add_argument("--step-edge", type=float, default=ffn.STEP_EDGE)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--t-other", type=float, default=100e-6)
    ap.add_argument("--pcie-gen", type=int, default=3)
    ap.add_argument("--lanes", type=int, default=4)
    ap.add_argument("--link-eff", type=float, default=0.8)
    ap.add_argument("--output", default=None)
    args = ap.parse_args()
    if args.wdtype and args.uniform_formats:
        ap.error("--wdtype routed-only sweep and --uniform-formats cannot be combined")
    if args.packing_mode == "occupancy" and args.chip_budget is None and args.occupancy_target_us is None:
        ap.error("occupancy mode requires --chip-budget or --occupancy-target-us")
    if args.packing_mode == "min-chips" and (args.chip_budget is not None or args.occupancy_target_us is not None):
        ap.error("budget/target selectors require --packing-mode occupancy")
    if args.reuse != 4 or args.overhead != ffn.OVERHEAD:
        ap.error("final scheduler uses approved R=4/OVERHEAD16; use ffn_perf.py for legacy assumptions")
    if args.batch < 1 or args.trials < 1 or args.freq <= 0 or args.rram_lat < 1:
        ap.error("batch/trials/frequency/RRAM latency must be positive")
    if args.t_other < 0 or args.step_edge < 0 or not 0 < args.link_eff <= 1:
        ap.error("t_other/step_edge must be nonnegative; link efficiency must be in (0,1]")
    if args.chip_budget is not None and args.chip_budget < 1:
        ap.error("chip budget must be positive")
    if args.occupancy_target_us is not None and args.occupancy_target_us <= 0:
        ap.error("occupancy target must be positive")
    if args.comparison_budget_multiplier is not None and args.comparison_budget_multiplier < 1:
        ap.error("comparison budget multiplier must be >=1")
    args.link = ffn.link_bw(args.pcie_gen, args.lanes, args.link_eff)
    models = ffn.load_models()
    keys = args.models.split(",") if args.models else list(models)
    policies = (args.uniform_formats.split(",") if args.uniform_formats else
                args.wdtype.split(",") if args.wdtype else ["native"])
    depths, precisions = ((64, 128), ("bf16", "fp32")) if args.matrix else ((args.layer_slots,), (args.partial_y,))
    results = {}
    if args.output:
        os.makedirs(args.output, exist_ok=True)
        _FINAL_CACHE_PATH = os.path.join(args.output, "service_cache.json")
        if os.path.exists(_FINAL_CACHE_PATH):
            with open(_FINAL_CACHE_PATH) as stream:
                _FINAL_VISIT_CACHE.update(json.load(stream))
    try:
        for key in keys:
            model = models[key]
            for policy in policies:
                if policy != "native" and policy not in ffn.WFORMATS:
                    raise ValueError("unknown format " + policy)
                override = list(formats(model, policy) if args.uniform_formats else
                                (policy if policy != "native" and model["chip_formats"].get("routed") else None, None, None))
                if args.shared_wdtype is not None and model["chip_formats"].get("shared"):
                    override[1] = args.shared_wdtype
                if args.dense_wdtype is not None and model["chip_formats"].get("dense"):
                    override[2] = args.dense_wdtype
                ffn.configure(model, *override)
                for depth, precision in itertools.product(depths, precisions):
                    run = copy.copy(args)
                    run.layer_slots, run.partial_y = depth, precision
                    k3_modes = ("colocated", "disjoint") if args.k3_placement == "both" else (args.k3_placement,)
                    modes = k3_modes if model.get("expert_proj_dim") else ("ordinary",)
                    placements = ("replicate", "shard") if args.shared_comparison and not model.get("expert_proj_dim") else ("replicate",)
                    for mode, placement in itertools.product(modes, placements):
                        label = format_label(model, *override)
                        name = f"{key}|{label}|{precision}|{depth}|{mode}|{placement}"
                        if name not in results:
                            results[name] = final_case(model, tuple(override), run, placement, mode)
                            results[name]["format_policies"] = []
                        results[name]["format_policies"].append(policy)
    except (KeyError, ValueError) as exc:
        ap.error(str(exc))
    command = shlex.join(["python3", "model/model_fit.py"] + sys.argv[1:])
    summary = final_summary(results, command)
    if args.output:
        os.makedirs(args.output, exist_ok=True)
        with open(os.path.join(args.output, "results.json"), "w") as stream:
            json.dump(dict(schema="generic-fit-final-v1", assumptions=vars(args), models=results), stream, separators=(",", ":"))
            stream.write("\n")
        with open(os.path.join(args.output, "summary.md"), "w") as stream:
            stream.write(summary)
        print(f"Final results: {args.output}/results.json and summary.md ({len(results)} cases)")
    else:
        print(summary)


if __name__ == "__main__":
    main()
