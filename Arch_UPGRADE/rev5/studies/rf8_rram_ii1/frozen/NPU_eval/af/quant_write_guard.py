"""Four-register quantizer sideband; outputs are sampled before each edge.

Caller supplies quantizer inputs (after routing) and actual H-bank releases.
This models cancellation/identity, not numerical quantization or admission.
"""
from config_replay import uint


class QuantWriteGuard:
    def __init__(self):
        self.pipeline = [None] * 4

    def tick(self, incoming=None, release=None, rst_n=True):
        """incoming=(bank, identity); release=bank. Identity is caller-owned.

        A result is canceled iff its bank was released on any edge from
        acceptance through consumption (inclusive). No generation counter.
        """
        if incoming is not None:
            uint(incoming[0], 1)
        if release is not None:
            uint(release, 1)
        if not rst_n:
            self.__init__()
            return None
        old = self.pipeline[-1]
        result = None if old is None else dict(bank=old[0], identity=old[1],
                  canceled=old[2] or release == old[0])
        updated = []
        for entry in ([None if incoming is None else (*incoming, False)] + self.pipeline[:-1]):
            updated.append(None if entry is None else
                           (entry[0], entry[1], entry[2] or release == entry[0]))
        self.pipeline = updated
        return result
