"""Finite-resource generic extension of rev4 timing; see SPEC.md."""
from collections import deque
from functools import lru_cache
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'rev4'))
from npu_cycles import ChipPass, tile, up
from drain_leaf_timing import DrainLeafTiming
import ffn_perf as ffn
sys.path.insert(0, str(HERE))


def ceildiv(a, b):
    return (a + b - 1) // b


def chunks(inter):
    if not isinstance(inter, int) or inter <= 0:
        raise ValueError('intermediate must be a positive integer')
    count = ceildiv(inter, 2304)
    width = ceildiv(ceildiv(inter, count), 64) * 64
    return [dict(index=i, offset=i*width, valid=min(width, inter-i*width), padded=width)
            for i in range(count)]


def geometry(hidden, inter, fmt):
    if hidden <= 0 or hidden > 8192 or hidden % 32 or inter <= 0 or inter > 2304 or inter % 64:
        raise ValueError('H must be 32-aligned <=8192; virtual I must be 64-aligned <=2304')
    wb, sb, block = ffn.WFORMATS[fmt]
    yc = ceildiv(hidden, 64)
    sweep = 64 if block == 128 and yc > 80 else 80
    return dict(hidden=hidden, inter=inter, hcols=inter//64, ycols=yc,
                cpw=32//wb, scale_bits=sb, period=block//32,
                sweeps=[min(sweep, yc-i) for i in range(0, yc, sweep)],
                xflits=ceildiv(hidden, 64), xsflits=ceildiv(hidden, 2048))


