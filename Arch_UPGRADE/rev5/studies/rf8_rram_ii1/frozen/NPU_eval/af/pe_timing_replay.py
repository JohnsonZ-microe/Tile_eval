"""Frozen-core occupancy and commit timing; excludes floating-point evaluation."""
from collections import deque
from config_replay import uint


class PeTimingReplay:
    def __init__(self):
        self.cycle = 0
        self.pending = deque()
        self.occupied = set()

    @staticmethod
    def addresses(request):
        fmt, base, mask = request['fmt'], request['base'], request['mask']
        uint(fmt, 3)
        uint(base, 7)
        uint(mask, 4)
        uint(request['tag'], 32)
        columns = 8 if fmt in (0, 4) else 2 if fmt == 5 else 4
        if fmt > 5 or mask == 0 or base+columns > 80:
            return set()
        return {(column, lane) for column in range(base, base+columns)
                for lane in range(4) if mask & (1 << lane)}

    def tick(self, request=None, rst_n=True):
        if not rst_n:
            cancelled = len(self.pending)
            self.pending.clear()
            self.occupied.clear()
            self.cycle = 0
            return dict(ready=False, accepted=None, committed=None, cancelled=cancelled)
        addresses = self.addresses(request) if request is not None else set()
        ready = not self.occupied.intersection(addresses)
        accepted = dict(request) if request is not None and ready else None
        committed = None
        if self.pending and self.pending[0]['due'] == self.cycle:
            transaction = self.pending.popleft()
            self.occupied.difference_update(transaction['addresses'])
            committed = transaction['request']
        if accepted is not None:
            accepted['descriptor_error'] = not bool(addresses)
            self.occupied.update(addresses)
            self.pending.append(dict(due=self.cycle+35, addresses=addresses, request=accepted))
        result = dict(cycle=self.cycle, ready=ready, accepted=accepted,
                      committed=committed, cancelled=0)
        self.cycle += 1
        return result
