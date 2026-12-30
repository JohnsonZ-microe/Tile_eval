"""GU ACT/H_UP control timing only; no arithmetic, bias wait or slot migration."""
from collections import deque


class GuEpilogue:
    def __init__(self, tokens):
        if type(tokens) is not int or not 1 <= tokens <= 4:
            raise ValueError('tokens must be 1..4')
        self.tokens = tokens
        self.cycle = self.inputs = self.outputs = self.beat = 0
        self.beats = (tokens*36+7)//8
        self.state = 'idle'
        self.pending = deque()

    def tick(self, start=False, hup_ready=False, rst_n=True):
        if not rst_n:
            cancelled = len(self.pending)
            self.__init__(self.tokens)
            return dict(cancelled=cancelled, sync1=False, hup_valid=False, act_accept=None, act_consume=None)
        act_accept = self.inputs if self.state == 'act' else None
        act_consume = self.pending[0][1] if self.pending and self.pending[0][0] == self.cycle else None
        hup_valid = self.state == 'hup'
        beat = self.beat if hup_valid else None
        last = hup_valid and self.beat == self.beats-1
        sync1 = False
        if start:
            if self.state != 'idle':
                raise ValueError('GU epilogue restart requires slot lifecycle/reset')
            self.state = 'act'
        if act_accept is not None:
            self.pending.append((self.cycle+24, act_accept))
            self.inputs += 1
            if self.inputs == 36:
                self.state = 'act_wait'
        if act_consume is not None:
            self.pending.popleft()
            if act_consume != self.outputs:
                raise ValueError('ACT output order mismatch')
            self.outputs += 1
            if self.outputs == 36:
                self.state = 'hup'
        if hup_valid and hup_ready:
            self.beat += 1
            if last:
                self.state = 'done'
                sync1 = True
        self.cycle += 1
        return dict(act_accept=act_accept, act_consume=act_consume,
                    hup_valid=hup_valid, beat=beat, last=last, sync1=sync1)
