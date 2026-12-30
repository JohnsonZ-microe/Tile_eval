"""Inspect pre-edge memory handshakes in the imported memory testbench VCD."""
import argparse
from collections import deque
import hashlib
import json
from pathlib import Path

SIGNALS=('clk','rst_n','sr','sv','rd_req','rd_valid','rreq','rready','rvalid')


def edges(path):
    scope=[]
    codes={}
    values={}
    changes={}
    timestamp=0
    header=True
    with Path(path).open(encoding='ascii') as stream:
        for line in stream:
            fields=line.split()
            if not fields:continue
            if header:
                if fields[0]=='$scope':scope.append(fields[2])
                elif fields[0]=='$upscope':scope.pop()
                elif fields[0]=='$var' and scope==['tb_memory_v4'] and fields[4] in SIGNALS:
                    if fields[2]!='1':raise ValueError('handshake signal must be scalar')
                    codes.setdefault(fields[3],[]).append(fields[4])
                elif fields[0]=='$enddefinitions':
                    found={name for names in codes.values() for name in names}
                    if found!=set(SIGNALS):raise ValueError('missing exact top-level memory signals')
                    header=False
                continue
            if fields[0].startswith('#'):
                if values.get('clk')=='0' and changes.get('clk')=='1':
                    yield timestamp,dict(values)
                values.update(changes)
                changes={}
                next_time=int(fields[0][1:])
                if next_time<timestamp:raise ValueError('nonmonotonic VCD')
                timestamp=next_time
            elif fields[0][0] in '01xXzZ' and fields[0][1:] in codes:
                for name in codes[fields[0][1:]]:changes[name]=fields[0][0].lower()
        if values.get('clk')=='0' and changes.get('clk')=='1':
            yield timestamp,dict(values)
    if header:raise ValueError('missing VCD definitions')


def check(path):
    pipelines={'staging':('sr','sv',2),'hbank':('rd_req','rd_valid',2),
               'external_memory':('rreq','rvalid',3)}
    pending={name:deque() for name in pipelines}
    counts={name:dict(requests=0,returns=0,cancelled=0) for name in pipelines}
    cycle=0
    resets=0
    active=False
    sampled=0
    for timestamp,values in edges(path):
        sampled+=1
        if values.get('rst_n')=='0':
            if active or not resets:resets+=1
            for name,queue in pending.items():
                counts[name]['cancelled']+=len(queue)
                queue.clear()
            cycle=0
            active=False
            continue
        if values.get('rst_n')!='1':raise ValueError('unknown reset at clock edge')
        active=True
        for signal in SIGNALS:
            if values.get(signal) not in ('0','1'):
                raise ValueError('unknown %s at VCD timestamp %s'%(signal,timestamp))
        if (values['rready']=='1')!=(len(pending['external_memory'])<3):
            raise ValueError('external memory credit-ready mismatch at cycle %s'%cycle)
        for name,(request,valid,latency) in pipelines.items():
            queue=pending[name]
            expected=bool(queue and queue[0]==cycle)
            if expected!=(values[valid]=='1'):
                raise ValueError('%s return mismatch at cycle %s timestamp %s'%(name,cycle,timestamp))
            if expected:
                queue.popleft()
                counts[name]['returns']+=1
            accepted=values[request]=='1' and (name!='external_memory' or values['rready']=='1')
            if accepted:
                queue.append(cycle+latency)
                counts[name]['requests']+=1
        cycle+=1
    if not sampled or not resets or any(pending.values()) or any(not value['returns'] for value in counts.values()):
        raise ValueError('empty, resetless, unfinished or uncovered memory waveform')
    digest=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    return dict(status='passed',sha256=digest.hexdigest(),sampled_edges=sampled,resets=resets,streams=counts,
                checker_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                sampling='pre-edge values before all updates at a rising-clock timestamp',
                scope='imported waveform handshake latency and memory credit only; no data/RTL source equivalence claim')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vcd',type=Path)
    args=parser.parse_args()
    try:result=check(args.vcd)
    except (OSError,ValueError) as error:result=dict(status='failed',error=str(error))
    print(json.dumps(result,indent=2))
    return 0 if result['status']=='passed' else 1


if __name__=='__main__':raise SystemExit(main())
