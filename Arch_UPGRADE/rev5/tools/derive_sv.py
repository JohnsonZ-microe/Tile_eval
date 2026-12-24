"""Reproducible Rev5 sharing and top integration. Frozen inputs never edited."""
from pathlib import Path
import argparse
from gu_fp32_sv import extend_sched, extend_bus, extend_top
ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'baseline/Tile_eval/rev4/rtl'
EXT=ROOT/'baseline/extension/rtl'

MATH_PORTS='''    input logic math_req_valid,
    output logic math_req_ready,
    input logic [1:0] math_req_op,
    input logic [255:0] math_req_a, math_req_b,
    output logic math_rsp_valid,
    input logic math_rsp_ready,
    output logic [255:0] math_rsp_data,
    output logic vector_ports_idle,
    output logic legacy_storage_idle,
'''
MATH='''    // Exactly the original physical arithmetic instances; only muxes,
    // ownership and bounded result holding are added. One request in flight.
    logic math_pending;
    logic [1:0] math_op_q;
    logic [7:0] mul_vo;
    logic math_fire, math_idle;
    assign math_idle = !math_pending && !math_rsp_valid;
    assign vector_ports_idle = math_idle && vm_idle;
    assign math_req_ready = rst_n && vec_lock_grant && vec_lock_req && math_idle;
    assign math_fire = math_req_valid && math_req_ready;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            math_pending <= 0; math_op_q <= 0;
            math_rsp_valid <= 0; math_rsp_data <= 0;
        end else begin
            if (math_rsp_valid && math_rsp_ready) math_rsp_valid <= 0;
            if (math_fire) begin math_pending <= 1; math_op_q <= math_req_op; end
            if (math_pending && ((math_op_q == 0 && &mul_vo) ||
                (math_op_q == 1 && &addb_vo) || (math_op_q == 2 && &add_vo))) begin
                for (int c=0;c<8;c++) math_rsp_data[c*32 +: 32] <=
                    math_op_q == 0 ? mul_r[c] : math_op_q == 1 ? addb_r[c] : add_r[c];
                math_rsp_valid <= 1; math_pending <= 0;
            end
        end
    end
    for (genvar c = 0; c < 8; c++) begin : rowmath
        pe4_fmul fm (.clk, .rst_n,
            .in_valid(vec_lock_grant ? (math_fire && math_req_op==0) : mul_v[c]),
            .a(vec_lock_grant ? math_req_a[c*32 +: 32] : mul_a[c]),
            .b(vec_lock_grant ? math_req_b[c*32 +: 32] : mul_b[c]),
            .out_valid(mul_vo[c]), .result(mul_r[c]));
        pe3_add ab (.clk, .rst_n, .bypass(1'b0),
            .in_valid(vec_lock_grant ? (math_fire && math_req_op==1) : addb_v[c]),
            .left_value(vec_lock_grant ? math_req_a[c*32 +: 32] : addb_left[c]),
            .right_value(vec_lock_grant ? math_req_b[c*32 +: 32] : addb_right[c]),
            .out_valid(addb_vo[c]), .result(addb_r[c]), .commit_value());
        pe3_add ay (.clk, .rst_n, .bypass(1'b0),
            .in_valid(vec_lock_grant ? (math_fire && math_req_op==2) : add_v[c]),
            .left_value(vec_lock_grant ? math_req_a[c*32 +: 32] : add_left[c]),
            .right_value(vec_lock_grant ? math_req_b[c*32 +: 32] : add_right[c]),
            .out_valid(add_vo[c]), .result(add_r[c]), .commit_value());
    end
'''

def yacc():
    t=(EXT/'pe4_yacc_upgrade.sv').read_text(encoding='utf-8')
    t=t.replace('module pe4_yacc_upgrade','module pe5_yacc').replace('pe4_vec_bank_port vector_port','pe5_vec_bank_port vector_port')
    t=t.replace('    input  logic clk, rst_n,',MATH_PORTS+'    input  logic clk, rst_n,',1)
    a=t.index('    for (genvar c = 0; c < 8; c++) begin : rowmath')
    b=t.index('    logic [5:0] cur_slot;',a)
    t=t[:a]+MATH+t[b:]
    t=t.replace('!rv0 && !rv1 && !v_set_req && !v_clr_req;',
                '!rv0 && !rv1 && !v_set_req && !v_clr_req &&\n        !(|mul_vo) && !(|addb_vo) && !(|add_vo) && math_idle;')
    t=t.replace('if (!vec_lock_req && vm_idle)', 'if (!vec_lock_req && vm_idle && math_idle)')
    t=t.replace('    always_ff @(posedge clk) begin\n        if (!rst_n) begin\n            vec_lock_grant',
                '    assign legacy_storage_idle = lease_quiet;\n    always_ff @(posedge clk) begin\n        if (!rst_n) begin\n            vec_lock_grant')
    return t

