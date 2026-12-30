"""Measure bounded protocol contention cases from RTL waveforms, not a model."""
from collections import deque
from pathlib import Path
import hashlib
from vcd_bus_check import edges


def analyze(rows):
    cases=[];case=None;outstanding=deque()
    def finish():
        if case is None:return
        if outstanding:raise ValueError('outstanding credits at reset/end')
        if case['y_beats']!=10 or case['h_beats'] not in (5,9,14,18) or case['status_beats']!=1:
            raise ValueError('incomplete contention packet counts')
        if len(set(case['return_delays']))!=1:raise ValueError('nonuniform return delay')
        case['credit_delay']=case.pop('return_delays')[0]
        case['tokens']={5:1,9:2,14:3,18:4}[case['h_beats']]
        case['y_packet_edges']=case['y_last']+1
        if case['y_packet_edges']!=case['y_beats']+case['y_source_bubbles']+case['y_credit_stalls']:
            raise ValueError('packet interval accounting mismatch')
        cases.append(dict(case))
    for edge,(timestamp,b,a) in enumerate(rows):
        if b.get('rst_n')==0:
            finish();case=None;outstanding.clear();continue
        sent=bool(a.get('up_valid'))
        kind=(a.get('up_sideband',0) or 0)&3
        if sent and kind==1 and a.get('up_payload')==0x12340000:
            if case is not None:raise ValueError('new case before reset')
            case=dict(start_edge=edge,start_ps=timestamp,y_beats=0,h_beats=0,status_beats=0,
                      y_source_bubbles=0,y_credit_stalls=0,h_wait_bubbles=0,h_wait_credit=0,
                      return_delays=[],h_first_request=None)
        if case is None:continue
        c=edge-case['start_edge']
        returned=b.get('up_credit')
        if returned is None:raise ValueError('missing credit input')
        for _ in range(returned):
            if not outstanding:raise ValueError('unearned returned credit')
            case['return_delays'].append(c-outstanding.popleft())
        if b.get('hup_valid') and case['h_first_request'] is None:case['h_first_request']=c
        if case['y_beats']<10:
            if not b.get('ysrc_valid'):
                case['y_source_bubbles']+=1
                case['h_wait_bubbles']+=int(bool(b.get('hup_valid')))
            elif b.get('dut.credit')==0:
                case['y_credit_stalls']+=1
                case['h_wait_credit']+=int(bool(b.get('hup_valid')))
            elif not b.get('ysrc_ready'):raise ValueError('unexpected Y arbitration loss')
        if sent:
            outstanding.append(c)
            if kind==1:
                if a.get('up_payload')!=0x12340000+case['y_beats']:raise ValueError('Y payload order')
                case['y_beats']+=1;case['y_last']=c
            elif kind==0:
                if case['y_beats']!=10:raise ValueError('H interleaves locked Y packet')
                if a.get('up_payload')!=0x56780000+case['h_beats']:raise ValueError('H payload order')
                case.setdefault('h_first',c);case['h_last']=c;case['h_beats']+=1
            elif kind==2:
                if a.get('up_payload')!=0x9abc:raise ValueError('STATUS data')
                case['status_beats']+=1;case['status_edge']=c
            else:raise ValueError('unexpected source kind')
        if a.get('dut.credit')+len(outstanding)!=6:raise ValueError('credit conservation')
    finish()
    if len(cases)!=20 or {(r['tokens'],r['credit_delay']) for r in cases}!={(t,d) for t in range(1,5) for d in (1,6,7,16,64)}:
        raise ValueError('incomplete 20-case matrix')
    return cases


def check(path):
    return dict(status='passed',cases=analyze(edges(path)),sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='measured protocol RTL arbitration with synthetic Y cadence; not actual Tile SRAM throughput')

if __name__=='__main__':
    import argparse,json
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('vcd',type=Path)
    print(json.dumps(check(p.parse_args().vcd),indent=2))
