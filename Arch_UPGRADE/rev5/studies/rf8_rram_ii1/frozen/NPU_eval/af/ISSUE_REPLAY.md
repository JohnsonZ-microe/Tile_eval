# Native issue stream replay

Source: current Rev4 `pe4_sched.sv` resolve_class, CMD latch, iss_step and
iss_fire0/1. Scope: native H=5120, I=2304; no generic mapping extensions.

`issue_replay.py` enumerates requests independently as phase/block/column loops,
rather than calling the RTL arithmetic oracle or TileCycleModel. It includes
scale words at period 1 or 4, GU/D phase offsets, and optional bias-tail rereads.

| fmt | columns/word | scale words/refresh | period | GU words | D words |
|---|---:|---:|---:|---:|---:|
| FP4 | 8 | 1 | 1 | 1600 | 792 |
| FP8 UE8M0 | 4 | 1 | 1 | 3040 | 1512 |
| FP8 FP32 scale | 4 | 3 | 4 | 3000 | 1494 |
| FP8 BF16 scale | 4 | 2 | 4 | 2960 | 1476 |
| INT4 | 8 | 2 | 1 | 1760 | 864 |
| BF16 | 2 | 0 | 1 | 5760 | 2880 |

These are current image-layout word counts, not latency. Bias adds two reads
per phase but only three stored words: GU reads tail 0/1, D reads tail 1/2.
The word shared by both phases is deliberately reread. Addresses refer to
1024-bit words, not bytes. Full-record address wrap is rejected by this model;
the RTL's 21-bit arithmetic alone does not establish equivalent rejection.

## Eligibility and outstanding limitations

The stream advances only when selected, memory ready, RQ occupancy below four,
and operands are ready for the first word/group. Bias bypasses operand readiness.
A fresh phase waits for an empty RQ; later words retain the started flag.
Returned credit and a same-edge pop do not bypass pre-edge capacity checks.

Selection, operand readiness and RQ count are supplied by the caller. This is
not yet a predictor of raw CMD/CTX acceptance, slot migration, staging ownership,
ACT/Y overlap or full Tile issue cycles. Tests compose it with MemoryReplay
under stalls to check address-sequence conservation, not to claim RTL parity.

## Optional trace comparison

The calibration monitor now records pass/phase/slot/kb/group on memory_issue;
the CSV schema and address payload remain unchanged. Older traces with -1
metadata are insufficient for this check and must not be silently upgraded.

```
python NPU_eval/af/calibration.py calibration-events.csv --issue-config workload.json
```

`workload.json` is an ordered list of complete native phases, for example:

```json
[{"epoch":0,"pass":7,"phase":0,"fmt":0,"base":20,"bias":true}]
```

Derive the workload from the test input/vector manifest, never by copying the
observed issue sequence. The checker compares every address and descriptor,
rejecting missing/extra phases and requests. It does not support cancelled
partial phases yet; those must remain outside this optional check rather than
being truncated to manufacture a PASS. Existing latency/conservation checks
still apply. No server trace for the new fields has been collected locally.

Local coverage: six formats × two phases × bias on/off, phase-start fences,
backpressure stability, scale reuse, memory/RQ composition, malformed configs,
and altered/missing/extra trace requests. AF regression: 52 tests passed on
2026-11-12; no new HDL validation or full-system performance claim.

The issue comparison now consumes rows lazily and keeps only the current
expected word, instead of allocating a complete second copy of every phase.
It stops at the first mismatch. The outer calibration CSV reader still loads
the trace, so this is not a constant-memory claim for the complete CLI.
Word records use standard-library NamedTuple rather than requiring dataclasses;
no plugin or backport is needed for that type on Python 3.6. Local tests run on
the installed newer Python, not an unverified Python 3.6 runtime.
