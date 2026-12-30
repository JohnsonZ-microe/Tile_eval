"""Replay Y solely from external command/load/ready inputs.

Internal SRAM ports are compared outputs, never model stimulus.
Requires packed command-array aliases from the updated yacc testbench.
"""
import hashlib
from pathlib import Path
from y_numeric_replay import YNumericReplay
from vcd_bus_check import edges


def check_rows(rows,mode='baseline'):
    if mode not in ('baseline','direct'):raise ValueError('unknown Y replay mode')
    if mode=='direct':
        from experimental_y_direct import DirectYExperiment
        model=DirectYExperiment()
    else:model=YNumericReplay()
    initialized=False
    counts=dict(edges=0,loads=0,commits=0,drains=0,writes=0,beats=0,stalls=0,resets=0,illegal_drains=0,zero_slot_drains=0)
    for timestamp,before,after in rows:
        counts['edges']+=1
        def read(name):
            value=before.get(name)
            if value is None:raise ValueError('missing/unknown input '+name+' at '+str(timestamp))
            return value
        def equal(name,expected,post=False):
            values=after if post else before
            if name not in values or values[name]!=expected:
                raise ValueError(('post ' if post else 'pre ')+name+' mismatch at '+str(timestamp))
        reset=not read('rst_n')
        load=commit=drain=None
        if not reset:
            if not initialized:raise ValueError('sampled reset absent')
            if read('load_valid'):
                load={key:read('load_'+key) for key in ('base','cen','data')}
                counts['loads']+=1
            if read('commit_trigger'):
                slots=read('model_commit_slots');weights=read('model_commit_weights');bias=read('commit_db')
                commit=dict(bank=read('commit_bank'),mask=read('commit_mask'),
                            slots=[(slots>>(6*i))&63 for i in range(4)],
                            weights=[(weights>>(32*i))&0xffffffff for i in range(4)],
                            bias=[(bias>>(16*i))&65535 for i in range(80)],
                            bias_enabled=bool(read('commit_bias_en')))
                counts['commits']+=int(model.control.commit.state=='idle')
            if read('drain_valid'):
                drain=dict(bank=read('drain_bank'),slot=read('drain_slot'),start=read('drain_col_start'),
                           count=read('drain_count'),segment=read('drain_segment'),last_segment=bool(read('drain_last_seg')))
                counts['drains']+=int(model.control.drain.state=='idle')
            equal('commit_busy',int(model.control.commit.state!='idle'))
        zero_slot=(not reset and drain is not None and model.control.drain.state=='idle'
                   and 0<drain['count'] and drain['start']+drain['count']<=80
                   and (drain['bank'],drain['slot']) not in model.control.valid_slots)
        ready=False if reset else bool(read('yb_ready'))
        event=model.tick(load=load,commit=commit,drain=drain,ready=ready,rst_n=not reset)
        # On the first sampled reset edge pre-edge DUT registers may be X.
        if initialized:
            write=event['write']
            for bank in (0,1):
                enabled=write is not None and write[0]==bank
                equal('dut.we%d'%bank,int(enabled))
                if enabled:
                    equal('dut.waddr%d'%bank,write[1])
                    equal('dut.wdata%d'%bank,model.memory[bank].memory[write[1]][0])
                    counts['writes']+=1
        if reset:
            initialized=True;counts['resets']+=1
        else:
            equal('yb_valid',int(event['output_pre']['valid']))
            if event['output_pre']['valid']:
                equal('yb_payload',event['output_pre']['payload'])
                d=event['control']['drain']
                for signal,key in (('yb_tag','tag'),('yb_segment','segment'),('yb_last','last')):
                    equal(signal,int(d[key]))
                counts['beats']+=int(ready);counts['stalls']+=int(not ready)
        equal('commit_busy',int(model.control.commit.state!='idle'),True)
        equal('yb_valid',int(event['output_post']['valid']),True)
        equal('yb_payload',event['output_post']['payload'],True)
        illegal=0 if reset else int(event['control']['drain']['illegal'])
        equal('drain_illegal',illegal,True)
        equal('v0_drain',int(zero_slot),True)
        counts['illegal_drains']+=illegal
        counts['zero_slot_drains']+=int(zero_slot)
        for bank in (0,1):
            enabled=event['mux']['post']['enable'][bank]
            equal('dut.re%d'%bank,int(enabled),True)
            if enabled:equal('dut.raddr%d'%bank,event['mux']['post']['address'][bank],True)
    if any(not counts[k] for k in ('loads','commits','writes','beats')):
        raise ValueError('load/commit/write/output coverage absent')
    if (model.control.commit.state!='idle' or model.control.drain.state!='idle' or
            model.control.drain.clear_pending is not None or model.job is not None or model.words or model.write_pending):
        raise ValueError('unfinished Y workload')
    return counts


def check(path,mode='baseline'):
    top='tb_yacc_direct_v4.probe' if mode=='direct' else 'tb_yacc_v4'
    return dict(status='passed',mode=mode,top=top,counts=check_rows(edges(path,top),mode),
                sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='external-input Y numerical/control/memory replay; upstream PE dot products and physical SRAM excluded')

if __name__=='__main__':
    import argparse,json
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('vcd',type=Path)
    p.add_argument('--mode',choices=['baseline','direct'],default='baseline')
    args=p.parse_args()
    print(json.dumps(check(args.vcd,args.mode),indent=2))
