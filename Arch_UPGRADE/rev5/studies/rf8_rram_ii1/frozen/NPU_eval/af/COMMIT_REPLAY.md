# Y commit control model

Source: current `Tile_eval/rev4/rtl/pe4_yacc.sv` CIDLE/CRD/CWT/CDONE,
`pe4_fmul.sv` four registers and `pe3_float.sv`/`pe3_round.sv` seven-register
adder. Scope: AF-ESTIMATE-001 revision 2, local control prediction only.

`CommitReplay` accepts bank, four-bit mask and four slot addresses. It
captures the descriptor in idle; triggers while busy are ignored, not queued.
All 16 masks are modeled, including mask zero and noncontiguous lanes.
Inactive lanes cost a CRD step. Every active lane visits ten rows of eight
columns, address `10*slot+row`. CRD is advertised as read-active even for an
inactive lane, matching the RTL signal used by DRAIN arbitration.

With trigger E0, first CRD request is registered E1. CWT reaches count=4 at
E6 and registers addb_v; the bias-add accepts E7, produces output after E13;
the sequencer observes it at E14 and registers add_v; the accumulator add
accepts E15, produces output after E21; write-enable is registered E22.
Thus read-request to write-request is 21 edge intervals, successive active
rows start 22 cycles apart. The SRAM applies the registered write at E23,
not E22. Last-row v_set_req is likewise applied to vbit on the next edge.

Reset cancels pending control/write/set requests. The model predicts address,
busy/read-active and write/set timing, not arithmetic, bias values, csnap,
dbuf loads, shared read-port data, or set/clear collision outcomes. Repeated
slot addresses are accepted like the RTL but numerical accumulation into
the same slot is NOT certified. No energy, area or timing closure claim.

## Evidence

Two new tests cover all masks, 0/7/31/63 slot boundaries, registered write
application, reset cancellation and ignored busy triggers.

Read-only inspection of historical `Tile_eval/vcd/yacc_v4.vcd` found 1280
registered cre→we pairs, all at +21 cycles, all craddr/waddr equal, no
outstanding tail. File hash is the same recorded in DRAIN_REPLAY.md:
`373cb42a6e7e69d4a1c74f1a3e97571f311b4245ef46dfc555f57af401d07c30`.
This observation uses observed request edges and is not an independent
prediction of all command-to-request timing or current-source validation.
The integrated commit/DRAIN shared-port and numerical model remains pending.

```text
python -B -m unittest discover -s NPU_eval/af/tests -p test_commit_replay.py
```
