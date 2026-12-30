"""pe4_yacc DRAIN control edges, excluding shared-port data correctness."""


class DrainReplay:
    def __init__(self, restart_on_yield=True):
        self.restart_on_yield = restart_on_yield
        self.state = 'idle'
        self.wait = self.row = self.last_row = 0
        self.bank = self.slot = self.segment = 0
        self.last_segment = self.zero = self.valid = False
        self.clear_pending = None

    def tick(self, command=None, slot_valid=False, ready=False,
             commit_read_bank=None, rst_n=True):
        if not rst_n:
            self.__init__(self.restart_on_yield)
            return dict(valid=False, fire=False, clear_applied=None, illegal=False)
        visible = dict(valid=self.valid, row=self.row, last=self.row == self.last_row,
                       tag=(self.bank << 7) | (self.slot << 1), segment=self.segment,
                       zero=self.zero)
        event = dict(visible, fire=self.valid and ready, read_request=None,
                     clear_applied=self.clear_pending, illegal=False,
                     yield_stall=self.state == 'wait' and commit_read_bank == self.bank)
        self.clear_pending = None
        if self.state == 'idle' and command is not None:
            if set(command) != {'bank', 'slot', 'start', 'count', 'segment', 'last_segment'}:
                raise ValueError('explicit DRAIN fields required')
            for field, maximum in (('bank', 1), ('slot', 63), ('start', 255), ('count', 255), ('segment', 3)):
                if type(command[field]) is not int or not 0 <= command[field] <= maximum:
                    raise ValueError('DRAIN field outside port width')
            if type(command['last_segment']) is not bool:
                raise ValueError('last_segment must be boolean')
            if command['count'] == 0 or command['start']+command['count'] > 80:
                event['illegal'] = True
            else:
                self.bank, self.slot, self.segment = command['bank'], command['slot'], command['segment']
                self.row = command['start']//8
                self.last_row = (command['start']+command['count']-1)//8
                self.last_segment = command['last_segment']
                self.zero = not slot_valid
                self.wait = 0
                self.state = 'zero' if self.zero else 'wait'
        elif self.state == 'wait' and event['yield_stall']:
            if self.restart_on_yield:
                self.wait = 0
        elif self.state == 'wait':
            if self.wait == 0:
                event['read_request'] = (self.bank, 10*self.slot+self.row)
                self.wait = 1
            elif self.wait < 4:
                self.wait += 1
            else:
                self.state = 'send'
        elif self.state in ('send', 'zero'):
            if not self.valid:
                self.valid = True
            if event['fire']:
                self.valid = False
                if self.row == self.last_row:
                    if self.last_segment and not self.zero:
                        self.clear_pending = (self.bank, self.slot)
                    self.state = 'idle'
                else:
                    self.row += 1
                    self.wait = 0
                    self.state = 'zero' if self.zero else 'wait'
        return event
