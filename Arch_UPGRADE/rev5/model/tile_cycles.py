"""Rev5 cycle-stepped performance model (not a bit/cycle-exact RTL replacement).

The immutable Rev4 scheduler is the STEP baseline. Vector timing models the
serialized controller and bounded link, with explicit external response times.
All cycle fields are edge indices; missing environment inputs are never zero.
Python >=3.6, standard library only.
"""
from collections import deque
import importlib.util
import math
from pathlib import Path
import struct

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    '_rev5_frozen_rev4_cycles', str(ROOT / 'baseline/Tile_eval/rev4/model/tile_cycles.py'))
rev4 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rev4)
FORMATS = rev4.FORMATS
LATENCIES = dict(rev4.LATENCIES)


def _bits(x):
    return struct.unpack('>I', struct.pack('>f', x))[0]


PRESETS = {
    'clamp10': (_bits(1), 0xff800000, _bits(10), _bits(-10), _bits(10), 0, 0, 0),
    'swiglu': (_bits(1), 0xff800000, 0x7f800000, 0xff800000, 0x7f800000, 0, 0, 0),
    'oai': (_bits(1.702), 0xff800000, _bits(7), _bits(-7), _bits(7), _bits(1), 0, 0),
    'situ': (_bits(1), 0xff800000, 0x7f800000, 0xff800000, 0x7f800000, 0, _bits(4), _bits(25)),
}
# Request acceptance -> wrapper response visible after NBA. Consumers sample
# one edge later. These are RTL-derived, not measured qualification.
PORT_VISIBLE = {'bank_write': 0, 'bank_read': 2, 'mul': 4, 'add': 7, 'param': 4}
LATENCY_EVIDENCE = {
    'ports': dict(status='rtl_derived', visible_edges=PORT_VISIBLE,
                  consumer_extra_edges=1, next_request_extra_edges=1,
                  sources=['rtl/pe5_vec_bank_port.sv', 'rtl/pe5_yacc.sv',
                           'rtl/pe5_param_reader.sv']),
    'act': dict(status='contract_and_existing_supplementary_simulation',
                pipeline_cycles=[24, 64], visible_edges=[23, 63], ii=1,
                source='docs/ACTIVATION.md'),
    'step': dict(status='inherited_partially_calibrated',
                 source='baseline/Tile_eval/rev4/docs/CYCLE_MODEL.md'),
}
STEP_LIMITS = [
    'Rev4 ordered-input fill abstracts registered pop/write/issue edges.',
    'Rev4 standalone DRAIN uses CRD-only yield, not the full same-bank commit fence.',
    'Rev4 autonomous stimulus is not raw CTRL/CMD/X/H input replay.',
    'STEP model equality is baseline compatibility, not RTL calibration.',
]
ENV_KEYS = {'x_gap', 'h_gap', 'hub_turn', 'up_credit_period', 'row_delay',
            'main_ready_delay', 'coef_delay_mean', 'coef_delay_scale',
            'release_delay', 'credit_pauses'}


def activation_config(config):
    if isinstance(config, str):
        key = config.lower().replace('legacy ', '')
        if key not in PRESETS:
            raise ValueError('unknown activation preset: ' + config)
        config = PRESETS[key]
    config = tuple(config)
    if len(config) != 8 or any(type(x) is not int or not 0 <= x <= 0xffffffff for x in config):
        raise ValueError('activation requires eight uint32 configuration words')
    v = [struct.unpack('>f', struct.pack('>I', x))[0] for x in config]
    if (not all(math.isfinite(v[i]) for i in (0, 5, 6, 7)) or
            any(math.isnan(v[i]) for i in (1, 2, 3, 4)) or
            v[6] < 0 or v[7] < 0 or v[1] > v[2] or v[3] > v[4]):
        raise ValueError('illegal ACT configuration')
    return config


def rev4_compat(**overrides):
    """Explicit legacy environment assumptions, not measured chip latencies."""
    env = dict(x_gap=1, h_gap=1, up_credit_period=1, hub_turn=2)
    env.update(overrides)
    return env


