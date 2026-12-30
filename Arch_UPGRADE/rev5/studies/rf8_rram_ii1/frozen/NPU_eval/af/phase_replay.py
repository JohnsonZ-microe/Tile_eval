"""Isolated issue/RQ/PE with optional finite GU ingress; excludes Tile epilogues."""
from issue_replay import IssueStream
from memory_replay import MemoryReplay
from pe_timing_replay import PeTimingReplay
from operand_replay import OperandHolds
from ingress_replay import GuIngress
from capture_replay import CaptureReplay
from h_path_replay import HPathReplay


def run_phase(fmt, phase, mask=15, bias=False, max_cycles=100000, ingress_interval=None,
              ingress_arrivals=None, capture_events=False, d_ready_cycle=None,
              h_inputs=None, h_bank=None):
    if not isinstance(capture_events, bool):
        raise ValueError('capture_events must be boolean')
    if d_ready_cycle is not None and (phase != 1 or type(d_ready_cycle) is not int or d_ready_cycle < 0):
        raise ValueError('D readiness requires phase 1 and a nonnegative cycle')
    if h_inputs is not None:
        if phase != 1 or d_ready_cycle is not None or type(h_bank) is not int or h_bank not in (0,1):
            raise ValueError('H path requires phase 1, explicit bank and no supplied ready edge')
        if not isinstance(h_inputs, dict) or any(type(c) is not int or c < 0 or
                not isinstance(v, dict) or set(v)-{'h','take','release'} for c,v in h_inputs.items()):
            raise ValueError('H inputs must map nonnegative cycles to h/take/release operations')
    elif h_bank is not None:
        raise ValueError('H bank requires H inputs')
    h_path = HPathReplay() if h_inputs is not None else None
    h_ready = False
    h_ready_next = False
    events = [] if capture_events else None

    def emit(cycle, sample, name, transaction, **fields):
        if events is not None:
            events.append(dict(cycle=cycle, sample=sample, event=name,
                               transaction=transaction, **fields))
    if isinstance(mask, bool) or not isinstance(mask, int) or not 1 <= mask <= 15:
        raise ValueError('nonempty four-bit token mask required')
    if isinstance(max_cycles, bool) or not isinstance(max_cycles, int) or max_cycles < 1:
        raise ValueError('positive cycle bound required')
    stream, memory, core = IssueStream(fmt, phase, bias=bias), MemoryReplay(), PeTimingReplay()
    finite_ingress = ingress_interval is not None or ingress_arrivals is not None
    if finite_ingress and (phase != 0 or mask not in (1, 3, 7, 15)):
        raise ValueError('finite ingress requires native GU contiguous token mask')
    if ingress_interval is not None and ingress_arrivals is not None:
        raise ValueError('choose periodic supply or explicit arrivals, not both')
    ingress = (GuIngress(bin(mask).count('1'), 1 if ingress_interval is None else ingress_interval,
                         arrivals=ingress_arrivals) if finite_ingress else None)
    holds = OperandHolds()
    capture = CaptureReplay()
    visible_commit = None
    last_commit = None
    descriptors = {}
    counts = dict(issued=0, returned=0, consumed=0, accepted=0, committed=0,
                  pe_blocked=0, inflight_blocked=0, rq_blocked=0, operand_blocked=0)
    first_accept = last_accept = None
    for cycle in range(max_cycles):
        if h_path is not None and (cycle in h_inputs or h_path.pending):
            h_edge = h_path.tick(**h_inputs.get(cycle, {}))
            h_ready = h_edge['bank']['ready_before'][h_bank]
            h_ready_next = h_edge['bank']['ready'][h_bank]
        elif h_path is not None:
            h_ready = h_ready_next if cycle else False
        head = memory.queue[0] if memory.queue and memory.queue[0]['due'] < cycle else None
        word = descriptors[head['transaction']] if head else None
        request = None
        if word and word.kind == 'weight':
            if holds.usable(word.kb):
                request = dict(fmt=fmt, base=word.group*stream.ncols, mask=mask,
                               tag=(phase << 18) | (word.kb << 10) | (word.group << 4),
                               first=word.kb == 0, last=word.last)
            else:
                counts['operand_blocked'] += 1
        pe = core.tick(request)
        descriptor = None
        if pe['accepted'] is not None:
            descriptor = dict(tag=pe['accepted']['tag'],
                              kind=((phase << 1) | int(word.last)) if word.kb == stream.blocks-1 else 0)
        capture_event = capture.tick(descriptor, visible_commit)
        visible_commit = pe['committed']
        consume = word is not None and (word.kind != 'weight' or pe['accepted'] is not None)
        memory_ready = len(memory.inflight) < 3
        if stream.current is not None:
            if not memory_ready:
                counts['inflight_blocked'] += 1
            elif len(memory.queue) == 4:
                counts['rq_blocked'] += 1
        issue_block = stream.current.kb if stream.current is not None else 160
        ingress_ready = ingress is None or stream.current is None or ingress.fill.available(issue_block)
        if d_ready_cycle is not None:
            ingress_ready = cycle >= d_ready_cycle
        if h_path is not None:
            ingress_ready = h_ready
        issued = stream.tick(memory_ready, len(memory.queue), ingress_ready)
        event = memory.tick(issued is not None, consume)
        operand_request = None
        if issued is not None and ((issued.kind == 'scale' and issued.scale_index == 0) or
                                   (issued.kind == 'weight' and issued.group == 0)):
            operand_request = issued.kb
        operand_return = holds.tick(operand_request)
        if ingress is not None:
            ingress.tick(issue_block, operand_request)
        if issued is not None:
            if event['accepted'] is None:
                raise ValueError('issue accepted without memory reservation')
            descriptors[event['accepted']] = issued
            counts['issued'] += 1
            emit(cycle, 'pre', 'memory_issue', event['accepted'], address=issued.address,
                 kind=issued.kind, kb=issued.kb, group=issued.group)
        if event['returned'] is not None:
            counts['returned'] += 1
            emit(cycle, 'pre', 'memory_return', event['returned'])
        if event['consumed'] is not None:
            emit(cycle, 'pre', 'memory_consume', event['consumed'], kind=word.kind,
                 kb=word.kb, group=word.group)
            del descriptors[event['consumed']]
            counts['consumed'] += 1
        if pe['accepted'] is not None:
            counts['accepted'] += 1
            first_accept = cycle if first_accept is None else first_accept
            last_accept = cycle
            emit(cycle, 'pre', 'pe_accept', pe['accepted']['tag'],
                 base=pe['accepted']['base'], mask=mask)
        if operand_request is not None:
            emit(cycle, 'pre', 'staging_request' if phase == 0 else 'hbank_request', operand_request)
        if operand_return is not None:
            emit(cycle, 'pre', 'staging_consume' if phase == 0 else 'hbank_consume', operand_return)
        if capture_event['captured'] is not None:
            captured = capture_event['captured']
            emit(cycle, 'pre', 'result_capture', captured['tag'], kind=captured['kind'])
        if pe['committed'] is not None:
            counts['committed'] += 1
            last_commit = cycle
            emit(cycle, 'post', 'pe_commit_visible', pe['committed']['tag'],
                 base=pe['committed']['base'])
        if request is not None and not pe['ready']:
            counts['pe_blocked'] += 1
        if (stream.current is None and not memory.queue and not core.pending and not holds.pending
                and not capture.queue and visible_commit is None):
            if not counts['issued'] == counts['returned'] == counts['consumed'] or counts['accepted'] != counts['committed']:
                raise ValueError('phase transaction conservation failed')
            if ingress is not None and (ingress.sent != len(ingress.fill.sequence) or
                                        ingress.popped != ingress.sent or ingress.writes != ingress.sent or
                                        ingress.bus.fifo or ingress.pending_reads or
                                        ingress.reads != holds.requests):
                raise ValueError('phase ingress conservation failed')
            if capture.accepted != counts['accepted'] or capture.captured != counts['committed']:
                raise ValueError('capture conservation failed')
            return dict(cycles=cycle+1, core_cycles=last_commit+1,
                        capture_peak=capture.peak, captured=capture.captured,
                        first_accept=first_accept, last_accept=last_accept,
                        counts=counts, format=fmt, phase=phase, mask=mask,
                        operand_requests=holds.requests, operand_returns=holds.returns,
                        events=events,
                        ingress=None if ingress is None else ingress.summary(),
                        scope=('external H and ownership pulses drive D readiness' if h_path is not None else
                               'explicit D bank-ready edge %s' % d_ready_cycle if d_ready_cycle is not None else
                               'ideal ingress availability' if ingress is None else
                               'finite 128-entry FIFO and staging identities; '+ingress.summary()['producer']) +
                              '; two tagged operand holds and E2 return, isolated phase; not full Tile or RTL-calibrated latency')
    raise TimeoutError('phase replay exceeded cycle bound')
