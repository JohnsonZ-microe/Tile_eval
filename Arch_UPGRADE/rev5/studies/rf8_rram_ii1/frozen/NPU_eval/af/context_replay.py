"""Registered CTRL-to-CTX write path; task occupancy remains an external input."""
from config_replay import decode_command, uint


class ContextReplay:
    def __init__(self, tile_id=16):
        self.tile_id = uint(tile_id, 7)
        self.words = [[None]*16 for bank in range(2)]
        self.modes = [None, None]
        self.pending = None

    @staticmethod
    def target(address):
        for bank, base in enumerate((0x100, 0x180)):
            if base <= address <= base+0x40:
                return bank, (address-base)//4
        return None

    def tick(self, valid=False, payload=0, sideband=0, active_slots=0, rst_n=True):
        uint(payload, 512)
        uint(sideband, 32)
        if isinstance(active_slots, bool) or active_slots not in (0, 1, 2):
            raise ValueError('active_slots must be 0, 1 or 2')
        if not rst_n:
            self.pending = None
            return dict(command=None, write=None, errors=[], reset=True)
        dtype = sideband & 7
        result = dict(command=None, write=None, errors=[], reset=False)
        pending = self.pending
        if valid and dtype == 0:
            selected = (payload >> 11) & 1
            destination = self.target(pending[0]) if pending else None
            if destination and destination[0] == selected and not active_slots and pending[0] % 4 == 0:
                raise ValueError('CMD overlaps pending write to selected CTX; readback ACK required')
            # SCAN has priority over descriptor/context/full-slot errors
            # in pe4_sched. Known malformed fields do not depend on CTX.
            phase = payload & 3
            malformed = (phase == 3 or (payload >> 9) & 3 == 3 or
                         not 1 <= (payload >> 43) & 7 <= 4 or
                         (payload >> 12) & 255 != 0 or
                         (payload >> 20) & 3 != 3)
            if phase == 2:
                result['errors'].append('UNSUPPORTED')
            elif malformed or active_slots == 2:
                result['errors'].append('CMD_ILLEGAL')
            elif self.modes[selected] is None or any(word is None for word in self.words[selected]):
                raise ValueError('uninitialized CTX: current RTL reset-validity behavior is not calibrated')
            else:
                try:
                    result['command'] = decode_command(payload, (sideband >> 3) & 255,
                        [(self.words[bank], self.modes[bank]) for bank in range(2)])
                except ValueError:
                    result['errors'].append('CMD_ILLEGAL')
        if pending:
            address, data = pending
            destination = self.target(address)
            if address % 4:
                result['errors'].append('REG_ADDR')
            elif destination:
                if active_slots:
                    result['errors'].append('CTX_BUSY')
                else:
                    bank, index = destination
                    if index == 16:
                        self.modes[bank] = data
                    else:
                        self.words[bank][index] = data
                    result['write'] = dict(bank=bank, index=index, data=data)
            else:
                raise ValueError('non-CTX register write requires the register-file replay')
        self.pending = None
        if valid and dtype == 4 and (payload & 15) == 1 and ((payload >> 4) & 127) in (self.tile_id, 127):
            self.pending = ((payload >> 11) & 4095, (payload >> 23) & 0xffffffff)
        return result
