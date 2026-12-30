"""Predict SRAM operand return edges from request edges, without DUT outputs."""
from collections import deque


class OperandHolds:
    def __init__(self):
        self.cycle = 0
        self.pending = deque()
        self.banks = [None, None]
        self.requests = self.returns = 0

    def usable(self, block):
        resident = self.banks[block % 2]
        if resident is not None and resident != block:
            raise ValueError('stale operand hold: requested block %s, resident %s' % (block, resident))
        return resident is not None

    def tick(self, request=None, rst_n=True):
        if not rst_n:
            self.__init__()
            return None
        returned = None
        if self.pending and self.pending[0][0] == self.cycle:
            due, returned = self.pending.popleft()
            self.banks[returned % 2] = returned
            self.returns += 1
        if request is not None:
            if isinstance(request, bool) or not isinstance(request, int) or not 0 <= request < 160:
                raise ValueError('invalid native operand block')
            self.pending.append((self.cycle+2, request))
            self.requests += 1
        self.cycle += 1
        return returned


def check_operand_trace(rows, latency=2):
    if not isinstance(latency,int) or isinstance(latency,bool) or latency<1:
        raise ValueError('positive integer SRAM latency required')
    streams={name:deque() for name in ('staging','hbank')}
    accepted={name:0 for name in streams}
    returned={name:0 for name in streams}
    cancelled={name:0 for name in streams}
    epoch=None
    for row in rows:
        if row['epoch']!=epoch:
            if row['event']!='reset' or row['cycle']!=0:
                raise ValueError('operand epoch lacks reset')
            for name,pending in streams.items():
                cancelled[name]+=len(pending)
                pending.clear()
            epoch=row['epoch']
        for name,pending in streams.items():
            if pending and pending[0]<row['cycle']:
                raise ValueError('missing %s return at cycle %s'%(name,pending[0]))
            if row['event']==name+'_request':
                due=row['cycle']+latency
                if pending and pending[-1]==due:
                    raise ValueError('duplicate %s request edge'%name)
                pending.append(due)
                accepted[name]+=1
            elif row['event']==name+'_consume':
                if row['sample']!='pre' or not pending or pending[0]!=row['cycle']:
                    raise ValueError('%s return latency/count mismatch'%name)
                pending.popleft()
                returned[name]+=1
    if any(streams.values()):
        raise ValueError('unfinished operand reads')
    return dict(accepted=accepted,returned=returned,cancelled_by_reset=cancelled,
                scope='request to scheduler sampling only; hold data/ownership and PE gating not calibrated')
