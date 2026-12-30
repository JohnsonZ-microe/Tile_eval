"""Cycle-stepped rev4 tile / 64-tile tree integration. See SPEC.md for scope."""
from collections import deque
from functools import lru_cache
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE / 'vendor/rram_npu/model'))
sys.path.insert(0, str(ROOT / 'Tile_eval/rev4/model'))
import tile_cycles as tile
import up_tree_sim as up
from drain_leaf_timing import DrainLeafTiming


class ChipPass(tile.TileCycleModel):
    """One serial expert pass. Tile compute is symmetric; up links are not.

    The original synthetic credit timer and GU+2 H-loopback are replaced
    by the actual 64-leaf network. No independent network cost is added
    to an already completed standalone tile pass.
    """
    def __init__(self, fmt='fp4', n_tok=4, bias_en=False):
        super().__init__(fmt=fmt, n_tok=n_tok, bias_en=bias_en, drain=False)
        self.tree = up.Tree(self._sink)
        self.h_slices = {}
        self.h_emitted = []
        self.h_arrivals = deque()
        self.x_fifo = deque()
        self.x_arrivals = deque()
        self.x_returns = deque()
        self.x_credits = 128
        self.x_sent = 0
        self.h_enqueued = False
        self.x_pop_lanes = {}
        self.max_x_fifo = 0
        self.down_flits = 2  # GU CMD at 0; D CMD at 1
        self.first_hub = None
        self.phase_ref = None

    def _sink(self, c, packet):
        assert packet[0] == 'H'
        assert packet[1] not in self.h_slices
        self.h_slices[packet[1]] = c

    def _credits(self, st, t):
        pass  # actual per-link credits live in Tree, no synthetic timer

    def _latch(self, phases, t):
        for i, p in enumerate(phases):
            if t == up.DOWN_LAT + i:
                p.timing.latch = t

    def _fill(self, phases, t, st):
        gu, d = phases
        self.phase_ref = phases
        while self.x_returns and self.x_returns[0] <= t:
            self.x_returns.popleft()
            self.x_credits += 1
        while self.x_arrivals and self.x_arrivals[0][0] <= t:
            _, item = self.x_arrivals.popleft()
            self.x_fifo.append(item)
        self.max_x_fifo = max(self.max_x_fifo, len(self.x_fifo))
        assert len(self.x_fifo) <= 128
        if self.x_fifo and gu.timing.latch is not None:
            kind, idx, lane = self.x_fifo[0]
            kb = gu.words[gu.wi]['kb'] if gu.wi < len(gu.words) else gu.nkb
            writable = (idx <= 1 or kb >= (64 * (idx - 1) if kind == 'XS' else 2 * idx - 2))
            if writable:
                self.x_fifo.popleft()
                self.x_returns.append(t + 11)
                key = (kind, idx)
                self.x_pop_lanes[key] = self.x_pop_lanes.get(key, 0) + 1
                if self.x_pop_lanes[key] == self.n_tok:
                    (gu.xs_popped if kind == 'XS' else gu.x_popped)[idx] = True
                gu.x_si += 1
                st.counters['CNT_X_POP'] += 1
        while self.h_arrivals and self.h_arrivals[0] <= t:
            self.h_arrivals.popleft()
            d.h_done += 1
            st.counters['CNT_H_IN'] += 1
            if d.h_done == d.h_total:
                d.h_ready_cycle = t + self.lat['QUANT']

        # One down broadcast port, H first, then X/XS; CMDs own cycles 0,1.
        if t < 2:
            return
        hi = len(self.h_emitted)
        if hi < d.h_total:
            block = hi // self.n_tok
            first, last = (32 * block) // 36, (32 * block + 31) // 36
            if all(s in self.h_slices and self.h_slices[s] < t for s in range(first, last + 1)):
                self.h_emitted.append(t)
                self.h_arrivals.append(t + up.DOWN_LAT)
                self.down_flits += 1
                return
        if self.x_sent < len(gu.x_seq) and self.x_credits:
            self.x_arrivals.append((t + up.DOWN_LAT, gu.x_seq[self.x_sent]))
            self.x_sent += 1
            self.x_credits -= 1
            self.down_flits += 1

    def _launcher(self, phases, st, t):
        gu = phases[0]
        if not self.h_enqueued and st.h_q and st.h_q[0][1] <= t:
            cp, ready, beats = st.h_q.popleft()
            for leaf in range(64):
                # One launcher setup cycle, matching standalone _launcher.
                self.tree.enqueue(leaf, t + 1, ('H', leaf), beats)
            self.h_enqueued = True
            st.counters['CNT_UP_PKT'] += 1  # representative tile
        if self.h_enqueued and len(self.h_slices) < 64:
            self.tree.step(t)
            if not gu.retired and all(not q for q in self.tree.tq):
                gu.timing.sync1 = t  # last of all 64 leaf LAST transmissions
                gu.retired = True
                st.counters['CNT_SYNC1'] += 1
                st.counters['CNT_GU'] += 1

    def run(self):
        phases = [tile._Phase(i, name, self.fmt, self.n_tok, self.bias_en)
                  for i, name in enumerate(('GU', 'D'))]
        st = tile._SimState(self.lat['UP_CREDITS'])
        for t in range(200000):
            self._latch(phases, t)
            self._fill(phases, t, st)
            self._issue(phases, st, t)
            self._consume(phases, st, t)
            self._commit(phases, st, t)
            self._launcher(phases, st, t)
            d = phases[1]
            if d.retired and t >= max(st.yacc_free, d.timing.sync1 + 11):
                assert len(self.h_slices) == 64 and d.h_done == d.h_total
                assert st.counters['CNT_X_POP'] == 83 * self.n_tok
                return {
                    'cycles': t + 1, 'fmt': tile.FORMATS[self.fmt], 'n_tok': self.n_tok,
                    'phases': [{name: getattr(p.timing, name) for name in tile.PhaseTiming.__slots__}
                               for p in phases],
                    'h_slice_arrival': [self.h_slices[i] for i in range(64)],
                    'h_broadcast_cycles': self.h_emitted,
                    'h_ready_cycle': d.h_ready_cycle, 'y_commit_complete': st.yacc_free,
                    'max_x_fifo': self.max_x_fifo, 'down_flits': self.down_flits,
                    'up_root_beats': self.tree.hub_beats,
                    'stalls_per_tile': st.stalls, 'counters_per_tile': st.counters,
                }
        raise RuntimeError('chip pass deadlock: no result emitted')


