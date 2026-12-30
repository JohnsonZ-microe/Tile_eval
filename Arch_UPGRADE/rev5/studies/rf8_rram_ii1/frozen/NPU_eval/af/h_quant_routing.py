"""H routing register plus quantizer write guard, with synchronous reset.

Owner/pass and release are caller-supplied pre-edge values. No numeric payload
or command admission prediction. Quantizer output is consumed at H edge + 5.
"""
from config_replay import uint
from quant_write_guard import QuantWriteGuard


class HQuantRouting:
    def __init__(self):
        self.pending = None
        self.guard = QuantWriteGuard()

    def tick(self, h=None, owners=(None, None), release=None, rst_n=True):
        """h=(pass,row,lane); owners=(pass0_or_None,pass1_or_None).

        Returns pre-edge quantizer result and post-edge routing error/acceptance.
        Error from a canceled result is separate from routing rejection.
        """
        if len(owners) != 2:
            raise ValueError('two H-bank owners required')
        for owner in owners:
            if owner is not None:
                uint(owner, 8)
        if release is not None:
            uint(release, 1)
        if h is not None:
            pass_id, row, lane = h
            uint(pass_id, 8); uint(row, 10); uint(lane, 3)
        if not rst_n:
            self.__init__()
            return dict(output=None, routed=False, route_error=False)
        output = self.guard.tick(self.pending, release)
        self.pending = None
        if h is not None and row < 72:
            for bank, owner in enumerate(owners):
                if owner == pass_id and release != bank:
                    self.pending = (bank, bank << 10 | lane << 7 | row)
                    break
        return dict(output=output, routed=self.pending is not None,
                    route_error=h is not None and self.pending is None)
