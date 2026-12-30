"""Conditional arithmetic-cell replay at observed Y cell inputs."""
import hashlib
from collections import deque
from pathlib import Path
from fp32_bits import add,multiply
from vcd_bus_check import edges

UNKNOWN=object()

CELLS=tuple(('dut','rowmath[%d].%s'%(lane,kind)) for lane in range(8) for kind in ('fm','ab','ay'))


def check_rows(rows,cells=CELLS):
    queues={cell:deque() for cell in cells}
    counts={'.'.join(cell):dict(inputs=0,outputs=0,cancelled=0,unknown_inputs=0,unknown_outputs=0) for cell in cells}
    initialized=False;edge_count=0
    for timestamp,before,after in rows:
        edge_count+=1
        if before.get('rst_n') not in (0,1):raise ValueError('unknown reset')
        reset=not before['rst_n']
        if reset:initialized=True
        if not initialized:raise ValueError('sampled reset absent')
        for cell in cells:
            prefix='.'.join(cell)+'.';queue=queues[cell];count=counts['.'.join(cell)]
            def read(name):
                value=before.get(prefix+name)
                if value is None:raise ValueError('unknown/missing '+prefix+name)
                return value
            if reset:
                count['cancelled']+=sum(v is not None for v in queue);queue.clear();expected=None
            else:
                multiply_cell=cell[-1].endswith('.fm');latency=4 if multiply_cell else 7
                incoming=None
                valid=before.get(prefix+'in_valid')
                if prefix+'in_valid' not in before:raise ValueError('missing '+prefix+'in_valid')
                if valid is None:
                    incoming=UNKNOWN;count['unknown_inputs']+=1
                elif valid:
                    if multiply_cell:incoming=multiply(read('a'),read('b'))
                    else:
                        left,right=read('left_value'),read('right_value')
                        incoming=right if read('bypass') else add(left,right)
                    count['inputs']+=1
                queue.append(incoming)
                expected=queue.popleft() if len(queue)>=latency else None
            expected_valid=None if expected is UNKNOWN else int(expected is not None)
            if after.get(prefix+'out_valid')!=expected_valid:
                raise ValueError(prefix+'out_valid mismatch at '+str(timestamp))
            if expected is UNKNOWN:count['unknown_outputs']+=1
            elif expected is not None:
                if after.get(prefix+'result')!=expected:raise ValueError(prefix+'result mismatch at '+str(timestamp))
                count['outputs']+=1
    if any(any(v is not None for v in q) for q in queues.values()):raise ValueError('unfinished arithmetic pipeline')
    if not initialized or any(not c['outputs'] for c in counts.values()):raise ValueError('arithmetic coverage absent')
    return dict(edges=edge_count,cells=counts)


def check(path):
    result=check_rows(edges(path,'tb_yacc_v4',extra_scopes=CELLS))
    return dict(status='passed',**result,sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='24 Y arithmetic cells from observed cell inputs; integer arithmetic and 4/7-stage pipeline; not full COMMIT scheduling')

if __name__=='__main__':
    import argparse,json
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('vcd',type=Path)
    print(json.dumps(check(p.parse_args().vcd),indent=2))
