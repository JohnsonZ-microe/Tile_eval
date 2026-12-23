
    task automatic probe_send(input logic [511:0] p,input logic [31:0] sb);
        @(negedge clk);dn_valid=1;dn_payload=p;dn_sideband=sb;
        @(negedge clk);dn_valid=0;repeat(5)@(negedge clk);
    endtask
    task automatic probe_write(input int address,input logic [31:0] data);
        logic [511:0] p;
        p=0;p[3:0]=1;p[10:4]=7'h7f;p[22:11]=12'(address);p[54:23]=data;
        probe_send(p,32'd4);
    endtask
    task automatic probe_reset;
        @(negedge clk);dn_valid=0;rst_n=0;repeat(4)@(negedge clk);rst_n=1;repeat(4)@(negedge clk);
    endtask
    task automatic probe_config(input int ctx);
        logic [31:0] words[0:15];
        for(int k=0;k<16;k++)words[k]=0;
        words[0]={16'd160,16'd5120};words[1]={16'd2304,16'd36};words[3]=1;words[4]=64;
        for(int k=0;k<8;k++)words[8+k]=pe4_pkg::V41_ACT[k];
        for(int k=0;k<16;k++)probe_write('h100+'h80*ctx+4*k,words[k]);
        probe_write('h140+'h80*ctx,0);
    endtask
    task automatic probe_command(input int ctx);
        logic [511:0] p;
        p=0;p[8:2]=7;p[11]=1'(ctx);p[20]=1;p[21]=1;p[42:22]=64;p[45:43]=1;p[48]=1;p[49]=1;
        for(int l=0;l<4;l++)p[102+40*l+:32]=32'h3f800000;
        probe_send(p,0);
    endtask
    task automatic activation_control_probes;
        int ctx;
        activation_probe=1;
        for(int bad=0;bad<7;bad++)begin
            probe_reset();ctx=bad%2;probe_config(ctx);
            case(bad)
                0:probe_write('h120+'h80*ctx,32'h7f800000);
                1:probe_write('h134+'h80*ctx,32'h7fc00000);
                2:probe_write('h138+'h80*ctx,32'hbf800000);
                3:probe_write('h13c+'h80*ctx,32'h7f800000);
                4:probe_write('h124+'h80*ctx,32'h7fc00000);
                5:probe_write('h124+'h80*ctx,32'h41800000);
                6:probe_write('h12c+'h80*ctx,32'h41800000);
            endcase
            probe_command(ctx);repeat(12)@(negedge clk);
            if(dut.run_active||!dut.sched_u.err_q[pe4_pkg::ERR_CMD_ILLEGAL])$fatal(1,"invalid activation accepted case=%0d",bad);
        end
        probe_reset();probe_config(0);probe_config(1);probe_command(0);
        if(!dut.run_active)$fatal(1,"valid ACT configuration rejected");
        probe_write('h120,32'h40000000);probe_write('h1a0,32'h40400000);
        if(dut.sched_u.ctx_word[0][8]!==32'h3f800000||dut.sched_u.ctx_word[1][8]!==32'h3f800000||
           !dut.sched_u.err_q[pe4_pkg::ERR_CTX_BUSY])$fatal(1,"CTX write protection");
        probe_reset();repeat(70)begin @(negedge clk);if(dut.act_out_valid)$fatal(1,"reset ACT leaked output");end
        probe_write('h300,1);repeat(8)@(negedge clk);
        if(!dut.sched_u.err_q[pe4_pkg::ERR_REG_ADDR])$fatal(1,"unexpected loader register");
        probe_reset();$display("ACT_CONTROL_PASS illegal=7 busy_ctx=2 reset=1 reserved=1");
    endtask
