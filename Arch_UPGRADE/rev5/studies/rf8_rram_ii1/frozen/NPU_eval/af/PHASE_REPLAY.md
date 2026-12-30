# Issue/RQ/PE dependency composition

Date: 2026-11-13. `phase_replay.py` connects IssueStream, MemoryReplay and
the new PeTimingReplay using pre-edge decisions and post-edge state updates.
Sources: frozen `Tile_eval/rev3/rtl/tile_pe_v3.sv` occupancy/release contract,
Rev4 scheduler issue/RQ logic, external-memory three-request credit budget.
No RTL or arithmetic golden is changed.

## Contract and boundaries

- Core accepts disjoint destination elements at II=1, commits at accept+35,
  and releases occupied elements on the commit edge without same-edge reuse.
  The same address may be accepted at E0, E36, E72; commits are E35, E71, E107.
- Destination granularity is column/token, not an entire column. First-block
  requests obey the same hazard rule. Invalid descriptors claim no elements
  but still receive delayed responses. Reset cancels pending transactions.
- Memory returns at issue+3; the registered RQ head is consumed no earlier
  than issue+4. Full/credit checks use old state, not same-edge releases.
- Scale/bias words consume in order without PE; weight words wait for core
  destination readiness. Counters prove request/return/consume and PE conservation.
- Operands are assumed immediately available at every required k-block. This
  is an isolation experiment, NOT a claim that finite staging can retain all K
  or provide zero-delay reads. SRAM latency, overwrite fences, X/H traffic,
  arithmetic values, ACT/quant/y epilogues, slot overlap and network are absent.

## Local isolation results

No bias; mask=15; counts from first issue at cycle zero through final core commit,
including both boundary edges. These are model counts, not server measurements.

| Format | GU cycles | D cycles | GU PE-blocked | GU inflight-blocked | GU RQ-blocked |
|---|---:|---:|---:|---:|---:|
| FP4 | 5776 | 2609 | 4134 | 321 | 3815 |
| FP8 UE8M0 | 5788 | 2622 | 2703 | 801 | 1907 |
| FP8 FP32 scale | 5790 | 2625 | 2705 | 999 | 1752 |
| FP8 BF16 scale | 5789 | 2624 | 2745 | 841 | 1949 |
| INT4 | 5777 | 2610 | 3816 | 480 | 3498 |
| BF16 | 7718 | 3878 | 0 | 1919 | 0 |

Issue blockers prioritize inflight over RQ when both apply. PE-blocked cycles
can overlap issue blockers; do not sum all three as an additive latency breakdown.
Narrow-format groups revisit destinations before their 36-cycle dependency window
expires. BF16 has enough column groups to avoid that conflict here, but pays
more weight words and the three-credit memory bubble. This motivates comparing
dependency-window improvements separately from memory credit/latency changes;
it is not evidence of PPA savings or a prediction for finite-buffer live traffic.

Reproduce locally from the repository root:

```
python -B -m unittest discover -s NPU_eval/af/tests -p test_pe_timing_replay.py
python -B -c "import sys;sys.path.insert(0,'NPU_eval/af');from phase_replay import run_phase;print(run_phase(0,0))"
```

Tests cover same-address E36 reaccept, disjoint lanes, invalid descriptors,
reset cancellation, six formats and both phases with bias, conservation and
hard timeout. No new VCS evidence, FPGA run, full Tile cycle calibration,
timing closure, power or area result is implied. Published AF snapshots remain unchanged.

## Two operand holds added — 2026-11-13

The current composition now includes two parity-indexed hold registers and the
fixed request+2 return edge. The core sees old hold state before that edge's
update. Model-only block tags detect stale/parity-overwritten operands; they do
not add tags or hazard protection to RTL. A stale valid bank fails the model
instead of silently stalling to conceal an unsafe RTL condition. Reset cancels
in-flight reads and clears the holds. Ingress data/scale availability remains
ideal: finite X/XS SRAM ownership and raw bus arrival are still not modeled.
The table above remains the earlier isolation snapshot, not newly certified RTL data.

