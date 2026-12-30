"""Conditional ALARM register replay; error pulses and pass selection observed."""
from pathlib import Path
import hashlib
from alarm_replay import AlarmReplay
from vcd_bus_check import edges


def check(path):
    model=AlarmReplay();initialized=False
    counts=dict(edges=0,resets=0,generated=0,accepted=0,w1c=0,mask_writes=0)
    for timestamp,before,after in edges(path,'tb_control_v4',extra_scopes=(('dut','sched_u'),)):
        prefix='dut.sched_u.'
        def read(name):
            value=before.get(name)
            if value is None:raise ValueError('missing/unknown '+name+' at '+str(timestamp))
            return value
        counts['edges']+=1
        if not read('rst_n'):
            initialized=True;counts['resets']+=1
            event=model.tick(rst_n=False)
        else:
            if not initialized:raise ValueError('sampled reset required')
            address=read(prefix+'reg_wr_addr')
            write=read(prefix+'reg_wr_valid')
            data=read(prefix+'reg_wr_data') & ((1<<22)-1)
            clear=data if write and address==8 else 0
            mask=data if write and address==12 else None
            event=model.tick(events=read(prefix+'err_new'),
                             first_pass=read(prefix+'err_first_pass_n'),w1c=clear,
                             mask_write=mask,ready=read(prefix+'alarm_ready'))
            counts['w1c']+=int(bool(clear));counts['mask_writes']+=int(mask is not None)
        expected=dict(err_q=model.errors,alarm_mask_q=model.mask,alarm_armed=int(model.armed),
                      alarm_pending=int(model.pending),alarm_payload=model.payload,
                      err_first_bit=model.first_bit,err_first_pass=model.first_pass)
        for name,value in expected.items():
            if after.get(prefix+name)!=value:
                raise ValueError('%s at %s: expected %s got %s'%(name,timestamp,value,after.get(prefix+name)))
        for key in ('generated','accepted'):counts[key]+=int(event[key])
    if not counts['generated'] or not counts['accepted']:
        raise ValueError('ALARM coverage absent: '+str(counts))
    return dict(status='passed',counts=counts,sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='register replay only; observed err_new and selected pass metadata; no independent error generation or pass selection')
