"""Registered CTRL read and two-entry STATUS queue; no sticky-error generator."""
from collections import deque
from config_replay import uint


class StatusReplay:
    def __init__(self, tile_id=16):
        self.tile_id = uint(tile_id, 7)
        self.queue = deque()
        self.pending = None

    @staticmethod
    def address_ok(address):
        return address % 4 == 0 and (address <= 0x10 or 0x20 <= address <= 0x50 or
                                    0x100 <= address <= 0x140 or 0x180 <= address <= 0x1c0)

    def source(self, alarm=None):
        if alarm is not None:
            return dict(payload=uint(alarm, 128), tag=0xf3, src=self.tile_id)
        return dict(self.queue[0]) if self.queue else None

    def tick(self, reader, valid=False, payload=0, sideband=0, ready=False, alarm=None, rst_n=True):
        uint(payload, 512)
        uint(sideband, 32)
        source = self.source(alarm)
        if not rst_n:
            self.queue.clear()
            self.pending = None
            return dict(enqueued=False, popped=False, dropped=False, count=0)
        count = len(self.queue)
        popped = bool(ready and alarm is None and count)
        enqueued = self.pending is not None and count < 2
        dropped = self.pending is not None and count == 2
        reply = None
        if enqueued:
            address, tag = self.pending
            legal = self.address_ok(address)
            data = uint(reader(address), 32) if legal else 0
            reply = dict(payload=data | (address << 32) | (int(not legal) << 44),
                         tag=tag, src=self.tile_id)
        if popped:
            self.queue.popleft()
        if reply is not None:
            self.queue.append(reply)
        self.pending = None
        if valid and sideband & 7 == 4 and payload & 15 == 2 and (payload >> 4) & 127 in (self.tile_id, 127):
            self.pending = ((payload >> 11) & 4095, (sideband >> 3) & 255)
        return dict(enqueued=enqueued, popped=popped, dropped=dropped, count=len(self.queue),
                    accepted_source=source if ready else None)
