"""Reuse the frozen original STEP bench and add cycle-by-cycle V4 shadow.
Only the DUT module name changes in the original bench; no baseline edit.
"""
from pathlib import Path
import argparse
ROOT=Path(__file__).resolve().parents[1]
SHADOW='''
    wire gold_up_valid,gold_sync0,gold_sync1,gold_error;
    wire [127:0] gold_payload;
    wire [23:0] gold_sideband;
    tile_ffn_v4 #(.RRAM_WORDS(262144)) golden (
        .clk,.rst_n,.dn_valid,.dn_payload,.dn_sideband,.up_credit,
        .up_valid(gold_up_valid),.up_payload(gold_payload),.up_sideband(gold_sideband),
        .sync0(gold_sync0),.sync1(gold_sync1),.err_line(gold_error),
        .sim_load(sim_load_r),.sim_addr(sim_addr_r),.sim_data(sim_data_r));
    always @(posedge clk) if(rst_n) begin
        if({up_valid,sync0,sync1,err_line} !== {gold_up_valid,gold_sync0,gold_sync1,gold_error})
            $fatal(1,"Rev5 STEP control/cycle differs from Rev4 at %0d",cycle_count);
        if(up_valid && {up_payload,up_sideband} !== {gold_payload,gold_sideband})
            $fatal(1,"Rev5 STEP phit differs from Rev4 at %0d",cycle_count);
        if(dut.vec_busy || dut.vec_lock_grant) $fatal(1,"vector activated in STEP regression");
    end
'''
def generate():
    s=(ROOT/'baseline/Tile_eval/rev4/tb/tb_tile_v4.sv').read_text()
    assert s.count('tile_ffn_v4 #')==1
    return s.replace('tb_tile_v4','tb_step_v5').replace('tile_ffn_v4 #','tile_ffn_v5 #').replace('endmodule',SHADOW+(ROOT/'tools/timing_probe.sv.inc').read_text()+'\nendmodule')
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--check',action='store_true');a=ap.parse_args()
    p=ROOT/'tb/tb_step_v5.sv';s='// Generated from immutable Rev4 bench.\n'+generate()
    if a.check:assert p.read_text()==s,'stale STEP bench'
    else:p.write_text(s)
