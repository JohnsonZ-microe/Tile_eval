"""Finite native GU ingress under an explicit local FIFO-space-aware producer."""
from collections import deque
from bus_replay import BusReplay
from staging_fill_replay import StagingFill


class GuIngress:
    def __init__(self, tokens, interval=1, arrivals=None):
        if type(interval) is not int or interval < 1:
            raise ValueError('positive integer arrival interval required')
        self.fill = StagingFill(tokens)
        if arrivals is not None:
            if (not isinstance(arrivals, (list, tuple)) or len(arrivals) != len(self.fill.sequence) or
                    any(type(cycle) is not int or cycle < 0 for cycle in arrivals) or
                    any(after <= before for before, after in zip(arrivals, arrivals[1:]))):
                raise ValueError('arrival schedule requires one strictly increasing nonnegative cycle per flit')
            arrivals = tuple(arrivals)
        self.arrivals = arrivals
        self.sent_cycles = []
        self.bus = BusReplay()
        self.interval = interval
        self.cycle = self.sent = self.popped = self.writes = 0
        self.high_water = self.producer_stalls = self.reads = 0
        self.banks = {(kind, lane, bank): None for kind in (0, 1)
                      for lane in range(tokens) for bank in (0, 1)}
        self.pending_reads = deque()

    def tick(self, issue_block, request=None):
        if self.pending_reads and self.pending_reads[0][0] == self.cycle:
            due, block = self.pending_reads.popleft()
            for lane in range(self.fill.tokens):
                for kind, index in ((0, block//2), (1, block//64)):
                    if self.banks[kind, lane, index % 2] != index:
                        raise ValueError('staging overwritten/unwritten at SRAM read: block=%s lane=%s kind=%s' %
                                         (block, lane, kind))
            self.reads += 1
        old_count = len(self.bus.fifo)
        head = self.bus.fifo[0] if self.bus.fifo else None
        descriptor = None if head is None else tuple(head[key] for key in ('kind', 'lane', 'idx', 'pass'))
        event = self.fill.tick(descriptor, issue_block)
        if event['error']:
            raise ValueError('generated ingress order mismatch')
        self.popped += int(event['popped'])
        if event['written'] is not None:
            kind, lane, index, pass_id = event['written']
            self.banks[kind, lane, index % 2] = index
            self.writes += 1
        offered = self.sent < len(self.fill.sequence) and (
            self.cycle % self.interval == 0 if self.arrivals is None else self.cycle == self.arrivals[self.sent])
        send = offered and (self.arrivals is not None or old_count < 128)
        self.producer_stalls += int(offered and not send)
        sideband = 0
        if send:
            kind, lane, index, pass_id = self.fill.sequence[self.sent]
            sideband = (2 if kind else 1) | (pass_id << 3) | (lane << 11) | (index << 14)
            self.sent += 1
            self.sent_cycles.append(self.cycle)
        pre, post = self.bus.tick(dn_valid=send, dn_sideband=sideband, pop=event['popped'])
        if post['xfifo_ovf']:
            raise ValueError('ingress FIFO overflow')
        self.high_water = max(self.high_water, post['xfifo_level'])
        if request is not None:
            self.pending_reads.append((self.cycle+1, request))
        self.cycle += 1

    def summary(self):
        return dict(sent=self.sent, popped=self.popped, writes=self.writes,
                    high_water=self.high_water, producer_stalls=self.producer_stalls,
                    sampled_reads=self.reads, interval=self.interval if self.arrivals is None else None,
                    sent_cycles=list(self.sent_cycles),
                    producer=('local pre-edge FIFO-space-aware; no hub/credit transport delay'
                              if self.arrivals is None else 'explicit raw Down arrival cycles; no automatic input delay'))
