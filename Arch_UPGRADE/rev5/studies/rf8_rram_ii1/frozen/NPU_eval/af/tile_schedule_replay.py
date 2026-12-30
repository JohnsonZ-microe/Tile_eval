"""Continuous native Tile prediction from external ports and initialized RRAM.

No observed issue, completion, occupancy or retirement enters tick(). The PE,
RRAM/RQ, operand holds, two command slots, H ownership, Y engine and output
credits persist across phases. Supplying an explicit RRAM image enables the
numerical datapath; omitting it is an explicitly timing-only diagnostic.
"""
from bus_replay import BusReplay
from context_replay import ContextReplay
from slot_replay import SlotReplay
from h_path_replay import HPathReplay
from staging_fill_replay import StagingFill
from memory_replay import MemoryReplay
from operand_replay import OperandHolds
from pe_timing_replay import PeTimingReplay
from capture_replay import CaptureReplay
from issue_replay import IssueStream
from drain_driven_output_replay import DrainDrivenOutputReplay
from tile_register_replay import TileRegisterReplay, ERROR_BITS


class TileScheduleReplay:
    def __init__(self, image=None):
        self.cycle = 0
        self.context = ContextReplay()
        self.slots = SlotReplay()
        self.h = HPathReplay()
        self.fifo = BusReplay()
        self.memory = MemoryReplay()
        self.pe = PeTimingReplay()
        self.capture = CaptureReplay()
        self.holds = [OperandHolds(), OperandHolds()]
        self.image = image
        self.data = None
        if image is not None:
            from tile_datapath_replay import TileDatapathReplay
            self.data = TileDatapathReplay(image)
        self.output = DrainDrivenOutputReplay(numeric=self.data is not None)
        self.registers = TileRegisterReplay()
        self.sequence = 0
        self.last_tail_pass = 0
        self.retired_once = False
        self.streams = [None, None]
        self.fill = None
        self.descriptors = {}
        self.visible = None
        self.take = self.release = self.pending_commit = None
        self.d_commit_wait = False
        self.unsupported = set()

    def tick(self, *, valid=False, payload=0, sideband=0, credit=0, rst_n=True):
        if not rst_n:
            # RTL retains CTX contents over reset; datapath work is canceled.
            context, data, output = self.context, self.data, self.output
            self.__init__(self.image)
            if data is not None:
                data.reset()
                self.data = data
                output.tick(rst_n=False)
                self.output = output
            self.context = context
            self.context.tick(rst_n=False)
            return []
        cycle = self.cycle
        events = []
        if self.data is not None:
            self.data.begin(cycle)
            load = self.data.load
            self.data.load = None
        else:
            load = None
        numerical_error = None
        delayed_errors = immediate_errors = 0
        alarm_before = self.registers.packed_alarm()

        def emit(name, **fields):
            events.append(dict(cycle=cycle, event=name, **fields))

        old_slots = self.slots.slots
        # Output first samples old commit busy. A new D commit pulse is registered.
        y_control = self.output.y_control
        y_idle = y_control.commit.state == 'idle'
        d_retire = self.d_commit_wait and y_idle
        h_ready = self.h.bank.ready
        queue = self.memory.queue
        old_rq_count = len(queue)
        old_fifo_empty = not self.fifo.fifo
        old_iss = [s is not None and s.current is not None for s in self.streams]
        epi = self.output.output.uplink.epilogue
        pstate = (5 if self.d_commit_wait else
                  {'act':2, 'act_wait':3, 'hup':4}.get(epi.state, 1) if epi else
                  int(self.retired_once))
        level = (int(old_fifo_empty) << 7) | (pstate << 4) | (int(old_iss[0]) << 3) | (int(old_iss[1]) << 2) | (old_rq_count & 3)
        reader = lambda address: self.registers.read(address, self.context, level)
        head = queue[0] if queue and queue[0]['due'] < self.memory.cycle else None
        descriptor = self.descriptors[head['transaction']] if head else None
        request = None
        if descriptor:
            word, cmd, stream = descriptor
            if word.kind == 'weight' and self.holds[cmd['phase']].usable(word.kb):
                request = dict(fmt=cmd['fmt'], base=word.group*stream.ncols,
                               mask=cmd['token_mask'], tag=(cmd['pass'] << 19) |
                               (cmd['phase'] << 18) | (word.kb << 10) | (word.group << 4),
                               first=word.kb == 0, last=word.last)
        pe = self.pe.tick(request)
        accepted = None
        if pe['accepted'] is not None:
            accepted = dict(tag=request['tag'], command=cmd,
                            final=word.last, phase=cmd['phase'])
            if self.data is not None:
                accepted['numerical'], numerical_error = self.data.accept(word, cmd, stream)
            emit('pe_accept', tag=request['tag'])
        cap = self.capture.tick(accepted, self.visible)
        self.visible = pe['committed']
        if pe['committed'] is not None:
            emit('pe_commit_visible', tag=pe['committed']['tag'])
        capture = capture_payloads = None
        if cap['captured'] is not None:
            record = cap['captured']
            if self.data is not None:
                self.data.captured(record)
            emit('result_capture', tag=record['tag'])
            if record['final']:
                if record['phase'] == 0:
                    capture = (record['command']['tokens'], record['command']['pass'])
                    if self.data is not None:
                        capture_payloads = self.data.h_payloads(record['command'])
                else:
                    # P_DCOMMIT starts after this edge; retire only on a later edge.
                    self.d_commit_wait = True
        if self.pending_commit is not None:
            emit('y_commit', bank=self.pending_commit['bank'], mask=self.pending_commit['mask'])
        old_valid_slots = set(y_control.valid_slots)
        out = self.output.tick(valid=valid, payload=payload, sideband=sideband,
                               capture=capture, capture_payloads=capture_payloads,
                               commit=self.pending_commit, up_credit=credit, load=load,
                               status=self.registers.status.source(self.registers.alarm.source()))
        # Registered reads sample old context/error/counter state.
        self.registers.before(valid=valid, payload=payload, sideband=sideband,
                              ready=out['bus_pre']['st_ready'], reader=reader)
        self.pending_commit = None
        for bank, slot_id in sorted(y_control.valid_slots - old_valid_slots):
            emit('y_ready_visible', bank=bank, slot=slot_id)
        if out['drain_command'] is not None:
            d = out['drain_command']
            emit('drain_accept', bank=d['bank'], slot=d['slot'], start=d['start'], count=d['count'])
        if out['epilogue'] is not None:
            for name in ('act_accept', 'act_consume'):
                if out['epilogue'][name] is not None:
                    emit(name, transaction=out['epilogue'][name])
        if out['bus_post']['up_valid']:
            events.append(dict(cycle=cycle+1, event='up_beat', sideband=out['bus_post']['up_sideband'],
                               payload=out['bus_post']['up_payload']))
        if out['bus_post']['up_credit_err']:
            delayed_errors |= 1 << 11
        retire = d_retire or out['retired_pass'] is not None
        if retire:
            self.retired_once = True
            if old_slots[0] is None:
                raise ValueError('predicted retirement without a command')
            cmd_retire = old_slots[0]
            emit('retire', pass_id=cmd_retire['pass'], phase=cmd_retire['phase'])
            events.append(dict(cycle=cycle+1, event='sync1', pass_id=cmd_retire['pass'], phase=cmd_retire['phase']))
            if d_retire:
                self.pending_commit = dict(bank=cmd_retire['ybank'], mask=cmd_retire['token_mask'],
                                           slots=cmd_retire['y_slots'])
                if self.data is not None:
                    self.pending_commit.update(self.data.commit(cmd_retire))
                self.d_commit_wait = False
        # Both slots share the physical memory queue and frozen PE hazards.
        selected = 0 if self.streams[0] is not None and self.streams[0].current is not None else 1
        stream = self.streams[selected]
        issued = None
        memory_ready = len(self.memory.inflight) < 3
        x_stall = False
        issuing_cmd = old_slots[selected]
        if stream is not None and stream.current is not None:
            block = stream.current.kb
            ready = (self.fill is not None and self.fill.available(block)) if issuing_cmd['phase'] == 0 else h_ready[issuing_cmd['hbank']]
            if selected == 0:
                w = stream.current
                first = w.scale_index == 0 if w.kind == 'scale' else w.group == 0
                x_stall = first and not ready and memory_ready
            issued = stream.tick(memory_ready, len(queue), ready)
        consume = descriptor is not None and (descriptor[0].kind != 'weight' or pe['accepted'] is not None)
        mem = self.memory.tick(issued is not None, consume)
        operand_requests = [None, None]
        if issued is not None:
            self.descriptors[mem['accepted']] = (issued, issuing_cmd, stream)
            emit('memory_issue', transaction=mem['accepted'], address=issued.address,
                 pass_id=issuing_cmd['pass'], phase=issuing_cmd['phase'], kb=issued.kb, group=issued.group)
            if ((issued.kind == 'scale' and issued.scale_index == 0) or
                    (issued.kind == 'weight' and issued.group == 0)):
                operand_requests[issuing_cmd['phase']] = issued.kb
        for phase, name in enumerate(('staging', 'hbank')):
            returned = self.holds[phase].tick(operand_requests[phase])
            if operand_requests[phase] is not None:
                emit(name+'_request', kb=operand_requests[phase])
                if self.data is not None:
                    self.data.request(cycle, operand_requests[phase], issuing_cmd)
            if returned is not None:
                emit(name+'_consume', kb=returned)
        for name, key in (('memory_return', 'returned'), ('memory_consume', 'consumed')):
            if mem[key] is not None:
                emit(name, transaction=mem[key])
        if mem['consumed'] is not None:
            if self.data is not None:
                self.data.consume(descriptor[0], descriptor[1])
            del self.descriptors[mem['consumed']]
        if self.data is not None:
            self.data.finish_operands(cycle)
        # FIFO uses old head, and pushes raw arrivals without delaying them.
        popped = False
        if self.fill is not None:
            head_flit = self.fifo.fifo[0] if self.fifo.fifo else None
            identity = tuple(head_flit[k] for k in ('kind','lane','idx','pass')) if head_flit else None
            gu_stream = next((s for s in self.streams if s is not None and s.phase == 0), None)
            block = gu_stream.current.kb if gu_stream and gu_stream.current else 160
            filled = self.fill.tick(identity, block)
            if filled['error']:
                raise ValueError('unsupported malformed X/XS sequence at edge %s' % cycle)
            popped = filled['popped']
            if popped and self.data is not None:
                self.data.write = dict(head_flit)
        _, fifo_post = self.fifo.tick(dn_valid=valid, dn_payload=payload, dn_sideband=sideband, pop=popped)
        if fifo_post['xfifo_ovf']:
            raise ValueError('external X/XS overflow at edge %s' % cycle)
        h_input = ((sideband >> 3)&255, (sideband >> 14)&1023, (sideband >> 11)&7) if valid and sideband&7 == 3 else None
        h_event = self.h.tick(h=h_input, take=self.take, release=self.release)
        if self.take is not None:
            emit('bank_take', bank=self.take[0], pass_id=self.take[1], tokens=self.take[2])
        if self.release is not None:
            emit('bank_release', bank=self.release)
        if h_event['quant_input'] is not None:
            emit('quant_accept', transaction=h_event['quant_input'][1])
        if h_event['quant_output'] is not None:
            emit('quant_consume', transaction=h_event['quant_output']['identity'])
        if h_event['write'] is not None:
            bank, row, lane = h_event['write']
            emit('bank_write', bank=bank, row=row, lane=lane)
        if h_event['observe_state']:
            b = self.h.bank
            packed = (int(b.owner[0]) | (int(b.owner[1]) << 1) |
                      (int(b.ready[0]) << 2) | (int(b.ready[1]) << 3) |
                      (b.passes[0] << 4) | (b.passes[1] << 12) | (int(b.error) << 20))
            emit('bank_state', payload=packed)
        if h_event['route_error'] or h_event['bank']['error']:
            delayed_errors |= 1 << 5
        if h_event['quant_output'] is not None and h_event['quant_output']['canceled']:
            immediate_errors |= 1 << 5
        if self.data is not None:
            if self.data.h_tick(cycle, h_event, payload):
                immediate_errors |= 1 << 18
            immediate_errors |= self.data.errors.tick(numerical_error)['scheduler_events']
        self.take = self.release = None
        # Non-CTX register effects are not silently treated as calibrated.
        context_valid = valid
        if valid and sideband&7 == 4 and payload&15 == 1:
            address = (payload >> 11)&4095
            if self.context.target(address) is None:
                context_valid = False
        ctx = self.context.tick(context_valid, payload, sideband,
                                active_slots=sum(s is not None for s in old_slots))
        if ctx['errors']:
            for error in ctx['errors']:
                delayed_errors |= 1 << ERROR_BITS[error]
        if ctx['command'] is not None:
            ctx['command']['_sequence'] = self.sequence
            self.sequence += 1
        slot = self.slots.tick(ctx['command'], retire)
        if retire:
            self.streams = [self.streams[1], None]
            if cmd_retire['phase'] == 1:
                self.release = cmd_retire['hbank']
        if slot['accepted_slot'] is not None:
            cmd = ctx['command']
            self.streams[slot['accepted_slot']] = IssueStream(cmd['fmt'], cmd['phase'], cmd['base'], cmd['bias'])
            self.holds[cmd['phase']].banks = [None, None]
            if self.data is not None:
                self.data.held[cmd['phase']].clear()
            if cmd['phase'] == 0:
                if self.fill is not None and self.fill.position != len(self.fill.sequence):
                    raise ValueError('overlapping GU fills require explicit staging ownership')
                self.fill = StagingFill(cmd['tokens'], cmd['pass'])
                self.take = (cmd['hbank'], cmd['pass'], cmd['tokens'])
            emit('command_accept', pass_id=cmd['pass'], phase=cmd['phase'], slot=slot['accepted_slot'])
        # Y error pulses are registered at the output controller edge.
        ye = out.get('y', {})
        yc = ye.get('control', ye)
        de = yc.get('drain', {})
        if de.get('illegal'): delayed_errors |= 1 << 9
        drain = out['drain_command']
        if drain is not None and not de.get('illegal') and (drain['bank'], drain['slot']) not in old_valid_slots:
            delayed_errors |= 1 << 8
        first_pass = old_slots[0]['pass'] if old_slots[0] else old_slots[1]['pass'] if old_slots[1] else 0
        increments = (retire and not d_retire, d_retire, False, popped, h_input is not None,
                      issued is not None, x_stall, any(old_iss) and not memory_ready,
                      self.registers.up, out['bus_pre']['credit_stall'], de.get('yield_stall', False),
                      self.registers.sync, self.registers.ctrl_seen)
        self.registers.finish(valid=valid, payload=payload, sideband=sideband,
                              ready=out['bus_pre']['st_ready'], first_pass=first_pass,
                              immediate=immediate_errors, delayed=delayed_errors, increments=increments,
                              up=out['bus_post']['up_valid'], sync=retire)
        if self.registers.packed_alarm() != alarm_before:
            emit('alarm_state_v1', payload=self.registers.packed_alarm())
        self.cycle += 1
        return events

