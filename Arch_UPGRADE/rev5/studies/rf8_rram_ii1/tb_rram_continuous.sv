module tb_rram_continuous;
    timeunit 1ns; timeprecision 1ps;
    logic clk=0, rst_n=0, run_active=0, rd_req=0, rd_ready;
    logic [20:0] rd_addr=0, sim_addr=0;
    logic rd_valid, sim_load=0, load_err;
    logic [1023:0] rd_data, sim_data=0;
    integer cycle=0, issued=0, returned=0, longest=0, streak=0, ii1=0;
    integer at[0:767];
    always #0.5 clk=~clk;
    pe4_rram #(.WORDS(1024)) dut(.*);
    function automatic logic [1023:0] value(input integer address);
        return {32{32'(address ^ 32'h51a7c39d)}};
    endfunction
    initial begin #10000; $fatal(1,"RRAM watchdog"); end
    // Both request and returned data are sampled BEFORE the rising-edge updates.
    // A request at E0 is captured by the consumer at E3, not at post-E2.
    always @(posedge clk) begin
        if (rst_n && run_active) begin
            if (dut.outstanding > 3) $fatal(1,"credit overflow");
            if (rd_valid) begin
                if (returned>=issued || cycle-at[returned]!=3)
                    $fatal(1,"return order/latency idx=%0d",returned);
                if (rd_data !== value(returned)) $fatal(1,"return value idx=%0d",returned);
                returned++;
            end
            if (rd_req && rd_ready) begin
                if (rd_addr !== 21'(issued)) $fatal(1,"issue order");
                at[issued]=cycle; issued++;
                streak++;
                if (streak>longest) longest=streak;
            end else streak=0;
            if (load_err) $fatal(1,"unexpected load error");
            cycle++;
        end
    end
    initial begin
        if (!$value$plusargs("II1=%d",ii1)) ii1=0;
        repeat(3) @(negedge clk);
        rst_n=1;
        for (integer i=0;i<768;i++) begin
            sim_load=1; sim_addr=21'(i); sim_data=value(i);
            @(negedge clk);
        end
        sim_load=0; run_active=1;
        while (issued<768) begin
            rd_addr=21'(issued);
            // First 512 requests have no source bubbles; subsequent traffic
            // pauses deterministically and then resumes to verify ordering.
            rd_req=(issued<512 || cycle%17<11);
            @(negedge clk);
        end
        rd_req=0;
        while(returned<768) @(negedge clk);
        repeat(4) @(negedge clk);
        if (dut.outstanding!==0 || rd_valid) $fatal(1,"undrained RRAM");
        if (ii1 && longest<512) $fatal(1,"II1 coverage: longest=%0d",longest);
        $display("PASS continuous_rram issued=%0d returned=%0d longest=%0d latency=3 credits=3 ii1=%0d",issued,returned,longest,ii1);
        $finish;
    end
endmodule
