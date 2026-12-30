"""GU epilogue timing with external credit edges; no numerical H payloads."""
from gu_epilogue_replay import GuEpilogue
from bus_replay import BusReplay


def replay_hup(capture_cycle, tokens, pass_id, credits, *, initial_credit, max_cycles=10000):
    if type(capture_cycle) is not int or capture_cycle < 0:
        raise ValueError('nonnegative capture cycle required')
    if type(initial_credit) is not int or not 0 <= initial_credit <= 6:
        raise ValueError('explicit initial bus credit required')
    if type(pass_id) is not int or not 0 <= pass_id < 256:
        raise ValueError('eight-bit pass required')
    epilogue, bus = GuEpilogue(tokens), BusReplay()
    bus.credit = initial_credit
    result = dict(act_accept=[],act_consume=[],up_beat=[],sync1=[])
    for cycle in range(capture_cycle,capture_cycle+max_cycles):
        source=None
        if epilogue.state=='hup':
            source=dict(payload=0,src=16,tag=pass_id,last=epilogue.beat==epilogue.beats-1)
        pre,post=bus.tick(up_credit=credits.get(cycle,0),h=source)
        e=epilogue.tick(start=cycle==capture_cycle,hup_ready=pre['hup_ready'])
        if post['up_credit_err']:
            raise ValueError('credit return inconsistent with isolated H_UP stream')
        for name in ('act_accept','act_consume'):
            if e[name] is not None:result[name].append((cycle,e[name]))
        if post['up_valid']:result['up_beat'].append((cycle+1,post['up_sideband']))
        if e['sync1']:
            result['sync1'].append(cycle+1)
            return result
    raise TimeoutError('H_UP cannot finish within explicit cycle bound')
