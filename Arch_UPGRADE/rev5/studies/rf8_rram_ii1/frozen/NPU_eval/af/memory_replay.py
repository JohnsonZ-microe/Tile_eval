"""Edge-based memory/RQ replay, independent of TileCycleModel heuristics."""
from collections import deque


class MemoryReplay:
    def __init__(self, latency=3, credits=3, depth=4):
        if any(not isinstance(value,int) or isinstance(value,bool) or value<1
               for value in (latency,credits,depth)):
            raise ValueError('positive integer memory configuration required')
        self.latency,self.credits,self.depth=latency,credits,depth
        self.reset()

    def reset(self):
        self.cycle=0
        self.next_id=0
        self.queue=deque()
        self.inflight=deque()

    def tick(self, request=False, consume_ready=False):
        ready=len(self.inflight)<self.credits and len(self.queue)<self.depth
        returned=self.inflight[0] if self.inflight and self.inflight[0]['due']==self.cycle else None
        consumed=self.queue[0] if self.queue and self.queue[0]['due']<self.cycle and consume_ready else None
        accepted=None
        if consumed is not None:
            self.queue.popleft()
        if returned is not None:
            self.inflight.popleft()
        if request and ready:
            accepted=dict(transaction=self.next_id,due=self.cycle+self.latency)
            self.next_id+=1
            self.queue.append(accepted)
            self.inflight.append(accepted)
        result=dict(cycle=self.cycle,ready=ready,
                    accepted=None if accepted is None else accepted['transaction'],
                    returned=None if returned is None else returned['transaction'],
                    consumed=None if consumed is None else consumed['transaction'],
                    rq_after=len(self.queue),inflight_after=len(self.inflight))
        self.cycle+=1
        return result


def check_memory_trace(rows):
    replay=MemoryReplay()
    epoch=None
    count=0
    grouped={}
    for row in rows:
        if row['event'] in ('reset','memory_issue','memory_return','memory_consume'):
            grouped.setdefault((row['epoch'],row['cycle']),[]).append(row)
    for (current_epoch,cycle),events in sorted(grouped.items()):
        if current_epoch!=epoch:
            if not any(row['event']=='reset' for row in events):
                raise ValueError('memory replay epoch lacks reset')
            replay.reset()
            epoch=current_epoch
        observed={}
        for row in events:
            if row['event']=='reset':
                continue
            if row['event'] in observed:
                raise ValueError('multiple memory events of same type at one edge')
            observed[row['event']]=row['transaction']
        while replay.cycle<=cycle:
            active=observed if replay.cycle==cycle else {}
            result=replay.tick('memory_issue' in active,'memory_consume' in active)
            for event,key in (('memory_issue','accepted'),('memory_return','returned'),('memory_consume','consumed')):
                if result[key]!=active.get(event):
                    raise ValueError('memory replay mismatch epoch=%s cycle=%s event=%s expected=%s actual=%s'%(
                        epoch,result['cycle'],event,result[key],active.get(event)))
            count+=int(result['accepted'] is not None)
    if replay.queue or replay.inflight:
        raise ValueError('memory replay ends with pending requests')
    return dict(issued=count,scope='fixed memory latency, inflight credit and RQ capacity; issue/consume intent supplied by trace, not full scheduler prediction')
