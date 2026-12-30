# Lightweight server capture — no VCD needed

Only local source has been changed. No remote command has been run. Synchronize the new `tb/tb_tile_v4.sv` and `scripts/run.py` before invoking the following from the server's rev4 directory. The compute RTL and golden are unchanged.

```bash
bash scripts/run_vcs.sh --test tile --suite smoke --seed 817 --calibration-trace
bash scripts/run_vcs.sh --test tile --suite full --seed 817 --calibration-trace
bash scripts/run_vcs.sh --test tile --suite full --seed 817 --calibration-trace --credit-period 8 --input-gap 3
bash scripts/run_vcs.sh --test tile --suite full --seed 817 --calibration-trace --overlap
```

Do not add `--waves`. Each run uses a new Products directory. Start with smoke; stop on compile/test failure, and return the corresponding log rather than treating an empty trace as success. Full covers six formats × 1–4 tokens; it is not a substitute for a dedicated mid-flight reset scenario. Such scenarios remain pending; initial reset alone does not count.

Return `calibration-events.csv`, `manifest.json`, `checks.json`, `exit_code.txt`, `run_tile.log`, `compile_tile.log`, plus `vectors/flits.txt` and source hashes (or the small changed TB/script snapshot). The existing matrix weight image is not required to start timing diagnosis. Compress only after simulation exits:

```bash
gzip -k calibration-events.csv
```

Run the local diagnostic checker:

```bash
python NPU_eval/af/calibration.py PATH/calibration-events.csv
python NPU_eval/af/calibration.py PATH/calibration-events.csv --expected PATH/expected-events.csv
```

The first command checks PE E0→E35 visibility and transaction conservation, not full scheduler parity. The second requires an independently generated, input-bound expected trace; do not copy actual events as expected. The current autonomous TileCycleModel does not yet consume raw CTRL/CMD/X/H timing. A matching input-driven replay adapter and ACT/Y arbitration calibration remain pending first server capture. No output is marked calibrated by default.

## Schema 2

CSV columns: epoch, cycle, sample, event, transaction, pass, phase, slot, kb, group, bank, payload. Cycle0 is the first active rising edge after reset; epochs distinguish later resets. `pre` records inputs consumed on that edge; `post` records register outputs visible after NBA. Unused identity fields are -1. Payload is 512-bit hex; down transaction stores the full 32-bit sideband, down payload stores the 512-bit flit. Omitted credit events mean credit=0, not an inferred response. Memory sequence IDs reset each epoch. PE tag associates accept/visible commit. Returned memory data is not included: this is a timing trace, not an arithmetic replacement for the scoreboard.

Coverage checklist: requests/returns/consumes; queue full/empty; fixed PE latency; repeated destination occupancy; long credit stops; ACT and quant input/output; H ownership release; Y valid publication; DRAIN/output; serial vs legal overlap; reset cancellation. Dedicated traffic for missing cases must be added before their closure. No false paths, tolerance offsets, arbitrary timeout success or weakened golden are allowed.

## Diagnostic hardening — 2026-11-12

The invariant checker requires an explicit reset at cycle zero for epoch zero and every subsequent sequential epoch. A missing reset cannot silently cancel pending work. Repeated resets within one epoch, incorrect pre/post sampling, backward time and nonsequential memory event IDs are rejected. Reset-cancelled PE and memory transactions are counted separately. Comparing two empty traces is a failure, not equivalence evidence.

Memory issue/return/consume IDs currently come from separate monitor counters, not transaction IDs carried through the DUT. Sequence checks therefore detect malformed/missing trace records but cannot prove that returned data belongs to the correct request. Independent address/metadata association and same-stimulus replay remain necessary. Likewise, an explicit reset record proves only that the monitor observed reset, not that every DUT state was cleared correctly.

## Independent memory contract replay

`memory_replay.py` now models the memory interface and scheduler return-queue reservation with pre-edge decisions and post-edge updates. Sources: `pe4_sram.sv` module `pe4_rram` and `pe4_sched.sv` return-fill/count logic. A request accepted at E0 returns to the scheduler at E3; the registered full bit permits consumption no earlier than E4. Three memory credits count requests not yet sampled as returns. Four RQ entries count issued requests not yet consumed. A return or consume at the current edge does not bypass the old-state ready checks.

The calibration CLI also checks this contract. It predicts return cycles from accepted requests and verifies credit/queue capacity and earliest consumption. Issue intent and downstream consumption readiness are supplied by the observed trace: this is a component contract check, NOT an independent full-scheduler replay. Data values, request identity inside the DUT, operand availability, scale ownership and arbitration still need separate evidence.

Local unit coverage includes continuous requests, the full-credit bubble, separate RQ saturation, simultaneous push/pop, reset clearing, missing/early returns, early consume and unfinished requests. All 24 AF Python tests passed locally on 2026-11-12. No VCS or DC run is implied.

The analytical-model discrepancy in `tile_cycles.py` that allowed consumption when `ret == cycle` was corrected locally on 2026-11-12. A regression across all six formats checks every return/consume pair, including bias and scale words. Published NPU totals are unchanged; operand-hold and phase ordering still need alignment before a replacement full-system snapshot can be called calibrated.

## Operand return contract

`operand_replay.py` independently predicts staging/h-bank scheduler sampling at request + 2 edges, following `pe4_staging.sv` req_q/req_qq and `pe4_hbuf.sv` vq/vqq. The scheduler's hold registers capture on that sampling edge; PE input can use the newly captured value only at a later edge. The checker detects missing, early, late, duplicate and unfinished return pulses, with separate streams and reset cancellation. It does not certify the data, parity-bank ownership or whether PE accepted the correct operand. The existing trace has no return address/tag, so such identity cannot be inferred from latency alone.

The CLI now runs PE, memory/RQ and operand contract checks together. Local AF regression: 27 tests passed. Full independent CTRL/CMD/X/H-driven scheduling and server event evidence remain pending.

## Existing waveform cross-check

`python -B NPU_eval/af/vcd_memory_check.py Tile_eval/vcd/memory_v4.vcd`

This reads the existing memory testbench waveform without VCS or new dependencies.
On 2026-11-12 it checked 160 staging, 32 h-bank and 121 external-memory requests
with matching returns at +2/+2/+3 sampled edges. It also checked external-memory
credit-ready. Report: `reports/af-estimate/20261112-calibration-hardening/MEMORY_VCD.md`.
There were no pending reads at reset, so in-flight reset remains uncovered.
The result is bound to the VCD hash, not automatically to current RTL source.

## Return-queue identity instrumentation

The Tile bench now includes an always-enabled, read-only RQ identity monitor.
It snapshots issue metadata independently of DUT queue pointers, checks E3
returns and old-state capacity, and compares the complete 1024-bit returned word
and descriptor at consumption. Final PASS requires conserved nonzero traffic.
This complements, rather than upgrades, the counter-based CSV checks. It remains
uncompiled locally and requires a new server run. Details and explicit coverage
limits: `NPU_eval/af/RQ_IDENTITY.md`. Existing source snapshots and historical
PASS records are unchanged.

## Expected-trace gate hardening

On 2026-11-12 a negative CLI test reproduced an acceptance loophole: identical
actual/expected files with PE commit at accept+34 could pass because comparison
mode skipped the invariant checker. Both modes now require the same PE latency,
sampling, reset and conservation checks, in addition to memory/operand contracts.
Matching files do not establish calibration; comparison output explicitly retains
`cycle_calibration: not calibrated`. Expected-trace source provenance still needs
separate evidence. The regression first failed against the old CLI, then passed
after the fix. This changes local evidence validation, not RTL or golden arithmetic.
