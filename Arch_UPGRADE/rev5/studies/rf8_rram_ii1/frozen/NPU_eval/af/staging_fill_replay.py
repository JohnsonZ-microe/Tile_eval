"""Isolated native GU fill control; no bus, SRAM data or slot migration oracle."""


class StagingFill:
    def __init__(self, tokens, pass_id=0):
        if type(tokens) is not int or not 1 <= tokens <= 4:
            raise ValueError('tokens must be 1..4')
        if type(pass_id) is not int or not 0 <= pass_id <= 255:
            raise ValueError('pass must be eight bits')
        self.tokens, self.pass_id = tokens, pass_id
        self.sequence = []
        for group in range(3):
            self.sequence.extend((1, lane, group, pass_id) for lane in range(tokens))
            for index in range(group*32, min(group*32+32, 80)):
                self.sequence.extend((0, lane, index, pass_id) for lane in range(tokens))
        self.position = 0
        self.pending_write = None
        self.x_popped, self.xs_popped = set(), set()
        self.cycle = 0

    def available(self, block):
        if type(block) is not int or not 0 <= block < 160:
            raise ValueError('native GU block must be 0..159')
        return block//2 in self.x_popped and block//64 in self.xs_popped

    def tick(self, head=None, issue_block=0, active=True):
        if type(issue_block) is not int or not 0 <= issue_block <= 160:
            raise ValueError('invalid issue block')
        if self.position == len(self.sequence):
            if head is not None:
                raise ValueError('post-pass input requires slot lifecycle model')
            expected = None
        else:
            expected = self.sequence[self.position]
        writable = False
        if expected is not None:
            kind, lane, index, pass_id = expected
            writable = (index <= 1 or issue_block >= (64*(index-1) if kind else 2*index-2))
        popped = head is not None and active and writable
        error = popped and tuple(head) != expected
        written = self.pending_write
        if popped and not error:
            self.pending_write = tuple(head)
            if lane == self.tokens-1:
                (self.xs_popped if kind else self.x_popped).add(index)
            self.position += 1
        elif not popped:
            self.pending_write = None
        self.cycle += 1
        return dict(popped=popped, error=error, written=written,
                    pending_write=self.pending_write, complete=self.position == len(self.sequence))
