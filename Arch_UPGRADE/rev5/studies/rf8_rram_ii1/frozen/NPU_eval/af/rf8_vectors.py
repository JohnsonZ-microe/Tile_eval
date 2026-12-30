"""RF8 handshake scheduling with unchanged Rev3 stimuli and arithmetic oracle."""
import importlib.util
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
SPEC=importlib.util.spec_from_file_location('rf8_baseline_vectors',ROOT/'Tile_eval/rev3/model/vectors.py')
BASE=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BASE)


def schedule(samples,interval=8):
    if interval not in (8,36):raise ValueError('only reviewed reservation intervals are allowed')
    delay=BASE.latency()
    if delay!=35:raise ValueError('RF8 requires reviewed 35-edge commit delay')
    model=BASE.ArrayReference()
    occupied=set()
    pending={}
    releases={}
    rows=[]
    cycle=sticky=accepts=commits=stalls=longest=run=0
    empty=dict(samples[0],rst=1,valid=0)
    for sample in list(samples)+[empty.copy() for index in range(delay+1)]:
        while True:
            claim=BASE.addresses(sample)
            ready=bool(sample['rst'] and not occupied.intersection(claim))
            accepted=bool(ready and sample['valid'])
            expected=dict(valid=0,done=0,tag=0,mask=0,colmask=0,base=0,error=0,results=0)
            if not sample['rst']:
                occupied.clear();pending.clear();releases.clear()
                model=BASE.ArrayReference();sticky=0
            else:
                if cycle in releases:occupied.difference_update(releases.pop(cycle))
                if cycle in pending:
                    previous=pending.pop(cycle)
                    expected.update(model.execute(previous),valid=1,tag=previous['tag'],base=previous['base'])
                    sticky|=expected['error'];commits+=1
                if accepted:
                    occupied.update(claim)
                    releases[cycle+interval-1]=claim
                    pending[cycle+delay]=dict(sample)
                    accepts+=1
            run=run+1 if accepted else 0
            longest=max(longest,run)
            expected.update(sticky=sticky,busy=int(bool(pending)),ready=int(ready))
            rows.append((dict(sample),expected))
            cycle+=1
            if accepted or not sample['valid'] or not sample['rst']:break
            stalls+=1
            if stalls>1000000:raise RuntimeError('RF8 scheduling timeout')
    if pending or occupied or releases:raise RuntimeError('undrained RF8 scheduler')
    return rows,model.rf,dict(cycles=cycle,accepts=accepts,commits=commits,stalls=stalls,longest_accept_run=longest)


def generate(destination,seed=817,suite='smoke'):
    destination.mkdir(parents=True,exist_ok=False)
    samples,coverage=BASE.stimuli(seed,suite)
    rows,rf,stats=schedule(samples)
    inputs=['rst','valid','fmt','weights','activations','ascales','wscales','mask','base','first','last','tag']
    outputs=['valid','done','tag','mask','colmask','base','error','sticky','results','busy','ready']
    with (destination/'array.txt').open('w') as stream:
        for sample,expected in rows:
            stream.write(' '.join(format(sample[key],'x') for key in inputs)+' '+
                         ' '.join(format(expected[key],'x') for key in outputs)+'\n')
    with (destination/'rf.txt').open('w') as stream:
        for column in range(80):
            for lane in range(4):stream.write('%x %x %08x\n'%(column,lane,rf[column][lane]))
    sources=[ROOT/'Tile_eval/rev3/model/vectors.py',ROOT/'Tile_eval/model/reference.py',
             ROOT/'Tile_eval/model/generate_vectors.py',Path(__file__).resolve()]
    stats.update(seed=seed,suite=suite,coverage=coverage,reservation_interval=8,commit_delay=35,
                 status='expected vectors only; RTL unverified',
                 sources={str(path.relative_to(ROOT)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest() for path in sources})
    (destination/'vectors.json').write_text(json.dumps(stats,indent=2))
    return stats