@lru_cache(maxsize=None)
def pass_profile(fmt, n_tok, bias_en=False):
    return ChipPass(fmt, n_tok, bias_en).run()


def drain(batch, buffer_hold=0):
    """Final Y only. Written-slot DRAIN handshake timing and finite tree credits.

    buffer_hold is cycles from final hub beat to external consumer release.
    A zero hold still has a next-cycle handoff; SPEC EXP-Y-001 records it.
    """
    if batch < 1 or buffer_hold < 0:
        raise ValueError('batch must be positive and buffer_hold nonnegative')
    received = [0] * batch
    done = [None] * batch
    releases = []
    def sink(c, packet):
        token = packet[2]
        received[token] += 1
        if received[token] == 64:
            done[token] = c
            releases.append(c + 1 + buffer_hold)
    tree = up.Tree(sink)
    source = DrainLeafTiming(tree)
    free, nxt = 2, 0
    for c in range(1000000 + batch * buffer_hold):
        while releases and releases[0] <= c:
            releases.pop(0)
            free += 1
        if free and nxt < batch:
            free -= 1
            for leaf in range(64):
                # Descriptor arrival; source starts only when this leaf is idle.
                tree.enqueue(leaf, c + up.DOWN_LAT,
                             ('Y', leaf, nxt), 10)
            nxt += 1
        source.step(c)
        if done[-1] is not None:
            return dict(cycles=c + 1, token_capture_cycles=done,
                        root_beats=tree.hub_beats, buffer_hold=buffer_hold,
                        leaf_timing=source.report())
    raise RuntimeError('Y drain deadlock')


def support_reasons(m):
    """Complete native rev4 gate: never substitute a different network."""
    reasons = []
    if m['hidden'] != 5120:
        reasons.append('hidden != 5120')
    if m.get('moe_inter') != 2304:
        reasons.append('routed intermediate != 2304')
    if m.get('n_shared') and m.get('shared_inter') != 2304:
        reasons.append('shared intermediate != 2304')
    if m.get('layers_dense'):
        reasons.append('dense/virtual-expert mapping not implemented by fixed rev4')
    if m.get('expert_proj_dim'):
        reasons.append('latent projection / multiple visits unsupported')
    if m.get('act') != 'swiglu_clamp' or m.get('act_params') != {'limit': 10.0}:
        reasons.append('activation differs from fixed V4.1 clamp contract')
    if m.get('expert_bias') not in (True, False):
        reasons.append('expert_bias unknown')
    if m.get('route_weight_at') != 'h':
        reasons.append('WPLACE=h required; no numerical rewrite authorized')
    return reasons
