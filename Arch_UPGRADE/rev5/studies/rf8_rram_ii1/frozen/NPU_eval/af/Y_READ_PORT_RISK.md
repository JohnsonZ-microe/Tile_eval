# Y shared read-port identity risk — RTL confirmation pending

Source: current pe4_yacc registered cre/dre, registered bank mux, behavioral
pe4_sram LAT=2, and DWAIT sample condition. Local diagnostic introduced under
AF-ESTIMATE-001 revision 2. No RTL fix, server run or historical PASS change.

The earlier control-only model did not test which row was present at yq when
DRAIN assembled dphit. `y_read_port_replay.py` adds a row-identity model:
request registered E0, mux registered E1, SRAM address captured E2, data
registered E3, consumer samples E4. Read data continuously reflects the held
SRAM address as in the current behavioral wrapper, not an imagined held
per-consumer response. Commit wins a same-bank mux collision.

## Reproduction

Assume bank 0 slot 0 already valid, with distinct row data. At cycle 0 start
a one-lane commit to bank 0 slot 1. Start full slot-0 DRAIN after an explicit
offset, ready always high. Scanning offsets 0..21 (one 22-cycle commit-row
period) predicts mismatches at offsets 7, 14 and 21. Other-bank commit has
no mismatch for all these offsets.

For offset 21: DRAIN command E21, first drain-read request E22. Commit next
row request E23 freezes DWAIT for that edge, but its registered read still
travels through the shared port. DRAIN assembles at E27, when the predicted
visible row is address 11 (slot 1 row 1), not address 0 (slot 0 row 0).
Further predicted wrong captures occur at E49, E71 and E93.

This is a source-derived candidate defect, not verified hardware corruption.
The diagnostic uses fixed row identities, ignores numeric writes, and assumes
a stable initialized drain slot. The existing simultaneous-start probe does
not cover all relative offsets; a clean simultaneous test cannot close this
risk. Historical yacc VCD had no overlap/yield and is likewise insufficient.

## Required confirmation and possible repair direction

Extend the server yacc test with distinct data in different slots and offsets
7/14/21 (preferably every 0..21). Record cre/dre, mux re/address, pipe_a, yq,
dwait_cnt, yield, and output payload. Keep the independent strict payload
comparison. If confirmed, preserve read-response identity until DRAIN consumes
it: capture into a dedicated response register with aligned valid/owner, or
provide a rigorously tracked port reservation/retry. Pausing a countdown
alone does not guarantee the output register retains the right row. Do not
serialize all Tile phases or weaken the golden to hide this issue.

Local regression intentionally asserts the current predicted failure set;
this is a defect-reproduction test, NOT a test declaring the hardware safe.
Update that expectation only alongside an explained RTL repair and independent
server evidence. Module/full Tile validation remains pending.

## Current server probe supersedes simultaneous-only test

`tb_yacc_v4.sv` now scans 22 start offsets for each bank (44 cases). Each
case first writes lane-0 data into slot 0, then concurrently commits lane-1
data into slot 1 while draining slot 0. Different lane values ensure wrong
slot reads cannot pass just because both slots contain the same numbers.
Inactive lane 0 adds a CRD step before lane-1 commit; the full 22-offset scan
covers that shift rather than assuming the model's lane-0 offset numbers.

Overlap DRAIN runs ready-high; the original 128 packets and destination
slot drains retain periodic backpressure. Each case drains both slots,
giving 88 new packets and 216 total. Every failure includes bank, slot,
column, commit_lead, got and expected; PROBE lines are flushed before each
case. Each bank must exercise nonzero yield. There is no forced state.

Run `bash scripts/run_vcs.sh --test yacc --suite full --seed 817 --waves`.
Current acceptance is `CHECK yacc_overlap banks=2 offsets=44 packets=88
yields=<positive>` followed by `PASS yacc packets=216 cycles=<positive>` and
exit 0. This supersedes the previous 132-packet simultaneous-only criterion
described in Y_CONTROL_REPLAY.md. Old reports remain unchanged. The runner
rejects old counts. Local runner/source checks passed; no HDL compilation
or VCS success is claimed. A failure is expected evidence to investigate,
not permission to alter the numerical expected result.

The testbench additionally shadows each SRAM's sampled read-port address
and its one-register data-output identity, independently of DUT pipe_a.
On every DWAIT data-assembly edge it compares the predicted visible address
with `10*dslot+drow`, rejecting uninitialized identity with four-state checks.
This monitor does not drive DUT signals or read data contents as an oracle.
It assumes the current LAT=2 behavioral wrapper; a changed macro latency
requires an explicit monitor contract update, not silent reuse.

Successful execution must also print `CHECK yacc_read_identity rows=2160`.
A failure reports bank/slot/row, actual versus expected address and cycle,
potentially before the outgoing payload mismatch. The monitor checks all
216 packets, not just the new overlap cases. Local source checks confirm
the probe is read-only and uses port requests rather than DUT pipe_a; they
do not substitute for compiling or executing the SystemVerilog.

The same two-register identity tracking has now been replayed against the
historical yacc VCD from observed SRAM re/raddr inputs: all 1280 DRAIN
assembly edges matched their requested row. Mutating a sampled read-port
address is rejected. This supports the monitor sampling convention for the
existing behavioral wrapper, but the historical file has no overlap/yield
coverage and cannot establish safety for the new 44 scenarios.

The runner now requires exactly one `CHECK yacc_read_identity rows=2160`
before PASS and records `read_identity_rows` in coverage. Missing, shortened,
duplicate and out-of-order evidence is rejected. Local checks: two historical
waveform tests and ten runner diagnostics tests passed; not HDL execution.