def bus():
    t=(BASE/'pe4_bus.sv').read_text(encoding='utf-8').replace('module pe4_bus','module pe5_bus',1)
    ports='''    input logic vec_valid,
    output logic vec_ready,
    input logic [127:0] vec_payload,
    input logic [23:0] vec_sideband,
    output logic legacy_quiet,
'''
    t=t.replace('    input  logic clk, rst_n,',ports+'    input  logic clk, rst_n,',1)
    t=t.replace('logic [1:0] grant;', 'logic [2:0] grant;').replace('logic [1:0] active_src;', 'logic [2:0] active_src;')
    t=t.replace("assign dn_reserved = dn_valid && (dtype == 3'd6 || dtype == 3'd7);",'assign dn_reserved = 1\'b0; // Rev5 vector decoder owns types 6/7')
    for n in (1,2,3):
        for lhs in ('grant == ','grant = ','active_src <= '):
            t=t.replace(lhs+f"2'd{n}",lhs+f"3'd{n}")
        t=t.replace(f"                    2'd{n}: begin",f"                    3'd{n}: begin")
    t=t.replace("else if (st_valid) grant = 3'd3;", "else if (st_valid) grant = 3'd3;\n        else if (vec_valid) grant = 3'd4;")
    t=t.replace("(grant == 3'd3 && st_valid));", "(grant == 3'd3 && st_valid) || (grant == 3'd4 && vec_valid));")
    t=t.replace("    assign st_ready  =", "    assign vec_ready = beat_fire && grant == 3'd4;\n    assign legacy_quiet = xfifo_empty && (!active_valid || active_src==3'd4) &&\n        !(up_valid && up_sideband[1:0]!=3) && !hup_valid && !ysrc_valid && !st_valid;\n    assign st_ready  =")
    t=t.replace('                    default: begin\n                        up_payload <= st_payload;', "                    3'd3: begin\n                        up_payload <= st_payload;")
    anchor='''                endcase
            end
            // capture source addresses'''
    replacement='''                    3'd4: begin
                        up_payload <= vec_payload; up_sideband <= vec_sideband;
                        active_src <= 3'd4; active_valid <= !vec_sideband[17];
                    end
                    default: ;
                endcase
            end
            // capture source addresses'''
    assert anchor in t
    return extend_bus(t.replace(anchor,replacement,1))

def sched():
    t=(BASE/'pe4_sched.sv').read_text(encoding='utf-8').replace('module pe4_sched','module pe5_sched',1)
    t=t.replace('    output logic act_in_valid,', '    output logic [31:0] act_cfg [0:7],\n    output logic act_in_valid,',1)
    t=t.replace('        logic legal;','        logic legal;',1)
    t=t.replace('        int nc, nkb, swd, per, guw, dwv;', '        int nc, nkb, swd, per, guw, dwv;\n        logic [31:0] ac [0:7];',1)
    old="        for (int k = 0; k < 8; k++)\n            if (w[8+k] != V41_ACT[k]) r.legal = 1'b0;"
    assert old in t
    t=t.replace(old, "        for (int k=0;k<8;k++) ac[k]=w[8+k];\n        r.legal=r.legal&&pe5_pkg::act_cfg_legal(ac);",1)
    anchor='    assign act_in_valid ='
    assert anchor in t
    t=t.replace(anchor,'    for (genvar k=0;k<8;k++) assign act_cfg[k]=ctx_word[slot[0].ctx_sel][8+k];\n'+anchor,1)
    # One writeback per issuer: equivalent NBA priority, portable across simulators.
    for slot in (0,1):
        old=("                iss[%d] <= nxt;\n" % slot +
             "                if (nxt.kb == ((slot[%d].phase == 0)\n" % slot +
             "                        ? cp[slot[%d].ctx_sel].nkb : 17'(NKB_D)))\n" % slot +
             "                    iss[%d].valid <= 1'b0;" % slot)
        new=("                if (nxt.kb == ((slot[%d].phase == 0)\n" % slot +
             "                        ? cp[slot[%d].ctx_sel].nkb : 17'(NKB_D)))\n" % slot +
             "                    nxt.valid = 1'b0;\n" +
             "                iss[%d] <= nxt;" % slot)
        assert old in t
        t=t.replace(old,new,1)
    return t


