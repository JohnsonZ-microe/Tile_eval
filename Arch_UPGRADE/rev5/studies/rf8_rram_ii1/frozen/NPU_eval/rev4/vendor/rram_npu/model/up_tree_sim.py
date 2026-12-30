#!/usr/bin/env python3
"""Bounded cycle-level timing model of the UP (gather) tree of the RRAM FFN chip (see docs/data_bus.md §5-§8).

What is modelled (one core_clk domain, all numbers in cycles):
  tiles (64) -> L1 nodes (16) -> L2 nodes (4) -> hub.  Tile t sits under L1 t//4 and L2 t//16 (assumed numbering).
  - Up phit = 128 b (16 B). A tile emits one 1-phit beat per cycle while it holds a credit.
  - Every link has wire pipeline stages S (tile->L1 1, L1->L2 2, L2->hub 4; §7.2 CH/PAR_STAGES) and a per-child input
    FIFO at the receiver (L1 6, L2 8, hub 4 x 12 entries). One credit per FIFO entry; credits return over the same S.
    Timing convention: a beat launched in cycle c can be popped at the receiver from c+S+3; a pop in cycle c gives the
    sender its credit back in c+S+1. Round trip = 2S+4 = 6/8/12 cycles = exactly the FIFO depths, so a link can stream.
  - Node uncontended latency 3 cycles (input FIFO write, arbiter, gearbox/output register).
  - Packet-held round-robin arbiter over 4 children (grant held until `last`; no bubble between packets).
  - Never-wait 2:1 gearbox: packs 2 consecutive beats of the granted packet into one output beat (rewrites nphit), sends a
    lone `last` beat half full, and may read 2 FIFO entries per cycle (needed for 2 phits/cycle out at L1).
  - Hub: drains one 512 b beat per cycle, round-robin over its 4 inputs, packet-held.
Scenarios:
  (i)   H_UP gather, n_tok 1..4, all 64 tiles inject at t=0: first/last beat at the hub vs serialization lower bound.
  (ii)  H emission: the h assembler emits H flits (32 BF16, D order: idx-major lane-minor, idx 0..71) as soon as the
        covering tile slices (tile t holds h columns 36t..36t+35) have fully arrived, at most 1 down flit per cycle.
        Last-H emission and arrival at tiles (+12 down latency) vs the bound last-slice + 72*n_tok + 12.
  (iii) Y drain: hub issues DRAIN per token (12-cycle down latency), each tile sends a 10-phit Y_UP on receipt; egress has
        2 x 10 KB token buffers -> at most 2 tokens outstanding; the next DRAIN is issued when a buffer is reserved.
  (iv)  H_UP gather while 2 Y_UP tokens are outstanding (worst case allowed by the 2 egress buffers), with the tile
        sending its queued packets in order or giving H_UP priority over not-yet-started Y_UP.
NOT modelled: this is a bounded timing model of the up tree only. It is NOT a sequencer/lockstep proof. The down path is
a fixed 12-cycle latency (no X/CTRL/CMD contention), STATUS packets are absent, and SwiGLU/quantizer latency is 0.

Usage: python3 model/up_tree_sim.py [--ntok 1,2,3,4] [--batch 20] [--egress-dma 0] [--hmap linear|rr]
Generic: --model PRESET [--visit routed|shared|dense], or --hidden H --inter I,
         with --partial-y bf16|fp32 and optional --wdtype FORMAT.
Generic drains reserve the existing two 10 KiB buffers, capture 64 packets per
segment, and wait for segment DMA before reuse. Default stdout stays unchanged.
"""
import argparse
import math
from collections import deque

import ffn_perf as ffn

TILES = 64
INTER = 2304
H_PER_TILE = INTER // TILES        # 36 h columns per tile
H_BLOCKS = INTER // 32             # 72 H flits per token
PHIT_B = 16
Y_PHITS = 80 * 2 // PHIT_B         # 10
DOWN_LAT = 12                      # hub -> tile, §7.4
GU_CYC, D_CYC = 1530, 765

# (wire stages, receiver FIFO depth) per link level, §7.2
TILE_L1 = (1, 6)
L1_L2 = (2, 8)
L2_HUB = (4, 12)