def words(g, phase, bias):
    out = []
    if bias:
        gu_bytes, d_bytes = 4*g['hcols'], 2*g['ycols']
        ids = range(ceildiv(gu_bytes, 128)) if phase == 'GU' else range(gu_bytes//128, ceildiv(gu_bytes+d_bytes, 128))
        out.extend(dict(kind='B', kb=0, g=0, bidx=i, sweep=0) for i in ids)
    cols = [2*g['hcols']] if phase == 'GU' else g['sweeps']
    nkb = (g['hidden'] if phase == 'GU' else g['inter'])//32
    for sweep, c in enumerate(cols):
        ng = ceildiv(c, g['cpw'])
        sw = ceildiv(c*g['scale_bits'], 1024)
        for kb in range(nkb):
            if kb % g['period'] == 0:
                out.extend(dict(kind='S', kb=kb, g=0, swi=i, sweep=sweep) for i in range(sw))
            out.extend(dict(kind='W', kb=kb, g=i, sweep=sweep,
                            last=(kb == nkb-1 and i == ng-1)) for i in range(ng))
    return out


def image_bytes(hidden, inter, fmt, bias):
    total = 0
    for chunk in chunks(inter):
        g = geometry(hidden, chunk['padded'], fmt)
        count = len(words(g, 'GU', False)) + len(words(g, 'D', False))
        if bias:
            count += ceildiv(2*(2*g['hcols']+g['ycols']), 128)
        total += count*128*64
    return total


class GenericPass(ChipPass):
    def __init__(self, hidden, inter, fmt, n_tok, bias=False, act_latency=24):
        if type(bias) is not bool or act_latency < 1:
            raise ValueError('explicit boolean bias and positive ACT latency required')
        super().__init__(fmt, n_tok, bias)
        self.g = geometry(hidden, inter, fmt)
        self.lat['ACT'] = act_latency
        self.lat['ACT_COLS'] = self.g['hcols']
        self.d_sweeps_done = 0
        self.sweep_events = []
        self.sweep_resume = 0
        self.d_first_matrix_issue = None

    def _phases(self):
        phases = []
        for i, name in enumerate(('GU', 'D')):
            p = tile._Phase(i, name, self.fmt, self.n_tok, self.bias_en)
            p.words = words(self.g, name, self.bias_en)
            p.nkb = (self.g['hidden'] if name == 'GU' else self.g['inter'])//32
            p.ncols = self.g['cpw']
            p.x_popped = [False]*self.g['xflits']
            p.xs_popped = [False]*self.g['xsflits']
            p.x_seq = []
            if name == 'GU':
                for grp in range(self.g['xsflits']):
                    p.x_seq += [('XS', grp, lane) for lane in range(self.n_tok)]
                    p.x_seq += [('X', x, lane) for x in range(grp*32, min((grp+1)*32,self.g['xflits']))
                                for lane in range(self.n_tok)]
            p.h_total = (self.g['inter']//32)*self.n_tok
            p.hup_beats = ceildiv(self.g['hcols']*self.n_tok, 8)
            phases.append(p)
        return phases

    def _fill(self, phases, t, st):
        gu, d = phases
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
            writable = idx <= 1 or kb >= (64*(idx-1) if kind == 'XS' else 2*idx-2)
            # Small generic GU column counts invalidate rev4's >=9-word
            # distance argument. Never overwrite an operand still in RQ.
            pending_old = idx > 1 and any(e['phase'] is gu and e['word']['kind']=='W'
                and e['word']['kb']//(64 if kind=='XS' else 2)==idx-2 for e in st.rq)
            if writable and not pending_old:
                self.x_fifo.popleft()
                self.x_returns.append(t+11)
                key = (kind,idx)
                self.x_pop_lanes[key] = self.x_pop_lanes.get(key,0)+1
                if self.x_pop_lanes[key] == self.n_tok:
                    (gu.xs_popped if kind=='XS' else gu.x_popped)[idx] = True
                gu.x_si += 1
                st.counters['CNT_X_POP'] += 1
        while self.h_arrivals and self.h_arrivals[0] <= t:
            self.h_arrivals.popleft()
            d.h_done += 1
            st.counters['CNT_H_IN'] += 1
            if d.h_done == d.h_total:
                d.h_ready_cycle = t+self.lat['QUANT']
        if t < 2:
            return
        hi = len(self.h_emitted)
        if hi < d.h_total:
            block = hi//self.n_tok
            first, last = 32*block//self.g['hcols'], (32*block+31)//self.g['hcols']
            if all(s in self.h_slices and self.h_slices[s] < t for s in range(first,last+1)):
                self.h_emitted.append(t)
                self.h_arrivals.append(t+up.DOWN_LAT)
                self.down_flits += 1
                return
        if self.x_sent < len(gu.x_seq) and self.x_credits:
            self.x_arrivals.append((t+up.DOWN_LAT,gu.x_seq[self.x_sent]))
            self.x_sent += 1
            self.x_credits -= 1
            self.down_flits += 1

    def _issue(self, phases, st, t):
        d = phases[1]
        if phases[0].wi == len(phases[0].words) and d.wi < len(d.words):
            if d.words[d.wi]['sweep'] > self.d_sweeps_done or t < self.sweep_resume:
                st.stalls['d_sweep_fence'] += 1
                return
        previous=d.wi
        super()._issue(phases, st, t)
        if d.wi>previous and d.words[previous]['kind']=='W' and self.d_first_matrix_issue is None:
            self.d_first_matrix_issue=t

    def _commit(self, phases, st, t):
        while st.commits and st.commits[0][0] <= t:
            _, p, w = st.commits.popleft()
            p.timing.last_commit = t
            if not w['last']:
                continue
            if p.phase == 'GU':
                p.act_start = t+1
                self._arm_hup(p,st)
            else:
                rows = self.n_tok*ceildiv(self.g['sweeps'][w['sweep']],8)
                trigger = max(t+1,st.yacc_free+1)
                # Four-lane sequencer also scans every disabled token lane.
                st.yacc_free = (trigger+self.lat['YACC_WARM']+rows*self.lat['YACC_ROW']
                                + (4-self.n_tok))
                self.sweep_resume = st.yacc_free+1
                self.d_sweeps_done += 1
                self.sweep_events.append(dict(sweep=w['sweep'], last_commit=t,
                                              yacc_complete=st.yacc_free, rows=rows))
                if self.d_sweeps_done == len(self.g['sweeps']):
                    p.timing.sync1 = trigger
                    p.retired = True
                    st.counters['CNT_SYNC1'] += 1
                    st.counters['CNT_D'] += 1

    def run(self):
        phases = self._phases()
        st = tile._SimState(self.lat['UP_CREDITS'])
        st.stalls['d_sweep_fence'] = 0
        for t in range(200000):
            self._latch(phases,t)
            self._fill(phases,t,st)
            self._issue(phases,st,t)
            self._consume(phases,st,t)
            self._commit(phases,st,t)
            self._launcher(phases,st,t)
            d = phases[1]
            if d.retired and t >= max(st.yacc_free,d.timing.sync1+11):
                assert len(self.h_slices)==64 and d.h_done==d.h_total
                assert st.counters['CNT_X_POP']==len(phases[0].x_seq)
                assert st.counters['CNT_RRAM_RD']==sum(len(p.words) for p in phases)
                return dict(cycles=t+1, geometry=self.g, n_tok=self.n_tok,
                            fmt=tile.FORMATS[self.fmt], bias=self.bias_en, act_latency=self.lat['ACT'],
                            phases=[{k:getattr(p.timing,k) for k in tile.PhaseTiming.__slots__} for p in phases],
                            h_slice_arrival=[self.h_slices[i] for i in range(64)],
                            h_broadcast_cycles=self.h_emitted, h_ready_cycle=d.h_ready_cycle,
                            d_first_matrix_issue=self.d_first_matrix_issue,
                            sweep_events=self.sweep_events, max_x_fifo=self.max_x_fifo,
                            up_root_beats=self.tree.hub_beats, down_flits=self.down_flits,
                            counters_per_tile=st.counters, stalls_per_tile=st.stalls)
        raise RuntimeError('generic pass timed out')


@lru_cache(maxsize=None)
def profile(hidden, inter, fmt, n_tok, bias=False, act_latency=24):
    return GenericPass(hidden, inter, fmt, n_tok, bias, act_latency).run()


@lru_cache(maxsize=None)
def drain(hidden,batch,element_bytes=2,buffer_hold=0):
    if hidden <= 0 or hidden > 8192 or batch < 1 or element_bytes not in (2,4) or buffer_hold < 0:
        raise ValueError('invalid drain arguments')
    yc = ceildiv(hidden,64)
    segcols = 10240//(64*element_bytes)
    segments = []
    for token in range(batch):
        for start in range(0,yc,segcols):
            lengths = [max(0,min(yc,hidden-leaf*yc,start+segcols)-start)*element_bytes for leaf in range(64)]
            segments.append(dict(token=token,start=start,bytes=lengths,
                                 phits=[max(1,ceildiv(n,16)) for n in lengths]))
    received = [0]*len(segments)
    done = [None]*len(segments)
    releases = deque()
    def sink(c,p):
        idx=p[2]
        received[idx]+=1
        if received[idx]==64:
            done[idx]=c
            releases.append(c+1+buffer_hold)
    tree=up.Tree(sink)
    source=DrainLeafTiming(tree)
    nxt,free=0,2
    for c in range(1000000+batch*buffer_hold):
        while releases and releases[0]<=c:
            releases.popleft(); free+=1
        if free and nxt<len(segments):
            for leaf in range(64):
                tree.enqueue(leaf,c+up.DOWN_LAT,
                             ('Y',leaf,nxt),segments[nxt]['phits'][leaf])
            nxt+=1; free-=1
        source.step(c)
        if done[-1] is not None:
            assert sum(sum(s['bytes']) for s in segments)==hidden*batch*element_bytes
            return dict(cycles=c+1,segments=len(segments),segment_capture_cycles=done,
                        payload_bytes=hidden*batch*element_bytes,root_beats=tree.hub_beats,
                        partial_format='bf16' if element_bytes==2 else 'fp32',buffer_hold=buffer_hold,
                        leaf_timing=source.report())
    raise RuntimeError('generic drain timed out')