def _environment(value):
    if value == 'rev4_compat':
        value = rev4_compat()
    env = dict(value or {})
    if set(env) - ENV_KEYS:
        raise ValueError('unknown environment keys: ' + ', '.join(sorted(set(env) - ENV_KEYS)))
    for k, v in env.items():
        if k == 'credit_pauses':
            previous = -1
            for pair in v:
                if len(pair) != 2 or any(type(x) is not int for x in pair):
                    raise ValueError('credit pause needs integer [start, end)')
                a, b = pair
                if a < 0 or b <= a or a < previous:
                    raise ValueError('credit pauses must be ordered and nonoverlapping')
                previous = b
        elif v is not None:
            minimum = 1 if k in ('x_gap', 'h_gap', 'up_credit_period', 'row_delay',
                                  'coef_delay_mean', 'coef_delay_scale', 'release_delay') else 0
            if type(v) is not int or v < minimum:
                raise ValueError('%s must be an integer >= %d or null' % (k, minimum))
    return env


class TileReport(rev4.TileReport):
    def __init__(self):
        super().__init__()
        self.total_cycles = self.finish_cycle = None
        self.compute_done_cycle = self.last_output_cycle = self.done_cycle = None
        self.release_cycle = self.lease_release_cycle = None
        self.events = []
        self.segments = []
        self.resources = {}
        self.unresolved = []
        self.assumptions = {}
        self.limitations = []
        self.config = {}
        self.status = 'unresolved_environment'
        self.calibration = 'not_calibrated'

    def stage_timeline(self):
        stages = {}
        for event in self.events:
            name = event.get('stage')
            if name is None:
                continue
            if name not in stages:
                stages[name] = dict(stage=name, first_edge=event['cycle'], last_edge=event['cycle'])
            stages[name]['last_edge'] = max(stages[name]['last_edge'], event['cycle'])
            stages[name]['first_edge'] = min(stages[name]['first_edge'], event['cycle'])
        return sorted(stages.values(), key=lambda v: v['first_edge'])

    def summary(self):
        return dict(phases=len(self.phases), phase_timeline=[dict(vars(p)) if hasattr(p, '__dict__') else
                            {k: getattr(p, k) for k in p.__slots__} for p in self.phases],
                    gu_sync1_cycles=[p.sync1-p.latch+1 for p in self.phases
                                     if p.phase == 'GU' and p.sync1 is not None and p.latch is not None],
                    d_sync1_cycles=[p.sync1-p.latch+1 for p in self.phases
                                    if p.phase == 'D' and p.sync1 is not None and p.latch is not None],
                    total_cycles=self.total_cycles, finish_cycle=self.finish_cycle,
                    compute_done_cycle=self.compute_done_cycle,
                    last_output_cycle=self.last_output_cycle, done_cycle=self.done_cycle,
                    release_cycle=self.release_cycle, lease_release_cycle=self.lease_release_cycle,
                    stalls=self.stalls, counters=self.counters, resources=self.resources,
                    segments=self.segments, stage_timeline=self.stage_timeline(), unresolved=self.unresolved,
                    assumptions=self.assumptions, config=self.config, status=self.status,
                    calibration=self.calibration, latency_evidence=LATENCY_EVIDENCE,
                    limitations=self.limitations,
                    cycle_convention='edge index; pre=consumer sampling; post=after NBA; durations are edge differences')


