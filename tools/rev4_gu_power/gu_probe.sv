// Read-only second simulation top. Frozen DUT and bench are unchanged.
`timescale 1ns/1ps
`define GU_DUT tb_tile_v4.dut
module rev4_gu_power_probe;
    bit active = 0, finished = 0, saw_sync = 0, saw_last = 0;
    integer cycles = 0, pe_issues = 0, pe_commits = 0, act_inputs = 0;
    integer hup_beats = 0, rram_reads = 0, ntok = 0;
    integer expected_pe = 0, expected_rram = 0, expected_hup = 0;
    longint start_ps = 0, end_ps = 0;
    integer rd[0:17], wr[0:17];
    string path, meta_path, counts_path;
    initial begin
        foreach (rd[i]) begin rd[i] = 0; wr[i] = 0; end
        if (!$value$plusargs("POWER_VCD=%s", path) ||
            !$value$plusargs("POWER_META=%s", meta_path) ||
            !$value$plusargs("POWER_COUNTS=%s", counts_path) ||
            !$value$plusargs("POWER_EXPECT_PE=%d", expected_pe) ||
            !$value$plusargs("POWER_EXPECT_RRAM=%d", expected_rram))
            $fatal(1, "POWER missing arguments");
        if ($test$plusargs("OVERLAP") || $test$plusargs("CMD_RETIRE_PROBE") ||
            $test$plusargs("VCD=")) $fatal(1, "POWER incompatible bench mode");
    end
    // Bench drives commands on falling edges; sample after its blocking writes.
    // Both boundaries have the same 1 ps offset, preserving whole clock cycles.
    always @(negedge tb_tile_v4.clk) begin
        #0.001;
        if (!active && !finished && tb_tile_v4.rst_n &&
            tb_tile_v4.dn_valid && tb_tile_v4.dn_sideband[2:0] == 0 &&
            tb_tile_v4.dn_payload[1:0] == 0) begin
            active = 1;
            ntok = int'(tb_tile_v4.dn_payload[45:43]);
            expected_hup = (36 * ntok + 7) / 8;
            start_ps = longint'($realtime * 1000.0);
            $dumpfile(path);
            $dumpvars(0, tb_tile_v4.dut);
            $display("POWER_GU_BEGIN time_ps=%0d tokens=%0d", start_ps, ntok);
        end else if (active && saw_sync && saw_last) begin : finish_window
            integer fd;
            active = 0; finished = 1;
            end_ps = longint'($realtime * 1000.0);
            $dumpoff;
            $dumpflush;
            if (pe_issues != expected_pe || pe_commits != expected_pe ||
                rram_reads != expected_rram || act_inputs != 36 ||
                hup_beats != expected_hup || end_ps-start_ps != cycles*10000)
                $fatal(1, "POWER incomplete GU cycles=%0d issue=%0d commit=%0d rram=%0d act=%0d hup=%0d",
                       cycles, pe_issues, pe_commits, rram_reads, act_inputs, hup_beats);
            fd = $fopen(meta_path, "w");
            if (!fd) $fatal(1, "POWER cannot open metadata");
            $fdisplay(fd, "{\"start_ps\":%0d,\"end_ps\":%0d,\"cycles\":%0d,\"tokens\":%0d,\"pe_issues\":%0d,\"pe_commits\":%0d,\"rram_reads\":%0d,\"act_inputs\":%0d,\"hup_beats\":%0d,\"complete\":true}",
                      start_ps, end_ps, cycles, ntok, pe_issues, pe_commits,
                      rram_reads, act_inputs, hup_beats);
            $fclose(fd);
            fd = $fopen(counts_path, "w");
            if (!fd) $fatal(1, "POWER cannot open counts");
            $fdisplay(fd, "id,reads,writes,clock_cycles");
            foreach (rd[i]) $fdisplay(fd, "%0d,%0d,%0d,%0d", i, rd[i], wr[i], cycles);
            $fclose(fd);
            $display("POWER_GU_COMPLETE cycles=%0d pe=%0d rram=%0d act=%0d hup=%0d",
                     cycles, pe_issues, rram_reads, act_inputs, hup_beats);
        end
    end
    always @(posedge tb_tile_v4.clk) if (active) begin
        cycles++;
        if (tb_tile_v4.dn_valid && tb_tile_v4.dn_sideband[2:0] == 0 &&
            tb_tile_v4.dn_payload[1:0] == 1) $fatal(1, "POWER D overlaps GU");
        if (`GU_DUT.pe_in_valid && `GU_DUT.pe_in_ready) pe_issues++;
        if (`GU_DUT.pe_out_valid) pe_commits++;
        if (`GU_DUT.act_in_valid) act_inputs++;
        if (`GU_DUT.rram_req && `GU_DUT.rram_ready) begin rram_reads++; rd[0]++; end
        if (tb_tile_v4.sim_load_r) $fatal(1, "POWER initialization overlaps GU");
        if (tb_tile_v4.sync1) saw_sync = 1;
        if (tb_tile_v4.up_valid && tb_tile_v4.up_sideband[1:0] == 0) begin
            hup_beats++;
            if (tb_tile_v4.up_sideband[17]) saw_last = 1;
        end
        for (integer t=0; t<4; t++) begin
            if (`GU_DUT.stg_rd_req) begin rd[1+t]++; rd[5+t]++; end
            if (`GU_DUT.stg_wr_x && `GU_DUT.stg_wr_lane == t) wr[1+t]++;
            if (`GU_DUT.stg_wr_xs && `GU_DUT.stg_wr_lane == t) wr[5+t]++;
            // ROM has no enable: four clocked reads on EVERY GU cycle.
            rd[14+t]++;
        end
        if (`GU_DUT.hbuf_u.bank0.re) rd[9]++;
        if (`GU_DUT.hbuf_u.bank0.we) wr[9]++;
        if (`GU_DUT.hbuf_u.bank1.re) rd[10]++;
        if (`GU_DUT.hbuf_u.bank1.we) wr[10]++;
        if (`GU_DUT.yacc_u.ybank0.re) rd[11]++;
        if (`GU_DUT.yacc_u.ybank0.we) wr[11]++;
        if (`GU_DUT.yacc_u.ybank1.re) rd[12]++;
        if (`GU_DUT.yacc_u.ybank1.we) wr[12]++;
        // FIFO asynchronous read energy uses dequeue as a transaction proxy.
        if (`GU_DUT.xfifo_pop && !`GU_DUT.xfifo_empty) rd[13]++;
        if (`GU_DUT.bus_u.fifo_we) wr[13]++;
    end
    final begin
        if (!finished) $error("POWER GU window did not complete");
    end
endmodule
`undef GU_DUT
