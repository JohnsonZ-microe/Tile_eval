"""Y commit control sequencer; excludes numerical data and vbit snapshots."""


class CommitReplay:
    def __init__(self):
        self.state = 'idle'
        self.cycle = self.lane = self.row = self.mask = self.bank = 0
        self.slots = (0, 0, 0, 0)
        self.write_due = None
        self.pending_write = self.pending_set = None

    def tick(self, command=None, rst_n=True):
        if not rst_n:
            self.__init__()
            return dict(busy=False, read_active=False, read=None, write=None, set_request=None,
                        write_applied=None, set_applied=None)
        result = dict(busy=self.state != 'idle', read_active=self.state == 'read',
                      bank=self.bank, read=None, write=None, set_request=None,
                      write_applied=self.pending_write, set_applied=self.pending_set)
        self.pending_write = self.pending_set = None
        if self.state == 'idle' and command is not None:
            if set(command) != {'bank', 'mask', 'slots'}:
                raise ValueError('commit bank/mask/slots required')
            if type(command['bank']) is not int or command['bank'] not in (0, 1):
                raise ValueError('invalid commit bank')
            if type(command['mask']) is not int or not 0 <= command['mask'] <= 15:
                raise ValueError('invalid commit mask')
            if len(command['slots']) != 4 or any(type(slot) is not int or not 0 <= slot < 64 for slot in command['slots']):
                raise ValueError('four six-bit slots required')
            self.bank, self.mask, self.slots = command['bank'], command['mask'], tuple(command['slots'])
            self.lane = self.row = 0
            self.state = 'read'
        elif self.state == 'read':
            if self.mask & (1 << self.lane):
                result['read'] = (self.bank, 10*self.slots[self.lane]+self.row)
                self.write_due = self.cycle+21
                self.state = 'wait'
            elif self.lane == 3:
                self.state = 'done'
            else:
                self.lane += 1
                self.row = 0
        elif self.state == 'wait' and self.cycle == self.write_due:
            self.pending_write = result['write'] = (self.bank, 10*self.slots[self.lane]+self.row)
            if self.row == 9:
                self.pending_set = result['set_request'] = (self.bank, self.slots[self.lane])
                self.row = 0
                self.mask &= ~(1 << self.lane)
                if self.lane == 3:
                    self.state = 'done'
                else:
                    self.lane += 1
                    self.state = 'read'
            else:
                self.row += 1
                self.state = 'read'
        elif self.state == 'done':
            self.state = 'idle'
        self.cycle += 1
        return result
