"""Sparse schema-1 ALARM channels; conditional on observed event/pass inputs."""
from alarm_replay import AlarmReplay


def state_word(model):
    return (model.errors | model.mask << 22 | int(model.armed) << 44 |
            int(model.pending) << 45 | model.first_bit << 46 |
            model.first_pass << 51 | model.payload << 59)


def check(rows):
    epochs={}; counts=dict(edges=0,generated=0,accepted=0,states=0)
    for row in rows:
        name=row['event']
        if name not in ('reset','alarm_inputs_v1','alarm_state_v1','alarm_end_v1'):continue
        epoch=row['epoch']; cycle=row['cycle']
        data=epochs.setdefault(epoch,dict(reset=False,inputs={},states={},end=None))
        if data['end'] is not None:raise ValueError('ALARM sample after terminal record')
        if name=='reset':
            if data['reset'] or cycle!=0 or row['sample']!='pre':raise ValueError('invalid reset')
            data['reset']=True;continue
        if name=='alarm_end_v1':
            value=int(row['payload'],16)
            if row['sample']!='post' or not 0<=value<1<<219:raise ValueError('invalid terminal record')
            if value>>187:raise ValueError('testbench reported errors')
            data['end']=(cycle,value);continue
        key='inputs' if name=='alarm_inputs_v1' else 'states'
        if row['sample']!=('pre' if key=='inputs' else 'post'):raise ValueError('invalid sample')
        value=int(row['payload'],16)
        if not 0<=value<1<<(76 if key=='inputs' else 187):raise ValueError('invalid payload width')
        if cycle in data[key]:raise ValueError('duplicate ALARM sample')
        data[key][cycle]=value
    if not epochs:raise ValueError('ALARM trace absent')
    for epoch,data in sorted(epochs.items()):
        if not data['reset'] or 0 not in data['inputs'] or 0 not in data['states']:
            raise ValueError('reset and initial ALARM samples required')
        if data['end'] is None:raise ValueError('terminal ALARM record required')
        end_cycle,end_state=data['end']
        if end_cycle<max(max(data['inputs']),max(data['states'])):
            raise ValueError('terminal record precedes samples')
        model=AlarmReplay();model.tick(rst_n=False);previous=None
        for cycle in range(end_cycle+1):
            raw=data['inputs'].get(cycle)
            if model.pending and raw is None:raise ValueError('missing pending ALARM input')
            raw=0 if raw is None else raw
            mask=(raw>>44)&((1<<22)-1) if raw>>66&1 else None
            event=model.tick(events=raw&((1<<22)-1),w1c=(raw>>22)&((1<<22)-1),
                             mask_write=mask,first_pass=(raw>>67)&255,ready=bool(raw>>75&1))
            current=state_word(model)
            wanted=current if previous is None or current!=previous else None
            if data['states'].get(cycle)!=wanted:
                raise ValueError('ALARM state mismatch epoch=%s cycle=%s'%(epoch,cycle))
            previous=current;counts['edges']+=1
            counts['states']+=int(wanted is not None)
            for key in ('generated','accepted'):counts[key]+=int(event[key])
        if model.pending:raise ValueError('pending ALARM at end of trace')
        if state_word(model)!=end_state:raise ValueError('terminal ALARM state mismatch')
    if not counts['generated'] or not counts['accepted']:raise ValueError('ALARM delivery coverage absent')
    return dict(status='passed',counts=counts,
                scope='observed error pulses/pass selection; register trajectory only, not independent error generation')


if __name__=='__main__':
    import argparse,hashlib,json,sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'Tile_eval/rev4/model'))
    from calibration_compare import read_events
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace',type=Path)
    args=parser.parse_args()
    result=check(read_events(args.trace))
    result['sha256']=hashlib.sha256(args.trace.read_bytes()).hexdigest()
    print(json.dumps(result,indent=2))