class TileCycleModel:
    def __init__(self, fmt=0, n_tok=4, bias_en=False, up_credit_period=None,
                 x_gap=None, h_gap=None, drain=True, activation='clamp10', environment=None):
        self.env = _environment(environment)
        for k, v in (('x_gap', x_gap), ('h_gap', h_gap), ('up_credit_period', up_credit_period)):
            if v is not None:
                self.env[k] = v
        self.env = _environment(self.env)
        # Frozen constructor validates the format and token geometry only.
        base = rev4.TileCycleModel(fmt, n_tok, bias_en, drain=drain)
        self.fmt, self.n_tok, self.bias_en, self.drain = base.fmt, n_tok, bias_en, drain
        self.activation = activation_config(activation)
        self.lat = dict(LATENCIES)
        self.lat['ACT'] = 24 if self.activation == PRESETS['clamp10'] else 64
        self.events = []
        self.accepted = 0

    def run_pass(self):
        return self.run_step(1)

    def run_step(self, n_passes):
        if type(n_passes) is not int or n_passes < 1:
            raise ValueError('n_passes must be positive')
        r = TileReport()
        r.config = dict(kind='STEP', fmt=FORMATS[self.fmt], n_tok=self.n_tok,
                        bias_en=self.bias_en, drain=self.drain, n_passes=n_passes,
                        activation_words=list(self.activation), act_cycles=self.lat['ACT'])
        r.assumptions = dict(environment=self.env, origin='first decoded CMD latch; reset/CTX programming excluded')
        r.limitations = list(STEP_LIMITS)
        required = ('x_gap', 'h_gap', 'up_credit_period', 'hub_turn')
        r.unresolved = [k for k in required if self.env.get(k) is None]
        if r.unresolved:
            for _ in range(n_passes):
                r.phases.extend([rev4.PhaseTiming('GU', self.fmt), rev4.PhaseTiming('D', self.fmt)])
            r.segments = [dict(name='ACT', inputs=36, ii=1, pipeline_cycles=self.lat['ACT'],
                               input_first_to_last_output_visible=35+self.lat['ACT']-1,
                               scope='isolated ACT stream, excludes scheduler/HUP')]
            self.events = []
            return r
        base = rev4.TileCycleModel(self.fmt, self.n_tok, self.bias_en,
                                   self.env['up_credit_period'], self.env['x_gap'],
                                   self.env['h_gap'], self.drain)
        base.lat.update(self.lat)
        base.lat['HUB_TURN'] = self.env['hub_turn']
        if self.env.get('credit_pauses'):
            raise ValueError('STEP credit pauses require raw replay; use up_credit_period for this baseline')
        old = base.run_step(n_passes)
        r.phases, r.stalls, r.counters = old.phases, old.stalls, old.counters
        r.finish_cycle, r.total_cycles = old.finish_cycle, old.total_cycles
        r.compute_done_cycle = max(rev4.yacc_commit_schedule((1 << self.n_tok)-1, p.sync1,
            self.lat['YACC_ROW'], self.lat['YACC_WARM'])['idle_visible'] for p in old.phases if p.phase == 'D')
        r.last_output_cycle = old.finish_cycle if self.drain else max(p.sync1 for p in old.phases if p.phase == 'GU')
        r.done_cycle = max(p.sync1 for p in old.phases)
        r.events = list(base.events)
        r.status = 'estimated'
        r.limitations.append('STEP finish retains Rev4 semantics; final Y port/lease completion is not independently calibrated.')
        self.events, self.accepted = r.events, base.accepted
        return r

    def run_gu_export(self):
        """One serialized unbiased GU, raw UP FP32 export, no ACT/H/D.

        Reuses the frozen PE/RRAM scheduling approximation. This extension
        does not inherit the old VCS qualification or model calibration.
        """
        if self.bias_en:
            raise ValueError('raw GU requires BIAS_EN=0')
        if self.env.get('credit_pauses'):
            raise ValueError('raw GU credit pauses require input replay')
        r = TileReport()
        r.config = dict(kind='GU_RAW_FP32', fmt=FORMATS[self.fmt], n_tok=self.n_tok,
                        mode_word=4, raw_phits=9*self.n_tok, payload_bytes=144*self.n_tok,
                        wire_bits=9*self.n_tok*152, bias_en=False, act_bypassed=True)
        r.assumptions = dict(environment=self.env, origin='isolated decoded GU CMD latch',
                             no_other_commands=True, no_hbank_owners=True)
        r.limitations = list(STEP_LIMITS) + [
            'Raw export replaces only the GU epilogue; PE scheduling retains inherited approximations.',
            'Host transfer, K-block vector ADD and final BF16 output are separate operations.',
            'New raw path has no inherited VCS or whole-Tile timing qualification.']
        r.unresolved = [k for k in ('x_gap', 'up_credit_period') if self.env.get(k) is None]
        if r.unresolved:
            r.phases = [rev4.PhaseTiming('GU', self.fmt)]
            return r

        class RawEngine(rev4.TileCycleModel):
            def _arm_hup(self, cp, st):
                # act_start is last PE commit + 1. Frozen launch arbitration
                # consumes an additional edge before the first physical beat.
                cp.hup_ready = cp.act_start
                st.h_q.append((cp, cp.hup_ready, 9*self.n_tok))

        base = RawEngine(self.fmt, self.n_tok, False,
                         self.env['up_credit_period'], self.env['x_gap'], 1, False)
        phase = rev4._Phase(0, 'GU', self.fmt, self.n_tok, False)
        r.phases = [phase.timing]
        base._simulate([phase], r)
        r.compute_done_cycle = phase.timing.last_commit
        r.last_output_cycle = r.done_cycle = phase.timing.sync1
        r.status = 'estimated'
        r.events = list(base.events)
        self.events, self.accepted = r.events, base.accepted
        return r

    def run_vector(self, opcode, d, tile_index=0, fused=False,
                   main_dtype='BF16', residual_dtype='BF16', out_dtype='BF16',
                   residual_out_dtype='BF16', beta=False, export_residual=False,
                   environment=None, operation=1):
        cfg = _vector_config(opcode, d, tile_index, fused, main_dtype, residual_dtype,
                             out_dtype, residual_out_dtype, beta, export_residual, operation)
        env = dict(self.env)
        if environment is not None:
            env.update(_environment(environment))
        env = _environment(env)
        r = TileReport()
        r.config = cfg
        r.assumptions = dict(environment=env, origin='V_BEGIN sampled at Tile down port E0',
                             initial_state='reset, quiescent Tile; parameters already programmed',
                             values='legal finite data; numerical fault timing not modeled',
                             credit_policy='one return at a time, >= period after physical beat and previous return')
        r.limitations = ['Single Tile only; no physical tree, HUB, HDMA or CDC timing inferred.',
                        'Resource busy intervals and concurrent stalls are not additive wall time.',
                        'Vector state timing is RTL-derived; measurement coverage is recorded separately.']
        r.segments = _local_segments(cfg)
        required = ['up_credit_period']
        if cfg['count']:
            required.append('row_delay')
            if fused:
                required.append('main_ready_delay')
        if cfg['opcode'] != 'ADD':
            required.append('coef_delay_scale')
            if cfg['opcode'] == 'LAYERNORM':
                required.append('coef_delay_mean')
        r.unresolved = [k for k in required if env.get(k) is None]
        if r.unresolved:
            if env.get('release_delay') is None:
                r.unresolved.append('release_delay')
            self.events = []
            return r
        _VectorEngine(cfg, env, r).run()
        self.events = r.events
        return r


