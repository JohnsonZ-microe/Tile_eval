"""Registered CTRL DRAIN decode from tile_ffn_v4, not command admission."""
from config_replay import uint


class DrainInputReplay:
    def __init__(self, tile_id=16):
        uint(tile_id, 7)
        self.tile_id = tile_id
        self.pending = None

    def tick(self, *, valid=False, payload=0, sideband=0, rst_n=True):
        uint(payload, 512)
        uint(sideband, 32)
        if not rst_n:
            self.pending = None
            return None
        current = self.pending
        self.pending = None
        if (valid and sideband & 7 == 4 and payload & 15 == 0
                and (payload >> 4) & 127 in (self.tile_id, 127)):
            address = (payload >> 11) & 4095
            data = (payload >> 23) & 0xffffffff
            self.pending = dict(bank=(address >> 6) & 1, slot=address & 63,
                                segment=(address >> 7) & 3, start=data & 255,
                                count=(data >> 8) & 255, last_segment=bool(data & (1 << 16)))
        return current
