#!/usr/bin/env python3
"""End-to-end decode model: GPU attention pool + 40 RRAM FFN chips (layer pipeline).

Per token and per layer l, a micro-batch of B tokens goes:
  GPU attention job(l)  -> hop -> PCIe in-serialization -> RRAM FFN step(l)
  -> PCIe out-serialization -> hop -> GPU attention job(l+1) ...
and after layer 39 the LM head runs on the GPU.

GPU pool: the layers are grouped into stages (default: one stage per KV-cache
sharing group). Each stage has n GPUs; each GPU owns whole micro-batches
(all their requests' KV for that stage) and holds the stage's weights, so a
GPU job reads a layer's weights once per micro-batch of B tokens.

Sizing, for each B:
  t_r    = RRAM step time (ffn_perf.simulate)
  t_cyc  = max(t_r, t_in, t_out)                chip issue interval (compute, PCIe in, PCIe out)
  T_sys  = B / t_cyc                            system tokens/s
  Lambda = sum over layers of per-layer latency + LM head   per-token latency
  user   = 1 / Lambda                           tokens/s per user
  N_req  = T_sys * Lambda                       concurrent requests
  n_c    = max(capacity need, throughput need)  GPUs in stage c (throughput from t_cyc)
The best operating point is the largest T_sys with user >= target.

All outputs are analytic service-time bounds with zero queueing: T_sys = B / the
slowest of mean RRAM service time and PCIe in/out serialization, and latency is the sum of per-layer service times with no
waiting. Queueing and finite-buffer effects are not modelled.

Conditional operating point (appended per context; --no-server skips it): one
stated server arrangement (system_assumptions.json, all ASSUMPTIONS) with host
DRAM, PCIe switch uplinks and NIC as aggregate per-server limits; every resource
at <= --headroom (0.8) utilisation; latency = service times + cross-server hops +
token return + batch formation (--form-intervals x B/T) + assumed queue delay
(--queue-us per layer visit). This is not a queueing proof. --sensitivity steps
host bandwidth and hop latency; --generic prints assumed generic-model GPU costs.

Usage: python3 model/system.py [--gpu rtx5090] [--ctx 8k,32k,128k,256k] [--user-tps 45]
       [--sensitivity] [--generic] [--check]
"""
import argparse
import json
import math
import os
import random

import ffn_perf as ffn

# ---- DeepSeek-V4.1-Flash attention side (config.json on HF) ----
H = 5120
N_LAYERS = 40
N_HEADS = 64
HEAD_DIM = 512
Q_LORA = 1280
O_LORA = 1024
O_GROUPS = 8
KV_DIM = 512
IDX_HEADS = 32
IDX_DIM = 128
TOPK = 512
SWA = 128
VOCAB = 129280
LATER_CAND = 16384

