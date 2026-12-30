"""Scheduler sticky-error/ALARM registers; event generation is upstream.

Inputs represent signals before an edge, including registered register writes.
Mask changes affect alarm eligibility on the next edge, as in pe4_sched.sv.
"""
from config_replay import uint


class AlarmReplay:
    def __init__(self):
        self.errors = self.mask = self.first_bit = self.first_pass = 0
        self.armed = True
        self.pending = False
        self.payload = 0

    def source(self):
        return self.payload if self.pending else None

    def tick(self, *, events=0, first_pass=0, w1c=0, mask_write=None,
             ready=False, rst_n=True):
        uint(events, 22); uint(first_pass, 8); uint(w1c, 22)
        if mask_write is not None: uint(mask_write, 22)
        if not rst_n:
            self.__init__()
            return dict(generated=False, accepted=False)
        old_errors, old_pending = self.errors, self.pending
        self.errors = (old_errors & ~w1c) | events
        if events and old_errors == 0:
            self.first_bit = (events & -events).bit_length()-1
            self.first_pass = first_pass
        eligible = self.errors & ~self.mask
        generated = self.armed and bool(eligible)
        if generated:
            self.pending = True
            self.armed = False
            self.payload = self.errors | (self.first_bit << 32) | (self.first_pass << 40)
        elif not eligible:
            self.armed = True
        accepted = bool(old_pending and ready)
        if accepted: self.pending = False
        if mask_write is not None: self.mask = mask_write
        return dict(generated=generated, accepted=accepted)
