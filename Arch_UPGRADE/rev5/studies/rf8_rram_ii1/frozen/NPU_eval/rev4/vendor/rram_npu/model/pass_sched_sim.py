#!/usr/bin/env python3
"""Bounded cycle model of the software-pipelined GU/D sequencer.

Resources are explicit: one RRAM word read/cycle, one down flit/cycle,
128 continuous X credits, one arrival-order X FIFO, one tile pop/cycle,
double X/XS staging, two h/y banks, two acknowledged CTRL contexts, and
up_tree_sim.Tree for H_UP, Y_UP and context-read STATUS traffic.

All tiles receive the same broadcast and deterministic operands. Every phase
checks a vector of 64 start cycles. This is a bounded timing model, not an RTL
lockstep proof. MAC fill/drain and activation/quantization pipeline depths
are assumptions exposed on the CLI. R=4 and the 512-bit tree remain fixed.

Example: python3 model/pass_sched_sim.py --model deepseek-v4.1-flash --batch 20
         python3 model/pass_sched_sim.py --suite --output-dir /tmp/pass_sched
"""
import argparse
from collections import Counter, deque
from dataclasses import dataclass, field
import json
import heapq
from functools import lru_cache
import math
from pathlib import Path
import random

import ffn_perf as ffn
import up_tree_sim as up


@dataclass
class Pipeline:
    mac_fill: int = 4
    mac_drain: int = 4
    activation: int = 4
    quantizer: int = 4
    rram_lat: int = 1
    prefetch_words: int = None  # M19: automatically RRAM_LAT+1
    down_lat: int = 12
    sync_lat: int = 11
    context_words: int = 17  # 16 class u32 writes + one EP/output-mode u32
    tile_y_lat: int = 1
    freq: float = 1e9
    link_gbs: float = 3.15

    def __post_init__(self):
        if not 1 <= self.rram_lat <= min(4, self.mac_fill):
            raise ValueError('RRAM latency must be 1..min(4, MAC fill)')
        if self.prefetch_words is None:
            self.prefetch_words = self.rram_lat + 1
        if self.prefetch_words != self.rram_lat + 1:
            raise ValueError("M19 prefetch depth must be RRAM_LAT+1")


@dataclass
class Pass:
    pid: int
    step: int
    visit: int
    cls: str
    tokens: tuple
    geometry: dict
    expert: int
    virtual: int
    bias_words: int = 0
    bias_valid: set = field(default_factory=set)
    down_bias_nonzero: bool = False
    gu_done: int = -1
    d_done: int = -1
    h_tiles: dict = field(default_factory=dict)
    h_sent: int = 0
    h_arrived: int = 0
    h_ready: int = -1
    v_snap: tuple = ()

    @property
    def n(self):
        return len(self.tokens)

    @property
    def hbank(self):
        return self.pid & 1

    @property
    def ybank(self):
        return self.step & 1

    @property
    def key(self):
        g = self.geometry
        return (self.visit, self.cls, g['hidden'], g['iv'], g['wdtype'],
                g['partial_y'], g.get('ep_partial', False), g['vsplit'],
                self.bias_words > 0, _freeze(g.get('context_fields', {})))


def _freeze(value):
    """Make optional register fields and JSON-restored keys hashable."""
    if isinstance(value, dict):
        return tuple((key, _freeze(item)) for key, item in sorted(value.items()))
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return value



