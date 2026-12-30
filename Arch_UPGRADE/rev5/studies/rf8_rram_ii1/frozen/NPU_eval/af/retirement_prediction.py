"""External-input retirement prediction under explicit isolated-phase conditions.

No RTL completion events are accepted. This is not continuous bus arbitration:
each GU epilogue starts with caller-specified credit and an idle bus; each D
retirement assumes an idle Y commit engine. These assumptions must be accepted.
"""
from trace_config_replay import decode_inputs
from staging_fill_replay import StagingFill
from phase_replay import run_phase
from hup_input_replay import replay_hup
from h_path_replay import HPathReplay


def predict(inputs, *, assume_idle_context=False, assume_isolated_bus=False,
            assume_idle_y_commit=False, initial_credit=None):
    if not all(x is True for x in (assume_idle_context,assume_isolated_bus,assume_idle_y_commit)):
        raise ValueError('explicit idle CTX, isolated bus and idle Y-commit assumptions required')
    if type(initial_credit) is not int or not 0 <= initial_credit <= 6:
        raise ValueError('explicit initial epilogue credit required')
    if any(r['event'] not in ('reset','down','credit') for r in inputs):
        raise ValueError('retirement prediction accepts external inputs only')
    epochs={r['epoch'] for r in inputs}
    if len(epochs)!=1:
        raise ValueError('one initialized epoch per prediction required')
    epoch=next(iter(epochs))
    decoded=decode_inputs(inputs,assume_idle_context_writes=True)
    configs=decoded['configurations']
    credit={r['cycle']:r['value'] for r in inputs if r['event']=='credit'}
    downs=[r for r in inputs if r['event']=='down']
    commands={}
    for cfg in configs:
        key=(cfg['pass'],cfg['phase'])
        matching=[r for r in downs if r['sideband']&7==0 and (r['sideband']>>3)&255==key[0]
                  and int(r['payload'],16)&3==key[1]]
        if len(matching)!=1 or key in commands:
            raise ValueError('ambiguous/reused pass command in isolated prediction')
        commands[key]=matching[0]
    gu={};cases=[];retirements=[];commits=[]
    for cfg in configs:
        key=(cfg['pass'],cfg['phase']);cmd=commands[key];raw=int(cmd['payload'],16)
        tokens=(raw>>43)&7;bank=(raw>>47)&1;origin=cmd['cycle']+1
        if cfg['phase']==0:
            incoming=[r for r in downs if r['sideband']&7 in (1,2) and (r['sideband']>>3)&255==cfg['pass']]
            identities=[(int(r['sideband']&7==2),(r['sideband']>>11)&7,(r['sideband']>>14)&1023,cfg['pass']) for r in incoming]
            if identities!=StagingFill(tokens,cfg['pass']).sequence:
                raise ValueError('GU ingress sequence unsupported')
            core=run_phase(cfg['fmt'],0,mask=(1<<tokens)-1,bias=cfg['bias'],
                           ingress_arrivals=[r['cycle']-origin for r in incoming],capture_events=True)
            epilogue=replay_hup(origin+core['cycles']-1,tokens,cfg['pass'],credit,initial_credit=initial_credit)
            retirement=epilogue['sync1'][0]-1
            gu[cfg['pass']]=dict(origin=origin,bank=bank,tokens=tokens,
                                last_consume=origin+max(e['cycle'] for e in core['events'] if e['event']=='memory_consume'))
            ready=None
        else:
            if cfg['pass'] not in gu or gu[cfg['pass']]['bank']!=bank or gu[cfg['pass']]['tokens']!=tokens:
                raise ValueError('D needs preceding matching GU bank/token ownership')
            prior=gu[cfg['pass']]
            h_inputs=[r for r in downs if r['sideband']&7==3 and (r['sideband']>>3)&255==cfg['pass']]
            operations={prior['origin']:dict(take=(bank,cfg['pass'],tokens))}
            for r in h_inputs:
                sb=r['sideband']
                operations.setdefault(r['cycle'],{})['h']=(cfg['pass'],(sb>>14)&1023,(sb>>11)&7)
            model=HPathReplay();cursor=0;ready=None
            def tick(cycle,ops):
                nonlocal ready
                e=model.tick(**ops)
                if e['route_error'] or e['bank']['error']:
                    raise ValueError('illegal H stream in isolated retirement prediction')
                if not e['bank']['ready_before'][bank] and e['bank']['ready'][bank]:ready=cycle+1
            for cycle in sorted(operations):
                while cursor<cycle and model.pending:tick(cursor,{});cursor+=1
                tick(cycle,operations[cycle]);cursor=cycle+1
            while model.pending:tick(cursor,{});cursor+=1
            if ready is None:raise ValueError('H bank never becomes complete')
            origin=max(origin,prior['last_consume']+1)
            core=run_phase(cfg['fmt'],1,mask=(1<<tokens)-1,bias=cfg['bias'],
                           d_ready_cycle=max(0,ready-origin),capture_events=False)
            # Last D capture -> enter DCOMMIT on next edge -> retire there;
            # registered SYNC1/commit trigger are sampled one further edge later.
            retirement=origin+core['cycles']
            # Registered scheduler outputs are consumed by Y control one edge
            # after retirement. Preserve all four slot fields, including
            # inactive lanes; mask controls which lanes actually commit.
            commits.append(dict(epoch=epoch,cycle=retirement+1,pass_id=cfg['pass'],
                                command=dict(bank=(raw>>46)&1,mask=(1<<tokens)-1,
                                             slots=tuple((raw>>(96+40*lane))&63 for lane in range(4))),
                                weights=tuple((raw>>(102+40*lane))&0xffffffff for lane in range(4))))
        retirements.append(dict(epoch=epoch,cycle=retirement,phase=cfg['phase'],pass_id=cfg['pass']))
        cases.append(dict(config=cfg,origin=origin,h_ready_sampled=ready,
                          retirement=retirement,sync1_sampled=retirement+1))
    cycles=[r['cycle'] for r in retirements]
    if cycles!=sorted(set(cycles)):
        raise ValueError('isolated phase predictions conflict; continuous scheduler required')
    return dict(retirements=retirements,cases=cases,commits=commits,
                assumptions=dict(idle_context=True,isolated_bus=True,idle_y_commit=True,initial_credit=initial_credit),
                scope='external-input conditional retirement prediction; no numeric payload or continuous arbitration')
