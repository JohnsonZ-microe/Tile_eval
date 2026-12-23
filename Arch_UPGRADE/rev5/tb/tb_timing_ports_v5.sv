`timescale 1ns/1ps
module tb_timing_ports_v5;
    logic clk=0,rst_n=0;
    always #5 clk=~clk;
    logic lock_req=0,grant;
    logic bv=0,br,bw=0,bs,bsr=0;
    logic [9:0] address=0;
    logic mv=0,mr,ms,msr=0;
    logic [1:0] mop=0;
    logic [255:0] bank_data,math_data;
    logic [5:0] slots[0:3]='{default:0};
    logic [31:0] weights[0:3]='{default:0};
    pe5_yacc y (
        .clk,.rst_n,.vec_lock_req(lock_req),.vec_resources_free(1'b1),.vec_lock_grant(grant),.vec_conflict(),
        .vec_req_valid(bv),.vec_req_ready(br),.vec_req_write(bw),.vec_req_bank(1'b0),.vec_req_row(address),
        .vec_req_data({8{32'h3f800000}}),.vec_req_be(32'hffffffff),.vec_rsp_valid(bs),.vec_rsp_ready(bsr),
        .vec_rsp_data(bank_data),.vec_rsp_error(),.math_req_valid(mv),.math_req_ready(mr),.math_req_op(mop),
        .math_req_a({8{32'h3f800000}}),.math_req_b({8{32'h40000000}}),.math_rsp_valid(ms),.math_rsp_ready(msr),
        .math_rsp_data(math_data),.vector_ports_idle(),.legacy_storage_idle(),
        .load_valid(1'b0),.load_base(7'b0),.load_cen(8'b0),.load_data(1024'b0),
        .commit_trigger(1'b0),.commit_bank(1'b0),.commit_bias_en(1'b0),.commit_db(1280'b0),
        .commit_mask(4'b0),.commit_slots(slots),.commit_weights(weights),.commit_busy(),.commit_rd_active(),
        .commit_bank_id(),.drain_yield(),.drain_valid(1'b0),.drain_bank(1'b0),.drain_slot(6'b0),
        .drain_col_start(8'b0),.drain_count(8'b0),.drain_segment(2'b0),.drain_last_seg(1'b0),
        .drain_illegal(),.v0_drain(),.yb_valid(),.yb_ready(1'b0),.yb_payload(),.yb_last(),.yb_segment(),.yb_tag());
    logic pv=0,pr,ps,psr=0,rr_req,rr_ready,rr_valid;
    logic [20:0] rr_addr;
    logic [1023:0] rr_data;
    pe4_rram #(.WORDS(16)) rr(.clk,.rst_n,.run_active(1'b0),.rd_req(rr_req),.rd_ready(rr_ready),
        .rd_addr(rr_addr),.rd_valid(rr_valid),.rd_data(rr_data),.sim_load(1'b0),.sim_addr(21'b0),.sim_data(1024'b0),.load_err());
    pe5_param_reader p(.clk,.rst_n,.start_valid(pv),.start_ready(pr),.rram_lease(grant),.start_word(21'b0),
        .param_word_begin(21'b0),.param_word_limit(22'd16),.element_count(13'd32),.busy(),.done(),.error(),
        .rr_req,.rr_ready,.rr_addr,.rr_valid,.rr_data,.out_valid(ps),.out_ready(psr),.out_data(),.out_count(),.out_offset(),.out_last());
    wire [7:0] details[0:2];
    assign details[0]=8'(bw);
    assign details[1]=8'(mop);
    assign details[2]=0;
    pe5_timing_monitor monitor(.clk,.rst_n,.req_fire({pv&&pr,mv&&mr,bv&&br}),.rsp_valid({ps,ms,bs}),
        .rsp_fire({ps&&psr,ms&&msr,bs&&bsr}),.detail(details),.operation(32'd1),.stage(8'd0),.row(13'd0),
        .lock_grant(grant),.event_fire(1'b0),.event_kind(8'd0),.event_stage(8'd0),.up_valid(1'b0),
        .down_valid(1'b0),.down_kind(8'd0),.down_operation(32'd0),.down_type(3'd0),.credit_return(2'd0),.act_in(1'b0),.act_out(1'b0),.act_legacy(1'b1));
    task automatic bank_test(input bit write_op,input integer hold_cycles);
        @(negedge clk);bw=write_op;bv=1;bsr=0;
        do @(posedge clk); while(!br);
        @(negedge clk);bv=0;
        wait(bs);repeat(hold_cycles) @(negedge clk);
        @(negedge clk);bsr=1;@(posedge clk);
        if(!write_op && bank_data!=={8{32'h3f800000}}) $fatal(1,"bank data");
        @(negedge clk);bsr=0;
    endtask
    task automatic math_test(input logic[1:0] op,input integer hold_cycles);
        @(negedge clk);mop=op;mv=1;msr=0;
        do @(posedge clk); while(!mr);
        @(negedge clk);mv=0;
        wait(ms);repeat(hold_cycles) @(negedge clk);
        @(negedge clk);msr=1;@(posedge clk);
        if(math_data!==(op==0 ? {8{32'h40000000}} : {8{32'h40400000}})) $fatal(1,"math data");
        @(negedge clk);msr=0;
    endtask
    task automatic param_test(input integer hold_cycles);
        @(negedge clk);pv=1;psr=0;
        do @(posedge clk); while(!pr);
        @(negedge clk);pv=0;
        wait(ps);repeat(hold_cycles) @(negedge clk);
        @(negedge clk);psr=1;@(posedge clk);@(negedge clk);psr=0;
    endtask
    // Keep requests and response-ready asserted to measure the achievable
    // minimum service interval, independently of the single-request driver.
    task automatic burst(input integer channel,input logic[1:0] op);
        integer accepted,completed;
        accepted=0;completed=0;
        @(negedge clk);
        case(channel)
            0: begin bw=op[0];bv=1;bsr=1;end
            1: begin mop=op;mv=1;msr=1;end
            2: begin pv=1;psr=1;end
        endcase
        while(completed<4) begin
            @(posedge clk);
            case(channel)
                0: begin if(bv&&br) accepted++;if(bs&&bsr) completed++;end
                1: begin if(mv&&mr) accepted++;if(ms&&msr) completed++;end
                2: begin if(pv&&pr) accepted++;if(ps&&psr) completed++;end
            endcase
            @(negedge clk);
            if(accepted==4) begin
                case(channel) 0:bv=0;1:mv=0;2:pv=0;endcase
            end
        end
        if(accepted!=4) $fatal(1,"burst transaction count");
        bv=0;mv=0;pv=0;bsr=0;msr=0;psr=0;
    endtask
    initial begin
        repeat(5) @(negedge clk);rst_n=1;lock_req=1;wait(grant);
        for(int hold_cycles=0;hold_cycles<=3;hold_cycles+=3) begin
            bank_test(1,hold_cycles);bank_test(0,hold_cycles);
            math_test(0,hold_cycles);math_test(1,hold_cycles);math_test(2,hold_cycles);
            param_test(hold_cycles);
        end
        burst(0,1);burst(0,0);burst(1,0);burst(1,1);burst(1,2);burst(2,0);
        repeat(5) @(negedge clk);lock_req=0;repeat(5) @(negedge clk);
        $display("REV5_TIMING_PORTS_PASS");$finish;
    end
    initial begin #100000; $fatal(1,"timing microbench timeout"); end
endmodule
