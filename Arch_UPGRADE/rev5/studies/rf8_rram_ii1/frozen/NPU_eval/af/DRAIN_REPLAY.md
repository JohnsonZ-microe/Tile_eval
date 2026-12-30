# DRAIN control-edge model

Scope: AF-ESTIMATE-001 revision 2; source `Tile_eval/rev4/rtl/pe4_yacc.sv`
DIDLE/DWAIT/DSEND/DV0 state machine and registered v_clr_req. Local control
model only, not independently RTL-calibrated, not FP32/BF16 data evaluation.

`DrainReplay.tick` receives a DRAIN descriptor, externally supplied slot
validity, downstream ready and current commit-read bank. Descriptor fields
must be explicit. Commands while busy are ignored as in the current FSM,
not queued or silently retried. Reset discards all control state.

For a command accepted at E0 with slot valid and no contention/backpressure:
registered drain-read request at E1; wait counter progresses at E2..E4;
data assembly at E5; registered output valid after E6; handshake at E7.
Subsequent rows handshake at E14, E21, etc. These are eight-column rows
packed into 128-bit BF16 payloads; this model does not compute those payloads.
`read_request` means the registered DRAIN request is asserted after this
edge, NOT the eventual macro read edge through the registered shared mux.

For an invalid/never-written slot, DV0 skips memory and emits zero beats;
first handshake E2, then E4, E6, etc. An unaligned range spans all affected
eight-column rows; columns outside the requested range must be zeroed by
the RTL, but data masking is not checked in this control-only model.

Same-bank commit reads freeze every DWAIT step, not only request initiation.
Different-bank reads do not freeze it. Once valid is asserted, ready stalls
preserve row/tag/segment/last until handshake. On the last beat of a final
segment of a written slot, v_clr_req is registered; the separate vbit owner
applies the clear NEXT edge. A nonfinal segment or zero-slot packet never
requests a clear. Data collision/arbitration correctness and simultaneous
commit set/clear are not established by this model.

Tests cover all ten rows of slot 63/bank 1, metadata, both output cadences,
same/different-bank interference, prolonged ready stall, unaligned two-row
range, final/nonfinal segment, invalid lengths and reset cancellation.

```text
python -B -m unittest discover -s NPU_eval/af/tests -p test_drain_replay.py
```

This model has not yet replaced the synthetic Y packet in run_gu. Full
integration requires shared bank content/valid ownership and the commit
read sequencer, not just connecting a fabricated ready signal. Published
AF results and historical RTL reports are unchanged.

## Historical waveform comparison

`vcd_drain_check.py` replays the imported `yacc_v4.vcd` from raw DRAIN
commands and ready inputs. Observed commit-read activity and registered
commit-set requests are explicitly supplied boundary inputs; the checker
does not independently predict commit timing or arithmetic. Slot validity
is maintained from those set requests and MODEL-predicted next-edge clears,
not read from the DUT vbit array. It compares output valid, metadata while
valid, read request/address, illegal status, yield and registered clear.

Observed evidence: 43204 edges, 128 commands/packets, 1280 output beats and
read requests, 128 clears, 4480 ready-stall cycles, ZERO yield cycles.
SHA-256: `373cb42a6e7e69d4a1c74f1a3e97571f311b4245ef46dfc555f57af401d07c30`.
Thus this file supplies no same-bank yield coverage, zero-slot coverage or
current-source identity proof. Payload arithmetic is deliberately not part
of this checker. Passing it does not close these remaining items.

```text
python -B NPU_eval/af/vcd_drain_check.py Tile_eval/vcd/yacc_v4.vcd
```

Regression mutates metadata and read addresses, and truncates an active
packet; every mutation must fail. Missing files cause the historical-file
tests to be explicitly skipped, not an implicit RTL PASS.
