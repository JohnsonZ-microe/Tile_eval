    // Optional lightweight capture; enable with +TIMING_TRACE=/absolute/file.csv.
    wire [2:0] timing_req={dut.param_start_valid&&dut.param_start_ready,
        dut.math_req_valid&&dut.math_req_ready,dut.bank_req_valid&&dut.bank_req_ready};
    wire [2:0] timing_rsp={dut.param_out_valid,dut.math_rsp_valid,dut.bank_rsp_valid};
    wire [2:0] timing_fire={dut.param_out_valid&&dut.param_out_ready,
        dut.math_rsp_valid&&dut.math_rsp_ready,dut.bank_rsp_valid&&dut.bank_rsp_ready};
    wire [7:0] timing_detail[0:2];
    assign timing_detail[0]=8'(dut.bank_req_write);
    assign timing_detail[1]=8'(dut.math_req_op);
    assign timing_detail[2]=0;
    logic timing_legacy;
    always_comb begin
        timing_legacy=1;
        for(int k=0;k<8;k++) if(dut.act_cfg[k]!=pe4_pkg::V41_ACT[k]) timing_legacy=0;
    end
    pe5_timing_monitor timing_u (
        .clk,.rst_n,.req_fire(timing_req),.rsp_valid(timing_rsp),.rsp_fire(timing_fire),
        .detail(timing_detail),.operation(dut.norm_u.cfg.operation),.stage(8'(dut.norm_u.state)),
        .row(dut.norm_u.offset>>3),.lock_grant(dut.vec_lock_grant),
        .event_fire(dut.event_valid&&dut.event_ready),.event_kind(dut.event_kind),.event_stage(dut.event_stage),
        .up_valid,.down_valid(dn_valid),.down_kind(dn_payload[7:0]),
        .down_operation(dn_payload[63:32]),.down_type(dn_sideband[2:0]),.credit_return(up_credit),
        .act_in(dut.act_in_valid),.act_out(dut.act_out_valid),.act_legacy(timing_legacy));
