"""DRAIN conversion/register replay from observed SRAM and control boundaries."""
import hashlib
from pathlib import Path
from y_drain_payload import drain_payload
from vcd_bus_check import edges


def check_rows(rows):
    initialized=False;phit=None;payload=0
    counts=dict(edges=0,captures=0,valid_edges=0,beats=0,zero_presentations=0,stalls=0)
    for timestamp,before,after in rows:
        counts['edges']+=1
        def read(name):
            value=before.get(name)
            if value is None:raise ValueError('unknown/missing '+name+' at '+str(timestamp))
            return value
        def equal(name,expected):
            if after.get(name)!=expected:raise ValueError(name+' mismatch at '+str(timestamp))
        if not read('rst_n'):
            initialized=True;phit=None;payload=0
            equal('yb_payload',0)
            continue
        if not initialized:raise ValueError('sampled reset absent')
        state=read('dut.dstate')
        if state==1 and read('dut.dwait_cnt')==4 and not read('drain_yield'):
            word=read('dut.yq1' if read('dut.dbank') else 'dut.yq0')
            phit=drain_payload(word,(1<<256)-1,read('dut.drow'),read('dut.dstart'),read('dut.dcount'))
            equal('dut.dphit',phit);counts['captures']+=1
        if state in (2,3) and not read('yb_valid'):
            if state==2 and phit is None:raise ValueError('send before capture')
            payload=0 if state==3 else phit
            counts['zero_presentations']+=int(state==3)
        equal('yb_payload',payload)
        if read('yb_valid'):
            counts['valid_edges']+=1
            counts['beats']+=int(bool(read('yb_ready')))
            counts['stalls']+=int(not read('yb_ready'))
    if not initialized or not counts['captures'] or not counts['beats']:
        raise ValueError('DRAIN payload coverage absent')
    return counts


def check(path):
    return dict(status='passed',counts=check_rows(edges(path,'tb_yacc_v4')),
                sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='DRAIN conversion and output registers; observed SRAM and FSM boundaries; no accumulation or full Tile calibration')


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('vcd',type=Path)
    print(json.dumps(check(parser.parse_args().vcd),indent=2))
