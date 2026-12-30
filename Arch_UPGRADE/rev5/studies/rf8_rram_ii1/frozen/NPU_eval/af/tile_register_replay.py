"""Autonomous Tile CTRL/STATUS/ALARM and saturating counters.

Scheduler supplies its predicted pre-edge events, never trace error fields.
"""
from alarm_replay import AlarmReplay
from status_replay import StatusReplay

ERROR_BITS = dict(CMD_ILLEGAL=2, X_ORDER=4, H_ORDER=5, H_BANK=6,
                  CTX_BUSY=15, REG_ADDR=16, UNSUPPORTED=19)


class TileRegisterReplay:
    def __init__(self):
        self.alarm = AlarmReplay()
        self.status = StatusReplay()
        self.counters = [0]*13
        self.pending = 0
        self.write = None
        self.clear = False
        self.up = self.sync = False
        self.init_done = False
        self.ctrl_seen = False

    def packed_alarm(self):
        a = self.alarm
        return (a.errors | (a.mask << 22) | (int(a.armed) << 44) |
                (int(a.pending) << 45) | (a.first_bit << 46) |
                (a.first_pass << 51) | (a.payload << 59))

    def read(self, address, context, level):
        if address == 0:
            # Scheduler TILE_ID is six bits (the external bus source is seven).
            return (int(self.init_done) << 31) | (3 << 8) | 16
        if address == 4: return level & 255
        if address == 8: return self.alarm.errors
        if address == 12: return self.alarm.mask
        if address == 16: return (self.alarm.first_bit << 8) | self.alarm.first_pass
        if 0x20 <= address <= 0x50: return self.counters[(address-0x20)//4]
        target = context.target(address)
        if target is not None:
            bank, index = target
            value = context.modes[bank] if index == 16 else context.words[bank][index]
            if value is None: raise ValueError('read of uninitialized CTX register')
            return value
        return 0  # Documented register mux default.

    def before(self, *, valid, payload, sideband, ready, reader):
        alarm = self.alarm.source()
        return self.status.tick(reader, valid, payload, sideband, ready, alarm)

    def finish(self, *, valid, payload, sideband, ready, first_pass,
               immediate=0, delayed=0, increments=(), up=False, sync=False):
        write = self.write
        raw = int(bool(valid and sideband & 7 in (6,7)))
        if valid and sideband & 7 == 5: raw |= (1 << 17) | (1 << 19)
        self.alarm.tick(events=self.pending | immediate | raw, first_pass=first_pass,
                        w1c=write[1] & ((1 << 22)-1) if write and write[0] == 8 else 0,
                        mask_write=write[1] & ((1 << 22)-1) if write and write[0] == 12 else None,
                        ready=ready)
        if self.clear:
            self.counters = [0]*13
        else:
            for index, enable in enumerate(increments):
                if enable: self.counters[index] = min(0xffffffff, self.counters[index]+1)
        self.up, self.sync = up, sync
        self.pending, self.write, self.clear = delayed, None, False
        if write and (write[0] % 4 or write[0] >= 0x200): self.pending |= 1 << 16
        if valid and sideband & 7 == 4 and (payload >> 4) & 127 in (16,127):
            op = payload & 15
            if op == 1: self.write = ((payload >> 11) & 4095, (payload >> 23) & 0xffffffff)
            elif op == 3: self.clear = True
            elif op >= 9: self.pending |= 1 << 1
            elif 4 <= op <= 8: self.pending |= 1 << 17
        self.init_done = True
        self.ctrl_seen = bool(valid and sideband & 7 == 4 and (payload >> 4) & 127 in (16,127))
