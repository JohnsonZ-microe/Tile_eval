"""Two-slot assignment order in pe4_sched; retirement is an explicit input.

Current semantics preserve a legal simultaneous admission after retirement.
legacy=True retains pre-repair loss for historical comparisons. Retirement is
still supplied by the caller, not independently predicted.
"""
from copy import deepcopy


class SlotReplay:
    def __init__(self, *, legacy=False):
        self.legacy = legacy
        self.slots = [None, None]

    def tick(self, command=None, retire=False, rst_n=True):
        if not rst_n:
            self.slots = [None, None]
            return dict(reset=True, slots=deepcopy(self.slots))
        old = deepcopy(self.slots)
        if retire and old[0] is None:
            raise ValueError('retirement without a head phase')
        if command is not None and not isinstance(command, dict):
            raise ValueError('decoded command descriptor required')
        accepted = None
        rejected = command is not None and all(x is not None for x in old)
        if retire:
            self.slots = [deepcopy(old[1]), None]
        if command is not None and not rejected:
            accepted = 1 if old[0] is not None and (self.legacy or not retire) else 0
            self.slots[accepted] = deepcopy(command)
        if self.legacy and retire:
            self.slots = [deepcopy(old[1]), None]
        return dict(reset=False, active_before=sum(x is not None for x in old),
                    ctx_write_busy=any(x is not None for x in old),
                    accepted_slot=accepted, rejected=rejected,
                    retired=old[0] if retire else None,
                    overwritten_admission=self.legacy and retire and accepted is not None,
                    slots=deepcopy(self.slots))
