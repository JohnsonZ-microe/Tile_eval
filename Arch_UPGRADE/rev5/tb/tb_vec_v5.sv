`timescale 1ns/1ps
module tb_vec_v5;
    parameter int TILE=0;
    logic clk=0,rst_n=0,dn_valid=0,sim_load=0;
    logic [511:0] dn_payload=0;
    logic [31:0] dn_sideband=0;
    logic [20:0] sim_addr=0;
    logic [1023:0] sim_data=0;
    logic [1:0] up_credit=0;
    wire up_valid,sync0,sync1,err_line;
    wire [127:0] up_payload;
    wire [23:0] up_sideband;
    tile_ffn_v5 #(.TILE_INDEX(TILE),.SRC_ID(16+TILE)) dut(.*);
    always #5 clk=~clk;
    logic [151:0] received[0:2047];
    integer wr=0,rd=0,pending=0,cycle=0,credit_period=1,checks=0;
    logic last_lease=0;
    always @(posedge clk) begin
        cycle=cycle+1;
        if(cycle>10000000) $fatal(1,"global timeout");
        if(!rst_n) begin wr=0;pending=0;last_lease=0;end
        else begin
            if(up_valid) begin
                if(wr>=2048) $fatal(1,"scoreboard capacity");
                received[wr]={up_sideband,up_payload};wr=wr+1;pending=pending+1;
            end
            if(last_lease!=dut.vec_lock_grant &&
                (!dut.vector_ports_idle || dut.rr_outstanding!=0)) $fatal(1,"owner changed with live operation");
            if(dut.vec_lock_grant && dut.yacc_u.legacy_live) $fatal(1,"overwrote live STEP bank");
            if(dut.vec_conflict) $fatal(1,"lease conflict");
            last_lease=dut.vec_lock_grant;
        end
    end
    always @(negedge clk) begin
        up_credit=0;
        if(rst_n && pending>0 && credit_period>0 && cycle%credit_period==0) begin
            up_credit=1;pending=pending-1;
        end
    end
    string file_name;
    integer fd,rc,cmd,n,at,timeout_count;
    logic [31:0] sb;
    logic [127:0] pay;
    logic [511:0] down;
    logic [1023:0] word_data;
    initial begin
        if(!$value$plusargs("SCRIPT=%s",file_name)) $fatal(1,"missing SCRIPT");
        fd=$fopen(file_name,"r");if(!fd) $fatal(1,"open script");
        while(!$feof(fd)) begin
            rc=$fscanf(fd,"%d",cmd);
            if(rc!=1) break;
            case(cmd)
                0: begin
                    rc=$fscanf(fd,"%d",n);@(negedge clk);#1;rst_n=0;dn_valid=0;sim_load=0;rd=0;
                    repeat(n) @(negedge clk);#1;rst_n=1;repeat(8) @(negedge clk);
                end
                1: begin
                    rc=$fscanf(fd,"%h %h",at,word_data);@(negedge clk);#1;
                    sim_load=1;sim_addr=21'(at);sim_data=word_data;
                    @(negedge clk);#1;sim_load=0;
                end
                2: begin
                    rc=$fscanf(fd,"%h %h",sb,down);@(negedge clk);#1;
                    dn_valid=1;dn_payload=down;dn_sideband=sb;
                    @(negedge clk);#1;dn_valid=0;
                end
                3: begin
                    rc=$fscanf(fd,"%h %h",sb,pay);timeout_count=0;
                    while(wr<=rd) begin
                        @(negedge clk);timeout_count=timeout_count+1;
                        if(timeout_count>20000) $fatal(1,"response timeout check=%0d state=%0d",checks,dut.norm_u.state);
                    end
                    if(received[rd]!=={sb[23:0],pay})
                        $fatal(1,"mismatch check=%0d got=%h want=%h",checks,received[rd],{sb[23:0],pay});
                    rd=rd+1;checks=checks+1;
                end
                4: begin rc=$fscanf(fd,"%d",n);repeat(n) @(negedge clk);end
                5: begin rc=$fscanf(fd,"%d",credit_period);end
                6: begin
                    rc=$fscanf(fd,"%d",n);#1;
                    if(dut.vec_busy || dut.vec_lock_grant || !dut.vector_ports_idle || wr!=rd)
                        $fatal(1,"not drained busy=%b lease=%b wr=%d rd=%d",dut.vec_busy,dut.vec_lock_grant,wr,rd);
                end
                7: begin
                    rc=$fscanf(fd,"%d",n);#1;
                    if(!dut.vec_busy || !dut.vec_lock_grant || dut.bus_u.credit!=0)
                        $fatal(1,"credit exhaustion failed to hold ownership");
                end
                default: $fatal(1,"bad script command");
            endcase
        end
        repeat(50) @(negedge clk);
        if(wr!=rd) $fatal(1,"unexpected trailing phits");
        $display("REV5_VECTOR_PASS tile=%0d checked_phits=%0d cycles=%0d",TILE,checks,cycle);$finish;
    end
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

endmodule
