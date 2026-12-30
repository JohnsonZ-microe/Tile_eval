"""Edge-level pe4_hbuf ownership/fence model (separate release-bank revision).

Caller supplies already accepted ownership pulses and quantizer writes.
Models flags and registered errors only, not SRAM payload/latency or routing.
All outputs describe post-edge state except ready_before. It deliberately
uses pre-edge write validation with release taking priority on the released
bank. It does not identify stale writes arriving after ownership changes.
"""
from config_replay import uint


class HBankOwnership:
    def __init__(self):
        self.owner = [False, False]
        self.passes = [0, 0]
        self.tokens = [0, 0]
        self.seen = [set(), set()]
        self.error = False

    @property
    def ready(self):
        return tuple(self.owner[b] and all((row, lane) in self.seen[b]
                     for row in range(72) for lane in range(min(self.tokens[b], 4)))
                     for b in range(2))

    def tick(self, *, take=None, release=None, write=None, rst_n=True):
        """take=(bank,pass,ntok); release=bank; write=(bank,row,lane).

        Width-legal invalid row/lane and ntok encodings are represented exactly
        as hardware does; command legality belongs to the scheduler model.
        """
        if take is not None:
            bank, pass_id, ntok = take
            uint(bank, 1); uint(pass_id, 8); uint(ntok, 3)
        if release is not None:
            uint(release, 1)
        if write is not None:
            wb, row, lane = write
            uint(wb, 1); uint(row, 7); uint(lane, 3)
        before = self.ready
        if not rst_n:
            self.__init__()
            return dict(reset=True, ready_before=before, ready=self.ready,
                        error=False, write_accepted=False, take_accepted=False,
                        handoff_write=False)
        illegal_take = take is not None and self.owner[bank] and release != bank
        bad_write = write is not None and (release == wb or not self.owner[wb] or row >= 72 or
                    lane >= 4 or lane >= self.tokens[wb] or (row, lane) in self.seen[wb])
        take_ok = take is not None and not illegal_take
        write_ok = write is not None and not bad_write
        # RHS validation uses old state; release, take, write commit in RTL order.
        if release is not None:
            self.owner[release] = False
        if take_ok:
            self.owner[bank] = True
            self.passes[bank] = pass_id
            self.tokens[bank] = ntok
            self.seen[bank].clear()
        if write_ok:
            self.seen[wb].add((row, lane))
        self.error = bool(illegal_take or bad_write)
        return dict(reset=False, ready_before=before, ready=self.ready,
                    error=self.error, write_accepted=write_ok, take_accepted=take_ok,
                    handoff_write=bool(take_ok and write_ok and bank == wb))