The source condition `iss*_kb0 = iss_fire* && first_of_kb* && !bias` requests an
operand read at both the first scale word and weight group zero. They use the
same k-block. The model preserves both requests rather than assuming one read:

| Format family | GU operand requests | D operand requests | Duplicate requests per GU/D |
|---|---:|---:|---:|
| FP4 / FP8 UE8M0 / INT4 | 320 | 144 | 160 / 72 |
| FP8 FP32/BF16 scale | 200 | 90 | 40 / 18 |
| BF16 | 160 | 72 | 0 / 0 |

Suppressing redundant reads is a candidate for reducing SRAM/hold switching:
50% of requests for period-1 scales and 20% for period-4 scales in this layout.
These percentages are access counts, NOT energy or power savings. Before changing
RTL, verify that the first read captures the correct slot/pass/bank data, hold
overwrite ordering, bias transitions and overlapping phases. No candidate RTL
change or performance/energy benefit is claimed here.
# Optional predicted events

`run_phase(..., capture_events=True)` returns an `events` list in addition
to counters. Default capture is off and has no effect on scheduling. Events
include memory issue/address/kind, return, consume, operand request/consume,
PE accept and visible commit. All events at an edge are ordered with pre-edge
observations before post-edge commit. Memory IDs are independent of PE tags.

PE tags now follow the actual scheduler concatenation for the isolated
pass-zero scenario: `(phase << 18) | (kb << 10) | (group << 4)`. The former
memory-request ID was sufficient for occupancy timing but was not the RTL
tag encoding. This changes identification, not numerical data or scheduling.

The compact event list is NOT schema-2 RTL CSV: it has no fabricated reset
epoch, and contains model-only operand-return block identities. A future
trace adapter must explicitly map the phase origin, pass/slot, memory ID
offsets and supported fields, and must not hide missing/extra events. Raw
CTRL/CMD initialization and Tile epilogues are still outside this isolated
predictor. Passing this model's self-replay is
not independent RTL calibration.

Local tests check E+3 memory return, E+35 PE commit, counts/order/tag layout,
all-event equality under the same explicit arrival schedule, and detection
of missing, duplicate, altered-cycle and altered-ID events. Event capture is
also checked to leave the phase result unchanged.

## Scheduler result capture: distinct from core commit

The current composition includes `capture_replay.py`, derived from
`pe4_sched.sv` cap_q/cap_cnt and its `if (pe_out_valid)` capture block.
Every accepted weight adds one descriptor; the scheduler samples the core's
registered output on the edge AFTER its visible commit. Thus accept E0,
visible commit E35, scheduler capture E36 are distinct events.

`core_cycles` preserves the prior inclusive-through-core-commit metric.
`cycles` now includes the final scheduler capture and is one larger in the
isolated scenarios. Earlier tables in this file and STAGING_FILL_REPLAY.md
are historical core-completion counts, NOT silently updated total Tile
latencies. No acceptance or core commit is delayed by this accounting change.
The final capture may trigger ACT or D commit; neither epilogue is completed
merely because the descriptor queue is empty.

The RTL does not gate PE acceptance on capture fullness. Do not add imaginary
queue backpressure to make the model safe. A continuous stream can have at
most 36 descriptors outstanding with one accept per edge and E36 capture;
the array has 64 entries and the six-bit counter represents 0..63. The model
raises errors for underflow, tag mismatch or count overflow rather than
silently repairing the RTL behavior. This bound relies on the current fixed
core latency, no output backpressure, in-order outputs and reset cancellation.
Changing these assumptions requires rechecking the bound.

Intermediate descriptors use kind=0 even during D, as in current source.
Final-block GU descriptors use 0/1 and D descriptors 2/3, with the low bit
asserted only on the final word. This model checks descriptor identity/timing,
not GU snapshot data, D buffer arbitration or correctness of slot migration.

Local regression: 97 Python tests passed, exit 0, 13.928 seconds. Dedicated
tests cover 200 consecutive accepts with simultaneous pop/push, peak=36,
underflow/mismatch/overflow, reset cancellation, final kind and E36 sampling.
No new VCS/DC evidence or full-system throughput claim is implied.

