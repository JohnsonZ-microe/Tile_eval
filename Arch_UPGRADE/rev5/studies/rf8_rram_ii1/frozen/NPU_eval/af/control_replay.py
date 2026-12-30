"""Input-driven CTX write/read/CMD front end; not a complete Tile model."""
from bus_replay import BusReplay
from context_replay import ContextReplay
from status_replay import StatusReplay
from config_replay import uint


class ControlReplay:
    def __init__(self, tile_id=16):
        uint(tile_id, 6)
        self.bus = BusReplay(tile_id)
        self.context = ContextReplay(tile_id)
        self.status = StatusReplay(tile_id)
        self.cycle = 0
        self.init_done = False

    def read_context(self, address):
        if address == 0:
            return (int(self.init_done) << 31) | 0x300 | self.bus.tile_id
        destination = self.context.target(address)
        if destination is None:
            raise ValueError('mapped non-CTX register is outside this front-end model')
        bank, index = destination
        value = self.context.modes[bank] if index == 16 else self.context.words[bank][index]
        if value is None:
            raise ValueError('read of uninitialized CTX cannot be predicted')
        return value

    def tick(self, valid=False, payload=0, sideband=0, up_credit=0,
             active_slots=0, rst_n=True):
        uint(payload, 512)
        uint(sideband, 32)
        if valid and rst_n and sideband & 7 not in (0, 4):
            raise ValueError('only CMD and CTRL are supported by this front end')
        if valid and rst_n and sideband & 7 == 4 and payload & 15 not in (1, 2):
            raise ValueError('CTRL operation is outside CTX write/read scope')
        pre, post = self.bus.tick(rst_n=rst_n, dn_valid=valid, dn_payload=payload,
                                  dn_sideband=sideband, up_credit=up_credit,
                                  status=self.status.source())
        reply = self.status.tick(self.read_context, valid, payload, sideband,
                                 ready=pre['st_ready'], rst_n=rst_n)
        context = self.context.tick(valid, payload, sideband, active_slots, rst_n)
        self.init_done = bool(rst_n)
        result = dict(cycle=self.cycle, command=context['command'],
                      context_write=context['write'], errors=context['errors'],
                      reply=reply, up_valid=post['up_valid'],
                      up_payload=post['up_payload'], up_sideband=post['up_sideband'],
                      credit=post['dut.credit'], credit_error=post['up_credit_err'])
        self.cycle = self.cycle+1 if rst_n else 0
        return result
