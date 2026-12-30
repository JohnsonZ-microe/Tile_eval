"""Conditional Y SRAM replay from observed memory ports, not full Y producer."""
from pathlib import Path
import hashlib
from sram_data_replay import Lat2SramData
from vcd_bus_check import edges


def check(path):
    models=[None,None];counts=[dict(edges=0,writes=0,reads=0,known_returns=0,unknown_returns=0,reset_edges=0,partial_writes=0) for _ in range(2)]
    for timestamp,before,after in edges(path,'tb_yacc_v4',extra_scopes=(('dut','ybank0'),('dut','ybank1'))):
        for bank in range(2):
            prefix='dut.ybank%d.'%bank;count=counts[bank]
            def read(name):
                value=before.get(prefix+name)
                if value is None:raise ValueError('unknown/missing '+prefix+name+' at '+str(timestamp))
                return value
            we,re=before.get(prefix+'we'),before.get(prefix+'re')
            if models[bank] is None:
                # No SRAM reset exists. One known idle edge primes rvalid;
                # no observed write is discarded by this initialization.
                if we==0 and re==0:models[bank]=Lat2SramData()
                elif we==1 or re==1:raise ValueError('memory activity before idle priming')
                continue
            we,re=read('we'),read('re')
            write=(read('waddr'),read('wdata'),read('wbe')) if we else None
            event=models[bank].tick(read=read('raddr') if re else None,write=write)['post']
            count['edges']+=1;count['writes']+=we;count['reads']+=re
            count['reset_edges']+=int(before.get('rst_n')==0)
            count['partial_writes']+=int(bool(we and write[2]!=0xffffffff))
            if after.get(prefix+'rvalid')!=int(event['valid']):raise ValueError('rvalid mismatch bank=%s time=%s'%(bank,timestamp))
            if event['valid']:
                if event['known_mask']==(1<<256)-1:
                    if after.get(prefix+'rdata')!=event['data']:raise ValueError('rdata mismatch bank=%s time=%s address=%s'%(bank,timestamp,event['address']))
                    count['known_returns']+=1
                else:
                    # Parser cannot preserve individual unknown bits. Do not
                    # claim partial/unknown payload comparison as coverage.
                    count['unknown_returns']+=1
    if any(m is None or not c['writes'] or not c['known_returns'] for m,c in zip(models,counts)):
        raise ValueError('SRAM write/read coverage absent')
    return dict(status='passed',banks=counts,sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='observed SRAM ports; known valid return data only; unknown returns counted but not compared; no full Y/physical macro validation')


if __name__=='__main__':
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('vcd',type=Path)
    print(json.dumps(check(parser.parse_args().vcd),indent=2))
