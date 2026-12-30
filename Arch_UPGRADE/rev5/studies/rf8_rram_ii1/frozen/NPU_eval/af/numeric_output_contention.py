"""Output-path experiment with numerical COMMIT/SRAM/DRAIN, not application TPOT."""
from collections import Counter
from numeric_output_replay import NumericOutputReplay


def measure(tokens,credit_delay,interrupt=False,limit=3000,model_factory=NumericOutputReplay):
    if type(tokens) is not int or not 1<=tokens<=4:raise ValueError('tokens 1..4 required')
    if type(credit_delay) is not int or credit_delay<1:raise ValueError('positive credit delay required')
    m=model_factory()
    for base in range(0,80,8):
        m.tick(load=dict(base=base,cen=255,data=sum(0x40000000<<(32*i) for i in range(32))))
    commit=dict(bank=1,mask=1,slots=(3,0,0,0),weights=(0x40400000,)*4,
                bias=(0x3f80,)*80,bias_enabled=True)
    drain=dict(bank=1,slot=3,start=0,count=80,segment=2,last_segment=True)
    h=[0x12340000+i for i in range((36*tokens+7)//8)]
    expected_y=sum((0x4120 if interrupt else 0x40a0)<<(16*i) for i in range(8))
    due=Counter();counts=Counter();beats=[];status_done=False;retired=None
    for cycle in range(limit):
        ep=m.uplink.epilogue
        if ep is not None and ep.state=='hup' and m.uplink.bus.active==2:
            counts['h_blocked_by_y_lock']+=1
            counts['h_blocked_by_y_bubble']+=int(not m.y.control.drain.valid)
        old_credit=m.uplink.bus.credit
        event=m.tick(commit=commit if cycle==0 or (interrupt and cycle==233) else None,
                     drain=drain if cycle==230 else None,
                     capture=(tokens,7) if cycle==179 else None,
                     capture_payloads=h if cycle==179 else None,
                     status=dict(payload=9,src=16,tag=99) if cycle>=240 and not status_done else None,
                     up_credit=due.pop(cycle,0))
        pre,post=event['bus_pre'],event['bus_post']
        counts['credit_stall']+=int(pre['credit_stall'])
        counts['writes']+=int(event['y']['write'] is not None)
        if post['up_credit_err']:raise AssertionError('credit overreturn')
        if post['up_valid']:
            if old_credit==0:raise AssertionError('same-edge credit bypass')
            kind=post['up_sideband']&3
            beats.append(dict(cycle=cycle,kind=kind,payload=post['up_payload'],sideband=post['up_sideband']))
            due[cycle+credit_delay]+=1;status_done|=kind==2
        if event['retired_pass'] is not None:retired=cycle
        if m.uplink.bus.credit+sum(due.values())!=6:raise AssertionError('credit conservation')
        if retired is not None and status_done and sum(b['kind']==1 for b in beats)==10 and not due and m.y.control.drain.clear_pending is None:
            break
    else:raise ValueError('experiment horizon exhausted')
    if [b['payload'] for b in beats if b['kind']==0]!=h:raise AssertionError('H data loss/reorder')
    if [b['payload'] for b in beats if b['kind']==1]!=[expected_y]*10:raise AssertionError('Y data mismatch')
    if [b['payload'] for b in beats if b['kind']==2]!=[9]:raise AssertionError('STATUS mismatch')
    locked=None
    for b in beats:
        if locked is not None and b['kind']!=locked:raise AssertionError('packet interleaved')
        locked=None if b['sideband']>>17&1 else b['kind']
    if m.y.control.valid_slots:raise AssertionError('slot ownership leaked')
    return dict(model=type(m).__name__,tokens=tokens,credit_delay=credit_delay,interrupt=interrupt,gu_retire=retired,
                y_first=next(b['cycle'] for b in beats if b['kind']==1),
                y_last=max(b['cycle'] for b in beats if b['kind']==1),
                status_cycle=next(b['cycle'] for b in beats if b['kind']==2),
                final_credit=m.uplink.bus.credit,counters=dict(counts),beats=beats,
                scope='model output-path experiment; synthetic upstream commands/H; not full Tile RTL or application throughput')