def top():
    t=(BASE/'tile_ffn_v4.sv').read_text(encoding='utf-8').replace('module tile_ffn_v4','module tile_ffn_v5',1)
    t=t.replace('    pe4_sched #(', '    pe5_sched #(',1)
    t=t.replace('    pe4_act act_i', '    pe5_act act_i',1)
    t=t.replace('    logic act_in_valid, act_out_valid;', '    logic act_in_valid, act_out_valid;\n    logic [31:0] act_cfg [0:7];',1)
    t=t.replace('.gb(act_gb), .ub(act_ub),', '.gb(act_gb), .ub(act_ub), .cfg(act_cfg),',1)
    t=t.replace('.act_in_valid(act_in_valid),', '.act_cfg(act_cfg), .act_in_valid(act_in_valid),',1)
    t=t.replace('    parameter int RRAM_WORDS', '    parameter int TILE_INDEX = 0,\n    parameter int RRAM_WORDS',1)
    t=t.replace("SRC_ID = 32'd16", "SRC_ID = 32'(16+TILE_INDEX)")
    glue=(ROOT/'tools/top_vector.sv.inc').read_text(encoding='utf-8')
    t=t.replace('    // ---------------- instances ----------------',glue+'\n    // ---------------- instances ----------------',1)
    t=t.replace('    pe4_bus #(', '    pe5_bus #(',1)
    t=t.replace('        .dn_valid(dn_valid),', '        .vec_valid(vec_up_valid), .vec_ready(vec_up_ready),\n        .vec_payload(vec_up_payload), .vec_sideband(vec_up_sideband), .legacy_quiet(legacy_bus_quiet),\n        .dn_valid(dn_valid && !vec_busy && dn_sideband[2:0]<6),',1)
    t=t.replace('.run_active(run_active),\n        .rd_req(rram_req), .rd_ready(rram_ready), .rd_addr(rram_addr),\n        .rd_valid(rram_valid)',
                '.run_active(run_active || vec_busy || vec_lock_grant),\n        .rd_req(rr_phys_req), .rd_ready(rr_phys_ready), .rd_addr(rr_phys_addr),\n        .rd_valid(rr_phys_valid)',1)
    t=t.replace('.busy(), .out_valid(pe_out_valid)', '.busy(pe_busy), .out_valid(pe_out_valid)',1)
    t=t.replace('    pe4_yacc yacc_u (', '''    pe5_yacc yacc_u (
        .vec_lock_req, .vec_resources_free, .vec_lock_grant, .vec_conflict,
        .vec_req_valid(bank_req_valid), .vec_req_ready(bank_req_ready),
        .vec_req_write(bank_req_write), .vec_req_bank(bank_req_bank), .vec_req_row(bank_req_row),
        .vec_req_data(bank_req_data), .vec_req_be(bank_req_be),
        .vec_rsp_valid(bank_rsp_valid), .vec_rsp_ready(bank_rsp_ready),
        .vec_rsp_data(bank_rsp_data), .vec_rsp_error(bank_rsp_error),
        .math_req_valid, .math_req_ready, .math_req_op, .math_req_a, .math_req_b,
        .math_rsp_valid, .math_rsp_ready, .math_rsp_data, .vector_ports_idle, .legacy_storage_idle,''',1)
    t=t.replace('assign err_line = |(err_status_q & ~alarm_mask);',
                'assign err_line = |(err_status_q & ~alarm_mask) || vec_conflict || (vec_error_code!=0);')
    return t

def derive_all():
    files={'pe5_sched.sv':extend_sched(sched()),'pe5_yacc.sv':yacc(),'pe5_bus.sv':bus(),'tile_ffn_v5.sv':extend_top(top())}
    for old,new in [('pe4_vec_bank_port','pe5_vec_bank_port'),('pe4_param_reader','pe5_param_reader'),('pe4_vec_codec','pe5_vec_codec')]:
        files[new+'.sv']=(EXT/(old+'.sv')).read_text(encoding='utf-8').replace('pe4_vec_unpack','pe5_vec_unpack').replace('pe4_vec_pack','pe5_vec_pack').replace(old,new)
    return files

if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--check',action='store_true'); args=p.parse_args()
    for name,text in derive_all().items():
        text='// Rev5 generated by tools/derive_sv.py from frozen inputs.\n'+text
        dst=ROOT/'rtl'/name
        if args.check:
            assert dst.read_text(encoding='utf-8')==text, name+' is stale'
        else: dst.write_text(text,encoding='utf-8')
    print('derived Rev5 RTL checked' if args.check else 'derived Rev5 RTL written')