# per-layer attention weight parameters
P_ATTN = (H * Q_LORA                                    # wq_a
          + Q_LORA * N_HEADS * HEAD_DIM                 # wq_b
          + H * KV_DIM                                  # wkv (single latent KV head)
          + O_GROUPS * (N_HEADS * HEAD_DIM // O_GROUPS) * O_LORA   # wo_a (grouped low-rank)
          + O_GROUPS * O_LORA * H                       # wo_b
          + Q_LORA * IDX_HEADS * IDX_DIM                # indexer wq_b
          + H * IDX_DIM + H * IDX_HEADS                 # indexer wk, weights_proj
          + H * 384)                                    # router gate
P_HEAD = VOCAB * H

# cache record sizes (bytes/position), from the DeepSeek-V4.1-Flash attention analysis
C_MAIN = 288
C_INDEX = 68
C_GLOBAL = C_MAIN + C_INDEX
C_SWA = 528

# layer roles
ENC_GROUPS = [(2, 7), (8, 13), (14, 19)]
DEC_GROUP = (20, 39)
DEC_RESCAN = (24, 28, 32, 36)
DEFAULT_STAGES = [(0, 7), (8, 13), (14, 19), (20, 39)]


def layer_work(l, ctx):
    """(KV bytes read, index positions scanned, main-attention positions) per token."""
    kv = SWA * C_SWA
    scan = 0
    attn = SWA
    if l >= 2:
        kv += TOPK * C_MAIN
        attn += TOPK
    for a, _ in ENC_GROUPS:
        if l == a:
            scan = ctx // 2
    if l == DEC_GROUP[0]:
        scan = ctx
    if l in DEC_RESCAN:
        scan = min(ctx, LATER_CAND)
    kv += scan * C_INDEX
    return kv, scan, attn


def stage_kv_per_request(stage, ctx):
    """Persistent KV bytes per request held by a stage."""
    a, b = stage
    kv = (b - a + 1) * SWA * C_SWA
    for ga, gb in ENC_GROUPS:
        if a <= gb and ga <= b:
            kv += ctx // 2 * C_GLOBAL
    if a <= DEC_GROUP[1] and DEC_GROUP[0] <= b:
        kv += ctx * C_GLOBAL
    return kv


class Gpu:
    def __init__(self, spec, args):
        self.bw = spec["bw_gbs"] * 1e9 * args.gpu_bw_eff
        self.mem = spec["mem_gb"] * 1e9 - args.gpu_reserve_gb * 1e9
        eff = args.gpu_compute_eff
        self.flops = {p: spec[f"{p}_tflops"] * 1e12 * eff for p in ("fp4", "fp8", "bf16")}
        self.launch = args.gpu_launch_us * 1e-6
        self.args = args

    def layer_job(self, l, b, ctx):
        """GPU time for attention layer l on a micro-batch of b tokens."""
        a = self.args
        kv, scan, attn = layer_work(l, ctx)
        mem = P_ATTN * a.attn_w_bytes + b * kv
        t_proj = b * 2 * P_ATTN / self.flops[a.proj_prec]
        t_idx = b * 2 * IDX_HEADS * IDX_DIM * scan / self.flops[a.index_prec]
        t_attn = b * 4 * N_HEADS * HEAD_DIM * attn / self.flops[a.attn_prec]
        return max(mem / self.bw, t_proj + t_idx + t_attn) + self.launch

    def head_job(self, b):
        a = self.args
        mem = P_HEAD * a.head_bytes
        return max(mem / self.bw, b * 2 * P_HEAD / self.flops["bf16"]) + self.launch


def stages_of(args):
    return [(0, N_LAYERS - 1)] if args.single_stage else DEFAULT_STAGES


def size_stages(gpu, jobs, t_head, ctx, n_req, t_mb, util, args):
    """GPUs per stage = max(KV capacity need, throughput need).

    t_mb is the interval between micro-batches entering the pipeline (B / T) and
    util the maximum busy fraction per GPU.
    Row: (stage, n, n_cap, n_thr, weights GB, KV MiB/request, busy fraction, occupancy s).
    """
    rows = []
    stages = stages_of(args)
    for i, st in enumerate(stages):
        a, e = st
        occ = sum(jobs[a:e + 1])
        w = (e - a + 1) * P_ATTN * args.attn_w_bytes
        if i == 0:
            w += P_HEAD * 2                               # embedding table (BF16)
        if e == N_LAYERS - 1:
            occ += t_head
            w += P_HEAD * args.head_bytes
        kv = stage_kv_per_request(st, ctx)
        free = gpu.mem - w
        n_cap = math.inf if free <= 0 else math.ceil(n_req * kv / free)
        n_thr = math.ceil(occ / (util * t_mb))
        n = max(n_cap, n_thr, 1)
        rows.append((st, n, n_cap, n_thr, w / 1e9, kv / 2**20, occ / (n * t_mb), occ))
    return rows


def solve(gpu, b, ctx, t_r, args):
    link = ffn.link_bw(3, args.pcie_lanes, args.link_eff)
    t_in = b * ffn.IN_BYTES / link
    t_out = b * ffn.OUT_BYTES / link
    t_fixed = t_in + t_r + t_out + 2 * args.hop_us * 1e-6
    jobs = [gpu.layer_job(l, b, ctx) for l in range(N_LAYERS)]
    t_head = gpu.head_job(b)
    lam = sum(jobs) + N_LAYERS * t_fixed + t_head
    # Each chip pipelines link-in, compute and link-out (full-duplex PCIe), so
    # the per-micro-batch issue interval is the slowest of the three.
    t_cycle = max(t_r, t_in, t_out)
    limiter = "rram" if t_cycle == t_r else ("pcie-in" if t_cycle == t_in else "pcie-out")
    t_sys = b / t_cycle
    n_req = t_sys * lam

    rows = size_stages(gpu, jobs, t_head, ctx, n_req, t_cycle, args.gpu_util, args)
    return {
        "B": b, "t_r": t_r, "t_cycle": t_cycle, "limiter": limiter, "t_sys": t_sys, "user": 1 / lam, "n_req": n_req,
        "gpus": sum(r[1] for r in rows), "stages": rows, "jobs": jobs, "t_head": t_head,
        "t_in": t_in, "t_out": t_out,
        "lat": {"gpu": sum(jobs) + t_head, "rram": N_LAYERS * t_r,
                "link": N_LAYERS * (t_in + t_out), "hops": N_LAYERS * 2 * args.hop_us * 1e-6},
        "host_gbs": t_sys * N_LAYERS * (ffn.IN_BYTES + ffn.OUT_BYTES) * 2 / 1e9,
    }


# ---------------------------------------------------------------------------
# Server arrangement and utilisation-headroom operating point (review R10/R11).
# Shared host resources are aggregate per server: host DRAM, PCIe switch
# uplinks (per direction) and the RDMA NIC. Every GPU<->RRAM byte bounces
# through host memory (no P2P on the RTX 5090): written once and read once in
# the server that owns the memory; a cross-server transfer bounces in both
# servers and crosses the NIC. Nothing here is a queueing proof.
# ---------------------------------------------------------------------------

def load_assumptions():
    here = os.path.dirname(os.path.abspath(__file__))
    return json.load(open(os.path.join(here, "system_assumptions.json")))


def server_caps(srv, scale=1.0):
    """Aggregate per-server capacities in bytes/s (shared, not per card)."""
    up = srv["uplinks"] * ffn.link_bw(srv["uplink_gen"], srv["uplink_lanes"], srv["uplink_eff"])
    return {"dram": srv["host_dram_peak_gbs"] * srv["host_dram_eff"] * 1e9 * scale,
            "up": up * scale, "down": up * scale,
            "nic_tx": srv["nic_gbs"] * 1e9 * scale, "nic_rx": srv["nic_gbs"] * 1e9 * scale}


def place(stage_n, srv):
    """RRAM chip l -> server l // rram_per_server; GPUs greedily to the server holding
    most of their stage's chips. Returns (n_servers, chip_server, gpu_dist per stage)."""
    rps, gps = int(srv["rram_per_server"]), int(srv["gpus_per_server"])
    g_tot = sum(n for _, n in stage_n)
    ns = max(math.ceil(N_LAYERS / rps), math.ceil(g_tot / gps))
    chip = [l // rps for l in range(N_LAYERS)]
    free = [gps] * ns
    dist = {}
    for st, n in sorted(stage_n, key=lambda x: -x[1]):
        cnt = [0] * ns
        for l in range(st[0], st[1] + 1):
            cnt[chip[l]] += 1
        d = [0] * ns
        for _ in range(n):
            s = max((s for s in range(ns) if free[s] > 0), key=lambda s: (cnt[s], -s))
            d[s] += 1
            free[s] -= 1
        dist[st] = [x / n for x in d]
    return ns, chip, dist


def transfers(stages, chip, dist, ns):
    """Per-token transfers: (src distribution, dst distribution, bytes)."""
    def stage_of(l):
        return next(st for st in stages if st[0] <= l <= st[1])
    pt = lambda s: [1.0 if i == s else 0.0 for i in range(ns)]
    out = []
    for l in range(N_LAYERS):
        out.append((dist[stage_of(l)], pt(chip[l]), ffn.IN_BYTES))
        nxt = stage_of(min(l + 1, N_LAYERS - 1))          # layer 39 -> LM head on the last stage
        out.append((pt(chip[l]), dist[nxt], ffn.OUT_BYTES))
    return out


def server_loads(xfers, ns):
    """Bytes per system token on each shared server resource, and cross-server fraction per transfer."""
    keys = ("dram", "up", "down", "nic_tx", "nic_rx")
    load = [dict.fromkeys(keys, 0.0) for _ in range(ns)]
    cross = []
    for src, dst, by in xfers:
        pc = 0.0
        for s in range(ns):
            for t in range(ns):
                w = src[s] * dst[t]
                if w == 0:
                    continue
                load[s]["dram"] += 2 * by * w                 # device write + device/NIC read
                load[s]["up"] += by * w
                load[t]["down"] += by * w
                if s != t:
                    pc += w
                    load[s]["down"] += by * w                 # NIC reads source host memory
                    load[t]["up"] += by * w                   # NIC writes destination host memory
                    load[t]["dram"] += 2 * by * w
                    load[s]["nic_tx"] += by * w
                    load[t]["nic_rx"] += by * w
        cross.append(pc)
    return load, cross


def operate(gpu, b, ctx, t_r, args, srv, cap_scale=1.0):
    """Operating point at <= headroom utilisation of every resource, with batch-formation
    and queue-delay terms in the per-token latency. Iterates GPU sizing <-> placement."""
    base = solve(gpu, b, ctx, t_r, args)
    stages = stages_of(args)
    caps = server_caps(srv, cap_scale)
    hop, xhop = args.hop_us * 1e-6, srv["xhop_us"] * 1e-6
    nic = srv["nic_gbs"] * 1e9 * cap_scale
    lam_svc = 1 / base["user"]
    t_q = N_LAYERS * args.queue_us * 1e-6
    gpu_cap = min(args.gpu_util, args.headroom)
    t_chip = b / base["t_cycle"]                          # chip-side throughput limit (rram/pcie)
    T, extra, res = args.headroom * t_chip, 0.0, None
    for _ in range(20):
        t_form = args.form_intervals * b / T
        lam = lam_svc + extra + t_form + t_q
        n_req = T * lam
        rows = size_stages(gpu, base["jobs"], base["t_head"], ctx, n_req, b / T, gpu_cap, args)
        ns, chip, dist = place([(r[0], r[1]) for r in rows], srv)
        xf = transfers(stages, chip, dist, ns)
        load, cross = server_loads(xf, ns)
        # token return: last-stage GPU (LM head) -> first-stage GPU (embedding), via host
        p_ret = 1 - sum(p * q for p, q in zip(dist[stages[-1]], dist[stages[0]]))
        x_hops = sum(pc * (xhop + b * by / nic) for pc, (_, _, by) in zip(cross, xf))
        t_ret = hop + p_ret * xhop
        new_extra = x_hops + t_ret
        lim = [("chip " + base["limiter"], t_chip)]
        for s in range(ns):
            for k, v in load[s].items():
                if v > 0:
                    lim.append((f"server{s} {k}", caps[k] / v))
        name, t_max = min(lim, key=lambda x: x[1])
        T_new = args.headroom * t_max
        res = dict(T=T, t_max=t_max, bottleneck=name, lam=lam, n_req=n_req, rows=rows, ns=ns,
                   chip=chip, dist=dist, load=load, cross=cross, x_hops=x_hops, t_ret=t_ret,
                   t_form=t_form, t_q=t_q, lim=lim)
        if abs(T_new - T) < 1e-9 * T and abs(new_extra - extra) < 1e-12:
            break
        T, extra = T_new, new_extra
    T = res["T"]
    res.update(B=b, base=base, user=1 / res["lam"], gpus=sum(r[1] for r in res["rows"]),
               rho_chip=T / t_chip, caps=caps,
               util={k: T / v for k, v in res["lim"]},
               host_gbs=T * sum(l["dram"] for l in res["load"]) / 1e9,
               host_gbs_flat=T * N_LAYERS * (ffn.IN_BYTES + ffn.OUT_BYTES) * 2 / 1e9,
               card_in=T * ffn.IN_BYTES / ffn.link_bw(3, args.pcie_lanes, args.link_eff),
               card_out=T * ffn.OUT_BYTES / ffn.link_bw(3, args.pcie_lanes, args.link_eff),
               slack_q_us=(1 / args.user_tps - (res["lam"] - t_q)) / N_LAYERS * 1e6)
    return res


def best_operate(gpu, ctx, t_r, args, srv, cap_scale=1.0):
    """Largest operating throughput with user >= target over hardware batches (R=4, B<=64);
    if none meets the target, the highest-user-rate point (flagged)."""
    cands = [operate(gpu, b, ctx, t_r[b], args, srv, cap_scale) for b in sorted(t_r)
             if args.analytical_sizing or (args.reuse == 4 and b <= 64)]
    ok = [r for r in cands if r["user"] >= args.user_tps]
    if ok:
        return max(ok, key=lambda r: r["T"]), True
    return max(cands, key=lambda r: r["user"]), False


def print_operate(r, met, args, srv, label=""):
    L, base = r["base"]["lat"], r["base"]
    lat = r["lam"]
    verdict = ("MEETS" if met else "MISSES") + f" {args.user_tps:g} tok/s/user"
    print(f"  -> conditional operating point{label}: B={r['B']}, {r['T']/1e3:.1f}k tok/s "
          f"({r['rho_chip']*100:.0f}% of chip limit {r['B']/base['t_cycle']/1e3:.1f}k), "
          f"{r['user']:.1f} tok/s/user, {r['n_req']:.0f} requests, {r['gpus']} GPUs, "
          f"{r['ns']} servers; bottleneck {r['bottleneck']} at {r['util'][r['bottleneck']]*100:.0f}%; {verdict}")
    print(f"     latency {lat*1e3:.2f} ms = gpu {L['gpu']*1e3:.2f} + rram {L['rram']*1e3:.2f} + link {L['link']*1e3:.2f}"
          f" + hops {L['hops']*1e3:.2f} + cross-server {r['x_hops']*1e3:.2f} + token return {r['t_ret']*1e3:.3f}"
          f" + batch formation {r['t_form']*1e3:.3f} + queue {r['t_q']*1e3:.2f} (assumed {args.queue_us:g} us/layer)")
    rho = r["rho_chip"]
    md1 = rho / (2 * (1 - rho)) * base["t_cycle"] if rho < 1 else math.inf
    print(f"     queue slack: target still met with up to {r['slack_q_us']:.1f} us queue delay per layer visit "
          f"(reference only: an open M/D/1 queue at {rho*100:.0f}% would wait {md1*1e6:.0f} us per visit, so the "
          f"verdict needs a fixed micro-batch circulation, not independent arrivals)")
    if not met:
        need = 1 / args.user_tps
        comp = {"rram": L["rram"], "gpu": L["gpu"], "link": L["link"], "hops": L["hops"] + r["x_hops"] + r["t_ret"]}
        print(f"     shortfall {args.user_tps - r['user']:.1f} tok/s/user ({(lat - need)*1e3:.2f} ms over "
              f"{need*1e3:.2f} ms); largest term {max(comp, key=comp.get)}")
    caps = r["caps"]
    for s in range(r["ns"]):
        ld = r["load"][s]
        g = sum(round(d[s] * n) for (st, n, *_), d in zip(r["rows"], [r["dist"][x[0]] for x in r["rows"]]))
        c = sum(1 for x in r["chip"] if x == s)
        print(f"     server{s}: {g} GPU + {c} RRAM; host DRAM {r['T']*ld['dram']/1e9:.1f}/{caps['dram']/1e9:.0f} GB/s, "
              f"uplink up {r['T']*ld['up']/1e9:.1f} / down {r['T']*ld['down']/1e9:.1f} of {caps['up']/1e9:.0f} GB/s, "
              f"NIC tx {r['T']*ld['nic_tx']/1e9:.2f} / rx {r['T']*ld['nic_rx']/1e9:.2f} of {caps['nic_tx']/1e9:.0f} GB/s")
    print(f"     host-memory bounce {r['host_gbs']:.0f} GB/s total ({r['host_gbs_flat']:.0f} GB/s without cross-server "
          f"double bounce); per RRAM card PCIe in {r['card_in']*100:.0f}% / out {r['card_out']*100:.0f}% busy")
    for st, n, n_cap, n_thr, w, kv, busy, _ in r["rows"]:
        print(f"     stage L{st[0]}-{st[1]}: {n} GPU (capacity {n_cap}, throughput {n_thr}), busy {busy*100:.0f}%")


def sensitivity(gpu, ctx, t_r, args, srv):
    print(f"=== sensitivity at {ctx//1024}K (one step on the two least-known inputs) ===")
    print("  case                            B   sys tok/s  user tok/s  GPUs  bottleneck            util  max host DRAM util")
    cases = [("baseline", {}, 1.0), ("host bandwidth x0.5", {}, 0.5), ("host bandwidth x1.5", {}, 1.5),
             ("hop 5 us, cross-server 5 us", {"hop_us": 5, "xhop_us": 5}, 1.0),
             ("hop 20 us, cross-server 20 us", {"hop_us": 20, "xhop_us": 20}, 1.0)]
    for name, ov, sc in cases:
        a = argparse.Namespace(**vars(args))
        s2 = dict(srv)
        if "hop_us" in ov:
            a.hop_us = ov["hop_us"]
            s2["xhop_us"] = ov["xhop_us"]
        r, met = best_operate(gpu, ctx, t_r, a, s2, sc)
        dram = max(r["util"][k] for k in r["util"] if k.endswith("dram"))
        print(f"  {name:30s}{r['B']:3d}  {r['T']/1e3:8.1f}k  {r['user']:9.1f}{'' if met else '*'}  {r['gpus']:4d}  "
              f"{r['bottleneck']:20s} {r['util'][r['bottleneck']]*100:4.0f}%  {dram*100:5.1f}%")
    print("  (* = target missed; best user rate shown)\n")


def generic_table(gpu, args, ctx=32768, b=20):
    """Assumed GPU-side per-layer costs for the generic presets (R10b stays deferred)."""
    A = load_assumptions()["generic"]
    here = os.path.dirname(os.path.abspath(__file__))
    models = json.load(open(os.path.join(here, "models.json")))
    cap = A["chip_capacity_gb"] * 1e9
    print(f"=== generic models: ASSUMED GPU-side cost per layer visit, B={b}, ctx {ctx//1024}K, {args.gpu} "
          f"(all UNVERIFIED assumptions; system_assumptions.json) ===")
    print("  model               class        layers  attn W  KV/pos   KV/req  attn job  EP c  EP red  K3 proj  t_other")
    print("                                           MB/lyr  KiB/lyr  GB@ctx  us/lyr          us/lyr  us/lyr   us/lyr")
    v41 = sum(gpu.layer_job(l, b, ctx) for l in range(N_LAYERS)) / N_LAYERS
    print(f"  {'deepseek-v4.1-flash':19s} {'(modelled)':11s} {N_LAYERS:6d}  {P_ATTN*args.attn_w_bytes/1e6:6.0f}  "
          f"{'-':>7s}  {sum(stage_kv_per_request(st, ctx) for st in DEFAULT_STAGES)/1e9:6.2f}  {v41*1e6:8.0f}  "
          f"{1:4d}  {0:6.0f}  {0:7.0f}  {v41*1e6:7.0f}")
    for key, cls in A["model_class"].items():
        m = models.get(key)
        if m is None:
            continue
        c = A["classes"][cls]
        hdim = m["hidden"]
        layers = (m["layers_moe"] or 0) + (m["layers_dense"] or 0)
        w = c["attn_h2"] * hdim * hdim * args.attn_w_bytes
        if c["topk"]:
            kv_read = c["full_frac"] * (min(ctx, c["topk"]) * c["kv_b"] + ctx * c["idx_b"])
        else:
            kv_read = c["full_frac"] * ctx * c["kv_b"]
        kv_read += (1 - c["full_frac"]) * 2 * c["state_b"]          # linear-attention state read + write
        kv_hold = c["full_frac"] * ctx * (c["kv_b"] + c["idx_b"]) + (1 - c["full_frac"]) * c["state_b"]
        t_attn = (w + b * kv_read) / gpu.bw + gpu.launch
        # EP chip count from the largest FP4 layer (routed region for latent MoE)
        hid_r = m.get("expert_proj_dim") or hdim
        p_layer = 3 * hid_r * (m["moe_inter"] or 0) * (m["n_routed"] or 0)
        p_layer = max(p_layer, 3 * hdim * (m["dense_inter"] or 0))
        ep = max(1, math.ceil(p_layer * A["fp4_bytes_per_weight"] / cap))
        t_ep = 0.0 if ep == 1 else (ep * b * hid_r * A["ep_partial_bytes"]) / gpu.bw + gpu.launch
        t_k3 = 0.0
        if m.get("expert_proj_dim"):
            t_k3 = 2 * hdim * m["expert_proj_dim"] * A["k3_proj_bytes"] / gpu.bw + 2 * gpu.launch
        tot = t_attn + t_ep + t_k3
        print(f"  {key:19s} {cls:11s} {layers:6d}  {w/1e6:6.0f}  {c['kv_b']*c['full_frac']/1024:7.2f}  "
              f"{kv_hold*layers/1e9:6.2f}  {t_attn*1e6:8.0f}  {ep:4d}  {t_ep*1e6:6.0f}  {t_k3*1e6:7.0f}  {tot*1e6:7.0f}")
    print("  attn job = (attention weights + B x KV/state bytes read) / effective GPU bandwidth + launch; "
          "EP red = GPU FP32 sum of c chip partials; K3 proj = 7168<->3584 BF16 projections + RMSNorm (2 launches).")
    print("  model_fit.py uses t_other = 100 us per logical layer; these rows are the assumed replacement, not a measured cost.\n")


def check(gpu, args, srv, rng=None):
    """R2 regression: a slow link must cap T_sys and GPU sizing must follow it."""
    b, ctx, t_r = 16, 8192, 200e-6
    base = solve(gpu, b, ctx, t_r, args)
    assert base["limiter"] == "rram" and base["t_sys"] == b / t_r, base["limiter"]
    slow = argparse.Namespace(**vars(args))
    slow.link_eff = args.link_eff * 0.01
    r = solve(gpu, b, ctx, t_r, slow)
    t_out = b * ffn.OUT_BYTES / ffn.link_bw(3, slow.pcie_lanes, slow.link_eff)
    assert r["limiter"] == "pcie-out" and abs(r["t_sys"] - b / t_out) < 1e-9 * r["t_sys"]
    assert r["t_sys"] < base["t_sys"] and r["gpus"] <= base["gpus"]
    assert abs(r["n_req"] - r["t_sys"] / r["user"]) < 1e-9 * r["n_req"]
    print("PASS: system throughput = min(compute, PCIe in, PCIe out); N_req = T_sys x latency")

    # R10/R11: conditional operating point is self-consistent.
    eps = 1e-9
    r = operate(gpu, 20, ctx, 262e-6, args, srv)
    T, lam = r["T"], r["lam"]
    assert abs(r["n_req"] - T * lam) < eps * r["n_req"] and abs(r["user"] - 1 / lam) < eps * r["user"]
    parts = 1 / r["base"]["user"] + r["x_hops"] + r["t_ret"] + r["t_form"] + r["t_q"]
    assert abs(lam - parts) < eps * lam, (lam, parts)
    assert abs(r["t_form"] - args.form_intervals * 20 / T) < eps * r["t_form"] + 1e-15
    assert all(u <= args.headroom + eps for u in r["util"].values())
    assert abs(r["util"][r["bottleneck"]] - args.headroom) < eps
    assert r["rho_chip"] <= args.headroom + eps
    assert r["card_in"] <= args.headroom + eps and r["card_out"] <= args.headroom + eps
    gcap = min(args.gpu_util, args.headroom)
    for st, n, n_cap, n_thr, w, kv, busy, occ in r["rows"]:
        assert busy <= gcap + eps and abs(busy - occ * T / 20 / n) < eps
        assert n_cap == math.inf or n * (gpu.mem - w * 1e9) >= r["n_req"] * kv * 2**20 * (1 - eps)
    assert r["gpus"] == sum(x[1] for x in r["rows"]) <= r["ns"] * srv["gpus_per_server"]
    assert len(r["chip"]) == N_LAYERS and max(r["chip"]) < r["ns"]
    for d in r["dist"].values():
        assert abs(sum(d) - 1) < eps
    # link load: host traffic = flat bounce + one extra bounce per cross-server transfer
    xf = transfers(stages_of(args), r["chip"], r["dist"], r["ns"])
    extra = T * sum(2 * by * pc for pc, (_, _, by) in zip(r["cross"], xf)) / 1e9
    assert abs(r["host_gbs"] - (r["host_gbs_flat"] + extra)) < 1e-6 * r["host_gbs"]
    assert abs(r["host_gbs_flat"] - T * N_LAYERS * (ffn.IN_BYTES + ffn.OUT_BYTES) * 2 / 1e9) < 1e-9 * r["host_gbs_flat"]

    # Shared host bandwidth is one aggregate pool per server, not a per-card allowance.
    one = dict(srv, gpus_per_server=64, rram_per_server=N_LAYERS, host_dram_peak_gbs=50.0, host_dram_eff=1.0)
    r1 = operate(gpu, 20, ctx, 262e-6, args, one)
    per_tok = N_LAYERS * (ffn.IN_BYTES + ffn.OUT_BYTES) * 2
    assert r1["ns"] == 1 and r1["bottleneck"] == "server0 dram" and max(r1["cross"]) == 0
    assert abs(r1["T"] - args.headroom * 50e9 / per_tok) < eps * r1["T"]
    two = dict(one, rram_per_server=N_LAYERS // 2, gpus_per_server=32)
    r2 = operate(gpu, 20, ctx, 262e-6, args, two)
    assert r2["ns"] == 2 and r2["T"] > r1["T"]           # two pools carry more than one

    # Queue term: assumed per-layer delay adds linearly; the reported slack exactly meets the target.
    q = argparse.Namespace(**vars(args))
    q.queue_us = r["slack_q_us"]
    rq = operate(gpu, 20, ctx, 262e-6, q, srv)
    assert abs(rq["user"] - args.user_tps) < 1e-6 * args.user_tps
    # Headroom 1, no formation/queue, unlimited single server: reduces to the service-time bound.
    h = argparse.Namespace(**vars(args))
    h.headroom, h.form_intervals, h.queue_us = 1.0, 0.0, 0.0
    big = dict(one, host_dram_peak_gbs=1e6)
    rh = operate(gpu, 20, ctx, 262e-6, h, big)
    assert abs(rh["T"] - rh["base"]["t_sys"]) < eps * rh["T"] and rh["x_hops"] == 0
    assert abs(rh["lam"] - (1 / rh["base"]["user"] + args.hop_us * 1e-6)) < eps * rh["lam"]
    print("PASS: operating point consistent (T x latency = requests, utilisation <= headroom, GPU busy, "
          "link load incl. cross-server bounce); shared host bandwidth is per server; queue/formation terms additive")


def parse_ctx(s):
    out = []
    for x in s.split(","):
        x = x.strip().lower()
        out.append(int(x[:-1]) * 1024 if x.endswith("k") else int(x))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu", default="rtx5090")
    ap.add_argument("--gpu-set", action="append", default=[],
                    help="override a preset field, e.g. --gpu-set mem_gb=48")
    ap.add_argument("--ctx", default="8k,32k,128k,256k")
    ap.add_argument("--user-tps", type=float, default=45)
    # RRAM chip
    ap.add_argument("--reuse", type=int, default=4)
    ap.add_argument("--analytical-sizing", action="store_true",
                    help="allow sizing operating points outside hardware R=4/B<=64")
    ap.add_argument("--freq", type=float, default=1e9)
    ap.add_argument("--rram-lat", type=int, default=1)
    ap.add_argument("--overhead", type=float, default=ffn.OVERHEAD)
    ap.add_argument("--step-edge", type=float, default=ffn.STEP_EDGE)
    ap.add_argument("--cold-start", action="store_true")
    ap.add_argument("--timing-profile", choices=("auto", "legacy", "overlap"), default="auto")
    ap.add_argument("--pcie-lanes", type=int, default=4)
    ap.add_argument("--link-eff", type=float, default=0.8)
    # GPU side
    ap.add_argument("--gpu-bw-eff", type=float, default=0.8)
    ap.add_argument("--gpu-compute-eff", type=float, default=0.5)
    ap.add_argument("--gpu-util", type=float, default=0.85, help="max busy fraction per GPU")
    ap.add_argument("--gpu-reserve-gb", type=float, default=2.0)
    ap.add_argument("--gpu-launch-us", type=float, default=15)
    ap.add_argument("--hop-us", type=float, default=10,
                    help="one-way GPU<->RRAM hop latency (host bounce if no GPUDirect RDMA)")
    ap.add_argument("--attn-w-bytes", type=float, default=1.0, help="FP8 attention weights")
    ap.add_argument("--head-bytes", type=float, default=2.0, help="BF16 LM head")
    ap.add_argument("--proj-prec", default="fp8")
    ap.add_argument("--index-prec", default="fp8")
    ap.add_argument("--attn-prec", default="bf16")
    ap.add_argument("--single-stage", action="store_true",
                    help="every GPU holds all 40 layers (no stage split)")
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1)
    # server arrangement, utilisation headroom and latency assumptions (R10/R11)
    ap.add_argument("--server-preset", default="rtx5090_4u", help="entry in system_assumptions.json 'server'")
    ap.add_argument("--server-set", action="append", default=[],
                    help="override a server field, e.g. --server-set host_dram_eff=0.3")
    ap.add_argument("--headroom", type=float, default=0.8,
                    help="max utilisation of every resource at the operating point (assumed queueing headroom)")
    ap.add_argument("--form-intervals", type=float, default=1.0,
                    help="batch-formation delay per token, in micro-batch issue intervals B/T")
    ap.add_argument("--queue-us", type=float, default=0.0,
                    help="assumed queue delay per layer visit (us); not a proven bound")
    ap.add_argument("--no-server", action="store_true", help="skip the conditional server operating point")
    ap.add_argument("--sensitivity", action="store_true",
                    help="one +/- step on host bandwidth and hop latency at the largest --ctx")
    ap.add_argument("--generic", action="store_true",
                    help="print the assumed GPU-side cost table for the generic model presets")
    ap.add_argument("--check", action="store_true", help="run regression checks and exit")
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    presets = json.load(open(os.path.join(here, "gpus.json")))
    spec = dict(presets[args.gpu])
    for kv in args.gpu_set:
        k, v = kv.split("=", 1)
        spec[k] = float(v)
    gpu = Gpu(spec, args)
    rng = random.Random(args.seed)
    srv = dict(load_assumptions()["server"][args.server_preset])
    for kv in args.server_set:
        k, v = kv.split("=", 1)
        srv[k] = float(v)
    if args.check:
        check(gpu, args, srv, rng)
        return

    print(f"GPU {args.gpu}: {spec['mem_gb']} GB, {spec['bw_gbs']} GB/s, "
          f"FP8 {spec['fp8_tflops']} / BF16 {spec['bf16_tflops']} TFLOPS dense "
          f"(eff bw {args.gpu_bw_eff}, compute {args.gpu_compute_eff}); "
          f"GPUDirect RDMA: {spec.get('gpudirect_rdma')}")
    print(f"Attention weights {P_ATTN/1e6:.1f} M params/layer "
          f"({P_ATTN*args.attn_w_bytes*N_LAYERS/1e9:.2f} GB for 40 layers), "
          f"LM head {P_HEAD/1e6:.0f} M params")
    print(f"RRAM: R={args.reuse}, {args.freq/1e9:.1f} GHz, read latency {args.rram_lat} cyc, "
          f"PCIe Gen3 x{args.pcie_lanes}; hop {args.hop_us} us; target {args.user_tps} tok/s/user")
    print("tok/s, latency and request counts are service-time bounds with zero queueing "
          "(T_sys = B / max(t_rram, t_pcie_in, t_pcie_out); latency = sum of service times)\n")
    print("Hardware operating points require R=4 and B<=64; larger rows are analytical sizing.\n")

    batches = [4, 8, 12, 16, 20, 24, 32, 40, 48, 64, 96, 128, 192, 256]
    cost = ffn.effective_overhead(args.overhead, args.rram_lat, args.timing_profile)
    t_r = {b: ffn.simulate(b, args.reuse, args.freq, cost,
                           args.trials, rng, args.step_edge, args.cold_start, args.timing_profile)[0] for b in batches}

    for ctx in parse_ctx(args.ctx):
        print(f"=== context {ctx//1024}K ===")
        print("    B  t_rram(us)  sys tok/s  user tok/s   reqs   GPUs  "
              "lat/token ms: gpu  rram  link  hops  limit")
        best = None
        for b in batches:
            r = solve(gpu, b, ctx, t_r[b], args)
            supported = args.reuse == 4 and b <= 64
            mark = "" if supported else "  [analytical sizing]"
            if (supported or args.analytical_sizing) and r["user"] >= args.user_tps and (best is None or r["t_sys"] > best["t_sys"]):
                best = r
            L = r["lat"]
            print(f"  {b:3d}  {r['t_r']*1e6:9.1f}  {r['t_sys']/1e3:8.1f}k  {r['user']:10.1f}  "
                  f"{r['n_req']:5.0f}  {r['gpus']:5d}  "
                  f"{L['gpu']*1e3:16.2f}  {L['rram']*1e3:4.2f}  {L['link']*1e3:4.2f}  "
                  f"{L['hops']*1e3:4.2f}  {r['limiter']}{mark}")
        if best:
            print(f"  -> best at >= {args.user_tps:g} tok/s/user (service-time bound, zero queueing): B={best['B']}, "
                  f"{best['t_sys']/1e3:.1f}k tok/s, {best['user']:.1f} tok/s/user, "
                  f"{best['n_req']:.0f} requests, {best['gpus']} GPUs, "
                  + (f"GPU<->RRAM traffic {best['host_gbs']/2:.0f} GB/s (P2P)"
                     if spec.get("gpudirect_rdma") else
                     f"host-memory bounce traffic {best['host_gbs']:.0f} GB/s (no GPUDirect RDMA)"))
            for st, n, n_cap, n_thr, w, kv, _, _ in best["stages"]:
                print(f"     stage L{st[0]}-{st[1]}: {n} GPU (capacity needs {n_cap}, "
                      f"throughput needs {n_thr}); weights {w:.2f} GB, KV {kv:.1f} MiB/request")
        else:
            print(f"  -> no batch size reaches {args.user_tps:g} tok/s/user")
        if not args.no_server:
            r, met = best_operate(gpu, ctx, t_r, args, srv)
            print_operate(r, met, args, srv)
            fp4 = argparse.Namespace(**vars(args))
            fp4.attn_w_bytes, fp4.proj_prec = 0.53, "fp4"
            r4, met4 = best_operate(Gpu(spec, fp4), ctx, t_r, fp4, srv)
            print(f"     optional FP4 attention projections (quality NOT validated): B={r4['B']}, "
                  f"{r4['T']/1e3:.1f}k tok/s, {r4['user']:.1f} tok/s/user, {r4['gpus']} GPUs, {r4['ns']} servers"
                  + ("" if met4 else " (target missed)"))
        print()
    if not args.no_server:
        print(f"Server assumptions ({args.server_preset}): {srv['source']}")
        print(f"Operating-point assumptions: every resource <= {args.headroom*100:.0f}% utilised (assumed headroom, "
              f"not a queue bound); batch formation {args.form_intervals:g} x B/T per token; queue {args.queue_us:g} us "
              f"per layer visit. Verdicts are conditional on these assumptions.")
        print("Engram: not in the pinned V4.1-Flash config; baseline assumption is GPU/host side (zero chip cost). "
              "Accepted baseline (user 2026-10-07).\n")
    if args.sensitivity:
        sensitivity(gpu, parse_ctx(args.ctx)[-1], t_r, args, srv)
    if args.generic:
        generic_table(gpu, args)


if __name__ == "__main__":
    main()