def h_up_phits(n_tok):
    return -(-72 * n_tok // PHIT_B)


def cdiv(a, b):
    return -(-a // b)


def shape_geometry(hidden=5120, inter=2304, wdtype="fp4", partial_y="bf16"):
    """Per-virtual-pass geometry; stored words exclude the assumed extra-sweep fill/drain timing.

    Existing tile-major column ownership is retained. A segment is the same
    local column range at all tiles, gathered into <=10 KiB and DMA-scattered
    into the token's output. Buffer sizes and tree credits are unchanged.
    """
    if hidden <= 0 or hidden > 8192 or hidden % 32 or inter <= 0:
        raise ValueError("hidden must be 32-aligned in 32..8192; inter must be positive")
    if partial_y not in ("bf16", "fp32"):
        raise ValueError("partial_y must be bf16 or fp32")
    iv = ffn.vinter(inter)
    wb, sb, blk = ffn.WFORMATS[wdtype]
    scale = ffn.ScalePerWeight(sb, blk)
    gu, d = ffn.pass_words(hidden, iv, wb, scale)
    cols = cdiv(hidden, TILES)
    sweep_cols = 64 if blk == 128 and cols > 80 else 80
    element = 2 if partial_y == "bf16" else 4
    segcols = 10240 // (TILES * element)
    segments = []
    for start in range(0, cols, segcols):
        end = min(cols, start + segcols)
        tile_payloads = [max(0, min(end, hidden - tile * cols) - start) * element
                         for tile in range(TILES)]
        # Even a tile with no valid columns sends one LAST phit so that the
        # segment always completes after exactly 64 packets.
        tile_phits = [max(1, cdiv(payload, PHIT_B)) for payload in tile_payloads]
        payload = (end - start) * element
        segments.append(dict(first_col=start, end_col=end, tile_payload=payload,
                             phits=max(tile_phits), tile_payloads=tile_payloads,
                             tile_phits=tile_phits, padded_bytes=TILES * payload,
                             wire_bytes=sum(tile_phits) * PHIT_B,
                             root_wire_bytes=lower_bound(tile_phits) * 64,
                             dma_bytes=sum(tile_payloads),
                             dma_pieces=[dict(tile=tile, offset=(tile * cols + start) * element,
                                              length=tile_payloads[tile])
                                         for tile in range(TILES) if tile_payloads[tile]]))
    if len(segments) > 4:
        raise ValueError("Y_UP's 2-bit segment field permits at most four segments")
    return dict(hidden=hidden, inter=inter, iv=iv, vsplit=ffn.vsplit(inter),
                wdtype=wdtype, partial_y=partial_y, element_bytes=element,
                gu_cols=2 * cdiv(iv, TILES), gu_colgroups=cdiv(2 * cdiv(iv, TILES), 32 // wb),
                h_cols=cols, h_per_tile=cdiv(iv, TILES), h_blocks=cdiv(iv, 32),
                x_flits=cdiv(hidden, 64), xs_flits=cdiv(cdiv(hidden, 32), 64),
                gu_words=gu, d_words=d, d_sweeps=cdiv(cols, 80),
                d_sweep_cols=[min(sweep_cols, cols - start) for start in range(0, cols, sweep_cols)],
                d_colgroups=[cdiv(min(sweep_cols, cols - start), 32 // wb)
                             for start in range(0, cols, sweep_cols)],
                y_segments=segments, output_bytes=hidden * element,
                reserved_buffers=2 if hidden * element > 10240 else 1)


def geometry_from_args(a):
    """Model shapes use derived visits, so latent/shared widths cannot leak across visits."""
    hidden, inter, wdtype = 5120, 2304, a.wdtype or "fp4"
    if a.model:
        m = ffn.load_models()[a.model]
        if a.visit == "dense" or (not m["n_routed"] and a.visit is None):
            candidates = [p for k, _, p in ffn.layer_presets(m) if k == "dense"]
            if not candidates:
                raise ValueError("this model has no dense layer")
            preset = candidates[0]
        elif not m["n_routed"]:
            raise ValueError("this dense model has no routed/shared visit")
        elif m.get("expert_proj_dim"):
            visits = dict(ffn.visit_presets(m))
            preset = visits[a.visit or "routed"]
        elif a.visit == "shared":
            if not m["n_shared"]:
                raise ValueError("this model has no shared expert")
            preset = dict(m, n_routed=0, top_k=0,
                          shared_inter=m["n_shared"] * (m["shared_inter"] or m["moe_inter"]),
                          n_shared=1, expert_proj_dim=None, _visit_class="shared")
        else:
            preset = m
        ffn.configure(preset)
        hidden, inter = ffn.HIDDEN, ffn.INTER
        wdtype = a.wdtype or ffn.FORMATS[ffn.ACTIVE_CLASS]
    elif a.visit:
        raise ValueError("--visit requires --model")
    return shape_geometry(a.hidden if a.hidden is not None else hidden,
                          a.inter if a.inter is not None else inter, wdtype, a.partial_y)


def add_geometry_args(ap):
    ap.add_argument("--model", default=None, help="models.json preset; default retains legacy V4.1 output")
    ap.add_argument("--visit", choices=("routed", "shared", "dense"), default=None)
    ap.add_argument("--hidden", type=int, default=None)
    ap.add_argument("--inter", type=int, default=None, help="full expert I; split into <=2304 virtual experts")
    ap.add_argument("--wdtype", choices=sorted(ffn.WFORMATS), default=None)
    ap.add_argument("--partial-y", choices=("bf16", "fp32"), default="bf16", help="EP partial-output geometry")


def generic_requested(a):
    return bool(a.model or a.visit or a.hidden is not None or a.inter is not None
                or a.wdtype or a.partial_y != "bf16")


def lower_bound(phits):
    """Sum each tile packet's rounded root beats; an int means a uniform payload."""
    counts = [phits] * TILES if isinstance(phits, int) else phits
    return sum(cdiv(cdiv(n, 2), 2) for n in counts)


class Link:
    """Sender credit counter + wire pipeline + receiver input FIFO (one per child port)."""
    __slots__ = ("S", "depth", "credits", "cred_q", "fifo")

    def __init__(self, stages, depth):
        self.S, self.depth, self.credits = stages, depth, depth
        self.cred_q = deque()
        self.fifo = deque()          # (poppable_from_cycle, beat)

    def can_send(self, c):
        q = self.cred_q
        while q and q[0] <= c:
            q.popleft()
            self.credits += 1
        return self.credits > 0

    def send(self, c, beat):
        self.credits -= 1
        self.fifo.append((c + self.S + 3, beat))
        assert len(self.fifo) <= self.depth, "FIFO overflow (credit bug)"

    def head(self, c):
        f = self.fifo
        return f[0][1] if f and f[0][0] <= c else None

    def pop(self, c):
        self.cred_q.append(c + self.S + 1)
        return self.fifo.popleft()[1]


class Node:
    """L1/L2 tree node up path: 4 input FIFOs, packet-held RR, never-wait 2:1 gearbox, credit-gated output."""
    __slots__ = ("inp", "out", "grant", "rr", "hold")

    def __init__(self, inputs, out):
        self.inp, self.out, self.grant, self.rr, self.hold = inputs, out, None, 0, None

    def step(self, c):
        if not self.out.can_send(c):
            return
        if self.grant is None:
            for i in range(4):
                k = (self.rr + i) & 3
                if self.inp[k].head(c) is not None:
                    self.grant = k
                    break
            else:
                return
        link = self.inp[self.grant]
        beats = [self.hold] if self.hold else []
        while len(beats) < 2 and not (beats and beats[-1][2]) and link.head(c) is not None:
            beats.append(link.pop(c))
        if not beats:
            return
        if len(beats) == 2 or beats[-1][2]:
            last = beats[-1][2]
            self.out.send(c, (beats[0][0], sum(b[1] for b in beats), last))
            self.hold = None
            if last:
                self.rr, self.grant = (self.grant + 1) & 3, None
        else:
            self.hold = beats[0]       # first half of a pair; wait for the packet's next beat


class Tree:
    def __init__(self, sink, stage_y=None):
        self.sink = sink                                   # sink(cycle, packet) on the last beat of a packet
        self.stage_y = stage_y  # optional RF admission after shared-slot reservation
        self.t_links = [Link(*TILE_L1) for _ in range(TILES)]
        self.m_links = [Link(*L1_L2) for _ in range(16)]
        self.h_links = [Link(*L2_HUB) for _ in range(4)]
        self.l1 = [Node(self.t_links[4 * j:4 * j + 4], self.m_links[j]) for j in range(16)]
        self.l2 = [Node(self.m_links[4 * q:4 * q + 4], self.h_links[q]) for q in range(4)]
        self.tq = [deque() for _ in range(TILES)]          # per tile: [ready_cycle, pkt, phits_left]
        self.slice_slots = [[None, None] for _ in range(TILES)]
        self.h_slot = [None for _ in range(TILES)]  # M22: dedicated 288 B GU capture
        self.hub_grant, self.hub_rr = None, 0
        self.hub_beats = 0
        self.first_hub = None

    def assert_tile_bounds(self, t):
        """Two H captures, two Y bank-backed descriptors and two STATUS registers.

        H always owns payload storage. Only an unlaunched Y may be unstaged;
        its y bank remains owned until the descriptor is read again.
        """
        q = self.tq[t]
        data = [entry for entry in q if entry[1][0] in ('H', 'Y')]
        assert sum(entry[1][0] == 'H' for entry in data) <= 2
        assert sum(entry[1][0] == 'Y' for entry in data) <= 2
        assert len(data) <= 4, 'up-path pending descriptor bound exceeded'
        assert sum(entry[1][0] == 'S' for entry in q) <= 2
        assert len(q) <= 6
        assert all(entry[3] * PHIT_B <= 288 for entry in data), 'slice exceeds 288 B'
        slots = [entry for entry in self.slice_slots[t] if entry is not None]
        assert len(slots) <= 2
        staged_bytes = sum(entry[3] * PHIT_B for entry in slots)
        assert staged_bytes <= 576, 'two shared slice slots exceeded'
        dedicated = self.h_slot[t]
        assert dedicated is None or (dedicated[1][0] == 'H' and dedicated[3] * PHIT_B <= 288)
        all_slots = slots + ([dedicated] if dedicated is not None else [])
        assert len(all_slots) <= 3
        assert sum(entry[3] * PHIT_B for entry in all_slots) <= 864
        assert sum(entry[2] < entry[3] for entry in data) <= 1, 'two leaf packets started'
        assert all(any(entry is slot for slot in all_slots)
                   for entry in data if entry[1][0] == 'H'), 'GU H capture has no slot'

    def stage_slices(self, t, cycle=None):
        q = self.tq[t]
        data = [entry for entry in q if entry[1][0] in ('H', 'Y')]
        hs = [entry for entry in data if entry[1][0] == 'H']
        old_shared = self.slice_slots[t]
        old_dedicated = self.h_slot[t]
        dedicated = self.h_slot[t]
        if dedicated is None or not any(dedicated is entry for entry in hs):
            # Existing H captures retain their physical slot through LAST.
            incoming = [entry for entry in hs if not any(entry is old for old in old_shared)]
            dedicated = incoming[0] if incoming else None
        self.h_slot[t] = dedicated
        selected = [entry if entry is not None and entry is not dedicated
                    and any(entry is live for live in data)
                    and (entry[1][0] == 'H' or entry[2] < entry[3]) else None
                    for entry in old_shared]
        for entry in hs:
            if entry is not dedicated and not any(entry is slot for slot in selected):
                assert None in selected, 'GU H capture has no reserved payload slot'
                selected[selected.index(None)] = entry
        for entry in data:
            if None not in selected:
                break
            if entry[1][0] == 'Y' and not any(entry is slot for slot in selected):
                retained = any(entry is old for old in old_shared)
                if not retained and self.stage_y is not None and (cycle is None or entry[0] > cycle):
                    continue
                slot = selected.index(None)
                selected[slot] = entry
                self.slice_slots[t] = selected  # reserve before the actual RF read
                if not retained and self.stage_y is not None and not self.stage_y(cycle, t, entry[1]):
                    selected[slot] = None
        for index, old in enumerate(old_shared):
            if old is not None and old[2] < old[3] and any(old is entry for entry in q):
                assert selected[index] is old, 'started slice changed its physical slot'
        if old_dedicated is not None and old_dedicated[2] < old_dedicated[3] and any(old_dedicated is entry for entry in q):
            assert dedicated is old_dedicated
        self.slice_slots[t] = selected
        self.assert_tile_bounds(t)

    def enqueue(self, t, ready, pkt, phits, front=False):
        e = [ready, pkt, phits, phits]
        q = self.tq[t]
        if front and q and q[0][2] < q[0][3]:              # head already started: go right behind it
            q.insert(1, e)
        elif front:
            q.appendleft(e)
        else:
            q.append(e)
        self.stage_slices(t)

    def step(self, c):
        # hub drain: one 512b beat per cycle, RR over 4 inputs, packet-held
        if self.hub_grant is None:
            for i in range(4):
                k = (self.hub_rr + i) & 3
                if self.h_links[k].head(c) is not None:
                    self.hub_grant = k
                    break
        if self.hub_grant is not None:
            link = self.h_links[self.hub_grant]
            if link.head(c) is not None:
                pkt, _, last = link.pop(c)
                self.hub_beats += 1
                if self.first_hub is None:
                    self.first_hub = c
                if last:
                    self.hub_rr, self.hub_grant = (self.hub_grant + 1) & 3, None
                    self.sink(c, pkt)
        for n in self.l2:
            n.step(c)
        for n in self.l1:
            n.step(c)
        for t in range(TILES):
            self.stage_slices(t, c)
            q = self.tq[t]
            if q and q[0][0] <= c and self.t_links[t].can_send(c):
                e = q[0]
                if e[1][0] in ('H', 'Y'):
                    if e is not self.h_slot[t] and not any(e is slot for slot in self.slice_slots[t]):
                        continue  # bank-backed Y waits for slot/read arbitration
                e[2] -= 1
                self.t_links[t].send(c, (e[1], 1, e[2] == 0))
                if e[2] == 0:
                    q.popleft()


def h_gather(n_tok, y_ahead=0, h_first=False, geometry=None):
    """All tiles get one H_UP packet at t0 (t0 = 0, or 1 when y_ahead Y_UP packets were queued at cycle 0 so the first
    one has started). Returns (first hub beat, per-tile last-beat cycle of H_UP), both relative to t0."""
    done = {}

    def sink(c, pkt):
        if pkt[0] == "H":
            done[pkt[1]] = c
    tr = Tree(sink)
    t0 = 1 if y_ahead else 0
    h_phits = cdiv(2 * geometry["h_per_tile"] * n_tok, PHIT_B) if geometry else h_up_phits(n_tok)
    y_phits = geometry["y_segments"][0]["tile_phits"] if geometry else [Y_PHITS] * TILES
    if geometry and y_ahead > 2 // geometry["reserved_buffers"]:
        raise ValueError("queued Y tokens exceed the existing two-buffer reservation limit")
    for t in range(TILES):
        for k in range(y_ahead):
            tr.enqueue(t, 0, ("Y", t, k), y_phits[t])
    c = 0
    while len(done) < TILES:
        if c == t0:
            for t in range(TILES):
                tr.enqueue(t, t0, ("H", t), h_phits, front=h_first)
        tr.step(c)
        c += 1
        assert c < 100000
    return tr.first_hub - t0, [done[t] - t0 for t in range(TILES)]


def slice_tile(s, hmap):
    """Tile that holds h slice s (columns 36s..36s+35). 'linear': tile s. 'rr': uncontended hub arrival order."""
    if hmap == "linear":
        return s
    return 16 * (s % 4) + 4 * ((s // 4) % 4) + s // 16


def h_emit(tile_done, n_tok, hmap="linear", geometry=None):
    """Hub H emission cycles, D order (idx-major, lane-minor), <= 1 flit/cycle; slice usable 1 cycle after its last beat."""
    ready = [tile_done[slice_tile(s, hmap)] + 1 for s in range(TILES)]
    out, t = [], -1
    per_tile = geometry["h_per_tile"] if geometry else H_PER_TILE
    blocks = geometry["h_blocks"] if geometry else H_BLOCKS
    for j in range(blocks):
        r = max(ready[s] for s in range(32 * j // per_tile, (32 * j + 31) // per_tile + 1))
        for _ in range(n_tok):
            t = max(t + 1, r)
            out.append(t)
    return out


def y_drain(batch, egress_dma=0, tile_lat=1, geometry=None, details=None):
    """Returns per-token completion cycles (last of 64 Y_UP packets drained at the hub); DRAIN(0) issued at cycle 0."""
    if geometry is not None:
        return segmented_y_drain(batch, geometry, egress_dma, tile_lat, details)
    cnt = [0] * batch
    done = [None] * batch
    release = []

    def sink(c, pkt):
        k = pkt[2]
        cnt[k] += 1
        if cnt[k] == TILES:
            done[k] = c
            release.append(c + 1 + egress_dma)
    tr = Tree(sink)
    free, nxt, last_issue, c = 2, 0, -1, 0
    while done[-1] is None:
        while release and release[0] <= c:
            release.pop(0)
            free += 1
        if free and nxt < batch and c > last_issue:       # reserve a buffer, issue DRAIN (1 down flit/cycle)
            free -= 1
            for t in range(TILES):
                tr.enqueue(t, c + DOWN_LAT + tile_lat, ("Y", t, nxt), Y_PHITS)
            nxt, last_issue = nxt + 1, c
        tr.step(c)
        c += 1
        assert c < 10 ** 6
    return done


def segmented_y_drain(batch, geometry, egress_dma=0, tile_lat=1, details=None):
    """One active segment/token; reuse waits for DMA, count exactly 64 packets/segment.

    Large tokens reserve both buffers until the final segment DMA finishes.
    egress_dma is either a delay per segment or callable(segment)->cycles.
    Final token capture releases tile ownership; DMA retains its own metadata.
    """
    segments = geometry["y_segments"]
    reserve = geometry["reserved_buffers"]
    done = [None] * batch
    counts = [[0] * len(segments) for _ in range(batch)]
    ready, releases = deque(), deque()
    segment_done, dma_done, issues = [], [], []
    free, nxt, cycle = 2, 0, 0
    dma_available = 0
    state = dict(buffer_wait_cycles=0, max_reserved=0, packet_count=0)

    def sink(c, pkt):
        nonlocal dma_available
        token, segment = pkt[2], pkt[3]
        counts[token][segment] += 1
        state["packet_count"] += 1
        assert counts[token][segment] <= TILES
        if counts[token][segment] == TILES:
            segment_done.append((token, segment, c))
            delay = egress_dma(segments[segment]) if callable(egress_dma) else egress_dma
            # A callable represents physical segment bytes on one shared DMA
            # direction. Serialize these transfers; independent capture-delay
            # integers retain the legacy egress_dma scenario semantics.
            dma_start = max(c + 1, dma_available) if callable(egress_dma) else c + 1
            completion = dma_start + delay
            if callable(egress_dma):
                dma_available = completion
            dma_done.append((token, segment, completion))
            if segment + 1 == len(segments):
                done[token] = c
                releases.append((completion, reserve))
            else:
                ready.append((completion, token, segment + 1))
    tr = Tree(sink)
    while done[-1] is None:
        while releases and releases[0][0] <= cycle:
            _, buffers = releases.popleft()
            free += buffers
        assert 0 <= free <= 2, "egress reservation overflow"
        if ready and ready[0][0] <= cycle:
            _, token, segment = ready.popleft()
        elif free >= reserve and nxt < batch:
            free -= reserve
            token, segment = nxt, 0
            nxt += 1
            state["max_reserved"] = max(state["max_reserved"], 2 - free)
        else:
            token = None
            if nxt < batch and free < reserve:
                state["buffer_wait_cycles"] += 1
        if token is not None:
            issues.append((token, segment, cycle))
            for tile in range(TILES):
                tr.enqueue(tile, cycle + DOWN_LAT + tile_lat,
                           ("Y", tile, token, segment), segments[segment]["tile_phits"][tile])
        tr.step(cycle)
        cycle += 1
        assert cycle < 10 ** 7, "bounded drain timeout"
    assert all(all(c == TILES for c in row) for row in counts)
    if details is not None:
        details.update(state, segment_done=segment_done, dma_done=dma_done, issues=issues,
                       final_dma=max(c for _, _, c in dma_done),
                       segment_count=len(segments), packet_counts=counts)
    return done


def generic_main(a, g):
    ntoks = [int(x) for x in a.ntok.split(",")]
    if a.batch < 1 or any(n < 1 or n > 4 for n in ntoks):
        raise ValueError("batch must be positive; n_tok must be in 1..4")
    if a.freq <= 0 or a.link_gbs <= 0 or a.egress_dma < 0 or a.tile_lat < 0:
        raise ValueError("frequency/link bandwidth must be positive; latencies must be nonnegative")
    print("up_tree_sim: BOUNDED timing model of the up tree only. NOT a sequencer/lockstep proof.")
    print(f"Shape H={g['hidden']}, I={g['inter']} -> I_v={g['iv']} x {g['vsplit']}; {g['wdtype']}; "
          f"EP partial y={g['partial_y']}; fixed {DOWN_LAT}-cycle down latency, unchanged 6/8/12 credits.")
    print(f"GU {g['gu_words']} stored-word cycles; D {g['d_words']} stored-word cycles; "
          f"D sweeps {g['d_sweeps']} columns {g['d_sweep_cols']} (assumed extra MAC fill/drain cost:8 cycles per extra sweep).")
    print(f"X/XS flits {g['x_flits']}/{g['xs_flits']}; H_UP/tile/token {2*g['h_per_tile']} B; "
          f"H flits/token {g['h_blocks']}; Y columns/tile {g['h_cols']}.")
    print("H gather/emission: n_tok / tile phits / root LB / last slice / last H at tile / fits D stored-word gap")
    for n in ntoks:
        _, done = h_gather(n, geometry=g)
        emit = h_emit(done, n, a.hmap, g)
        phits = cdiv(2 * g["h_per_tile"] * n, PHIT_B)
        print(f"  {n} / {phits} / {lower_bound(phits)} / {max(done)} / "
              f"{emit[-1]+DOWN_LAT} / {'yes' if emit[-1]+DOWN_LAT < g['d_words'] else 'NO'}")
    print(f"Y segments ({g['output_bytes']} B/token), reserve {g['reserved_buffers']} of existing 2 x 10240 B buffers:")
    for i, seg in enumerate(g["y_segments"]):
        print(f"  segment {i}: local cols [{seg['first_col']},{seg['end_col']}), "
              f"valid payload {min(seg['tile_payloads'])}..{max(seg['tile_payloads'])} B/tile, "
              f"{min(seg['tile_phits'])}..{max(seg['tile_phits'])} phits, {TILES} packets, "
              f"root LB {lower_bound(seg['tile_phits'])}; padded grid / leaf wire / root wire / logical DMA "
              f"{seg['padded_bytes']}/{seg['wire_bytes']}/{seg['root_wire_bytes']}/{seg['dma_bytes']} B")
    for name, dma in (("explicit DMA delay", a.egress_dma),
                      ("PCIe-paced", lambda seg: math.ceil(seg["dma_bytes"] / (a.link_gbs * 1e9) * a.freq))):
        details = {}
        done = y_drain(a.batch, dma, a.tile_lat, g, details)
        lb = sum(lower_bound(seg["tile_phits"]) for seg in g["y_segments"])
        h = max(1, a.batch // 2)
        steady = (done[-1] - done[h - 1]) / max(1, a.batch - h)
        print(f"  {name}: B={a.batch}, first/final capture {done[0]}/{done[-1]}, "
              f"final DMA {details['final_dma']}, steady {steady:.1f} cyc/token, root LB {lb}; "
              f"packets {details['packet_count']}, buffer-wait {details['buffer_wait_cycles']} cycles")
    ahead = 2 // g["reserved_buffers"]
    print(f"H contention: {ahead} Y token(s)' first segment queued per tile (buffer reservation limit)")
    for n in ntoks:
        values = []
        for ya, hf in ((0, False), (ahead, False), (ahead, True)):
            _, done = h_gather(n, ya, hf, g)
            values.append(h_emit(done, n, a.hmap, g)[-1] + DOWN_LAT)
        print(f"  n_tok={n}: last H at tile no-Y / Y-ahead / H-first = {values}")
    print("Not modelled: X/CTRL down contention, ingress reads, RRAM latency, activation latency, or full pass scheduling.")


def main():
    ap = argparse.ArgumentParser()
    add_geometry_args(ap)
    ap.add_argument("--ntok", default="1,2,3,4", help="comma list of tokens per pass for the H scenarios")
    ap.add_argument("--batch", type=int, default=20, help="tokens drained in the Y scenario")
    ap.add_argument("--egress-dma", type=int, default=0,
                    help="cycles from token complete to buffer free (0 = tree-paced; ~3250 = PCIe Gen3 x4 paced)")
    ap.add_argument("--tile-lat", type=int, default=1, help="DRAIN receipt -> first Y_UP beat (cycles)")
    ap.add_argument("--hmap", choices=["linear", "rr"], default="linear",
                    help="h-slice -> tile map for (ii); 'rr' = slices in uncontended hub arrival order")
    ap.add_argument("--freq", type=float, default=1e9)
    ap.add_argument("--link-gbs", type=float, default=3.15)
    a = ap.parse_args()
    if generic_requested(a):
        try:
            generic_main(a, geometry_from_args(a))
        except (ValueError, KeyError) as exc:
            ap.error(str(exc))
        return
    ntoks = [int(x) for x in a.ntok.split(",")]

    print("up_tree_sim: BOUNDED timing model of the up (gather) tree only. NOT a sequencer/lockstep proof.")
    print("Down path = fixed %d-cycle latency (no X/CTRL contention); SwiGLU/quantizer latency = 0; STATUS absent." % DOWN_LAT)
    print("Time origin t=0: cycle in which every tile may launch its first beat (H: h slices ready at every tile; Y: DRAIN(0) issued).\n")

    print("(i)+(ii) H_UP gather, all 64 tiles at t=0; H emission in D order (hmap=%s)" % a.hmap)
    print(" n_tok phits | root LB | 1st beat  last beat  sim/LB | last H emit  last H @tile  bound(+72n+12)  in D gap(%d)?"
          % D_CYC)
    res = {}
    for n in ntoks:
        first, done = h_gather(n)
        last = max(done)
        lb = lower_bound(h_up_phits(n))
        em = h_emit(done, n, a.hmap)
        bound = last + 72 * n + DOWN_LAT
        res[n] = (last, em[-1])
        print(f"   {n}    {h_up_phits(n):3d}  |  {lb:4d}   |  {first:4d}     {last:4d}    {last/lb:5.2f} |"
              f"    {em[-1]:4d}         {em[-1]+DOWN_LAT:4d}           {bound:4d}          "
              f"{'yes' if em[-1] + DOWN_LAT < D_CYC else 'NO'}")
    if a.hmap == "linear" and 4 in res:
        _, done = h_gather(4)
        em = h_emit(done, 4, "rr")
        print(f"   n_tok=4 with --hmap rr (h columns assigned in hub arrival order): last H emit {em[-1]}, "
              f"@tile {em[-1]+DOWN_LAT}")

    print(f"\n(iii) Y drain, B={a.batch}, 2 egress buffers, DRAIN latency {DOWN_LAT}, tile latency {a.tile_lat}, "
          f"egress buffer freed {a.egress_dma} cycles after token complete")
    done = y_drain(a.batch, a.egress_dma, a.tile_lat)
    h = a.batch // 2
    ss = (done[-1] - done[h - 1]) / (a.batch - h)
    lb = lower_bound(Y_PHITS)
    print(f"  token 0 complete {done[0]}, token {a.batch-1} complete {done[-1]} (total from DRAIN(0)); "
          f"steady state {ss:.1f} cycles/token vs serialization LB {lb} ({ss/lb:.2f}x); "
          f"LB total {lb*a.batch}")

    print("\n(iv) H_UP gather at t=0 with 2 Y_UP tokens queued at every tile since t=-1 (max allowed by 2 egress buffers)")
    print(" n_tok | last H slice: no Y / Y ahead / H first | last H @tile: Y ahead / H first  (D gap %d)" % D_CYC)
    for n in ntoks:
        lasts, ats = [], []
        for ya, hf in ((0, False), (2, False), (2, True)):
            _, d = h_gather(n, y_ahead=ya, h_first=hf)
            lasts.append(max(d))
            ats.append(h_emit(d, n, a.hmap)[-1] + DOWN_LAT)
        print(f"   {n}   |        {lasts[0]:4d} / {lasts[1]:4d} / {lasts[2]:4d}          |"
              f"        {ats[1]:4d} / {ats[2]:4d}")
    print("  'Y ahead' = tile sends packets in arrival order; 'H first' = tile puts H_UP ahead of Y_UP it has not started.")


if __name__ == "__main__":
    main()
