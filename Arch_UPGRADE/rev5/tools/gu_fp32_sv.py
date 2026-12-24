"""GU-RAW-FP32-1: narrow, reproducible edits to the inherited scheduler.

No PE/ACT arithmetic, snapshot storage or physical link width is added.
The raw mode is serialized and bypasses ACT and the H-bank/D lifecycle.
"""


def replace(text, old, new, count=1):
    assert text.count(old) == count, (old, text.count(old), count)
    return text.replace(old, new)


def extend_sched(t):
    t = replace(t, "            12'h00c: reg_rd_data_c = {10'b0, alarm_mask_q};",
                "            12'h00c: reg_rd_data_c = {10'b0, alarm_mask_q};\n"
                "            12'h014: reg_rd_data_c = 32'h47554631; // GUF1 capability signature")
    t = replace(t, '    output logic hup_valid,',
                '    output logic hup_fp32, // UP_H sideband bit 20\n    output logic hup_valid,')
    t = replace(t, '    logic [4:0] hup_beat, hup_beats;', '''    logic [5:0] hup_beat, hup_beats; // raw mode: up to 36 phits
    logic [1:0] raw_lane;
    logic [5:0] raw_col;
    wire raw_gu = slot[0].valid && ctx_mode[slot[0].ctx_sel][2];
    assign hup_fp32 = raw_gu;''')
    t = replace(t, '        if (r.fmt == 5) r.legal', '''        // Mode bit 2 exports the unbiased UP snapshot in FP32. It is not
        // an FP32 input/weight format and cannot apply affine bias per K chunk.
        r.legal = r.legal && mode[31:3] == 0 && (!mode[2] || !r.bias_en);
        if (r.fmt == 5) r.legal''')
    t = replace(t, '''        for (int e = 0; e < 8; e++)
            hup_payload[16*e +: 16] = hup_slot[8*hup_beat + e];''', '''        if (raw_gu) begin
            for (int e = 0; e < 4; e++)
                hup_payload[32*e +: 32] = gu_snap[36+int'(raw_col)+e][raw_lane];
        end else begin
            for (int e = 0; e < 8; e++)
                hup_payload[16*e +: 16] = hup_slot[8*hup_beat + e];
        end''')
    t = replace(t, '            last_hup_pass <= 0;',
                '            last_hup_pass <= 0; raw_lane <= 0; raw_col <= 0;')
    t = replace(t, '''                            if (slot[0].bias_en && !bias_gu_valid)
                                pend_act <= 1;''', '''                            if (raw_gu) begin
                                // All snapshot NBAs land before the first bus
                                // handshake. No ACT, H lease or D retirement.
                                pstate <= P_HUP;
                                hup_beats <= 6'(slot[0].n_tok) * 6'd9;
                                hup_beat <= 0; raw_lane <= 0; raw_col <= 0;
                                last_hup_pass <= slot[0].pass_id;
                            end else if (slot[0].bias_en && !bias_gu_valid)
                                pend_act <= 1;''')
    t = replace(t, '                P_HUP: if (hup_ready) begin', '''                P_HUP: if (hup_ready) begin
                    if (raw_gu) begin
                        if (raw_col == 32) begin raw_col <= 0; raw_lane <= raw_lane + 1; end
                        else raw_col <= raw_col + 4;
                    end''')
    t = replace(t, '                if (cphase == 2\'d2) ev_unsupported', '''                // Serialized raw export protects the one GU snapshot and
                // the shared staging state. No next-phase prefetch is allowed.
                if (raw_gu || (slot[1].valid && ctx_mode[slot[1].ctx_sel][2])) cbad = 1;
                if (ctx_mode[cctx][2]) begin
                    if (cphase != 0 || run_active_any || (|hbuf_owner_valid) || yacc_busy)
                        cbad = 1;
                    for (int l=0;l<4;l++)
                        if (l < cntok && pl[102+40*l +: 32] != 32'h3f800000) cbad = 1;
                end
                if (cphase == 2'd2) ev_unsupported''')
    t = replace(t, '                        hbuf_take <= 1;                  // GU owns its h bank',
                '                        hbuf_take <= !ctx_mode[cctx][2]; // raw GU has no H/D consumer')
    return t


def extend_bus(t):
    t = replace(t, '    input  logic hup_valid,',
                '    input  logic hup_fp32,\n    input  logic hup_valid,')
    t = replace(t, "up_sideband <= {4'b0, 2'd0, hup_last,",
                "up_sideband <= {3'b0, hup_fp32, 2'd0, hup_last,")
    return t


def extend_top(t):
    t = replace(t, '    logic hup_valid, hup_last;', '    logic hup_valid, hup_last, hup_fp32;')
    t = replace(t, '.hup_valid(hup_valid), .hup_ready(hup_ready),',
                '.hup_fp32(hup_fp32), .hup_valid(hup_valid), .hup_ready(hup_ready),', 2)
    return t
