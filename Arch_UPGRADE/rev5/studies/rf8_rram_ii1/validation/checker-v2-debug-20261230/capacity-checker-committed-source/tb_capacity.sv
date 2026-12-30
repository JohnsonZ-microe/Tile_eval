module tb_capacity;
    typedef struct packed { logic cons_fire; } sched_t;
    typedef struct packed {logic rram_req, rram_ready, rram_valid; sched_t sched_u;} dut_t;
    dut_t dut;
    integer rq_probe_issued, rq_probe_consumed, rq_probe_returned;
    integer rq_probe_full_reuse_hits=0, rq_probe_credit_reuse_hits=0;
    integer RQ_SAME_EDGE_REUSE, RRAM_SAME_EDGE_REUSE;
    integer reserved, inflight, issue, consume, returned;
    initial begin
        if (!$value$plusargs("RESERVED=%d",reserved) || !$value$plusargs("INFLIGHT=%d",inflight) ||
            !$value$plusargs("ISSUE=%d",issue) || !$value$plusargs("CONSUME=%d",consume) ||
            !$value$plusargs("RETURN=%d",returned) || !$value$plusargs("RQ_REUSE=%d",RQ_SAME_EDGE_REUSE) ||
            !$value$plusargs("CR_REUSE=%d",RRAM_SAME_EDGE_REUSE)) $fatal(1,"missing inputs");
        rq_probe_issued=100; rq_probe_consumed=100-reserved; rq_probe_returned=100-inflight;
        dut.rram_req=1'(issue); dut.rram_ready=1; dut.rram_valid=1'(returned); dut.sched_u.cons_fire=1'(consume);
            // Candidate admission uses resources released on THIS edge.
            // Counts still describe pre-edge occupancy; neither capacity grows.
            if (rq_probe_issued-rq_probe_consumed < 0 ||
                rq_probe_issued-rq_probe_consumed > 4 ||
                rq_probe_issued-rq_probe_returned < 0 ||
                rq_probe_issued-rq_probe_returned > 3)
                $fatal(1, "RQ probe pre-edge occupancy invariant");
            if (dut.rram_req && dut.rram_ready &&
                ((rq_probe_issued-rq_probe_consumed >= 4 &&
                  !(RQ_SAME_EDGE_REUSE && dut.sched_u.cons_fire)) ||
                 (rq_probe_issued-rq_probe_returned >= 3 &&
                  !(RRAM_SAME_EDGE_REUSE && dut.rram_valid))))
                $fatal(1, "RQ probe pre-edge capacity violation");
            if (dut.rram_req && dut.rram_ready) begin
                if (rq_probe_issued-rq_probe_consumed == 4 && dut.sched_u.cons_fire)
                    rq_probe_full_reuse_hits++;
                if (rq_probe_issued-rq_probe_returned == 3 && dut.rram_valid)
                    rq_probe_credit_reuse_hits++;
            end
        rq_probe_consumed+=consume;
        rq_probe_returned+=returned;
        rq_probe_issued+=issue;
            // Counters above apply consume, return, then issue. Assert the
            // resulting physical capacities as well as pre-edge admission.
            if (rq_probe_issued-rq_probe_consumed < 0 ||
                rq_probe_issued-rq_probe_consumed > 4 ||
                rq_probe_issued-rq_probe_returned < 0 ||
                rq_probe_issued-rq_probe_returned > 3)
                $fatal(1, "RQ probe post-edge capacity violation");

        $display("PASS capacity"); $finish;
    end
endmodule
