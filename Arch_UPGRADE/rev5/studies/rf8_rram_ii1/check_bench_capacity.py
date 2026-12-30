"""Execute the actual generated capacity guards under adversarial handshakes."""
import argparse
import itertools
import resource
import json
import subprocess
import sys
from pathlib import Path

study=Path(__file__).resolve().parent
sys.path.insert(0,str(study))
from prepare_benches import NEW_GUARD,POST_GUARD
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--out',type=Path,required=True)
out=parser.parse_args().out.resolve()
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
out.mkdir(parents=True,exist_ok=False)
source='''module tb_capacity;
    typedef struct packed { logic cons_fire; } sched_t;
    typedef struct packed {logic rram_req, rram_ready, rram_valid; sched_t sched_u;} dut_t;
    dut_t dut;
    integer rq_probe_issued, rq_probe_consumed, rq_probe_returned;
    integer rq_probe_full_reuse_hits=0, rq_probe_credit_reuse_hits=0;
    integer RQ_SAME_EDGE_REUSE, RRAM_SAME_EDGE_REUSE;
    integer reserved, inflight, issue, consume, returned;
    initial begin
        if (!$value$plusargs("RESERVED=%d",reserved) || !$value$plusargs("INFLIGHT=%d",inflight) ||
            !$value$plusargs("ISSUE=%d",issue) || !$value$plusargs("CONSUME=%d",consume) ||
            !$value$plusargs("RETURN=%d",returned) || !$value$plusargs("RQ_REUSE=%d",RQ_SAME_EDGE_REUSE) ||
            !$value$plusargs("CR_REUSE=%d",RRAM_SAME_EDGE_REUSE)) $fatal(1,"missing inputs");
        rq_probe_issued=100; rq_probe_consumed=100-reserved; rq_probe_returned=100-inflight;
        dut.rram_req=1'(issue); dut.rram_ready=1; dut.rram_valid=1'(returned); dut.sched_u.cons_fire=1'(consume);
''' + NEW_GUARD + '''
        rq_probe_consumed+=consume;
        rq_probe_returned+=returned;
        rq_probe_issued+=issue;
''' + POST_GUARD + '''
        $display("PASS capacity"); $finish;
    end
endmodule
'''
(out/'tb_capacity.sv').write_text(source)
with (out/'compile.log').open('w') as log:
    subprocess.run(['verilator','--binary','--top-module','tb_capacity','-Wno-fatal','--Mdir',str(out/'obj'),str(out/'tb_capacity.sv')],stdout=log,stderr=subprocess.STDOUT,check=True)
records=[]
# An entry can be consumed only if returned on an earlier edge. This keeps
# the same-edge return bypass prohibition independent of capacity admission.
for rq_reuse,cr_reuse,reserved,inflight,issue,consume,returned in itertools.product((0,1),(0,1),range(5),range(4),(0,1),(0,1),(0,1)):
    if inflight>reserved or consume>reserved-inflight or returned>inflight:continue
    free_queue=4-reserved+(consume if rq_reuse else 0)
    free_credit=3-inflight+(returned if cr_reuse else 0)
    expected=not issue or (free_queue>=1 and free_credit>=1)
    args=dict(RESERVED=reserved,INFLIGHT=inflight,ISSUE=issue,CONSUME=consume,RETURN=returned,RQ_REUSE=rq_reuse,CR_REUSE=cr_reuse)
    p=subprocess.run([str(out/'obj/Vtb_capacity')]+['+%s=%d'%(k,v) for k,v in args.items()],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,universal_newlines=True)
    actual=p.returncode==0 and 'PASS capacity' in p.stdout
    records.append(dict(inputs=args,expected_accept=expected,actual_accept=actual,matched=actual==expected))
    if expected!=actual:raise AssertionError((args,expected,p.stdout))
# Explicit corrupt pre-edge counts and underflows must still fail.
for reserved,inflight,consume,returned in ((5,0,1,0),(4,4,0,1),(-1,0,0,0),(0,-1,0,0),(0,0,1,0),(1,0,0,1)):
    args=dict(RESERVED=reserved,INFLIGHT=inflight,ISSUE=0,CONSUME=consume,RETURN=returned,RQ_REUSE=1,CR_REUSE=1)
    p=subprocess.run([str(out/'obj/Vtb_capacity')]+['+%s=%d'%(k,v) for k,v in args.items()],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,universal_newlines=True)
    records.append(dict(inputs=args,expected_accept=False,actual_accept=p.returncode==0,matched=p.returncode!=0))
    if p.returncode==0:raise AssertionError(args)
report=dict(tool='Verilator',scope='extracted candidate capacity checker only; not full Tile or VCS qualification',passed=True,cases=len(records),records=records)
(out/'checks.json').write_text(json.dumps(report,indent=2))
print(json.dumps(dict(passed=True,cases=len(records),output=str(out/'checks.json'))))
