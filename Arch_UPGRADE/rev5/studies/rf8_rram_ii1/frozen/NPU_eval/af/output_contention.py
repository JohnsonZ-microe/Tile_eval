"""Synthetic persistent-output stress; not full Tile/application throughput."""
from collections import Counter
from continuous_output_replay import ContinuousOutputReplay


def measure(*, tokens, credit_delay, capture_cycle=179, include_y=True, limit=2000):
    if type(tokens) is not int or not 1<=tokens<=4:raise ValueError('tokens 1..4 required')
    if type(credit_delay) is not int or credit_delay<1:raise ValueError('positive credit delay required')
    if type(capture_cycle) is not int or capture_cycle<0:raise ValueError('nonnegative capture edge required')
    m=ContinuousOutputReplay();due=Counter();sent=[];retired=[];status_done=False
    counts=Counter();first_h_ready=None;last_cycle=None
    for cycle in range(limit):
        old_credit=m.uplink.bus.credit
        ep=m.uplink.epilogue
        h_ready=ep is not None and ep.state=='hup'
        if h_ready and first_h_ready is None:first_h_ready=cycle
        if h_ready and m.uplink.bus.active==2:
            counts['h_blocked_by_y_lock']+=1
            if not m.y.drain.valid:counts['h_blocked_by_y_bubble']+=1
        status=dict(payload=9,src=16,tag=99) if cycle>=240 and not status_done else None
        returned=due.pop(cycle,0)
        event=m.tick(commit=dict(bank=1,mask=1,slots=(3,0,0,0)) if include_y and cycle==0 else None,
                     drain=dict(bank=1,slot=3,start=0,count=80,segment=2,last_segment=True) if include_y and cycle==230 else None,
                     capture=(tokens,7) if cycle==capture_cycle else None,status=status,up_credit=returned)
        pre,post=event['bus_pre'],event['bus_post']
        if post['up_credit_err']:raise AssertionError('credit overreturn')
        counts['credit_stall']+=int(pre['credit_stall'])
        if post['up_valid']:
            kind=post['up_sideband']&3
            sent.append(dict(cycle=cycle,kind=kind,last=bool(post['up_sideband']>>17&1)))
            status_done|=kind==2;due[cycle+credit_delay]+=1
        if event['retired_pass'] is not None:retired.append(cycle)
        if m.uplink.bus.credit+sum(due.values())!=6:raise AssertionError('credit not conserved')
        if post['up_valid'] and old_credit==0:raise AssertionError('same-edge credit bypass')
        if status_done and retired and (not include_y or len([b for b in sent if b['kind']==1])==10) and not due:
            last_cycle=cycle;break
    if last_cycle is None:raise ValueError('experiment horizon exhausted')
    expected={0:(36*tokens+7)//8,1:10 if include_y else 0,2:1}
    if any(sum(b['kind']==kind for b in sent)!=n for kind,n in expected.items()):raise AssertionError('missing or duplicated output')
    locked=None
    for beat in sent:
        if locked is not None and beat['kind']!=locked:raise AssertionError('packet interleaved')
        locked=None if beat['last'] else beat['kind']
    if m.y.valid_slots:raise AssertionError('Y slot leaked')
    return dict(tokens=tokens,credit_delay=credit_delay,capture_cycle=capture_cycle,include_y=include_y,
                first_h_ready=first_h_ready,gu_retire=retired[0],h_ready_to_retire=retired[0]-first_h_ready+1,
                status_cycle=next(b['cycle'] for b in sent if b['kind']==2),final_credit=m.uplink.bus.credit,
                counters=dict(counts),beats=sent,scope='synthetic output-only; no RTL contention calibration or application throughput claim')
