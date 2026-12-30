#!/usr/bin/env python3
"""On-chip data-bus traffic and timing check for the RRAM FFN chip.

Dataflow per expert pass (V4.1 legacy default; see docs/data_bus.md):
  GU phase  : every tile streams its gate/up slice (36+36 columns x 5120 k) and
              needs the pass's x (n_tok tokens x 5120 FP8 + per-32 UE8M0 scales) -> x is BROADCAST.
  SwiGLU    : each tile produces h for its own 36 intermediate columns.
  all-gather: every tile needs all 2304 h values -> tiles send 36*n_tok BF16 UP
              to the hub, the hub re-packs and BROADCASTs them.
  D phase   : every tile streams its down slice (80 output columns x 2304 k)
              and accumulates finished y columns locally (no reduction).
  drain     : at step end each tile sends 80 BF16 y values per token UP.
RRAM port order: GU(0) GU(1) D(0) GU(2) D(1) ... (after GU(p) comes D(p-1), then GU(p+1)), so h(p) is
all-gathered during D(p-1); only the pipeline start (GU(0)->GU(1)) has no D gap.

Up-tree numbers here are SERIALIZATION LOWER BOUNDS (per-width packet rounding, hub drains one 512b beat/cycle).
Link/arbitration/repacking completion comes from model/up_tree_sim.py, which the x prefix check also uses for the
H emission schedule.

Usage: python3 model/noc_check.py [--reuse 4] [--batch 20] [--ntok 4,1] [--sync-up 11] [--bcast-bytes 64] [--up-bytes 64]
Generic: --model PRESET [--visit routed|shared|dense], or --hidden H --inter I,
         with --partial-y bf16|fp32 and optional --wdtype FORMAT.
The generic x prefix read-order check covers FP4; other formats report packet
and column-sweep geometry. All default stdout stays byte-identical.
"""
import argparse
import os
import sys
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ffn_perf
import up_tree_sim  # noqa: E402  (same directory; stdlib only)