def _vector_config(opcode, d, tile, fused, main_dt, res_dt, out_dt, res_out_dt, beta, export, operation):
    aliases = {2: 'RMSNORM', 3: 'LAYERNORM', 4: 'ADD', 'RMS': 'RMSNORM', 'LN': 'LAYERNORM'}
    op = opcode.upper() if isinstance(opcode, str) else opcode
    op = aliases.get(op, op)
    if op not in ('ADD', 'RMSNORM', 'LAYERNORM'):
        raise ValueError('unsupported vector opcode')
    if type(d) is not int or not 1 <= d <= 327680 or type(tile) is not int or not 0 <= tile < 64:
        raise ValueError('bad dimension or Tile index')
    if type(operation) is not int or not 0 <= operation <= 0xffffffff:
        raise ValueError('operation must be uint32')
    if op == 'ADD' and (not fused or beta or export):
        raise ValueError('ADD requires residual and forbids beta/residual export')
    if (beta and op != 'LAYERNORM') or (export and not fused):
        raise ValueError('invalid beta/residual export flags')
    dtypes = [main_dt, res_dt, out_dt, res_out_dt]
    if any(t not in ('BF16', 'FP32') for t in dtypes):
        raise ValueError('dtype must be BF16 or FP32')
    width = (d+63)//64
    count = max(0, min(width, d-tile*width))
    return dict(kind='VECTOR', opcode=op, d=d, tile=tile, count=count, rows=(count+7)//8,
                parameter_words=(count+31)//32, fused=bool(fused), beta=bool(beta),
                export_residual=bool(export), dtypes=dtypes, operation=operation)


def _local_segments(c):
    """Isolated row service, relative to each first request, excluding link waits.

    These are not a hidden zero-wait whole-Tile simulation and cannot be added
    to infer total wall time. The concrete engine below adds controller/link edges.
    """
    rows = c['rows']
    parts = [('main_write', ['bank_write'])]
    if c['fused']:
        parts.append(('residual_add', ['bank_read', 'add', 'bank_write']))
    if c['opcode'] == 'LAYERNORM':
        parts.append(('mean_scan', ['bank_read']+['add']*4))
    if c['opcode'] != 'ADD':
        parts.append(('square_scan', ['bank_read']+(['add'] if c['opcode']=='LAYERNORM' else [])+['mul']+['add']*4))
        parts.append(('affine', ['bank_read']+(['add'] if c['opcode']=='LAYERNORM' else [])+['mul']*2+(['add'] if c['beta'] else [])+['bank_write']))
    parts.append(('export', ['bank_read']))
    if c['export_residual']:
        parts.append(('export_residual', ['bank_read']))
    result = []
    for name, ops in parts:
        t = 0
        events = []
        for op in ops:
            events.append(dict(port=op, req=t, visible=t+PORT_VISIBLE[op], consume=t+PORT_VISIBLE[op]+1))
            t += PORT_VISIBLE[op]+2
        result.append(dict(name=name, repetitions=rows, local_events=events,
                           first_request_to_last_consume=t-1 if ops else 0,
                           excludes='external waits, event/link scheduling, parameter fills'))
    if c['opcode'] != 'ADD':
        result.append(dict(name='parameter_fill', repetitions=c['parameter_words']*(1+int(c['beta'])),
                           local_events=[dict(port='param', req=0, visible=4, consume=5)],
                           first_request_to_last_consume=5))
    return result