def matrix_sequence(g, phase):
    """Scale-first words in k-major GU and sweep-major D; count is checked.

    A 32-k scale word may span a sweep boundary. For 128-k scales, each
    block/column-set scale is read before row zero and retained for four rows.
    Tuple: (kind, x index, final word using that X, D sweep).
    """
    wb, sb, block = ffn.WFORMATS[g['wdtype']]
    cpw = 32 // wb
    if phase == 'GU':
        shapes = [(g['hidden'], g['gu_cols'])]
    else:
        shapes = [(g['iv'], c) for c in g['d_sweep_cols']]
    weights = []
    if block == 32:
        for sweep, (k, cols) in enumerate(shapes):
            groups = ffn.cdiv(cols, cpw)
            for row in range(ffn.cdiv(k, 32)):
                for col in range(groups):
                    last = (row & 1 and col + 1 == groups) or (row + 1 == ffn.cdiv(k, 32) and col + 1 == groups)
                    weights.append(('W', row // 2, last, sweep))
        pitch = 1024 // (cpw * sb) if sb else None
        out = []
        for i, word in enumerate(weights):
            if pitch and i % pitch == 0:
                out.append(('S', None, False, word[3]))
            out.append(word)
    else:
        out = []
        scale_cols = 1024 // sb
        for sweep, (k, cols) in enumerate(shapes):
            groups = ffn.cdiv(cols, cpw)
            rows = ffn.cdiv(k, 32)
            for first_row in range(0, rows, 4):
                for row in range(first_row, min(first_row + 4, rows)):
                    for col in range(groups):
                        if row == first_row and col * cpw % scale_cols == 0:
                            out.append(('S', None, False, sweep))
                        last = (row & 1 and col + 1 == groups) or (row + 1 == rows and col + 1 == groups)
                        out.append(('W', row // 2, last, sweep))
    assert len(out) == g['gu_words' if phase == 'GU' else 'd_words'], (g, phase, len(out))
    return out


def build_work(model, batch, steps=2, seed=1, transition=None, partial_y='bf16', passes=None, ep_partial=False):
    """Actual uniform top-k work lists. The model runs one ordinary/routed visit.

    Shared experts on ordinary visits stay in the shared class. A latent
    model's shared visit is selectable through the derived-preset argument.
    """
    rng = random.Random(seed)
    work, by_step = [], {}
    for step in range(steps):
        m = transition if transition and step & 1 else model
        if m.get('expert_proj_dim'):
            m = ffn.visit_presets(m)[0][1]
        ffn.configure(m)
        active = ffn.ACTIVE_CLASS
        formats = dict(ffn.FORMATS)
        hidden, inter = ffn.HIDDEN, ffn.INTER
        bfit = min(64, 40960 // (2 * ffn.cdiv(hidden, 64) * 4), 339968 // ffn.IN_BYTES)
        if batch > bfit:
            raise ValueError(f'batch {batch} exceeds B_max {bfit} for H={hidden}')
        shared_inter, nr, topk, ns = ffn.SHARED_INTER, ffn.N_ROUTED, ffn.TOP_K, ffn.N_SHARED
        counts = {}
        for token in range(batch):
            for expert in rng.sample(range(nr), topk):
                counts.setdefault(expert, []).append(token)
        specs = [(active, expert, tokens, inter) for expert, tokens in sorted(counts.items())]
        if ns:
            cls = 'shared' if nr or active == 'shared' else 'dense'
            specs.extend((cls, nr + s, list(range(batch)), shared_inter) for s in range(ns))
        states = []
        for cls, expert, tokens, width in specs:
            fmt = formats[cls]
            g = up.shape_geometry(hidden, width, fmt, partial_y)
            g['ep_partial'] = ep_partial or partial_y == 'fp32'
            for virtual in range(g['vsplit']):
                for first in range(0, len(tokens), 4):
                    bias = ffn.bias_words(hidden, g['iv'], m.get('expert_bias'))
                    p = Pass(len(work), step, 1 if transition and step & 1 else 0, cls,
                             tuple(tokens[first:first + 4]), g, expert, virtual, bias)
                    work.append(p)
                    states.append(p)
        if passes is not None:
            # Repeated real geometry for intrinsic short/long resource checks.
            template = states[0]
            work = work[:-len(states)]
            states = []
            for _ in range(passes):
                p = Pass(len(work), step, template.visit, template.cls, template.tokens,
                         template.geometry, template.expert, template.virtual, template.bias_words)
                work.append(p)
                states.append(p)
        by_step[step] = dict(batch=batch, geometry=states[-1].geometry, passes=states)
        by_step[step]['ranked_ids'] = [expert for expert, tokens in counts.items() for _ in tokens]
    return work, by_step


def ranked_from_passes(passes):
    """Recover non-EP routed occurrences from a normalized token worklist.

    Virtual chunks reuse each expert/token membership. Explicit ranked_ids
    are required if original headers contain additional duplicate entries.
    """
    memberships = {}
    for item in passes:
        if item.cls == 'routed':
            memberships.setdefault(item.expert, set()).update(item.tokens)
    return [expert for expert, tokens in memberships.items() for _ in tokens]


class Scheduler:
    def __init__(self, work, steps, pipeline=None, ideal_data=False, drain=True, max_cycles=10000000):
        self.work, self.steps = work, steps
        self.cfg = pipeline or Pipeline()
        if self.cfg.context_words < 17 or self.cfg.rram_lat < 1:
            raise ValueError('context needs at least 17 u32 writes; RRAM latency must be at least 1 cycle')
        self.ideal_data, self.do_drain, self.max_cycles = ideal_data, drain, max_cycles
        self.stats = Counter()
        self.prep_costs = {}
        self.prep_ready = {}
        for step, info in steps.items():
            ep = info['geometry'].get('ep_partial', False)
            if ep and 'ranked_ids' not in info:
                raise ValueError('EP step requires full delivered-header ranked_ids')
            info.setdefault('ranked_ids', ranked_from_passes(info['passes']))
            self.prep_costs[step] = ffn.worklist_prep_cost(info['ranked_ids'], ep)
        self.events = []
        self.phase_order = [('GU', 0)]
        for pid in range(1, len(work)):
            self.phase_order.extend([('GU', pid), ('D', pid - 1)])
        self.phase_order.append(('D', len(work) - 1))
        self.phase_index = 0
        self.current = None
        self.future_reads = deque()
        self.read_next = {}
        self.read_sequences = {}
        for phase, pid in self.phase_order:
            seq = matrix_sequence(work[pid].geometry, phase)
            p = work[pid]
            gu_bias, d_bias = ffn.bias_phase_words(p.geometry['hidden'], p.geometry['iv'], p.bias_words > 0)
            seq = [('B', i, False, 0) for i in (gu_bias if phase == 'GU' else d_bias)] + seq
            self.read_sequences[(phase, pid)] = seq
        self.bias_expected = {op: frozenset(w[1] for w in seq if w[0] == 'B')
                              for op, seq in self.read_sequences.items()}
        self.pending_words = deque()  # (return cycle, op, index)
        self.returned = {}
        self.cmd_pending = deque()
        self.cmd_received = {}
        self.tile_cmd = [{} for _ in range(64)]
        self.tile_h_ready = [{} for _ in range(64)]
        self.tile_context = [[None, None] for _ in range(64)]
        self.tile_x_arrivals = [{} for _ in range(64)]
        self.tile_h_owner = [[None, None] for _ in range(64)]
        self.tile_y_owner = [[None, None] for _ in range(64)]
        self.operand_checked = set()
        self.tile_skew = {}  # fault injection: (CMD/H/X/Y, tile) -> ready-cycle offset
        self.cmd_sent = set()
        self.contexts = [dict(key=None, busy=False, acknowledged=False, refs=0),
                         dict(key=None, busy=False, acknowledged=False, refs=0)]
        self.copy_queue = deque()
        self.copies_pending = {}
        self.context_packets = {}
        self.context_pending = None
        self.down_events = []
        self.event_serial = 0
        self.x_entries = deque((p.pid,) + entry for p in work for entry in self.x_order(p))
        self.x_fifo = deque()
        self.xbuf, self.sbuf = {}, {}
        self.credits, self.credit_events = 128, deque()
        self.h_banks = [None, None]
        self.phase_bias = None  # local phase context; no GU-to-D bias epoch
        self.y_banks = [None, None]
        self.valid = [set(), set()]
        self.tile_valid = [set() for _ in range(64)]
        self.drain_queue = deque()
        self.tile_y_reads = deque()  # (earliest local RF-read cycle, drain descriptor)
        self.d_commit_cycle = -1
        self.drain_active = {}
        self.egress_free = 2
        self.dma_events = deque()
        self.dma_available = 0
        self.step_capture = {}
        self.step_dma = {}
        self.up_packets = 0
        self.tree = up.Tree(self.sink, self.stage_y_read)
        self.last_y_read = [-1] * 64
        self.cycle = 0
        self.finish_compute = None
        self.first_phase = None
        self.last_h = -1
        self.h_emit_queue = deque()
        self.sync_pending = deque()

    @staticmethod
    def x_order(p):
        g = p.geometry
        for group in range(g['xs_flits']):
            for lane in range(p.n):
                yield 'XS', group, lane
            for idx in range(32 * group, min(32 * group + 32, g['x_flits'])):
                for lane in range(p.n):
                    yield 'X', idx, lane

    def packet_all(self, ready, prefix, phits):
        for tile in range(64):
            self.tree.enqueue(tile, ready, prefix + (tile,), phits[tile] if isinstance(phits, list) else phits)
        self.up_packets += 64

    def sink(self, cycle, pkt):
        self.up_packets -= 1
        if pkt[0] == 'H':
            self.work[pkt[1]].h_tiles[pkt[-1]] = cycle
        elif pkt[0] == 'S':
            ctx = pkt[1]
            self.context_packets[ctx] += 1
            if self.context_packets[ctx] == 64:
                self.contexts[ctx]['acknowledged'] = True
                self.contexts[ctx]['busy'] = False
                self.events.append(('context_ack', cycle, ctx, self.contexts[ctx]['key']))
        else:
            step, token, segment = pkt[1:4]
            state = self.drain_active[(step, token)]
            state['count'][segment] += 1
            self.stats['y_packets'] += 1
            if state['count'][segment] == 64:
                segments = self.steps[step]['geometry']['y_segments']
                seg = segments[segment]
                dma = math.ceil(seg['dma_bytes'] / (self.cfg.link_gbs * 1e9) * self.cfg.freq)
                done = max(cycle + 1, self.dma_available) + dma
                self.dma_available = done
                self.step_dma[step] = done
                if segment + 1 < len(segments):
                    self.dma_events.append((done, 'segment', step, token, segment + 1))
                else:
                    assert all((step, token) not in v for v in self.tile_valid)
                    self.steps[step].setdefault('captured', set()).add(token)
                    self.dma_events.append((done, 'free', state['reserve'], 0, 0))
                    if len(self.steps[step]['captured']) == self.steps[step]['batch']:
                        assert self.y_banks[step & 1] == step
                        self.y_banks[step & 1] = None
                        assert all(owner[step & 1] is None for owner in self.tile_y_owner)
                        self.valid[step & 1].clear()
                        self.step_capture[step] = cycle
                        self.events.append(('bank_release', cycle, step))

    def context_for(self, key):
        for i, ctx in enumerate(self.contexts):
            if ctx['key'] == key and ctx['acknowledged']:
                return i
        return None

    def prepare_commands(self):
        # Two phase commands of lookahead; each is latched before context reuse.
        for op in self.phase_order[self.phase_index:self.phase_index + 2]:
            if op in self.cmd_sent or op in self.cmd_pending:
                continue
            p = self.work[op[1]]
            ctxid = self.context_for(p.key)
            if ctxid is None:
                if any(c['key'] == p.key and c['busy'] for c in self.contexts):
                    continue
                needed = {self.work[x[1]].key for x in self.phase_order[self.phase_index:self.phase_index + 2]}
                eligible = [i for i, c in enumerate(self.contexts) if not c['busy'] and not c['refs']]
                free = min(eligible, key=lambda i: (self.contexts[i]['key'] in needed, self.contexts[i]['key'] is not None)) if eligible else None
                if free is None:
                    self.stats['context_reuse_wait'] += 1
                    continue
                ctx = self.contexts[free]
                ctx.update(key=p.key, busy=True, acknowledged=False)
                self.context_packets[free] = 0
                self.copy_queue.extend(('WRITE', free, word) for word in range(self.cfg.context_words))
                self.copy_queue.append(('READ_ACK', free, 0))
                self.stats['context_copies'] += 1
                continue
            if op[0] == 'D' and self.y_banks[p.ybank] not in (None, p.step):
                continue  # hub capture fence precedes the new-bank D broadcast
            self.contexts[ctxid]['refs'] += 1
            self.cmd_pending.append(op)
            self.copies_pending[op] = ctxid

    def h_head(self):
        while self.h_emit_queue:
            p = self.work[self.h_emit_queue[0]]
            g = p.geometry
            if p.h_sent == g['h_blocks'] * p.n:
                self.h_emit_queue.popleft()
                continue
            block = p.h_sent // p.n
            first, last = 32 * block // g['h_per_tile'], (32 * block + 31) // g['h_per_tile']
            if all(t in p.h_tiles and p.h_tiles[t] < self.cycle for t in range(first, min(last, 63) + 1)):
                return p
            return None
        return None

    def down_event(self, ready, kind, value):
        heapq.heappush(self.down_events, (ready, self.event_serial, kind, value))
        self.event_serial += 1

    def down(self):
        c, cfg = self.cycle, self.cfg
        if self.cmd_pending:
            op = self.cmd_pending.popleft()
            self.cmd_sent.add(op)
            self.down_event(c + cfg.down_lat, 'CMD', (op, self.copies_pending[op]))
            self.stats['cmd_flits'] += 1
        elif not self.ideal_data and self.h_head() is not None:
            p = self.h_head()
            p.h_sent += 1
            self.down_event(c + cfg.down_lat + cfg.quantizer, 'H', p.pid)
            self.stats['h_flits'] += 1
        elif self.copy_queue:
            item = self.copy_queue.popleft()
            self.down_event(c + cfg.down_lat, 'CTRL', item)
            self.stats['ctrl_flits'] += 1
        elif self.drain_queue:
            step, token, segment = self.drain_queue.popleft()
            self.down_event(c + cfg.down_lat, 'DRAIN', (step, token, segment))
            self.stats['drain_flits'] += 1
        elif not self.ideal_data and self.x_entries and self.credits:
            entry = self.x_entries.popleft()
            self.x_fifo.append((c + cfg.down_lat + 1, entry))
            self.credits -= 1
            self.stats['x_flits'] += 1
        elif self.x_entries and not self.credits:
            self.stats['x_credit_blocked'] += 1

    def arrivals(self):
        c = self.cycle
        while self.down_events and self.down_events[0][0] <= c:
            _, _, kind, value = heapq.heappop(self.down_events)
            if kind == 'CMD':
                op, ctx = value
                self.cmd_received[op] = c
                for tile in range(64):
                    assert self.tile_context[tile][ctx] == self.work[op[1]].key
                    self.tile_cmd[tile][op] = c + self.tile_skew.get(('CMD', tile), 0)
                    if op[0] == 'D':
                        p = self.work[op[1]]
                        assert self.tile_y_owner[tile][p.ybank] in (None, p.step)
                        self.tile_y_owner[tile][p.ybank] = p.step
                self.contexts[ctx]['refs'] -= 1
                assert self.contexts[ctx]['key'] == self.work[op[1]].key
            elif kind == 'H':
                p = self.work[value]
                p.h_arrived += 1
                if p.h_arrived == p.geometry['h_blocks'] * p.n:
                    p.h_ready = c
                    for tile in range(64):
                        self.tile_h_ready[tile][p.pid] = c + self.tile_skew.get(('H', tile), 0)
                    self.last_h = c
            elif kind == 'DRAIN':
                self.tile_y_reads.append((c + self.cfg.tile_y_lat, value))
                assert len(self.tile_y_reads) <= 2, 'tile drain descriptor bound exceeded'
            elif value[0] == 'READ_ACK':
                for tile in range(64):
                    self.tile_context[tile][value[1]] = self.contexts[value[1]]['key']
                self.packet_all(c + 1, ('S', value[1]), 1)
        while self.credit_events and self.credit_events[0] <= c:
            self.credit_events.popleft()
            self.credits += 1
        assert 0 <= self.credits <= 128
        assert len(self.x_fifo) <= 128
        while self.sync_pending and self.sync_pending[0][0] <= c:
            self.sync_pending.popleft()
            self.stats['sync_pass_done'] += 1
        while self.dma_events and self.dma_events[0][0] <= c:
            _, kind, a, b, d = self.dma_events.popleft()
            if kind == 'free':
                self.egress_free += a
            else:
                self.drain_queue.append((a, b, d))
        assert 0 <= self.egress_free <= 2
        assert len(self.drain_queue) <= 2, 'hub drain descriptor bound exceeded'

    def capture_y(self):
        """Post one bank-backed descriptor after DRAIN reaches the tile.

        Arbitration occurs at the tile read edge, after DRAIN has crossed the
        down path. It does not alter phase readiness or inspect up credits.
        """
        if not self.tile_y_reads or self.tile_y_reads[0][0] > self.cycle:
            return
        due = (self.current is not None and self.current['op'][0] == 'D'
               and self.current['done'] is not None and self.current['done'] <= self.cycle)
        if due:
            self.stats['drain_commit_yield'] += 1
            return
        _, (step, token, segment) = self.tile_y_reads.popleft()
        assert self.d_commit_cycle != self.cycle, 'Y read collided with D commit'
        seg = self.steps[step]['geometry']['y_segments'][segment]
        self.packet_all(self.cycle, ('Y', step, token, segment),
                        seg.get('tile_phits', seg['phits']))
        self.events.append(('y_descriptor_ready', self.cycle, step, token, segment))

    def stage_y_read(self, cycle, tile, packet):
        """Every initial read and reread reserves a shared slot and yields to D."""
        assert any(entry is not None and entry[1] == packet for entry in self.tree.slice_slots[tile]), 'Y read before slot reservation'
        due = (self.current is not None and self.current['op'][0] == 'D'
               and self.current['done'] is not None and self.current['done'] <= cycle)
        if due or self.last_y_read[tile] == cycle:
            if due and tile == 0:
                self.stats['drain_commit_yield'] += 1
            return False
        assert self.d_commit_cycle != cycle, 'Y read collided with D commit'
        _, step, token, segment, _ = packet
        assert self.tile_y_owner[tile][step & 1] == step, 'Y reread after bank release'
        self.last_y_read[tile] = cycle
        self.events.append(('tile_y_read', cycle, step, token, segment, tile))
        self.stats['tile_y_reads'] += 1
        return True

    def pop_x(self):
        if self.ideal_data or not self.x_fifo or self.x_fifo[0][0] > self.cycle:
            return
        _, entry = self.x_fifo[0]
        pid, kind, idx, lane = entry
        key = lane, idx & 1
        table = self.xbuf if kind == 'X' else self.sbuf
        if key in table:
            return
        self.x_fifo.popleft()
        table[key] = pid, idx, self.cycle + 1
        for tile in range(64):
            self.tile_x_arrivals[tile][(pid, kind, idx, lane)] = self.cycle + 1 + self.tile_skew.get(('X', tile), 0)
        self.credit_events.append(self.cycle + self.cfg.sync_lat)
        self.stats['x_pops'] += 1
        self.stats['max_x_staging'] = max(self.stats['max_x_staging'], len(self.xbuf))
        self.stats['max_xs_staging'] = max(self.stats['max_xs_staging'], len(self.sbuf))
        assert len(self.xbuf) <= 8 and len(self.sbuf) <= 8

    def operand_ready(self, p, idx):
        if self.ideal_data:
            return True
        if (p.pid, idx) in self.operand_checked:
            return True
        eligible = [all(self.tile_x_arrivals[tile].get((p.pid, 'X', idx, lane), math.inf) <= self.cycle
                        and self.tile_x_arrivals[tile].get((p.pid, 'XS', idx // 32, lane), math.inf) <= self.cycle
                        for lane in range(p.n)) for tile in range(64)]
        assert len(set(eligible)) == 1, '64-tile operand readiness differs'
        if not all(eligible):
            return False
        self.operand_checked.add((p.pid, idx))
        return all(self.xbuf.get((l, idx & 1), (-1, -1, math.inf))[:2] == (p.pid, idx)
                   and self.xbuf[l, idx & 1][2] <= self.cycle
                   and self.sbuf.get((l, (idx // 32) & 1), (-1, -1, math.inf))[:2] == (p.pid, idx // 32)
                   and self.sbuf[l, (idx // 32) & 1][2] <= self.cycle for l in range(p.n))

    def release_operand(self, p, idx):
        if self.ideal_data:
            return
        for lane in range(p.n):
            del self.xbuf[lane, idx & 1]
            for tile in range(64):
                del self.tile_x_arrivals[tile][p.pid, 'X', idx, lane]
            if idx == min(32 * (idx // 32) + 31, p.geometry['x_flits'] - 1):
                del self.sbuf[lane, (idx // 32) & 1]
                for tile in range(64):
                    del self.tile_x_arrivals[tile][p.pid, 'XS', idx // 32, lane]

    def maybe_drain(self):
        if not self.do_drain:
            return
        for step, info in self.steps.items():
            if info['passes'][-1].d_done < 0:
                continue
            nxt = info.get('next_token', 0)
            reserve = info['geometry']['reserved_buffers']
            if nxt < info['batch'] and self.egress_free >= reserve:
                assert nxt in self.valid[step & 1]
                self.egress_free -= reserve
                info['next_token'] = nxt + 1
                self.drain_active[step, nxt] = dict(reserve=reserve, count=[0] * len(info['geometry']['y_segments']))
                self.drain_queue.append((step, nxt, 0))
            elif nxt < info['batch']:
                self.stats['egress_buffer_wait'] += 1

    def phase_ready(self, op):
        phase, pid = op
        p = self.work[pid]
        if op not in self.cmd_received:
            if phase == 'D' and self.y_banks[p.ybank] not in (None, p.step):
                self.stats['y_bank_wait'] += 1
            else:
                self.stats['command_wait'] += 1
            return False
        if phase == 'GU':
            if self.h_banks[p.hbank] is not None:
                self.stats['h_bank_wait'] += 1
                return False
            if p is self.steps[p.step]['passes'][0]:
                if p.step not in self.prep_ready:
                    cycles = self.prep_costs[p.step]['worklist_prep_cycles']
                    self.prep_ready[p.step] = self.cycle + cycles
                    self.events.append(('worklist_prep_wait', self.cycle, p.step, cycles))
                if self.cycle < self.prep_ready[p.step]:
                    self.stats['worklist_prep_wait'] += 1
                    return False
            self.h_banks[p.hbank] = pid
            for tile in range(64):
                assert self.tile_h_owner[tile][p.hbank] is None
                self.tile_h_owner[tile][p.hbank] = pid
        else:
            if p.h_ready < 0 and not self.ideal_data:
                self.stats['h_ready_wait'] += 1
                return False
            if self.y_banks[p.ybank] not in (None, p.step):
                self.stats['y_bank_wait'] += 1
                return False
            if self.y_banks[p.ybank] is None:
                self.y_banks[p.ybank] = p.step
            assert all(owner[p.ybank] == p.step for owner in self.tile_y_owner)
            p.v_snap = tuple(t in self.valid[p.ybank] for t in p.tokens)
            snapshots = [tuple((p.step, token) in self.tile_valid[tile] for token in p.tokens) for tile in range(64)]
            assert all(v == p.v_snap for v in snapshots), '64-tile V snapshot differs'
            assert self.h_banks[p.hbank] == pid
        return True

    def word_tag(self, op, index):
        phase, pid = op
        p = self.work[pid]
        word = self.read_sequences[op][index]
        stride = p.geometry['gu_words'] + p.geometry['d_words'] + p.bias_words
        record = (p.expert * p.geometry['vsplit'] + p.virtual) * stride
        # Distinct class regions use the class/visit portion of the epoch tag.
        # BIAS_OFFSET is the validated GU+D tail offset within this record.
        address = record + p.geometry['gu_words'] + p.geometry['d_words'] + word[1] if word[0] == 'B' else record
        return (p.step, p.pid & 255, p.visit, p.cls, address, p.expert,
                p.virtual, p.hbank, phase, word[0], index)

    def rram_arrivals(self):
        c = self.cycle
        while self.pending_words and self.pending_words[0][0] <= c:
            _, op, i, tag = self.pending_words.popleft()
            assert tag == self.word_tag(op, i), 'RRAM epoch tag mismatch'
            self.returned[op, i] = (c, tag)
    def rram(self):
        # run() consumed and checked the old epoch before this allocation.
        # Newly issued words return no earlier than the next clock edge.
        c, cfg = self.cycle, self.cfg
        assert len(self.pending_words) + len(self.returned) <= cfg.prefetch_words
        # Current phase owns the port; an exhausted stream permits lookahead.
        for index in range(self.phase_index, min(self.phase_index + 2, len(self.phase_order))):
            op = self.phase_order[index]
            if op not in self.cmd_received:
                break
            step = self.work[op[1]].step
            if self.cycle < self.prep_ready.get(step, math.inf):
                break  # dispatch addresses are unavailable before preparation
            seq = self.read_sequences[op]
            issued = self.read_next.get(op, 0)
            if issued == len(seq):
                continue
            occupied = len(self.pending_words) + len(self.returned)
            if occupied >= cfg.prefetch_words:
                self.stats['rram_queue_full'] += 1
                break
            if index > self.phase_index:
                self.stats['rram_prefetch_words'] += 1
            self.pending_words.append((c + cfg.rram_lat, op, issued, self.word_tag(op, issued)))
            self.read_next[op] = issued + 1
            self.stats['rram_reads'] += 1
            assert len(self.pending_words) + len(self.returned) <= cfg.prefetch_words
            break

    def execute(self):
        c, cfg = self.cycle, self.cfg
        if self.phase_index >= len(self.phase_order):
            return
        op = self.phase_order[self.phase_index]
        phase, pid = op
        p = self.work[pid]
        if self.current is None:
            if not self.phase_ready(op):
                return
            starts = []
            for tile in range(64):
                local = self.tile_cmd[tile][op]
                if phase == 'GU':
                    assert self.tile_h_owner[tile][p.hbank] == pid
                else:
                    local = max(local, self.tile_h_ready[tile].get(pid, c) if not self.ideal_data else c)
                    assert self.tile_y_owner[tile][p.ybank] == p.step
                    local += self.tile_skew.get(('Y', tile), 0)
                starts.append(max(c, local))
            assert len(set(starts)) == 1 and starts[0] == c, '64-tile phase starts differ'
            assert self.phase_bias is None, 'live phase bias overwrite'
            self.phase_bias = op if p.bias_words else None
            if p.bias_words:
                ci, ch = ffn.cdiv(p.geometry['iv'], 64), p.geometry['h_cols']
                # One compact phase context is reused by GU and D (M18/U12).
                phase_bytes = 4 * ci if phase == 'GU' else 2 * ch
                assert phase_bytes <= 256
                self.stats['max_bias_context_bytes'] = max(self.stats['max_bias_context_bytes'], phase_bytes)
                assert self.stats['max_bias_context_bytes'] <= 256
            p.bias_valid.clear()
            p.down_bias_nonzero = phase == 'D' and p.virtual == 0
            self.events.append(('phase_start', c, phase, pid, p.step, p.cls))
            self.stats['lockstep_checks'] += 1
            self.current = dict(op=op, idx=0, ready=c + cfg.mac_fill, sweep=0, done=None)
            if self.first_phase is None:
                self.first_phase = c
        st = self.current
        if st['done'] is not None:
            if c < st['done']:
                return
            if phase == 'GU':
                p.gu_done = c
                if not self.ideal_data:
                    phits = ffn.cdiv(2 * p.geometry['h_per_tile'] * p.n, 16)
                    self.packet_all(c + cfg.activation, ('H', pid), phits)
                    self.h_emit_queue.append(pid)
                else:
                    p.h_ready = c
            else:
                p.d_done = c
                self.d_commit_cycle = c
                assert not any(e[0] == 'tile_y_read' and e[1] == c for e in self.events[-2:]), 'D commit collided with Y read'
                assert self.h_banks[p.hbank] == pid
                self.h_banks[p.hbank] = None
                for tile in range(64):
                    assert self.tile_h_owner[tile][p.hbank] == pid
                    self.tile_h_owner[tile][p.hbank] = None
                self.valid[p.ybank].update(p.tokens)
                for valid in self.tile_valid:
                    valid.update((p.step, token) for token in p.tokens)
                if not self.do_drain and p is self.steps[p.step]['passes'][-1]:
                    self.y_banks[p.ybank] = None
                    for tile in range(64):
                        self.tile_y_owner[tile][p.ybank] = None
                    self.valid[p.ybank].clear()
            expected_bias = self.bias_expected[op]
            assert p.bias_valid == expected_bias, 'phase completion before bias data'
            self.phase_bias = None
            self.sync_pending.append((c + cfg.sync_lat, op))
            self.events.append(('phase_end', c, phase, pid))
            self.phase_index += 1
            self.current = None
            if self.phase_index == len(self.phase_order):
                self.finish_compute = c
            else:
                self.execute()
            return
        if c < st['ready']:
            return
        seq = self.read_sequences[op]
        word = seq[st['idx']]
        if phase == 'D' and word[3] != st['sweep']:
            st['sweep'] = word[3]
            st['ready'] = c + cfg.mac_fill + cfg.mac_drain
            self.stats['d_sweep_extra'] += cfg.mac_fill + cfg.mac_drain
            return
        key = op, st['idx']
        if key not in self.returned:
            self.stats['rram_latency_wait'] += 1
            return
        if phase == 'GU' and word[0] == 'W' and not self.operand_ready(p, word[1]):
            self.stats['x_operand_wait'] += 1
            return
        assert self.returned[key][1] == self.word_tag(op, st['idx']), 'RRAM consume tag mismatch'
        del self.returned[key]
        if word[0] == 'B':
            assert self.phase_bias == op
            assert word[1] not in p.bias_valid
            p.bias_valid.add(word[1])
            self.stats['bias_reads'] += 1
        elif word[0] == 'W':
            expected_bias = self.bias_expected[op]
            assert p.bias_valid == expected_bias, 'weights before phase bias data'
        if phase == 'GU' and word[0] == 'W' and word[2]:
            self.release_operand(p, word[1])
        st['idx'] += 1
        self.stats['word_cycles'] += 1
        if st['idx'] == len(seq):
            st['done'] = c + 1 + cfg.mac_drain

    def run(self):
        while self.cycle < self.max_cycles:
            self.arrivals()
            self.capture_y()
            if self.up_packets:
                heads = [(q[0][1], q[0][2]) if q else None for q in self.tree.tq]
                self.tree.step(self.cycle)
                for tile, head in enumerate(heads):
                    q = self.tree.tq[tile]
                    if head and head[1] == 1 and (not q or q[0][1] != head[0]):
                        pkt = head[0]
                        if pkt[0] == 'Y' and pkt[3] + 1 == len(self.steps[pkt[1]]['geometry']['y_segments']):
                            self.tile_valid[tile].remove((pkt[1], pkt[2]))
                            if not any(step == pkt[1] for step, _ in self.tile_valid[tile]):
                                self.tile_y_owner[tile][pkt[1] & 1] = None
                            self.stats['tile_v_clear'] += 1
                self.stats['up_active_cycles'] += 1
            self.prepare_commands()
            self.down()
            self.pop_x()
            self.rram_arrivals()
            self.execute()
            self.rram()
            self.maybe_drain()
            self.stats['max_x_fifo'] = max(self.stats['max_x_fifo'], len(self.x_fifo))
            data_desc = max(sum(e[1][0] in ('H', 'Y') for e in q) for q in self.tree.tq)
            self.stats['max_tile_up_descriptors'] = max(self.stats['max_tile_up_descriptors'], data_desc)
            payload = max(sum(entry[3] * up.PHIT_B for entry in
                self.tree.slice_slots[tile] + [self.tree.h_slot[tile]] if entry is not None)
                for tile in range(64))
            self.stats['max_tile_up_payload_bytes'] = max(self.stats['max_tile_up_payload_bytes'], payload)
            assert payload <= 864
            assert data_desc <= 4
            assert len(self.drain_queue) <= 2
            if self.finish_compute is not None and (not self.do_drain or len(self.step_capture) == len(self.steps)):
                break
            self.cycle += 1
        else:
            raise AssertionError('bounded sequencer timeout: ' + str((self.phase_index, self.stats, self.current)))
        expected = sum(len(seq) for seq in self.read_sequences.values())
        assert self.stats['rram_reads'] == self.stats['word_cycles'] == expected
        assert self.stats['lockstep_checks'] == 2 * len(self.work)
        assert self.h_banks == [None, None]
        assert self.phase_bias is None
        assert self.stats['bias_reads'] == sum(ffn.bias_read_words(p.geometry['hidden'], p.geometry['iv'], p.bias_words > 0) for p in self.work)
        result = dict(passes=len(self.work), steps=len(self.steps), stored_words=expected,
                      compute_cycles=self.finish_compute, capture_cycles=self.cycle + 1 if self.do_drain else self.finish_compute,
                      final_dma=max(self.step_dma.values(), default=self.finish_compute),
                      first_phase=self.first_phase, stats=dict(self.stats),
                      step_capture=self.step_capture, step_dma=self.step_dma,
                      assumptions=vars(self.cfg), bounded_model=True)
        result['worklist_prep_by_step'] = self.prep_costs
        return result

    def stop_after_drain(self):
        """Finish real DMA/credit/SYNC events, then invalidate stopped contexts."""
        assert self.finish_compute is not None
        assert len(self.step_capture) == len(self.steps)
        while self.dma_events or self.credit_events or self.sync_pending:
            self.cycle += 1
            self.arrivals()
            assert self.cycle < self.max_cycles
        assert self.egress_free == 2
        assert self.up_packets == 0 and not any(self.tree.tq)
        assert not self.pending_words and not self.returned
        assert not self.tile_y_reads and not self.drain_queue
        assert self.h_banks == self.y_banks == [None, None]
        assert not any(self.valid) and not any(self.tile_valid)
        assert self.phase_bias is None
        for context in self.contexts:
            context.update(key=None, busy=False, acknowledged=False, refs=0)
        self.tile_context = [[None, None] for _ in range(64)]
        self.stopped = True
        return self.cycle

    def restart(self, work, steps):
        """Restart this drained instance on the same monotonically increasing clock."""
        assert getattr(self, 'stopped', False), 'restart before STOP/drain'
        origin, cfg, ideal, drain = self.cycle, self.cfg, self.ideal_data, self.do_drain
        self.__init__(work, steps, cfg, ideal, drain, origin + self.max_cycles)
        self.cycle = origin
        self.restart_origin = origin


def intrinsic_costs(model, cfg):
    """Check assumed pipeline costs using 1/2/16 ideal-data logical passes.

    CTRL writes/STATUS acknowledgements and both phase CMDs remain real.
    Removing H/X/drain dependencies isolates MAC pipeline cost, not a claimed
    whole-system speedup. Slope/intercept must predict all three lengths.
    """
    values = []
    for count in (1, 2, 16):
        work, steps = build_work(model, 4, steps=1, passes=count)
        r = Scheduler(work, steps, cfg, ideal_data=True, drain=False).run()
        prep = sum(cost['worklist_prep_cycles'] for cost in r['worklist_prep_by_step'].values())
        extra = r['compute_cycles'] - r['stored_words'] - prep - r['stats'].get('d_sweep_extra', 0) - r['stats'].get('rram_latency_wait', 0)
        values.append((count, extra, r))
    overhead = (values[2][1] - values[1][1]) / (values[2][0] - values[1][0])
    edge = values[0][1] - overhead
    assert all(abs(extra - count * overhead - edge) < 1e-9 for count, extra, _ in values)
    return dict(overhead=overhead, step_edge=0, cold_start=edge,
                timing_basis='assumed 2*(MAC fill+drain); warm edge assumed 0; cold context cost per class',
                formula='sum(stored_words) + overhead * logical_passes + cold_edge + worklist_prep_cycles',
                calibration=[dict(passes=n, extra_cycles=e) for n, e, _ in values],
                assumptions=vars(cfg), scope='first-class cold copy; subsequent class misses remain separate waits')


@lru_cache(maxsize=128)
def isolated_tree_cost(hidden, inter, fmt, n, partial_y):
    """Independent geometry primitive: no scheduler observations are inputs."""
    g = up.shape_geometry(hidden, inter, fmt, partial_y)
    _, tile_done = up.h_gather(n, geometry=g)
    emitted = up.h_emit(tile_done, n, geometry=g)
    details = {}
    up.y_drain(1, 0, 1, g, details)
    segment_times = [c for _, _, c in details['segment_done']]
    wire_costs = [segment_times[0] + 1] + [segment_times[i] - segment_times[i - 1] for i in range(1, len(segment_times))]
    return emitted[-1], wire_costs


@lru_cache(maxsize=16)
def _ctrl_ack_last(tree_configuration):
    """Fixed one-phit CTRL ACK gather, keyed by the up-tree configuration.

    The argument is a cache key. The fresh calculation reads the matching
    module constants used by Tree. Callers pass the current link/FIFO shape.
    """
    current = (up.TILE_L1, up.L1_L2, up.L2_HUB, up.TILES, up.PHIT_B)
    if tree_configuration != current:
        raise ValueError('CTRL ACK cache key must match current up-tree configuration')
    _, done = up.h_gather(1, geometry=up.shape_geometry(512,512))
    return max(done)


def ctrl_ack_last():
    return _ctrl_ack_last((up.TILE_L1,up.L1_L2,up.L2_HUB,up.TILES,up.PHIT_B))


def analytical_prediction(work, steps, cfg, contexts=None, cold_start=True):
    """Worklist-derived phase recurrence, independent of scheduler wait counts.

    Uses actual n_tok, stored words, fill/drain/sweeps, H arrival from an
    isolated up-tree geometry calculation, context-copy lookahead, and a
    two-buffer PCIe reservation recurrence. It omits mixed H/Y/STATUS tree
    contention, deferred Y reread/commit arbitration, exact down FIFO
    prefix/credits, and partial-X starvation.
    Residuals report these limits; no universal overhead absorbs them.
    """
    phase_order = [('GU', 0)]
    for pid in range(1, len(work)):
        phase_order.extend([('GU', pid), ('D', pid - 1)])
    phase_order.append(('D', len(work) - 1))
    # ACK reply is one phit from every tile: reuse the independent tree primitive.
    copy_ack = cfg.context_words + cfg.down_lat + 1 + ctrl_ack_last()
    cold = copy_ack + cfg.down_lat
    initial = [] if cold_start else (list(contexts) if contexts is not None else list(dict.fromkeys(p.key for p in work))[:2])
    contexts = {_freeze(key): [-cfg.down_lat, -1] for key in initial}
    if len(contexts) > 2:
        raise ValueError('only two tile context fingerprints can be resident')
    gu_end, bank_ready = {}, [0, 0]
    phase_clock, previous_start, root_free, dma_free = 0, 0, 0, 0
    buffers = [0, 0]
    capture, compute_done, dma_done = {}, {}, {}
    copies = 0
    phase_floor_extra = 0
    for phase, pid in phase_order:
        p = work[pid]
        g = p.geometry
        if p.key not in contexts:
            if len(contexts) == 2:
                oldest = min(contexts, key=lambda k: contexts[k][1])
                del contexts[oldest]
            contexts[p.key] = [previous_start + copy_ack, previous_start]
            copies += 1
        ready, _ = contexts[p.key]
        contexts[p.key][1] = phase_clock
        start = max(phase_clock, ready + cfg.down_lat)
        if phase == 'GU' and p is steps[p.step]['passes'][0]:
            prep = ffn.worklist_prep_cost(steps[p.step].get('ranked_ids', ranked_from_passes(steps[p.step]['passes'])), g.get('ep_partial', False))
            start += prep['worklist_prep_cycles']
        if phase == 'D':
            emit, _ = isolated_tree_cost(g['hidden'], g['inter'], g['wdtype'], p.n, g['partial_y'])
            hready = gu_end[pid] + cfg.activation + emit + cfg.down_lat + cfg.quantizer
            constrained = max(start, hready, bank_ready[p.ybank] + cfg.down_lat)
            phase_floor_extra += constrained - start
            start = constrained
        phase_bias = ffn.bias_phase_words(g['hidden'], g['iv'], p.bias_words > 0)
        words = g['gu_words' if phase == 'GU' else 'd_words'] + len(phase_bias[phase == 'D'])
        extra_sweeps = (len(g['d_sweep_cols']) - 1) if phase == 'D' else 0
        phase_clock = start + words + (1 + extra_sweeps) * (cfg.mac_fill + cfg.mac_drain)
        previous_start = start
        if phase == 'GU':
            gu_end[pid] = phase_clock
        elif p is steps[p.step]['passes'][-1]:
            compute_done[p.step] = phase_clock
            info = steps[p.step]
            emit, wire = isolated_tree_cost(g['hidden'], g['inter'], g['wdtype'], p.n, g['partial_y'])
            issue = phase_clock + 1
            for token in range(info['batch']):
                reserve = g['reserved_buffers']
                slot = min(range(2), key=lambda b: buffers[b])
                issue = max(issue, max(buffers) if reserve == 2 else buffers[slot])
                for segment, seg in enumerate(g['y_segments']):
                    lb = up.lower_bound(seg.get('tile_phits', seg['phits']))
                    captured = max(issue + wire[segment], root_free + lb)
                    root_free = captured
                    dma_cycles = math.ceil(seg['dma_bytes'] / (cfg.link_gbs * 1e9) * cfg.freq)
                    dma_free = max(captured + 1, dma_free) + dma_cycles
                    if segment + 1 < len(g['y_segments']):
                        issue = dma_free
                if reserve == 2:
                    buffers = [dma_free, dma_free]
                else:
                    buffers[slot] = dma_free
                issue += 1
            bank_ready[p.ybank] = captured
            capture[p.step] = captured
            dma_done[p.step] = dma_free
    down_flits = sum(2 + p.n * (p.geometry['x_flits'] + p.geometry['xs_flits'] + p.geometry['h_blocks']) for p in work)
    down_flits += copies * (cfg.context_words + 1)
    bus_floor = down_flits + cfg.down_lat
    compute = max(phase_clock, bus_floor)
    return dict(compute_cycles=compute, capture_cycles=max(capture.values(), default=compute),
                final_dma=dma_free, context_copies=copies, cold_start=cold,
                overhead=2 * (cfg.mac_fill + cfg.mac_drain), warm_step_edge=0,
                bus_serialization_floor=bus_floor, dependency_floor_extra=phase_floor_extra,
                contexts=list(contexts), step_compute=compute_done, step_capture=capture, step_dma=dma_done,
                context_write_flits=copies * (cfg.context_words + 1),
                warm_stream=not cold_start, limitations=['mixed H/Y/STATUS up-tree contention', 'exact X FIFO credit/prefix stalls',
                             'down arbiter contention during context copies', 'packet startup overlap approximation'])


def context_miss_cost(pipeline=None):
    """Actual context copy/ACK/CMD cost, not a per-pass constant."""
    cfg = pipeline or Pipeline()
    return cfg.context_words + cfg.down_lat + 1 + ctrl_ack_last() + cfg.down_lat


def estimate_service(work_specs, batch, pipeline=None, partial_y='bf16', ep_partial=False,
                     cold_start=False, contexts=None, step_edge=ffn.STEP_EDGE, cold=None,
                     ranked_ids=None):
    """Independent final-P2 service estimate from actual chip-local token work.

    work_specs: one dict/real expert with class, hidden, inter, wdtype, tokens
    (remapped local token IDs 0..batch-1), optional expert/visit and bias_en.
    Expansion creates <=2304-wide virtual experts and <=4-token passes.
    contexts: up to two fingerprints from a preceding estimate. None in warm
    mode assumes the current visit's classes are resident; explicit [] forces
    a real context reload. Identical geometry on another visit is another key.
    Returns cycles: compute, capture, final_dma, occupancy plus context keys
    and the stated independent-predictor limitations. The default warm edge
    excludes one cold 121-cycle chip startup; cold_start=True includes it.
    EP ranked_ids must preserve all ranked occurrences, including duplicate
    and remote IDs. Non-EP callers may omit it: routed expert token memberships
    supply the occurrence stream before virtual expansion. M23/U10 charges
    the full direct-index dedup and parallel match cost on every step.
    """
    if cold is not None:
        cold_start = cold
    cfg = pipeline or Pipeline()
    work_specs = list(work_specs)
    ep_enabled = ep_partial or partial_y == 'fp32'
    if ep_enabled and ranked_ids is None:
        raise ValueError('EP service requires all ranked global ID occurrences (ranked_ids)')
    if ranked_ids is None:
        ranked_ids = [spec.get('expert', index) for index, spec in enumerate(work_specs)
                      if spec['class'] == 'routed' for _ in spec['tokens']]
    prep = ffn.worklist_prep_cost(ranked_ids, ep_enabled)
    if batch < 1 or batch > 64:
        raise ValueError('local batch must be 1..64')
    work = []
    used = set()
    for index, spec in enumerate(work_specs):
        tokens = tuple(spec['tokens'])
        if len(tokens) != len(set(tokens)) or any(t < 0 or t >= batch for t in tokens):
            raise ValueError('expert tokens must be distinct remapped local slots within batch')
        if not tokens:
            continue
        used.update(tokens)
        g = up.shape_geometry(spec['hidden'], spec['inter'], spec['wdtype'], partial_y)
        g['ep_partial'] = ep_partial or partial_y == 'fp32'
        g['context_fields'] = spec.get('context_fields', {})
        bias = ffn.bias_words(g['hidden'], g['iv'], spec.get('bias_en'))
        if batch > 40960 // (2 * g['h_cols'] * 4):
            raise ValueError('local batch exceeds fixed y-bank capacity')
        for virtual in range(g['vsplit']):
            for first in range(0, len(tokens), 4):
                work.append(Pass(len(work), 0, spec.get('visit', 0), spec['class'], tokens[first:first + 4],
                                 g, spec.get('expert', index), virtual, bias))
    if not work:
        return dict(compute_cycles=0, capture_cycles=0, final_dma=0, occupancy_cycles=0,
                    contexts=list(contexts or []), context_copies=0, context_write_flits=0)
    if used != set(range(batch)):
        raise ValueError('local output slots contain tokens without routed or shared work')
    shapes = {(p.geometry['hidden'], p.geometry['partial_y']) for p in work}
    if len(shapes) != 1:
        raise ValueError('one visit must have one input/output shape; estimate latent visits separately')
    # Preparation is charged once below. These recurrences measure the visit
    # after its worklist is ready, so they use an empty preparation stream.
    states = {0: dict(batch=batch, geometry=work[-1].geometry, passes=work, ranked_ids=[])}
    isolated = analytical_prediction(work, states, cfg, contexts, cold_start)
    cached = analytical_prediction(work, states, cfg, None, False)
    # Three identical visits provide a periodic GU(nextstep)/D(last) boundary.
    # The third visit also exercises reuse of y bank 0 after the first drain.
    cyclic_work, cyclic_steps = [], {}
    for step in range(3):
        step_passes = []
        for old in work:
            item = Pass(len(cyclic_work), step, old.visit, old.cls, old.tokens,
                        old.geometry, old.expert, old.virtual, old.bias_words)
            cyclic_work.append(item)
            step_passes.append(item)
        cyclic_steps[step] = dict(batch=batch, geometry=step_passes[-1].geometry,
                                  passes=step_passes, ranked_ids=[])
    recurring = analytical_prediction(cyclic_work, cyclic_steps, cfg, None, False)
    def period(field):
        values = recurring[field]
        return max(values[1] - values[0], values[2] - values[1])
    penalty = max(0, isolated['compute_cycles'] - cached['compute_cycles'])
    result = dict(isolated)
    result.update(compute_cycles=period('step_compute') + penalty,
                  capture_cycles=isolated['capture_cycles'], final_dma=isolated['final_dma'],
                  context_reload_penalty_cycles=penalty,
                  steady_capture_period=period('step_capture'),
                  steady_dma_period=period('step_dma'),
                  standalone_compute_cycles=isolated['compute_cycles'],
                  terminal_flush_cycles=max(0, cached['compute_cycles'] - period('step_compute')))
    if cfg.rram_lat != 1:
        extra = sum(ffn._read_queue_extra(p.geometry['gu_words'] + p.bias_words, cfg.rram_lat)
                    + ffn._read_queue_extra(p.geometry['d_words'], cfg.rram_lat) for p in work)
        for field in ('compute_cycles', 'capture_cycles', 'final_dma'):
            result[field] += extra
        result['rram_queue_estimate_cycles'] = extra
    for field in ('compute_cycles', 'capture_cycles', 'final_dma', 'steady_capture_period', 'steady_dma_period'):
        result[field] += step_edge
    # Compute may overlap prior-step drain. Large segmented tokens reserve both
    # buffers; their PCIe-paced token service also limits steady chip occupancy.
    wire_bound = batch * sum(up.lower_bound(s.get('tile_phits', s['phits']))
                             for s in work[-1].geometry['y_segments'])
    dma_bound = math.ceil(batch * work[-1].geometry['output_bytes'] / (cfg.link_gbs * 1e9) * cfg.freq)
    segmented_bound = 0
    if work[-1].geometry['reserved_buffers'] == 2:
        g = work[-1].geometry
        _, wire = isolated_tree_cost(g['hidden'], g['inter'], g['wdtype'], work[-1].n, partial_y)
        segmented_bound = batch * sum(wire) + dma_bound
    result.update(occupancy_cycles=max(result['compute_cycles'], result['steady_capture_period'] + penalty,
                                              result['steady_dma_period'] + penalty, wire_bound, dma_bound, segmented_bound),
                  serialized_output_bound=segmented_bound, wire_output_bound=wire_bound,
                  dma_output_bound=dma_bound, passes=len(work), stored_words=sum(p.geometry['gu_words'] +
                  p.geometry['d_words'] + ffn.bias_read_words(p.geometry['hidden'], p.geometry['iv'], p.bias_words > 0) for p in work),
                  bound_model='independent phase/context/bank/egress recurrence; not an RTL proof')
    for name in ('compute_cycles', 'capture_cycles', 'final_dma', 'occupancy_cycles',
                 'standalone_compute_cycles', 'steady_capture_period', 'steady_dma_period'):
        result[name] += prep['worklist_prep_cycles']
    for name in ('step_compute', 'step_capture', 'step_dma'):
        if name in result:
            result[name] = [value + prep['worklist_prep_cycles'] for value in result[name]]
    result.update(prep)
    return result


def simulate(model, batch=20, steps=3, pipeline=None, seed=1, transition=None,
             partial_y='bf16', passes=None, drain=True, ideal_data=False, ep_partial=False):
    """Return costs/components plus phase/bank events for imported callers."""
    cfg = pipeline or Pipeline()
    work, states = build_work(model, batch, steps, seed, transition, partial_y, passes, ep_partial)
    sim = Scheduler(work, states, cfg, ideal_data=ideal_data, drain=drain)
    result = sim.run()
    costs = intrinsic_costs(model, cfg)
    prep = sum(cost['worklist_prep_cycles'] for cost in result['worklist_prep_by_step'].values())
    base = result['stored_words'] + costs['overhead'] * result['passes'] + costs['cold_start'] + prep
    explicit = sum(result['stats'].get(k, 0) for k in
                   ('x_operand_wait', 'h_ready_wait', 'y_bank_wait', 'h_bank_wait', 'rram_latency_wait', 'd_sweep_extra'))
    extra_context = max(0, result['stats'].get('command_wait', 0) - costs['cold_start'])
    prediction = analytical_prediction(work, states, cfg)
    result.update(independent_prediction=prediction, prediction_compute_residual=result['compute_cycles'] - prediction['compute_cycles'],
                  prediction_capture_residual=result['capture_cycles'] - prediction['capture_cycles'],
                  candidate=costs, analytical_intrinsic_cycles=base,
                  analytical_with_explicit_stalls=base + explicit + extra_context,
                  intrinsic_residual=result['compute_cycles'] - base,
                  first_class_cold_cycles=context_miss_cost(cfg),
                  context_wait_cycles=result['stats'].get('command_wait', 0),
                  isolated_components=dict(resource_stalls=explicit, uncovered_command_wait=extra_context,
                                           egress_tail=result['capture_cycles'] - result['compute_cycles']))
    result['events'] = sim.events
    return result


def checks(cfg):
    models = ffn.load_models()
    base = models['deepseek-v4.1-flash']
    costs = intrinsic_costs(base, cfg)
    # Consume-before-allocation needs only LAT slots for a continuous stream.
    # M19 keeps one additional word as a hardware margin, not a minimum.
    for latency in (1, 2, 4):
        assert ffn._read_queue_extra(4096, latency, fill=4, depth=latency) == 0
        assert ffn._read_queue_extra(4096, latency, fill=4, depth=latency + 1) == 0
        service = []
        for depth in (latency, latency + 1):
            trial_cfg = Pipeline(rram_lat=latency)
            trial_cfg.prefetch_words = depth  # analytical minimum experiment, not legal hardware config
            trial_work, trial_steps = build_work(base, 4, steps=1, passes=2)
            trial = Scheduler(trial_work, trial_steps, trial_cfg, ideal_data=True, drain=False).run()
            assert trial['stats'].get('rram_latency_wait', 0) == 0
            service.append(trial['compute_cycles'])
        assert service[0] == service[1]
    # Worst slot case: a started Y, an unlaunched Y and two GU H captures.
    slots = up.Tree(lambda cycle, packet: None)
    slots.enqueue(0, 0, ('Y', 0), 18)
    slots.step(0)
    started_y = slots.tq[0][0]
    assert started_y[2] < started_y[3]
    slots.enqueue(0, 0, ('Y', 1), 18)
    slots.enqueue(0, 0, ('H', 0), 18)
    slots.enqueue(0, 0, ('H', 1), 18)
    assert slots.h_slot[0][1][0] == 'H'
    assert any(entry is started_y for entry in slots.slice_slots[0])
    assert all(any(entry is slot for slot in slots.slice_slots[0] + [slots.h_slot[0]])
               for entry in slots.tq[0] if entry[1][0] == 'H')
    assert not any(entry is slots.tq[0][1] for entry in slots.slice_slots[0])
    # A read Y payload can be evicted before launch by two H captures.
    # Its later reread must reserve a slot and yield to the actual D edge.
    restage_work, restage_steps = build_work(base, 4, steps=1)
    restage = Scheduler(restage_work, restage_steps, cfg)
    restage.tile_y_owner[0][0] = 0
    first_y = ('Y',0,0,0,0)
    second_y = ('Y',0,1,0,0)
    restage.tree.enqueue(0, 100, first_y, 3)
    restage.tree.enqueue(0, 100, second_y, 1)
    restage.tree.step(100)
    restage.tree.step(101)  # second Y is read once while the first packet owns the link
    assert any(e[0] == 'tile_y_read' and e[3] == 1 for e in restage.events)
    restage.tree.enqueue(0, 101, ('H',0,0), 1)
    restage.tree.enqueue(0, 101, ('H',1,0), 1)
    assert not any(entry is not None and entry[1] == second_y for entry in restage.tree.slice_slots[0])
    restage.tree.step(102)  # LAST accepted: release the first Y's shared slot
    restage.current = dict(op=('D',0),done=103)
    before_reads = restage.stats['tile_y_reads']
    restage.tree.step(103)
    assert restage.stats['tile_y_reads'] == before_reads
    assert restage.stats['drain_commit_yield'] >= 1
    restage.current = None
    restage.d_commit_cycle = 103
    # Fault injection: force a reserved reread onto the committed edge.
    reserved = next(entry for entry in restage.tree.tq[0] if entry[1] == second_y)
    free_slot = restage.tree.slice_slots[0].index(None)
    restage.tree.slice_slots[0][free_slot] = reserved
    try:
        restage.stage_y_read(103, 0, second_y)
    except AssertionError as exc:
        assert 'Y read collided with D commit' in str(exc)
    else:
        raise AssertionError('restaged Y/D collision was not detected')
    restage.tree.slice_slots[0][free_slot] = None
    restage.tree.step(104)
    assert restage.stats['tile_y_reads'] == before_reads + 1
    assert restage.events[-1] == ('tile_y_read',104,0,1,0,0)
    # Hand costs include duplicate and remote occurrences, and bitmap reset.
    assert ffn.worklist_prep_cost([5,5,8], True)['worklist_prep_cycles'] == 6
    assert ffn.worklist_prep_cost([5,5,8])['worklist_prep_cycles'] == 4
    assert ffn.worklist_prep_cost([])['worklist_prep_cycles'] == 0
    assert ffn.worklist_prep_cost([5,5,8], True, legacy=True)['worklist_prep_cycles'] == 0
    assert ffn.worklist_prep_cost([0,1023], True)['ep_lookup_cycles'] == 2
    for invalid in (-1,1024,65535):
        try:
            ffn.worklist_prep_cost([invalid])
        except ValueError:
            pass
        else:
            raise AssertionError('out-of-range ranked ID accepted')
    for chips in (1, 3, 5, 8):
        ranges = [ffn.ep_expert_range(17, chips, chip) for chip in range(chips)]
        assert ranges[0][0] == 0 and ranges[-1][1] == 17
        assert all(ranges[chip][1] == ranges[chip+1][0] for chip in range(chips-1))
        assert max(end-first for first,end in ranges)-min(end-first for first,end in ranges) <= 1
        assert all(ranges[ffn.ep_owner(expert,17,chips)][0] <= expert <
                   ranges[ffn.ep_owner(expert,17,chips)][1] for expert in range(17))
    plain_work, plain_steps = build_work(base, 1, steps=1)
    plain = Scheduler(plain_work, plain_steps, cfg, ideal_data=True, drain=False).run()
    ep_work, ep_steps = build_work(base, 1, steps=1, ep_partial=True)
    ep_steps[0]['ranked_ids'].append(255)  # remote ID must still be matched
    ep = Scheduler(ep_work, ep_steps, cfg, ideal_data=True, drain=False).run()
    assert ep['stats']['worklist_prep_wait'] == 15
    assert ep['compute_cycles'] - plain['compute_cycles'] == 8
    ffn.configure(base)
    ff_plain, _ = ffn.step_cycles([1]*6, 1, 4, cold_start=True)
    ff_ep, _ = ffn.step_cycles([1]*6, 1, 4, cold_start=True, ep_enabled=True,
        ranked_ids=ep_steps[0]['ranked_ids'])
    assert ff_ep - ff_plain == 8
    assert ff_ep == ep['compute_cycles']
    grouped = {}
    for item in plain_work:
        identity = item.cls, item.expert
        if identity not in grouped:
            grouped[identity] = dict(hidden=item.geometry['hidden'], inter=item.geometry['inter'],
                wdtype=item.geometry['wdtype'], tokens=list(item.tokens), expert=item.expert,
                bias_en=item.bias_words > 0)
            grouped[identity]['class'] = item.cls
    specs = list(grouped.values())
    no_match = estimate_service(specs, 1, cfg, ranked_ids=[5,5,8])
    with_match = estimate_service(specs, 1, cfg, ep_partial=True, ranked_ids=[5,5,8])
    assert with_match['dedup_cycles'] == 4 and with_match['ep_lookup_cycles'] == 2
    for field in ('compute_cycles','capture_cycles','final_dma','occupancy_cycles'):
        assert with_match[field]-no_match[field] == 2
    bias_sizing()
    # DRAIN is issued at 100, arrives at 100+down_lat, and reads after tile_y_lat.
    # A commit at that local edge must defer the read, even though issue 100
    # itself did not collide. This detects arbitration on the wrong edge.
    collision_work, collision_states = build_work(base, 1, steps=1)
    collision = Scheduler(collision_work, collision_states, cfg)
    read_cycle = 100 + cfg.down_lat + cfg.tile_y_lat
    collision.current = dict(op=('D',0), done=read_cycle)
    collision.drain_queue.append((0,0,0))
    collision.cycle = 100
    collision.down()
    collision.cycle = 100 + cfg.down_lat
    collision.arrivals()
    collision.cycle = read_cycle
    collision.capture_y()
    assert len(collision.tile_y_reads) == 1 and collision.stats['drain_commit_yield'] == 1
    assert not any(q for q in collision.tree.tq)
    collision.current = None
    collision.d_commit_cycle = read_cycle
    try:
        collision.capture_y()
    except AssertionError as exc:
        assert 'Y read collided with D commit' in str(exc)
    else:
        raise AssertionError('same-edge Y/D collision was not detected')
    # Negative injection above popped its descriptor before asserting.
    collision.tile_y_reads.append((read_cycle,(0,0,0)))
    collision.cycle += 1
    collision.capture_y()
    assert all(q and q[0][0] == read_cycle+1 for q in collision.tree.tq)
    for fmt in sorted(ffn.WFORMATS):
        for enabled in (True, False, 'UNVERIFIED'):
            g = up.shape_geometry(2880, 1440, fmt)
            tail = ffn.bias_words(g['hidden'], g['iv'], enabled)
            item = Pass(0,0,0,'routed',(0,),g,0,0,tail)
            test = Scheduler([item], {0:dict(batch=1,geometry=g,passes=[item])},
                             cfg, ideal_data=True, drain=False)
            observed = test.run()
            assert observed['stats'].get('bias_reads',0) == (3 if enabled is True else 0)
            assert test.phase_bias is None
            assert observed['stored_words'] == g['gu_words']+g['d_words']+(3 if enabled is True else 0)
    parity = []
    for key in ('deepseek-v4.1-flash', 'glm-4.5', 'qwen3-next-80b', 'gpt-oss-120b', 'deepseek-v3.2'):
        for n in (1, 4):
            work, states = build_work(models[key], n, steps=1)
            result = simulate(models[key], n, steps=1, pipeline=cfg)
            assert result['stats']['cmd_flits'] == 2 * result['passes']
            assert result['stats']['x_pops'] == result['stats']['x_flits']
            segments = len(states[0]['geometry']['y_segments'])
            assert result['stats']['y_packets'] == n * 64 * segments
            assert result['stats']['tile_v_clear'] == n * 64
            assert result['analytical_with_explicit_stalls'] == result['compute_cycles'], result
            # Public analytical API checked against an actual expert worklist.
            # Ideal operands isolate MAC assumptions from H/X/drain waits.
            work, states = build_work(models[key], n, steps=1)
            intrinsic = Scheduler(work, states, cfg, ideal_data=True, drain=False).run()
            ffn.configure(models[key])
            routed = {}
            for item in work:
                if item.cls == ffn.ACTIVE_CLASS:
                    routed.setdefault(item.expert, set()).update(item.tokens)
            analytical, _ = ffn.step_cycles([len(tokens) for tokens in routed.values()], n, 4,
                ffn.effective_overhead(2*(cfg.mac_fill+cfg.mac_drain), cfg.rram_lat, 'overlap'))
            words = sum(len(matrix_sequence(item.geometry, phase)) for item in work for phase in ('GU','D'))
            bias_reads = sum(ffn.bias_read_words(item.geometry['hidden'], item.geometry['iv'], item.bias_words > 0) for item in work)
            fills = (cfg.mac_fill + cfg.mac_drain) * sum(1 + len(item.geometry['d_sweep_cols']) for item in work)
            prep = ffn.worklist_prep_cost(states[0]['ranked_ids'])['worklist_prep_cycles']
            expected = words + bias_reads + fills + prep
            assert analytical == expected, ('independent ffn.step_cycles mismatch',key,n,analytical,expected)
            parity.append(dict(model=key,batch=n,ffn_step_cycles=analytical,
                independent_sequence_cycles=expected,scheduler_compute_cycles=intrinsic['compute_cycles'],
                observed_command_wait=intrinsic['stats'].get('command_wait',0)))
    # A drained restart has no live state and pays the cold class copy again.
    restart_work, restart_steps = build_work(base, 1, steps=1)
    restart_sim = Scheduler(restart_work, restart_steps, cfg)
    first = restart_sim.run()
    assert any(context['acknowledged'] for context in restart_sim.contexts)
    origin = restart_sim.stop_after_drain()
    assert origin >= first['final_dma']
    restart_work, restart_steps = build_work(base, 1, steps=1)
    restart_sim.restart(restart_work, restart_steps)
    restarted = restart_sim.run()
    cold_first = context_miss_cost(cfg) + ffn.worklist_prep_cost(restart_steps[0]['ranked_ids'])['worklist_prep_cycles']
    assert first['first_phase'] == restarted['first_phase'] - origin == cold_first
    assert first['compute_cycles'] == restarted['compute_cycles'] - origin
    assert first['step_capture'][0] < first['final_dma']
    result = simulate(base, 4, steps=3, pipeline=cfg)
    assert len(result['step_capture']) == 3
    assert result['stats']['max_x_fifo'] <= 128
    assert result['stats']['max_tile_up_descriptors'] <= 4
    result = simulate(models['deepseek-v3.2'], 4, steps=1, pipeline=cfg)
    assert result['stats']['d_sweep_extra'] == result['passes'] * (cfg.mac_fill + cfg.mac_drain)
    assert result['stats']['y_packets'] == 4 * 64 * 2
    assert result['analytical_with_explicit_stalls'] == result['compute_cycles'], result
    result = simulate(base, 4, steps=2, pipeline=cfg, transition=models['qwen3-next-80b'])
    assert result['stats']['context_copies'] >= 3
    assert result['analytical_with_explicit_stalls'] == result['compute_cycles'], result
    try:
        build_work(models['deepseek-v3.2'], 64, steps=1)
    except ValueError as exc:
        assert 'B_max 45' in str(exc)
    else:
        raise AssertionError('oversized batch accepted')
    for key in ('gpt-oss-120b', 'gpt-oss-20b'):
        for n in (1, 4):
            biased = simulate(models[key], n, steps=1, pipeline=cfg)
            assert biased['stats']['bias_reads'] == 3 * biased['passes']
            assert biased['analytical_with_explicit_stalls'] == biased['compute_cycles']
    # A skew on one tile must fail the phase-start assertion.
    work, states = build_work(base, 1, steps=1)
    skewed = Scheduler(work, states, cfg)
    # Preparation delays GU after CMD receipt. Make the injected arrival
    # miss that actual start edge rather than consume its new timing margin.
    skewed.tile_skew['CMD', 63] = ffn.worklist_prep_cost(states[0]['ranked_ids'])['worklist_prep_cycles'] + 1
    try:
        skewed.run()
    except AssertionError as exc:
        assert '64-tile phase starts differ' in str(exc)
    else:
        raise AssertionError('one-tile skew went undetected')
    work, states = build_work(base, 1, steps=1)
    skewed = Scheduler(work, states, cfg)
    skewed.tile_skew['X', 63] = 1000
    try:
        skewed.run()
    except AssertionError as exc:
        assert '64-tile operand readiness differs' in str(exc)
    else:
        raise AssertionError('one-tile operand skew went undetected')
    # Pipeline depths alter the assumed fill/drain cost.
    alternative = Pipeline(**dict(vars(cfg), mac_fill=cfg.mac_fill + 2, mac_drain=cfg.mac_drain + 3))
    changed = intrinsic_costs(base, alternative)
    assert changed['overhead'] == costs['overhead'] + 10
    costs['independent_step_parity'] = parity
    return costs


def bias_sizing():
    """Reproduce packed image sizes and phase-local raw-word reads."""
    rows = []
    for hidden, inter in ((2880, 1440), (5120, 2304), (8192, 2304)):
        gu, d = ffn.bias_phase_words(hidden, inter)
        rows.append(dict(hidden=hidden, virtual_inter=inter,
                         stored_words=ffn.bias_words(hidden, inter),
                         gu_raw_words=list(gu), d_raw_words=list(d),
                         phase_read_words=len(gu)+len(d),
                         gu_context_bytes=4*ffn.cdiv(inter,64),
                         d_context_bytes=2*ffn.cdiv(hidden,64)))
    assert rows[0]['stored_words'] == 2 and rows[0]['phase_read_words'] == 3
    assert rows[-1]['d_raw_words'] == [1,2,3]
    return dict(cases=rows, context_bytes_per_tile=256,
                context_bytes_per_chip=256*64, raw_word_bytes=128,
                lifetime='phase-local; no cross-phase bias epoch')


def service_examples():
    rows = []
    for key in ('deepseek-v4.1-flash', 'qwen3-next-80b'):
        work, _ = build_work(ffn.load_models()[key], 20, steps=1, seed=1)
        grouped = {}
        for item in work:
            identity = item.cls, item.expert
            if identity not in grouped:
                grouped[identity] = dict(expert=item.expert,
                    hidden=item.geometry['hidden'], inter=item.geometry['inter'],
                    wdtype=item.geometry['wdtype'], tokens=set(), bias_en=item.bias_words > 0)
                grouped[identity]['class'] = item.cls
            grouped[identity]['tokens'].update(item.tokens)
        specs = []
        for record in grouped.values():
            record['tokens'] = sorted(record['tokens'])
            specs.append(record)
        result = estimate_service(specs, 20)
        rows.append(dict(model=key, **{field: result[field] for field in
            ('passes','compute_cycles','occupancy_cycles','standalone_compute_cycles',
             'capture_cycles','final_dma','terminal_flush_cycles')}))
    return rows


def _step_starts(events, steps):
    """Cycle at which each step's first GU phase starts (after its worklist prep).

    Start-to-start periods cover whole steps. End-to-end periods would drop one
    GU, because the first GU of step k+1 runs before the last D of step k.
    """
    first = {info['passes'][0].pid: step for step, info in steps.items()}
    return {first[e[3]]: e[1] for e in events if e[0] == 'phase_start' and e[2] == 'GU' and e[3] in first}


def _service_specs(passes):
    """Group one step's passes back into per-expert estimate_service specs."""
    grouped = {}
    for item in passes:
        identity = item.cls, item.expert
        if identity not in grouped:
            grouped[identity] = dict(expert=item.expert, visit=item.visit, hidden=item.geometry['hidden'],
                                     inter=item.geometry['inter'], wdtype=item.geometry['wdtype'],
                                     tokens=set(), bias_en=item.bias_words > 0)
            grouped[identity]['class'] = item.cls
        grouped[identity]['tokens'].update(item.tokens)
    for record in grouped.values():
        record['tokens'] = sorted(record['tokens'])
    return list(grouped.values())


def _ffn_step_estimate(preset, info, batch, cfg):
    """ffn_perf.step_cycles on the exact routed counts of one simulated step."""
    ffn.configure(preset)
    occurrences = info['ranked_ids']
    counts = list(Counter(occurrences).values())
    overhead = ffn.effective_overhead(2 * (cfg.mac_fill + cfg.mac_drain), cfg.rram_lat, 'overlap')
    cycles, _ = ffn.step_cycles(counts, batch, 4, overhead, ranked_ids=occurrences)
    return cycles


def sustained_case(case):
    """Back-to-back micro-batches; per-step scheduler period vs. both estimators.

    case: (label, model key, visit-transition mode, batch, steps, seed, cfg dict,
    tree stages). Step 0 is the cold start and is excluded from the steady
    comparison; transition cases compare two-step periods (one per visit pair).
    """
    label, key, mode, batch, steps, seed, cfg_fields, tree = case
    cfg = Pipeline(**cfg_fields)
    saved = up.TILE_L1, up.L1_L2, up.L2_HUB
    if tree:
        up.TILE_L1, up.L1_L2, up.L2_HUB = tree
    isolated_tree_cost.cache_clear()
    try:
        models = ffn.load_models()
        model, transition = models[key], None
        if mode == 'latent-visits':
            visits = dict(ffn.visit_presets(model))
            model, transition = visits['routed'], visits['shared']
        work, states = build_work(model, batch, steps, seed, transition)
        sim = Scheduler(work, states, cfg)
        result = sim.run()  # run() keeps every bank/context/bias reuse assertion live
        presets = [transition if transition and step & 1 else model for step in range(steps)]
        ffn_est = [_ffn_step_estimate(presets[s], states[s], batch, cfg) for s in range(steps)]
        svc = [estimate_service(_service_specs(states[s]['passes']), batch, cfg) for s in range(steps)]
    finally:
        up.TILE_L1, up.L1_L2, up.L2_HUB = saved
        isolated_tree_cost.cache_clear()
    starts = _step_starts(sim.events, states)
    svc_est = [r['compute_cycles'] for r in svc]
    occ_est = [r['occupancy_cycles'] for r in svc]
    group = 2 if transition else 1
    first = group  # skip the cold first step / first visit pair
    periods, f_sum, s_sum, o_sum = [], [], [], []
    for s in range(first, steps - group + 1, group):
        if s + group not in starts:
            break
        periods.append(starts[s + group] - starts[s])
        f_sum.append(sum(ffn_est[s:s + group]))
        s_sum.append(sum(svc_est[s:s + group]))
        o_sum.append(sum(occ_est[s:s + group]))
    if not periods:
        raise ValueError('sustained comparison needs at least first+2 groups of steps')
    sim_period = sum(periods) / len(periods)
    ffn_period = sum(f_sum) / len(f_sum)
    svc_period = sum(s_sum) / len(s_sum)
    cap = [result['step_capture'][s] for s in range(steps)]
    cap_periods = [cap[s + group] - cap[s] for s in range(first, steps - group, group)]
    return dict(label=label, model=key, mode=mode or 'routed+shared', batch=batch, steps=steps,
                passes=result['passes'], context_copies=result['stats']['context_copies'],
                step_start=[starts[s] for s in range(steps)], step_capture=cap, compared_periods=len(periods),
                sim_period_cycles=sim_period, sim_capture_period_cycles=sum(cap_periods) / len(cap_periods),
                ffn_step_cycles=ffn_period, service_compute_cycles=svc_period,
                service_occupancy_cycles=sum(o_sum) / len(o_sum),
                gap_ffn_pct=100.0 * (sim_period - ffn_period) / ffn_period,
                gap_service_pct=100.0 * (sim_period - svc_period) / svc_period,
                cold_first_step=starts[group], waits={k: result['stats'].get(k, 0) for k in
                ('x_operand_wait', 'h_ready_wait', 'y_bank_wait', 'h_bank_wait', 'rram_latency_wait',
                 'command_wait', 'd_sweep_extra')},
                cfg=cfg_fields, tree=tree)


def _run_cases(cases, jobs):
    if jobs <= 1:
        return [sustained_case(c) for c in cases]
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(sustained_case, cases))


def sustained(cfg, batches=(16, 20, 24), steps=6, seed=1, jobs=1):
    """R8: V4.1 routed/shared class changes plus one Kimi-K3 latent geometry change."""
    base = vars(cfg)
    cases = [(f'V4.1 B={b}', 'deepseek-v4.1-flash', None, b, steps, seed, base, None) for b in batches]
    cases.append(('Kimi-K3 routed H=3584 <-> shared H=7168 B=20', 'kimi-k3', 'latent-visits', 20, steps + 2, seed, base, None))
    return _run_cases(cases, jobs)


def sensitivity(cfg, batch=20, steps=4, seed=1, jobs=1):
    """R9: one-step sensitivity of the steady V4.1 step period to each timing assumption."""
    base = vars(cfg)
    stage = lambda link: (link[0] + 1, 2 * (link[0] + 1) + 4)  # keep RTT == depth so links still stream
    deeper = (stage(up.TILE_L1), stage(up.L1_L2), stage(up.L2_HUB))
    variants = [('baseline', 'all defaults', {}, None),
                ('mac_fill', '+1 cycle', dict(mac_fill=cfg.mac_fill + 1), None),
                ('mac_drain', '+1 cycle', dict(mac_drain=cfg.mac_drain + 1), None),
                ('mac_fill+drain', '+4 each (8->16)', dict(mac_fill=cfg.mac_fill + 4, mac_drain=cfg.mac_drain + 4), None),
                ('activation', '+1 cycle', dict(activation=cfg.activation + 1), None),
                ('activation', '+16 cycles', dict(activation=cfg.activation + 16), None),
                ('quantizer', '+1 cycle', dict(quantizer=cfg.quantizer + 1), None),
                ('quantizer', '+16 cycles', dict(quantizer=cfg.quantizer + 16), None),
                ('rram_lat', '1->2 (prefetch 3)', dict(rram_lat=2, prefetch_words=None), None),
                ('rram_lat', '1->4 (prefetch 5)', dict(rram_lat=4, prefetch_words=None), None),
                ('down_lat', '+1 cycle', dict(down_lat=cfg.down_lat + 1), None),
                ('sync_lat', '+1 cycle', dict(sync_lat=cfg.sync_lat + 1), None),
                ('tile_y_lat', '+1 cycle', dict(tile_y_lat=cfg.tile_y_lat + 1), None),
                ('up-tree stages', '+1 per level ' + str(tuple(s for s, _ in deeper)), {}, deeper)]
    cases = []
    for name, step, change, tree in variants:
        fields = dict(base, **change)
        if 'prefetch_words' in change:
            fields['prefetch_words'] = fields['rram_lat'] + 1
        cases.append((f'{name} {step}', 'deepseek-v4.1-flash', None, batch, steps, seed, fields, tree))
    rows = _run_cases(cases, jobs)
    ref = rows[0]['sim_period_cycles']
    for (name, step, change, tree), row in zip(variants, rows):
        used = {'baseline': '-', 'mac_fill+drain': '8 (4+4)',
                'up-tree stages': str((up.TILE_L1[0], up.L1_L2[0], up.L2_HUB[0]))}
        row.update(parameter=name, step_change=step, value_used=getattr(cfg, name) if name in base else used[name],
                   delta_cycles=row['sim_period_cycles'] - ref,
                   delta_pct=100.0 * (row['sim_period_cycles'] - ref) / ref)
    return rows


def h_path_slack(cfg, model_key='deepseek-v4.1-flash', n_tok=4):
    """Cycles before the GU->H->D path becomes exposed (D(p) waits behind GU(p+1)).

    Exposed only if activation + H emission + down_lat + quantizer exceeds the
    shortest following GU phase. Uses the isolated up-tree primitive.
    """
    ffn.configure(ffn.load_models()[model_key])
    rows = []
    for cls in ('routed', 'shared'):
        inter = ffn.INTER if cls == 'routed' else ffn.SHARED_INTER
        g = up.shape_geometry(ffn.HIDDEN, inter, ffn.FORMATS[cls])
        emit, _ = isolated_tree_cost(ffn.HIDDEN, inter, g['wdtype'], n_tok, 'bf16')
        path = cfg.activation + emit + cfg.down_lat + cfg.quantizer
        gu = g['gu_words'] + cfg.mac_fill + cfg.mac_drain
        rows.append(dict(cls=cls, wdtype=g['wdtype'], h_path_cycles=path, h_emit_cycles=emit,
                         next_gu_cycles=gu, slack_cycles=gu - path))
    return rows


def _print_sustained(rows, freq):
    print('Sustained back-to-back micro-batches (bounded cycle model; step 0 cold start excluded).')
    print('Period = steady cycles per micro-batch (per visit pair for latent visits); gap = (sim - estimator)/estimator.')
    print(f"{'case':46s} {'steps':>5s} {'passes':>6s} {'copies':>6s} {'sim period':>11s} {'capture per':>11s} "
          f"{'ffn_perf':>10s} {'gap':>7s} {'est_service':>11s} {'gap':>7s} {'us':>7s}")
    for r in rows:
        print(f"{r['label']:46s} {r['steps']:5d} {r['passes']:6d} {r['context_copies']:6d} {r['sim_period_cycles']:11.0f} "
              f"{r['sim_capture_period_cycles']:11.0f} {r['ffn_step_cycles']:10.0f} {r['gap_ffn_pct']:+6.2f}% "
              f"{r['service_compute_cycles']:11.0f} {r['gap_service_pct']:+6.2f}% {r['sim_period_cycles'] / freq * 1e6:7.1f}")
        print(f"    {r['compared_periods']} steady periods; first steady GU start={r['cold_first_step']} cycles; "
              f"waits={json.dumps(r['waits'])}")


def _print_sensitivity(rows, freq):
    print('One-step timing sensitivity, V4.1 B=%d, %d back-to-back steps (bounded cycle model).' % (rows[0]['batch'], rows[0]['steps']))
    print(f"{'parameter':16s} {'value used':>12s} {'step':>24s} {'period cycles':>13s} {'delta':>8s} {'delta %':>9s} "
          f"{'est_service':>11s}")
    for r in rows:
        print(f"{r['parameter']:16s} {str(r['value_used']):>12s} {r['step_change']:>24s} {r['sim_period_cycles']:13.0f} "
              f"{r['delta_cycles']:+8.0f} {r['delta_pct']:+8.3f}% {r['service_compute_cycles']:11.0f}")
    cfg = Pipeline(**rows[0]['cfg'])
    print('H-path slack (n_tok=4): activation + H emission + down_lat + quantizer vs. next GU phase')
    for r in h_path_slack(cfg):
        print(f"  {r['cls']:6s} {r['wdtype']:4s}: H path {r['h_path_cycles']} cycles (emit {r['h_emit_cycles']}), "
              f"next GU {r['next_gu_cycles']} cycles, slack {r['slack_cycles']} cycles")
    print('RRAM latency is hidden by M19 prefetch (RRAM_LAT+1 words) up to min(4, MAC fill) cycles; larger is unsupported.')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--model', default='deepseek-v4.1-flash')
    ap.add_argument('--transition-model', default=None)
    ap.add_argument('--visit', choices=('routed', 'shared', 'dense'), default=None)
    ap.add_argument('--batch', type=int, default=20)
    ap.add_argument('--steps', type=int, default=3)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--ep-partial', action='store_true', help='EP output mode, also for BF16 partials')
    ap.add_argument('--partial-y', choices=('bf16', 'fp32'), default='bf16')
    ap.add_argument('--passes', type=int, default=None, help='repeat first real pass; use --no-drain')
    ap.add_argument('--no-drain', action='store_true')
    ap.add_argument('--ideal-data', action='store_true', help='calibration only; H/X dependencies omitted')
    ap.add_argument('--suite', action='store_true')
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--service-example', action='store_true', help='reproduce warm B=20 seed=1 local service table')
    ap.add_argument('--bias-sizing', action='store_true', help='reproduce packed phase bias sizing and raw-read counts')
    ap.add_argument('--sustained', action='store_true',
                    help='R8: back-to-back V4.1 B=16/20/24 and Kimi-K3 latent visits vs. ffn_perf/estimate_service')
    ap.add_argument('--sensitivity', action='store_true', help='R9: one-step timing sensitivity of the V4.1 step period')
    ap.add_argument('--batches', default='16,20,24', help='--sustained V4.1 batch list')
    ap.add_argument('--sustained-steps', type=int, default=None,
                    help='back-to-back steps (default 6 for --sustained, Kimi +2; 4 for --sensitivity)')
    ap.add_argument('--jobs', type=int, default=1, help='worker processes for --sustained/--sensitivity')
    ap.add_argument('--output-dir', default=None)
    ap.add_argument('--json', action='store_true')
    defaults = Pipeline()
    for name, value in vars(defaults).items():
        ap.add_argument('--' + name.replace('_', '-'), type=type(value), default=None if name == 'prefetch_words' else value)
    args = ap.parse_args()
    try:
        cfg = Pipeline(**{name: getattr(args, name) for name in vars(defaults)})
    except ValueError as exc:
        ap.error(str(exc))
    if args.batch < 1 or args.steps < 1 or cfg.prefetch_words < 1 or args.context_words < 17 or args.rram_lat < 1:
        ap.error('batch/steps/prefetch/RRAM latency must be positive; context_words must be at least 17')
    if any(v < 0 for k, v in vars(cfg).items() if k not in ('freq', 'link_gbs')) or cfg.freq <= 0 or cfg.link_gbs <= 0:
        ap.error('latencies must be nonnegative; frequency and link rate must be positive')
    models = ffn.load_models()
    if args.bias_sizing:
        print(json.dumps(bias_sizing(), indent=2))
        return
    if args.service_example:
        print(json.dumps(service_examples(), indent=2))
        return
    if args.check:
        print(json.dumps(dict(checks='PASS', candidate=checks(cfg)), indent=2))
        return
    if args.sustained or args.sensitivity:
        steps = args.sustained_steps or (6 if args.sustained else 4)
        if args.sustained:
            rows = sustained(cfg, tuple(int(b) for b in args.batches.split(',')), steps, args.seed, args.jobs)
            print(json.dumps(rows, indent=2) if args.json else '', end='\n' if args.json else '')
            if not args.json:
                _print_sustained(rows, cfg.freq)
        if args.sensitivity:
            rows = sensitivity(cfg, args.batch, steps, args.seed, args.jobs)
            if args.json:
                print(json.dumps(rows, indent=2))
            else:
                _print_sensitivity(rows, cfg.freq)
        return
    if args.suite:
        jobs = [(key, b, None) for key in ('deepseek-v4.1-flash', 'glm-4.5', 'qwen3-next-80b') for b in (1, 4, 20, 64)]
        jobs.extend([('deepseek-v3.2', 20, None), ('deepseek-v4.1-flash', 20, 'qwen3-next-80b')])
    else:
        jobs = [(args.model, args.batch, args.transition_model)]
    out = Path(args.output_dir) if args.output_dir else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    print('BOUNDED cycle model; not an RTL lockstep proof. R=4, down=512b, X FIFO=128.')
    print('Pipeline assumptions: ' + json.dumps(vars(cfg), sort_keys=True))
    for key, batch, transition in jobs:
        model = models[key]
        if args.visit == 'shared':
            model = dict(ffn.visit_presets(model)).get('shared') or dict(model, n_routed=0, top_k=0,
                     n_shared=1, shared_inter=model['n_shared'] * model['shared_inter'],
                     expert_proj_dim=None, _visit_class='shared')
        elif args.visit == 'dense':
            model = next(m for kind, _, m in ffn.layer_presets(model) if kind == 'dense')
        try:
            result = simulate(model, batch, args.steps, cfg, args.seed, models.get(transition),
                              args.partial_y, args.passes, not args.no_drain, args.ideal_data, args.ep_partial)
        except ValueError as exc:
            ap.error(str(exc))
        result.update(model=key, batch=batch, transition_model=transition)
        if out:
            (out / f'{key}_b{batch}_s{args.steps}_to_{transition or key}_{args.partial_y}_ep{int(args.ep_partial)}.json').write_text(json.dumps(result, indent=2))
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            s = result['stats']
            print(f"{key} B={batch} steps={args.steps} passes={result['passes']}: words={result['stored_words']} "
                  f"compute={result['compute_cycles']} capture={result['capture_cycles']} DMA={result['final_dma']} cycles")
            print(f"  candidate OVERHEAD={result['candidate']['overhead']:g}, warm STEP_EDGE={result['candidate']['step_edge']:g}, cold start={result['candidate']['cold_start']:g}; "
                  f"resource residual={result['intrinsic_residual']:g}; measured reconstruction={result['analytical_with_explicit_stalls']:g}")
            print(f"  independent compute prediction={result['independent_prediction']['compute_cycles']}, residual={result['prediction_compute_residual']} cycles; "
                  f"capture residual={result['prediction_capture_residual']} cycles")
            print('  waits/costs: ' + json.dumps({k: s.get(k, 0) for k in ('x_operand_wait', 'h_ready_wait',
                  'y_bank_wait', 'h_bank_wait', 'd_sweep_extra', 'command_wait', 'x_credit_blocked', 'egress_buffer_wait')}))
            print(f"  CTRL writes/read-ack flits={s['ctrl_flits']}; copies={s['context_copies']}; "
                  f"phase CMDs={s['cmd_flits']}; RRAM prefetch words={s.get('rram_prefetch_words',0)}; "
                  f"64-tile start assertions={s['lockstep_checks']}")


if __name__ == '__main__':
    main()