H = 5120
INTER = 2304
TILES = 64
GU_COLS = 2 * INTER // TILES        # 72 (36 gate + 36 up)
D_COLS = H // TILES                 # 80
WORD_K, WORD_C = 32, 8              # one 1024-bit word = 32 k x 8 columns of FP4
SCALE_EVERY = 16                    # one scale word per 16 weight words
FLIT = 64                           # down flit payload (B)
# x per token (V4.1 reference act_quant: per-32 UE8M0): 5120 FP8 + 160 one-byte scales = 5280 B of content.
# On the down bus: 80 X flits (64 FP8 each) + 3 XS flits (64 scales each, last one 32 valid) = 83 x 64 B = 5312 B.
X_CONTENT = H + H // 32
X_FLITS = H // FLIT                 # 80
XS_FLITS = -(-(H // 32) // FLIT)    # 3
X_BUS = (X_FLITS + XS_FLITS) * FLIT
H_FLITS = INTER // 32               # 72 H flits (32 BF16) per token
H_BYTES = INTER * 2                 # BF16 h, per token (= 72 x 64 B, no padding)
H_UP_B = INTER // TILES * 2         # 72 B per tile per token
Y_BYTES = D_COLS * 2                # BF16 y per tile per token (160 B)
CMD_BYTES = 64                      # legacy display; generic GU+D uses two phase CMDs
D_GAP_NOTE = "D(p-1)"


def cdiv(a, b):
    return -(-a // b)


def words(k, cols):
    w = (k // WORD_K) * (cols // WORD_C)
    return w + w // SCALE_EVERY


def up_rounding(payload, phit, up_bytes):
    """Per-width rounding: tile 1 phit/beat, L1 gearbox 2:1 (never waits), L2 2:1, hub drains up_bytes/cycle."""
    phits = max(1, cdiv(payload, phit))
    l1 = cdiv(phits, 2)
    l2 = cdiv(l1, 2)
    root = TILES * l2 * cdiv(4 * phit, up_bytes)
    return phits, l1, l2, root


# ---------------------------------------------------------------- x prefix / prefill check
def gu_seq(gu, geometry=None):
    """RRAM read sequence of one GU phase: scale word, then 16 weight words, repeated. Weight word w is k-block w//9
    (k-outer, 9 column groups inner), so x idx (64 k) = w//18. Entry: None (scale word) or (idx, last word of idx)."""
    if geometry is not None:
        if geometry["wdtype"] != "fp4":
            raise ValueError("the generic x prefix read-order model is scoped to FP4/UE8M0/32")
        groups = geometry["gu_colgroups"]
        nweights = cdiv(geometry["hidden"], WORD_K) * groups
        seq = []
        for first in range(0, nweights, SCALE_EVERY):
            seq.append(None)
            for w in range(first, min(first + SCALE_EVERY, nweights)):
                seq.append((w // (2 * groups), (w + 1) % (2 * groups) == 0 or w + 1 == nweights))
        assert len(seq) == gu
        return seq
    seq = []
    for k in range(gu):
        if k % (SCALE_EVERY + 1) == 0:
            seq.append(None)
        else:
            w = SCALE_EVERY * (k // (SCALE_EVERY + 1)) + k % (SCALE_EVERY + 1) - 1
            seq.append((w // 18, w % 18 == 17))
    return seq


def first_read(i, geometry=None):
    """Read index (relative to GU start) of the first weight word that uses x idx i."""
    w = (2 * geometry["gu_colgroups"] if geometry else 18) * i
    return w + w // SCALE_EVERY + 1


def pass_entries(n, geometry=None):
    """Send order inside a pass: for g in 0..2: XS(g) lanes 0..n-1, then X idx 32g..min(32g+31,79) idx-major lane-minor."""
    e = []
    xs = geometry["xs_flits"] if geometry else XS_FLITS
    x = geometry["x_flits"] if geometry else X_FLITS
    for g in range(xs):
        e += [("XS", g, l) for l in range(n)]
        e += [("X", i, l) for i in range(32 * g, min(32 * g + 32, x)) for l in range(n)]
    return e


def prefix_needed(n, w_resume, lat, geometry=None):
    """Analytic: entries of pass p+1 that must be at the tile at GU(p+1) start (t=0) if X is fully starved in [0, w_resume)
    and then sent 1/cycle (arrives lat cycles later, poppable 1 cycle after). Pops are in order, <= 1/cycle, and an entry
    must be popped by the cycle before the first read that uses it."""
    ent = pass_entries(n, geometry)
    need = [first_read(a if k == "X" else 32 * a, geometry) for k, a, _ in ent]
    pd = [0] * len(ent)
    nxt = 10 ** 9
    for j in range(len(ent) - 1, -1, -1):
        pd[j] = nxt = min(need[j] - 1, nxt - 1)
    # entry j >= P is sent at w_resume + (j - P) and poppable lat + 1 later; it must be poppable by pd[j]
    for p in range(len(ent) + 1):
        if all(j - p + w_resume + lat + 1 <= pd[j] for j in range(p, len(ent))):
            return p


def x_sim(n, h_block, gu, d, fifo=128, lat=12, sync_up=11, strict_scale=False, t_gu0=200, geometry=None):
    """Small cycle model of the x path for GU(0) GU(1) D(0) GU(2). Hub x streamer sends <= 1 X/XS per cycle when it holds
    a credit and no H flit is emitted that cycle; flit poppable at the tile lat+1 cycles later; tile pops <= 1 entry per
    cycle into double-buffered X staging (per lane, by idx parity) and the per-lane scale register; one sync[0] credit per
    pop, usable at the hub sync_up cycles later. Scale bytes are captured with each staged X entry (scale register free
    once a group's last X is staged) unless strict_scale (free only after the group's last use).
    h_block(inj) -> set of hub cycles carrying H for the burst whose slices are ready at cycle inj."""
    seq = gu_seq(gu, geometry)
    ent = [(p,) + e for p in range(3) for e in pass_entries(n, geometry)]
    xs = geometry["xs_flits"] if geometry else XS_FLITS
    x = geometry["x_flits"] if geometry else X_FLITS
    grp_last = [min(32 * g + 31, x - 1) for g in range(xs)]
    credits, cred_q, fq = fifo, deque(), deque()
    blocked, sent = set(), 0
    xbuf, sreg = {}, [None] * n
    phases = [("GU", 0), ("GU", 1), ("D", 0), ("GU", 2)]
    ph, start, k = 0, t_gu0, 0
    st = {"start": {}, "end": {}, "stall": {0: 0, 1: 0, 2: 0}, "fifo_min": {}, "deliv": {}, "h_last": {}}
    c = 0
    while ph < len(phases):
        while cred_q and cred_q[0] <= c:
            cred_q.popleft()
            credits += 1
        if c not in blocked and credits and sent < len(ent):
            fq.append((c + lat + 1, ent[sent]))
            sent += 1
            credits -= 1
        if c == start and phases[ph][0] == "GU":                        # entries of this pass at the tile (FIFO + staged)
            p = phases[ph][1]
            st["deliv"][p] = sum(1 for t, e in fq if t <= c and e[0] == p) \
                + sum(1 for v in xbuf.values() if v and v[0] == p) + sum(1 for v in sreg if v and v[0] == p)
        if fq and fq[0][0] <= c:                                         # tile pop (<= 1 per cycle)
            p, kind, a, l = fq[0][1]
            ok = xbuf.get((l, a & 1)) is None if kind == "X" else sreg[l] is None
            if ok:
                fq.popleft()
                cred_q.append(c + sync_up)
                if kind == "X":
                    xbuf[(l, a & 1)] = (p, a, c + 1)
                    if not strict_scale and a in grp_last:
                        sreg[l] = None
                else:
                    sreg[l] = (p, a, c + 1)
        kind, p = phases[ph]
        if c >= start:
            if c == start:
                st["start"][(kind, p)] = c
            if kind == "GU":
                nf = sum(1 for t, _ in fq if t <= c)
                st["fifo_min"][p] = min(st["fifo_min"].get(p, 10 ** 9), nf)
                item = seq[k]
                adv = True
                if item is not None:
                    i, lastw = item
                    adv = all((lambda v: v is not None and v[0] == p and v[1] == i and v[2] <= c)(xbuf.get((l, i & 1)))
                              for l in range(n))
                    if adv and strict_scale:
                        adv = all(sreg[l] is not None and sreg[l][0] == p and sreg[l][1] == i // 32 and sreg[l][2] <= c
                                  for l in range(n))
                    if adv and lastw:
                        for l in range(n):
                            xbuf[(l, i & 1)] = None
                            if strict_scale and i in grp_last:
                                sreg[l] = None
                if adv:
                    k += 1
                else:
                    st["stall"][p] += 1
                done = k == gu
            else:
                k += 1
                done = k == d
            if done:
                st["end"][(kind, p)] = c
                if kind == "GU":
                    blk = h_block(c + 1)
                    blocked |= blk
                    st["h_last"][p] = max(blk) - c              # last H emit, relative to first cycle after GU(p)
                ph, start, k = ph + 1, c + 1, 0
        c += 1
        assert c < 1000000, "bounded x-prefix timeout"
    return st


def generic_main(a, g):
    """Generic packet and prefix geometry; legacy default remains byte-identical."""
    r, gu, d = a.reuse, g["gu_words"], g["d_words"]
    ntoks = [int(x) for x in a.ntok.split(",")] if a.ntok else sorted({r, 1}, reverse=True)
    if a.batch < 1 or any(n < 1 or n > 4 for n in ntoks):
        raise ValueError("batch must be positive; n_tok must be in 1..4")
    print("noc_check: generic geometry; root numbers are SERIALIZATION LOWER BOUNDS, not a lockstep proof.")
    print(f"Shape H={g['hidden']}, I={g['inter']} -> I_v={g['iv']} x {g['vsplit']}; {g['wdtype']}; "
          f"EP partial y={g['partial_y']}; GU {gu}, D {d} stored-word cycles.")
    print(f"GU {g['gu_cols']} columns/tile, {g['gu_colgroups']} word-column groups; "
          f"D {g['h_cols']} columns/tile, {g['d_sweeps']} sweeps {g['d_sweep_cols']}, "
          f"word-column groups {g['d_colgroups']}; accepted intrinsic {ffn_perf.OVERHEAD} cycles/logical pass, "
          f"extra sweep fill/drain {ffn_perf.SWEEP_OVERHEAD} cycles (timing only).")
    x_bus = r * (g["x_flits"] + g["xs_flits"]) * FLIT
    x_content = r * (g["hidden"] + cdiv(g["hidden"], 32))
    h = r * g["iv"] * 2
    print(f"Broadcast R={r}: x {x_bus} B = {r} x ({g['x_flits']} X + {g['xs_flits']} XS) x 64 B, "
          f"content {x_content} B, padding {x_bus-x_content} B, {x_bus/gu:.2f} B/cycle over GU.")
    command_bytes = 2 * CMD_BYTES
    print(f"h {h} B = {r} x {g['h_blocks']} H flits x 64 B; CMD {command_bytes} B (GU+D); "
          f"GU averaged demand {(x_bus+h+command_bytes)/gu:.2f} B/cycle.")
    print("Packets: payload B / leaf phits / L1 beats / L2 beats / root LB cycles (per-packet rounding)")
    for n in range(1, 5):
        pay = 2 * g["h_per_tile"] * n
        values = up_rounding(pay, a.leaf_bytes, a.up_bytes)
        print(f"  H_UP n_tok={n}: {pay} / " + " / ".join(str(x) for x in values))
    root_y = 0
    for i, seg in enumerate(g["y_segments"]):
        packets = [up_rounding(payload, a.leaf_bytes, a.up_bytes) for payload in seg["tile_payloads"]]
        segment_root = sum(values[-1] // TILES for values in packets)
        root_y += segment_root
        print(f"  Y_UP segment={i} local cols [{seg['first_col']},{seg['end_col']}): "
              f"payload {min(seg['tile_payloads'])}..{max(seg['tile_payloads'])} B; "
              + " / ".join(f"{min(p[j] for p in packets)}..{max(p[j] for p in packets)}"
                           for j in range(3))
              + f" / root LB sum {segment_root}; exactly 64 packets; padded grid / leaf wire / root wire / logical DMA "
              f"{seg['padded_bytes']}/{sum(p[0] for p in packets)*a.leaf_bytes}/"
              f"{segment_root*a.up_bytes}/{seg['dma_bytes']} B")
    t_pcie = a.batch * g["output_bytes"] / (a.link_gbs * 1e9) * a.freq
    print(f"Y drain B={a.batch}: {g['output_bytes']} B/token, {len(g['y_segments'])} segments/token; "
          f"reserve {g['reserved_buffers']} of 2 x 10240 B buffers, tree LB {a.batch*root_y} cycles "
          f"vs PCIe payload {t_pcie:.0f} cycles (segment handshake/reuse costs require up_tree_sim).")
    if g["wdtype"] != "fp4":
        print("x prefix check skipped: generic read-order/staging model is scoped to FP4/UE8M0/32.")
        return
    groups = g["gu_colgroups"]
    print(f"x prefix: FP4 scale-first, one scale word then <=16 weight words; k-block outer, {groups} groups inner;")
    print(f"  X idx i first weight read = {2*groups}i+floor({2*groups}i/16)+1; "
          f"FIFO {a.fifo} entries, fixed credit RTT {a.sync_up+a.tree_lat+1} cycles.")
    print(" n_tok model | prefix needed / delivered@GU1 / stallGU1 / Hlast@tile / delivered@GU2 / stallGU2")
    ahead = 2 // g["reserved_buffers"]
    for n in ntoks:
        _, done = up_tree_sim.h_gather(n, geometry=g)
        emit = up_tree_sim.h_emit(done, n, geometry=g)
        _, dy = up_tree_sim.h_gather(n, y_ahead=ahead, geometry=g)
        emy = up_tree_sim.h_emit(dy, n, geometry=g)
        bursts = [("b2b", lambda inj, n=n: set(range(inj, inj+g["h_blocks"]*n))),
                  ("sim", lambda inj, em=emit: {inj+e for e in em}),
                  ("simY", lambda inj, em=emy: {inj+e for e in em}),
                  ("bound", lambda inj, n=n, last=max(done): set(range(inj, inj+last+g["h_blocks"]*n+1)))]
        for name, fn in bursts:
            st = x_sim(n, fn, gu, d, a.fifo, a.tree_lat, a.sync_up, geometry=g)
            prefix = prefix_needed(n, max(fn(0))+1, a.tree_lat, g)
            print(f"  {n} {name:5s} | {prefix} / {st['deliv'][1]} / {st['stall'][1]} / "
                  f"{st['h_last'][1]+a.tree_lat} / {st['deliv'][2]} / {st['stall'][2]}")
    print("Not modelled: full pass scheduler, CMD contention, activation/quantizer/ingress/RRAM latency.")


def main():
    ap = argparse.ArgumentParser()
    up_tree_sim.add_geometry_args(ap)
    ap.add_argument("--reuse", type=int, default=4)
    ap.add_argument("--freq", type=float, default=1e9)
    ap.add_argument("--bcast-bytes", type=int, default=64, help="broadcast tree width (B/cycle)")
    ap.add_argument("--up-bytes", type=int, default=64, help="gather tree root width (B/cycle)")
    ap.add_argument("--leaf-bytes", type=int, default=16, help="tile upstream port width = phit (B)")
    ap.add_argument("--tree-lat", type=int, default=12, help="hub->tile down pipeline cycles")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--link-gbs", type=float, default=3.15)
    ap.add_argument("--ntok", default=None, help="n_tok list for the x prefix check (default: reuse,1)")
    ap.add_argument("--fifo", type=int, default=128, help="x FIFO entries (shared, arrival order)")
    ap.add_argument("--sync-up", type=int, default=11,
                    help="tile pop -> credit usable at hub: tile reg 1 + wires 1+2+4 + L1 1 + L2 1 + hub reg 1")
    a = ap.parse_args()
    if up_tree_sim.generic_requested(a):
        try:
            generic_main(a, up_tree_sim.geometry_from_args(a))
        except (ValueError, KeyError) as exc:
            ap.error(str(exc))
        return
    r = a.reuse
    ntoks = [int(x) for x in a.ntok.split(",")] if a.ntok else sorted({r, 1}, reverse=True)

    gu = words(H, GU_COLS)
    d = words(INTER, D_COLS)
    print(f"Per pass (R={r}): GU {gu} cycles, D {d} cycles, pass {gu + d} cycles\n")

    x_bus, x_cont = r * X_BUS, r * X_CONTENT
    h = r * H_BYTES
    print("Broadcast (hub -> all tiles), bytes per pass:")
    print(f"  x   {x_bus:7d} on bus = {r} x ({X_FLITS} X + {XS_FLITS} XS) x {FLIT} B; content {x_cont} B "
          f"(5120 FP8 + 160 UE8M0 per token), padding {x_bus - x_cont} B   ({x_bus/gu:5.1f} B/cycle over GU)")
    print(f"  h   {h:7d}   ({r} x {H_FLITS} H flits; {h/gu:5.1f} B/cycle if spread over GU, actually a burst in {D_GAP_NOTE})")
    print(f"  cmd {CMD_BYTES:7d}")
    peak = (x_bus + h + CMD_BYTES) / gu
    print(f"  demand averaged over GU {peak:5.1f} B/cycle -> {peak/a.bcast_bytes*100:4.1f}% "
          f"of a {a.bcast_bytes*8}-bit broadcast tree")
    print(f"  average over pass       {(x_bus + h + CMD_BYTES)/(gu + d):5.1f} B/cycle\n")

    ph = a.leaf_bytes
    print(f"Up packets: phit {ph*8} b; tile 1 phit/beat, L1 out 2, L2 out 4 (never-wait gearbox: lone last beat half full);")
    print(f"hub drains one {a.up_bytes*8}b beat/cycle. Root cycles = 64 x L2 beats = SERIALIZATION LOWER BOUND "
          f"(simulated completion: model/up_tree_sim.py).")
    print("  packet      payload  phits(last valid B)  L1 beats  L2 beats  L1 node  L2 node  root LB  efficiency")
    rows = [(f"H_UP n_tok={n}", H_UP_B * n) for n in range(1, 5)] + [("Y_UP / token", Y_BYTES)]
    for name, pay in rows:
        phits, l1, l2, root = up_rounding(pay, ph, a.up_bytes)
        lastv = pay - (phits - 1) * ph
        print(f"  {name:13s} {pay:5d} B  {phits:3d} ({lastv:2d})            {l1:3d}       {l2:3d}     "
              f"{4*l1:4d}     {16*l2:4d}     {root:4d}    {TILES*pay/(root*a.up_bytes)*100:4.0f}%")
    print("  H_UP last phit: valid bytes = 72*n_tok - 16*(phits-1) (8 B when n_tok is odd), derived from n_tok in the pass CMD.\n")

    yb = a.batch * TILES * Y_BYTES
    t_drain = a.batch * up_rounding(Y_BYTES, ph, a.up_bytes)[3]
    t_pcie = a.batch * TILES * Y_BYTES / (a.link_gbs * 1e9) * a.freq
    print(f"y drain at step end (B={a.batch}): {yb/1e3:.1f} KB, >= {t_drain} cycles on-chip (lower bound) "
          f"vs {t_pcie:.0f} cycles on PCIe -> PCIe is {t_pcie/t_drain:.0f}x slower; drain is paced by egress\n")

    # ---------------- x prefix / prefill check
    lat = a.tree_lat
    rtt = a.sync_up + lat + 1
    print(f"x prefix / prefill check (R7). Shared arrival-order x FIFO of {a.fifo} entries; tile pops <= 1 entry/cycle into")
    print(f"double-buffered X staging + double-buffered scale regs (modelled as scale bytes captured with each staged X); GU reads k-block outer,")
    print(f"9 col groups inner, scale word per 16 -> X idx i first read at 18i+floor(18i/16)+1 (18-19 cycles per idx).")
    print(f"Credit RTT {rtt} cycles = SYNC up {a.sync_up} (tile reg + wire 1+2+4 + L1 + L2 + hub reg) + down {lat} + 1 pop.")
    print("H burst models: b2b = H back-to-back for 72*n_tok cycles from t=0 (reviewer); sim = up_tree_sim emission "
          "cycles (X uses gaps);")
    print("  simY = sim with 2 Y_UP tokens queued ahead of H_UP at every tile; bound = X starved until last slice + 72*n_tok.")
    print("[start]  GU(0)->GU(1) back to back. t=0 = first RRAM read of GU(1) = h(0) slices ready (SwiGLU/quantizer lat 0).")
    print("[steady] GU(1)->D(0)->GU(2): t=0 = first cycle after GU(1); h(1) burst must land in the D(0) gap of "
          f"{d} cycles.")
    print(" n_tok model | X resume  prefix  deliv@t0  FIFOmin  stall | H last@tile  in gap  deliv@GU(p+1)  stall")
    for n in ntoks:
        _, done = up_tree_sim.h_gather(n)
        em = up_tree_sim.h_emit(done, n)
        _, dy = up_tree_sim.h_gather(n, y_ahead=2)
        emy = up_tree_sim.h_emit(dy, n)
        models = [
            ("b2b", lambda inj, n=n: set(range(inj, inj + 72 * n))),
            ("sim", lambda inj, em=em: {inj + e for e in em}),
            ("simY", lambda inj, em=emy: {inj + e for e in em}),
            ("bound", lambda inj, n=n, ls=max(done): set(range(inj, inj + ls + 72 * n + 1))),
        ]
        for name, fn in models:
            st = x_sim(n, fn, gu, d, a.fifo, lat, a.sync_up)
            w = max(fn(0)) + 1
            pre = prefix_needed(n, w, lat)
            hl = st["h_last"][1] + lat
            print(f"   {n}  {name:5s} |  {w:4d}    {pre:4d}     {st['deliv'][1]:4d}     {st['fifo_min'][1]:4d}   "
                  f"{st['stall'][1]:4d} |    {hl:4d}      {'yes' if hl < d else 'NO '}      {st['deliv'][2]:4d}       "
                  f"{st['stall'][2]:4d}")
    print("  X resume = first cycle X may be sent after the burst (t=0 basis); prefix = pass-(p+1) X/XS entries that must be")
    print(f"  at the tile at t=0 if X is starved until then (analytic; compare with {a.fifo}); deliv = entries at the tile")
    print("  (FIFO + staged) at the phase start in the cycle model; stall = GU cycles lost waiting for x in GU(1)/GU(2).")
    for n in ntoks:
        st = x_sim(n, lambda inj, n=n: {inj + e for e in up_tree_sim.h_emit(up_tree_sim.h_gather(n)[1], n)},
                   gu, d, a.fifo, lat, a.sync_up, strict_scale=True)
        print(f"  strict single-buffered scale reg (n_tok={n}, sim): stall GU(1) {st['stall'][1]}, GU(2) {st['stall'][2]} "
              f"cycles (GU(2): {XS_FLITS - 1} XS-group boundaries; GU(1) adds the back-to-back pass start)")
    print("  Not modelled: Y_UP/DRAIN traffic on the down path, CMD/CTRL flits ahead of X, SwiGLU/quantizer latency,")
    print("  ingress read latency of the x streamer, RRAM_LAT; down path beyond H-vs-X priority is a fixed latency.\n")

    # alternative splits, per pass, bytes that must cross the network
    alt_k = TILES * r * (2 * INTER + H) * 4           # k-split everything: reduce FP32 partials
    alt_dk = TILES * r * H * 4                        # GU col-split, D k-split: reduce y partials
    ours = h                                          # all-gather h only
    print("Network traffic per pass, by weight-split choice (to all tiles / into reducers):")
    print(f"  k-split gate/up/down, reduce partial sums    {alt_k/1e6:6.2f} MB")
    print(f"  column-split gate/up, k-split down, reduce y  {alt_dk/1e6:6.2f} MB")
    print(f"  column-split both, all-gather h (chosen)      {ours/1e6:6.3f} MB  "
          f"({alt_dk/ours:.0f}x less than reducing y)")


if __name__ == "__main__":
    main()