class _VectorEngine:
    def __init__(self, cfg, env, report):
        self.cfg, self.env, self.r = cfg, env, report
        self.t = 0
        self.seq = 0
        self.bus_t = 0
        self.credit = 6
        self.returns = deque()
        self.next_return = 0
        self.tx_available = 0
        self.row = -1
        self.stage = 'acquire'
        self.r.stalls = dict(up_credit=0, event_slot=0, external_input=0, external_coef=0, external_release=0)
        self.r.counters = dict(bank_read=0, bank_write=0, mul=0, add=0, param=0, up_phits=0, down_flits=0)

    def event(self, name, cycle=None, sample='pre', **kw):
        e = dict(cycle=self.t if cycle is None else cycle, sample=sample, event=name,
                 operation=self.cfg['operation'], stage=self.stage, row=self.row)
        e.update(kw)
        self.r.events.append(e)

    def port(self, op):
        transaction = self.seq
        self.seq += 1
        visible = self.t+PORT_VISIBLE[op]
        consume = visible+1
        self.event('req_fire', port=op, transaction=transaction)
        self.event('rsp_visible', visible, 'post', port=op, transaction=transaction)
        self.event('rsp_fire', consume, port=op, transaction=transaction)
        self.r.counters[op] += 1
        res = self.r.resources.setdefault(op, dict(requests=0, busy_edge_intervals=0))
        res['requests'] += 1
        res['busy_edge_intervals'] += consume-self.t
        self.t = consume

    def bus_edge(self, send=False):
        t = self.bus_t
        paused = any(a <= t < b for a, b in self.env.get('credit_pauses', []))
        incoming = bool(self.returns and self.returns[0] <= t and t >= self.next_return and not paused)
        accepted = send and self.credit > 0
        if incoming:
            self.returns.popleft()
            self.next_return = t+self.env['up_credit_period']
            self.event('credit_return', t, stage='link')
        self.credit += int(incoming)-int(accepted)
        if accepted:
            self.returns.append(t+1+self.env['up_credit_period'])
        if not 0 <= self.credit <= 6:
            raise RuntimeError('credit conservation')
        self.bus_t += 1
        return accepted

    def emit(self, kind, phits=1):
        # emit() is called at the controller edge that enters SEND_EVENT.
        capture = max(self.t+1, self.tx_available)
        self.r.stalls['event_slot'] += capture-(self.t+1)
        self.event('event_fire', capture, kind=kind, phits=phits)
        self.t = capture+1  # controller's after_event state
        self.bus_t = max(self.bus_t, 0)
        while self.bus_t < capture+1:
            self.bus_edge()
        for index in range(phits):
            while True:
                edge = self.bus_t
                if self.bus_edge(send=True):
                    break
                self.r.stalls['up_credit'] += 1
            self.event('up_fire', edge, kind=kind, phit=index)
            self.event('up_visible', edge, 'post', kind=kind, phit=index)
            self.event('up_observed', edge+1, kind=kind, phit=index)
            self.r.counters['up_phits'] += 1
        self.tx_available = edge+1
        return edge+1  # external receiver sampling the registered bus output

    def down(self, kind, earliest):
        arrival = max(self.t, earliest)
        if kind in ('main', 'residual'):
            self.r.stalls['external_input'] += max(0, arrival-self.t)
        self.event('down', arrival, kind=kind)
        self.r.counters['down_flits'] += 1
        self.t = arrival+1  # registered vec_link slot consumed by Norm
        self.event('input_consume', kind=kind)

    def math(self, ops):
        for op in ops:
            self.t += 1
            self.port(op)

    def scan(self, mean=False):
        self.stage = 'mean_scan' if mean else 'square_scan'
        for row in range(self.cfg['rows']):
            self.row = row
            self.port('bank_read')
            ops = [] if mean else (['add'] if self.cfg['opcode']=='LAYERNORM' else [])+['mul']
            self.math(ops+['add']*4)
            if row+1 < self.cfg['rows']:
                self.t += 1
        # Empty Tile SCAN_READ/start_scan also emits explicit zero statistics.
        last = self.emit('stat_mean' if mean else 'stat_scale', 2)
        delay = self.env['coef_delay_mean' if mean else 'coef_delay_scale']
        arrival = max(self.t, last+delay)
        self.r.stalls['external_coef'] += arrival-self.t
        self.down('coef_mean' if mean else 'coef_scale', arrival)
        if not (mean and self.cfg['rows']==0):
            self.t += 1

    def run(self):
        c, r = self.cfg, self.r
        self.event('down', 0, kind='begin')
        r.counters['down_flits'] += 1
        self.event('cmd_accept', 1)
        self.event('lock_grant', 4, 'post')
        self.t = 5
        ack = self.emit('main_ready' if not c['count'] else 'begin_ack')
        self.stage = 'main_load'
        for row in range(c['rows']):
            self.row = row
            self.down('main', ack+self.env['row_delay'])
            self.t += 1
            self.port('bank_write')
            ack = self.emit('main_ready' if row+1==c['rows'] else 'main_row_ack')
        if c['fused'] and c['count']:
            self.stage = 'residual_add'
            for row in range(c['rows']):
                self.row = row
                barrier = self.env['main_ready_delay'] if row == 0 else 0
                self.down('residual', ack+barrier+self.env['row_delay'])
                self.t += 1
                self.port('bank_read')
                self.math(['add'])
                self.t += 1
                self.port('bank_write')
                if row+1 < c['rows']:
                    ack = self.emit('residual_row_ack')
                else:
                    self.t += 1
        if c['opcode'] != 'ADD':
            if c['opcode'] == 'LAYERNORM':
                self.scan(mean=True)
            self.scan()
            self.stage = 'affine'
            for row in range(c['rows']):
                self.row = row
                self.port('bank_read')
                if row % 4 == 0:
                    for _ in range(1+int(c['beta'])):
                        self.t += 1
                        self.port('param')
                self.math((['add'] if c['opcode']=='LAYERNORM' else [])+['mul']*2+(['add'] if c['beta'] else []))
                self.t += 1
                self.port('bank_write')
                if row+1==c['rows']:
                    r.compute_done_cycle = self.t
                self.t += 1
        else:
            r.compute_done_cycle = self.t-1 if c['count'] else self.t
        if r.compute_done_cycle is None:
            r.compute_done_cycle = self.t-1
        for residual in range(1+int(c['export_residual'])):
            self.stage = 'export_residual' if residual else 'export'
            for row in range(c['rows']):
                self.row = row
                self.port('bank_read')
                dtype = c['dtypes'][3 if residual else 2]
                r.last_output_cycle = self.emit(self.stage, 2 if dtype=='BF16' else 3)
        self.stage, self.row = 'finish', -1
        # WAIT_COEF directly emits DONE for empty Norm; empty ADD RES_IN does too.
        if not c['count'] and c['opcode'] != 'ADD':
            self.t -= 1
        r.done_cycle = self.emit('done')
        r.finish_cycle = r.total_cycles = r.done_cycle
        r.status = 'estimated'
        r.resources['bank_lease'] = dict(banks=2, begin_visible=4, end_visible=None, busy_edge_intervals=None)
        if self.env.get('release_delay') is None:
            r.unresolved = ['release_delay']
        else:
            self.stage = 'release'
            release_at = max(self.t, r.done_cycle+self.env['release_delay'])
            r.stalls['external_release'] = release_at-self.t
            self.down('release', release_at)
            r.lease_release_cycle = self.t+1
            self.event('lock_release', r.lease_release_cycle, 'post')
            self.t += 2
            r.release_cycle = self.emit('release_ack')
            r.resources['bank_lease'] = dict(banks=2, begin_visible=4,
                                            end_visible=r.lease_release_cycle,
                                            busy_edge_intervals=r.lease_release_cycle-4)
        r.events.sort(key=lambda e: (e['cycle'], e['sample']=='post'))


def profile(fmt='fp4', n_tok=4, bias_en=False, n_passes=1, **kwargs):
    return TileCycleModel(fmt=fmt, n_tok=n_tok, bias_en=bias_en, **kwargs).run_step(n_passes).summary()
