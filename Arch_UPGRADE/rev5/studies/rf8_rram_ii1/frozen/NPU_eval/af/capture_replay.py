"""Scheduler capture descriptor queue; no invented full-queue backpressure."""
from collections import deque


class CaptureReplay:
    def __init__(self):
        self.queue = deque()
        self.accepted = self.captured = self.peak = 0

    def tick(self, accepted=None, visible=None, rst_n=True):
        if not rst_n:
            cancelled = len(self.queue)
            self.__init__()
            return dict(captured=None, cancelled=cancelled)
        captured = None
        if visible is not None:
            if not self.queue:
                raise ValueError('capture descriptor underflow')
            captured = self.queue[0]
            if captured['tag'] != visible['tag']:
                raise ValueError('capture descriptor/PE tag mismatch')
            self.queue.popleft()
            self.captured += 1
        if accepted is not None:
            self.queue.append(dict(accepted))
            self.accepted += 1
        if len(self.queue) > 63:
            raise ValueError('capture six-bit count overflow; RTL has no full backpressure')
        self.peak = max(self.peak, len(self.queue))
        return dict(captured=captured, cancelled=0)
