"""Isolated Y commit/drain/bus timing; placeholder payload, explicit credits."""
from y_control_replay import YControlReplay
from bus_replay import BusReplay


def replay_y(trigger_cycle, commit, commands, credits, *, initial_credit, max_cycles=100000):
    if type(initial_credit) is not int or not 0 <= initial_credit <= 6:
        raise ValueError('explicit initial credit 0..6 required')
    if not commands or min(commands)<trigger_cycle:
        raise ValueError('nonempty commands at/after commit trigger required')
    model, bus = YControlReplay(), BusReplay()
    bus.credit=initial_credit
    result=dict(y_ready_visible=[],drain_accept=[],up_beat=[],yields=0)
    for cycle in range(trigger_cycle,trigger_cycle+max_cycles):
        d=model.drain
        source=None
        if d.valid:
            source=dict(payload=0,src=16,tag=(d.bank<<7)|(d.slot<<1),
                        segment=d.segment,last=d.row==d.last_row)
        pre,post=bus.tick(up_credit=credits.get(cycle,0),y=source)
        command=commands.get(cycle)
        if command is not None:
            if d.state!='idle': raise ValueError('DRAIN command while busy')
            result['drain_accept'].append((cycle,command['bank'],command['slot']))
        e=model.tick(commit if cycle==trigger_cycle else None,command,pre['ysrc_ready'])
        if e['drain']['illegal'] or post['up_credit_err']:
            raise ValueError('illegal DRAIN or inconsistent isolated credits')
        if e['commit']['set_applied'] is not None:
            bank,slot=e['commit']['set_applied']
            result['y_ready_visible'].append((cycle,bank,slot))
        if post['up_valid']:result['up_beat'].append((cycle+1,post['up_sideband']))
        result['yields']+=int(e['drain']['yield_stall'])
        if (cycle>max(commands) and model.commit.state=='idle' and d.state=='idle'
                and d.clear_pending is None and not model.valid_slots):
            return result
    raise TimeoutError('Y output replay unfinished; unconsumed slots or stalled output')
