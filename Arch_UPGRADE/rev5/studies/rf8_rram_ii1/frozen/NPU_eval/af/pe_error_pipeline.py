"""Accepted PE input errors through E35 commit and top-level edge detection.

Does not predict in_ready or operand data. The caller supplies only accepted
transactions. Error pulses are pre-edge inputs to the scheduler alarm logic.
"""
from collections import deque
from pe_error_prediction import classify


class PeErrorPipeline:
    def __init__(self):
        self.cycle = 0
        self.pending = deque()
        self.sticky = self.previous = 0

    def tick(self, accepted=None, *, rst_n=True):
        if not rst_n:
            self.__init__()
            return dict(committed_error=None, sticky=0, new_error=0, scheduler_events=0)
        error = classify(**accepted) if accepted is not None else None
        new = self.sticky & ~self.previous
        self.previous = self.sticky
        committed = None
        if self.pending and self.pending[0][0] == self.cycle:
            _, committed = self.pending.popleft()
            self.sticky |= committed
        if error is not None:
            self.pending.append((self.cycle+35, error))
        self.cycle += 1
        return dict(committed_error=committed, sticky=self.sticky, new_error=new,
                    scheduler_events=((new & 1) << 18) | (((new >> 1) & 1) << 2))
