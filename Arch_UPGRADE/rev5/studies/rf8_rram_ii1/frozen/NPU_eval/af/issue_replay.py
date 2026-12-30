"""Native Rev4 address/descriptor stream; eligibility is supplied externally."""
from typing import NamedTuple


class Word(NamedTuple):
    address: int
    kind: str
    kb: int
    group: int
    scale_index: int
    bias_index: int
    last: bool


class IssueStream:
    def __init__(self, fmt, phase, base=0, bias=False):
        for value, maximum in ((fmt, 5), (phase, 1), (base, (1 << 21)-1)):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
                raise ValueError('invalid native stream configuration')
        if not isinstance(bias, bool):
            raise ValueError('bias must be boolean')
        self.fmt, self.phase, self.base, self.bias = fmt, phase, base, bias
        self.ncols = (8, 4, 4, 4, 8, 2)[fmt]
        self.scale_words = (1, 1, 3, 2, 2, 0)[fmt]
        self.period = 4 if fmt in (2, 3) else 1
        self.blocks = 160 if phase == 0 else 72
        self.groups = (72 if phase == 0 else 80) // self.ncols
        self.gu_words = self.phase_size(160, 72 // self.ncols)
        self.d_words = self.phase_size(72, 80 // self.ncols)
        extent = self.gu_words + self.d_words + (3 if bias else 0)
        if base + extent > 1 << 21:
            raise ValueError('expert record would wrap the 21-bit address space')
        self._iterator = self._words()
        self.current = next(self._iterator, None)
        self.started = False
        self.accepted = 0

    def phase_size(self, blocks, groups):
        return blocks * groups + ((blocks + self.period - 1) // self.period) * self.scale_words

    def _words(self):
        if self.bias:
            tail = self.base + self.gu_words + self.d_words
            for index in range(self.phase, self.phase + 2):
                yield Word(tail + index, 'bias', 0, 0, 0, index, False)
        address = self.base + (self.gu_words if self.phase else 0)
        retained_bias_index = self.phase + 1 if self.bias else 0
        for block in range(self.blocks):
            if block % self.period == 0:
                for index in range(self.scale_words):
                    yield Word(address, 'scale', block, 0, index, retained_bias_index, False)
                    address += 1
            for group in range(self.groups):
                yield Word(address, 'weight', block, group, 0, retained_bias_index,
                           block == self.blocks-1 and group == self.groups-1)
                address += 1

    def tick(self, memory_ready, rq_count, operand_ready, selected=True):
        if isinstance(rq_count, bool) or not isinstance(rq_count, int) or not 0 <= rq_count <= 4:
            raise ValueError('invalid RQ occupancy')
        word = self.current
        if word is None:
            return None
        first = word.scale_index == 0 if word.kind == 'scale' else word.group == 0
        eligible = (selected and memory_ready and rq_count < 4 and
                    (self.started or rq_count == 0) and
                    (word.kind == 'bias' or operand_ready or not first))
        if not eligible:
            return None
        self.current = next(self._iterator, None)
        self.started = True
        self.accepted += 1
        return word


def check_issue_trace(rows, configurations):
    if not isinstance(configurations, list) or not configurations:
        raise ValueError('nonempty issue configuration list required')
    actual = (row for row in rows if row['event'] == 'memory_issue')
    count = 0
    for config in configurations:
        if not isinstance(config, dict) or set(config) != {'epoch', 'pass', 'phase', 'fmt', 'base', 'bias'}:
            raise ValueError('issue configuration fields must be explicit')
        if any(not isinstance(config[key], int) or isinstance(config[key], bool) for key in ('epoch', 'pass')) or config['epoch'] < 0 or not 0 <= config['pass'] < 256:
            raise ValueError('invalid epoch/pass')
        stream = IssueStream(config['fmt'], config['phase'], config['base'], config['bias'])
        while stream.current is not None:
            word = stream.tick(True, 0, True)
            row = next(actual, None)
            if row is None:
                raise ValueError('issue trace missing request %s' % count)
            wanted = dict(epoch=config['epoch'], **{'pass': config['pass']},
                          phase=config['phase'], kb=word.kb, group=word.group)
            if any(row.get(key) != value for key, value in wanted.items()) or int(row['payload'], 16) != word.address:
                raise ValueError('issue address/descriptor mismatch at request %s expected=%s address=%s' %
                                 (count, wanted, word.address))
            count += 1
    if next(actual, None) is not None:
        raise ValueError('issue trace contains extra requests')
    return dict(status='passed', requests=count, phases=len(configurations),
                scope='explicit complete phase address sequences only; not issue-cycle or raw CMD/CTX prediction')
