# RQ identity monitor — implementation pending VCS verification

Date: 2026-11-12. Scope: current Rev4 testbench only; no RTL or numerical
golden changes. Source contract: `pe4_sched.sv` four-entry reservation queue,
`pe4_sram.sv` three outstanding external-memory requests and E0→E3 sampling.

## Why this is needed

The existing CSV issue/return/consume counters can prove counts and latency,
but counters alone cannot detect corrupted RQ data or metadata. The new
`rq_identity_monitor` in `tb_tile_v4.sv` retains independent four-entry records.
It does not use the DUT queue's read/write/fill pointers as an oracle.

At request acceptance it snapshots the selected issue stream's slot, phase,
bias/scale kind, bias index, scale-word index, k-block, group, column count,
format and pass ID. It retains the acceptance cycle. At the scheduled E3
return it records all 1024 returned bits and rejects unknown data. At consume
it checks the snapshot against the actual queue head and current slot pass,
as well as full status and all 1024 data bits. Consume is checked before the
same-edge return update, prohibiting an accidental same-edge bypass.

Checks also cover old-state four-entry capacity, old-state three-request
credit, reservation count, unsolicited/early/late/missing returns and ambiguous
slot selection. Reset cancels monitor state; it does not clear DUT memory.
The final Tile PASS requires nonzero requests and equal issue/return/consume
counts, and emits `CHECK rq_identity issued=... returned=... consumed=...`.

## Evidence boundary

- This is a read-only monitor, not an independent predictor of issue eligibility.
- It validates return-to-consume data transport, not whether memory returned the
  data at the correct address. The existing numerical scoreboard remains required.
- It does not independently reconstruct final-word, ngroups or nkb metadata.
- It does not prove scale-bank contents, operand ownership or full Tile overlap.
- Source-contract tests are auxiliary and do not compile or execute SystemVerilog.
- No current VCS result is available. Prior Tile PASS cannot validate this monitor.

## Server collection

From the synchronized Rev4 directory:

```
bash scripts/run_vcs.sh --test tile --suite full --seed 817 --calibration-trace
```

Require no fatal/timeout, matching issue/return/consume totals in the CHECK line,
the ordinary strict `PASS tile`, and exit code zero. Return the manifest, checks,
compile_tile/run_tile logs and calibration CSV. No full VCD is required. Then
repeat seeds 818/819; only matching source snapshots can share verification status.
Run `NPU_eval/af/calibration.py` on the captured CSV for the existing timing
contracts. Full independent same-stimulus scheduler calibration remains pending.
