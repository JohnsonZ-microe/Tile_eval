`timescale 1ns/1ps
// Full Tile, real CTRL/CMD/X/XS/credit ports. No forced DUT state.
module tb_gu_export_v5;
    logic clk=0, rst_n=0, dn_valid=0, up_valid, sync0, sync1, err_line;
    logic [511:0] dn_payload=0;
    logic [31:0] dn_sideband=0;
    logic [127:0] up_payload;
    logic [23:0] up_sideband;
    logic [1:0] up_credit=0;
    logic sim_load=0;
    logic [20:0] sim_addr=0;
    logic [1023:0] sim_data=0;
    tile_ffn_v5 #(.RRAM_WORDS(16384)) dut(.*);
    always #5 clk=~clk;
    integer cycles=0, debt=0, timer=0, xfcredit=128, dones=0, beats=0;
    integer efd, fd, rfd, rc, wanted, addr, mode=0, probe_checks=0, stall_checks=0;
    integer timeout_cycles=4000000;
    logic [23:0] expected_sb;
    logic [127:0] expected_data, stalled_data;
    logic [511:0] pay;
    logic [31:0] sb;
    logic [1023:0] word_data;
    bit stalled=0, no_credit=0;
    string vecdir, line;
    always @(posedge clk) if(rst_n) begin
        cycles++;
        if(cycles>timeout_cycles) $fatal(1,"GU raw timeout");
        if(sync0) xfcredit++;
        if(sync1) dones++;
        if(mode==1) begin
            if(err_line) $fatal(1,"GU raw unexpected error %h",dut.err_status_q);
            if(dut.act_in_valid || dut.hbuf_take || dut.hbuf_release || dut.yacc_commit_trigger)
                $fatal(1,"GU raw used ACT/H/D");
            if(dut.hbuf_owner_valid!=0) $fatal(1,"GU raw leaked H bank ownership");
            if(stalled && (!dut.hup_valid || dut.hup_payload!==stalled_data))
                $fatal(1,"GU payload changed under backpressure");
            stalled=dut.hup_valid&&!dut.hup_ready;
            if(stalled) begin stalled_data=dut.hup_payload; stall_checks++; end
            if(up_valid) begin
                rc=$fscanf(efd,"%h %h",expected_sb,expected_data);
                if(rc!=2 || up_sideband!==expected_sb || up_payload!==expected_data)
                    $fatal(1,"GU beat %0d sb=%h/%h payload=%h/%h",beats,up_sideband,expected_sb,up_payload,expected_data);
                beats++;
            end
        end
        if(up_valid) debt++;
    end
    always @(negedge clk) begin
        up_credit=0;
        if(rst_n && !no_credit && debt>0) begin
            timer++;
            if(timer>=19) begin up_credit=1; debt--; timer=0; end
        end
    end
    task automatic send(input logic [511:0] p,input logic [31:0] s);
        if(s[2:0]==1 || s[2:0]==2) begin
            while(xfcredit<=0) @(negedge clk);
            xfcredit--;
        end
        @(negedge clk);dn_valid=1;dn_payload=p;dn_sideband=s;
        @(negedge clk);dn_valid=0;
    endtask
    task automatic wr(input int a,input logic [31:0] x);
        logic [511:0] p;
        p=0;p[3:0]=1;p[10:4]=7'h7f;p[22:11]=12'(a);p[54:23]=x;
        send(p,4); repeat(4)@(negedge clk);
    endtask
    task automatic reset_tile;
        @(negedge clk);rst_n=0;dn_valid=0;mode=0;stalled=0;no_credit=0;
        repeat(5)@(negedge clk);
        debt=0;timer=0;xfcredit=128;dones=0;rst_n=1;
        repeat(5)@(negedge clk);
    endtask
    task automatic config_raw;
        wr('h100,{16'd160,16'd5120});wr('h104,{16'd2304,16'd36});
        wr('h108,32'h32);wr('h10c,1);
        for(int j=4;j<8;j++)wr('h100+4*j,0);
        for(int j=0;j<8;j++)wr('h120+4*j,pe4_pkg::V41_ACT[j]);
        wr('h140,4);
    endtask
    task automatic cmd(input bit dphase,input logic [31:0] weight);
        logic [511:0] p;
        p=0;p[1:0]={1'b0,dphase};p[20]=1;p[21]=1;p[42:22]=64;p[45:43]=1;
        p[102+:32]=weight;send(p,0);repeat(8)@(negedge clk);
    endtask
    initial begin
        if(!$value$plusargs("VECTORS=%s",vecdir)) $fatal(1,"VECTORS required");
        // Reject unsupported phase, affine bias, weights and reserved mode bits.
        for(int bad=0;bad<4;bad++) begin
            reset_tile();config_raw();
            if(bad==1)wr('h108,32'h72);
            if(bad==3)wr('h140,12);
            cmd(bad==0,bad==2?32'h3f000000:32'h3f800000);
            if(!err_line || dut.sched_u.run_active_any || dut.hbuf_owner_valid!=0)
                $fatal(1,"GU invalid command accepted %0d",bad);
            probe_checks++;
        end
        // A second command must not overwrite raw staging/snapshot ownership.
        reset_tile();config_raw();cmd(0,32'h3f800000);cmd(0,32'h3f800000);
        if(!err_line || dut.sched_u.slot[1].valid) $fatal(1,"GU queued command accepted");
        probe_checks++;
        reset_tile();config_raw();cmd(0,32'h3f800000);wr('h140,0);
        if(!err_line || dut.sched_u.ctx_mode[0]!=4) $fatal(1,"GU busy CTX overwrite");
        probe_checks++;
        reset_tile();
        rfd=$fopen({vecdir,"/rram.hex"},"r");if(!rfd)$fatal(1,"missing image");
        while($fscanf(rfd,"%h %h",addr,word_data)==2) begin
            @(negedge clk);sim_load=1;sim_addr=21'(addr);sim_data=word_data;
        end
        @(negedge clk);sim_load=0;$fclose(rfd);
        efd=$fopen({vecdir,"/expect.txt"},"r");fd=$fopen({vecdir,"/flits.txt"},"r");
        if(!efd||!fd)$fatal(1,"missing vectors");mode=1;
        while($fgets(line,fd)) begin
            if($sscanf(line,"F %h %h",sb,pay)==2) send(pay,sb);
            else if($sscanf(line,"W %d",wanted)==1) begin
                while(dones<wanted || dut.sched_u.run_active_any || up_valid || dut.hup_valid) @(negedge clk);
                repeat(8)@(negedge clk);
            end else $fatal(1,"bad script line %s",line);
        end
        if(beats!=180 || dones!=8 || stall_checks==0) $fatal(1,"GU coverage beats=%0d done=%0d stalls=%0d",beats,dones,stall_checks);
        if($fscanf(efd,"%h %h",expected_sb,expected_data)==2)$fatal(1,"GU missing output");
        $fclose(fd);$fclose(efd);
        // Reset during a partially transmitted packet with no returned credits.
        mode=0;reset_tile();no_credit=1;
        fd=$fopen({vecdir,"/flits.txt"},"r");
        while($fgets(line,fd)) begin
            if($sscanf(line,"F %h %h",sb,pay)==2) send(pay,sb);
            else break;
        end
        $fclose(fd);
        while(!(dut.hup_valid&&!dut.hup_ready))@(negedge clk);
        reset_tile();repeat(80)@(negedge clk);
        if(up_valid || sync1 || dut.sched_u.run_active_any || dut.hbuf_owner_valid!=0 || dut.hup_valid)
            $fatal(1,"GU stale state after reset");
        probe_checks++;
        $display("REV5_GU_EXPORT_PASS beats=%0d probes=%0d stalls=%0d",beats,probe_checks,stall_checks);
        $finish;
    end
endmodule
