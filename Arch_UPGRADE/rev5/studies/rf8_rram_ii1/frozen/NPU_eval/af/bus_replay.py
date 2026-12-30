"""Input-driven edge model of the current pe4_bus, not a full Tile scheduler."""
from collections import deque


class BusReplay:
    def __init__(self, tile_id=16):
        if not 0 <= tile_id < 128:
            raise ValueError('tile_id must fit seven bits')
        self.tile_id = tile_id
        self.reset()

    def reset(self):
        self.fifo = deque()
        self.head = self.tail = self.active = 0
        self.credit = 6
        self.payload = self.sideband = 0

    def tick(self, rst_n=True, dn_valid=False, dn_payload=0, dn_sideband=0,
             pop=False, up_credit=0, h=None, y=None, status=None):
        for value, width in ((dn_payload, 512), (dn_sideband, 32), (up_credit, 2)):
            if not isinstance(value, int) or not 0 <= value < 1 << width:
                raise ValueError('input does not fit port width')
        dtype = dn_sideband & 7
        push = bool(dn_valid and dtype in (1, 2))
        count = len(self.fifo)
        entry = dict(kind=int(dtype == 2), lane=(dn_sideband >> 11) & 7,
                     idx=(dn_sideband >> 14) & 1023,
                     data=dn_payload, **{'pass': (dn_sideband >> 3) & 255})
        sources = (None, h, y, status)
        grant = self.active or next((index for index in range(1, 4)
                                    if sources[index] is not None), 0)
        selected = sources[grant]
        fire = bool(self.credit and selected is not None)
        pre = dict(cmd_valid=bool(dn_valid and dtype == 0),
                   h_valid=bool(dn_valid and dtype == 3),
                   ctrl_valid=bool(dn_valid and dtype == 4 and
                                   ((dn_payload >> 4) & 127) in (self.tile_id, 127)),
                   dn_reserved=bool(dn_valid and dtype in (6, 7)),
                   xfifo_push=push, xfifo_empty=count == 0, xfifo_level=count,
                   credit_stall=self.credit == 0 and selected is not None,
                   hup_ready=fire and grant == 1, ysrc_ready=fire and grant == 2,
                   st_ready=fire and grant == 3)
        if count:
            pre.update({'xfifo_out_' + name: value for name, value in self.fifo[0].items()})
        accepted_pop = bool(pop and count)
        overflow = push and count == 128
        total_credit = self.credit + up_credit
        credit_error = total_credit > 6
        if not rst_n:
            self.reset()
            fire = accepted_pop = overflow = credit_error = False
        else:
            if accepted_pop:
                self.fifo.popleft()
                self.tail = (self.tail + 1) % 128
            if push and count < 128:
                self.fifo.append(entry)
                self.head = (self.head + 1) % 128
            self.credit += (0 if credit_error else up_credit) - int(fire)
            if fire:
                last = True if grant == 3 else bool(selected['last'])
                self.payload = selected['payload']
                self.sideband = (grant - 1) | ((selected['src'] & 127) << 2)
                self.sideband |= (selected['tag'] << 9) | (int(last) << 17)
                if grant == 2:
                    self.sideband |= selected['segment'] << 20
                self.active = 0 if last else grant
        post = dict(xfifo_level=len(self.fifo), xfifo_empty=not self.fifo,
                    xfifo_ovf=overflow, sync0=accepted_pop, up_valid=fire,
                    up_payload=self.payload, up_sideband=self.sideband,
                    up_credit_err=credit_error, **{'dut.fhead': self.head,
                    'dut.ftail': self.tail, 'dut.credit': self.credit,
                    'dut.active_valid': bool(self.active)})
        return pre, post
