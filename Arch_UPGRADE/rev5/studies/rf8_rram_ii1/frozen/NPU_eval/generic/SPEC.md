# NPU-GENERIC-CYCLES-001 revision 1

- scope: 64-tile FFN/MoE mapping for all 23 frozen presets; batch 1/4/20.
- status: Python timing extension, not generic RTL verification.
- source: user instruction 2026-11-02; architecture/data_bus v0.12,
  model_support v0.9 M6/M8/M10/M11/M12/M18, original rev4 timing.
- implementation: generic_cycles.py, evaluate.py.
- verification: tests/test_generic.py and immutable result artifacts.

## Mapping and finite resources

Retain 64 tiles/chip, 10 GB RRAM/chip, 80 physical PE output columns,
36 local ACT columns, R<=4, RRAM 1024b LAT=3 with three credits,
same-column reaccept 36 cycles, PE commit +35, tree 128/256/512b and
6/8/12 receiver credits. Retain X FIFO 128, h capture 288 bytes,
two 10 KiB output buffers and 40 KiB y-bank storage per tile.

I is split into V=ceil(I/2304) balanced virtual chunks, each rounded to
64-column grid (vinter rule from the source). Each tile holds I_v/64
gate/up pairs. The final chunk masks unused columns; masks cost the same
cycles as padded zeros. D has ceil(H/64) local output columns, swept in
groups <=80 (<=64 for 128-k scale formats when H requires >80 columns).
Each D sweep commits to the FP32 y bank before PE columns are reused.
Virtual chunk outputs accumulate, with down bias enabled in chunk zero only.
This requires generic control, configurable ACT and VACC/WPLACE extensions;
it does not imply the fixed rev4 RTL accepts these commands.

GEN-LAYOUT-001: retain rev4 scale-first per-k-block image layout, generalized
to actual phase/sweep column count; scales held for four k-blocks for 128-k
formats. Bias tail is packed GU then D, with boundary rereads. Capacity is
calculated from the generated words, including padding and bias, not old
analytical image sizes. Per-expert virtual chunks stay on one EP shard.

GEN-PLACEMENT-001: resident per-layer deployment. If one layer image exceeds
10 GB, assign whole experts to finite 10 GB 64-tile chips with deterministic
first-fit decreasing. Shared experts execute exactly once. GPU combines
FP32 partial outputs of EP shards; that GPU/transport cost stays unknown.
Layer-count times per-layer shard count is a feasible dedicated pipeline
deployment, NOT a minimum chip-count packing optimization. No online RRAM
reprogramming, unlimited capacity, or implied single-chip full-model residence.

## Partition and timing scenarios

NPU: gate/up, configured activation, H quantization, down, weighted combine,
virtual accumulation, output capture. GPU: ALL attention/QKV/attention-output
projections/KV cache, norm/residual, router and scalar shared gates, Kimi-K3
latent down/up projections and intervening RMSNorm, EP combination, embedding
and output head. K3 retains two distinct routed/shared visits. These GPU
operations have null latency; they are never counted as zero in full TPOT.

GEN-ACT-001: generic plain/clamped/gpt-oss ACT uses a **conditional** 24-cycle
pipeline, II=1 pair/cycle with R lanes, inheriting the rev4 timing scenario.
SiTU softclip uses three serial 24-cycle stages, same II=1 by provisioned
pipeline stages (additional hardware assumption), and is reported as such.
`--act-latency`/`--situ-latency` allow explicit scenario changes. These are
timing assumptions, not measurements or a numerical/reference parity claim.

GEN-COMBINE-001: WPLACE=y for output-weighted references, h for V4.1;
VACC_FP32=1 for virtual chunks; 22-cycle row RMW plus one scan cycle per disabled token lane retained as conditional
generic combine latency. gpt-oss bias is applied once per real expert.
MiniMax-M3 unknown bias is evaluated with both false/true scenarios; unknown
activation formula/gate/weight-placement remain flagged, not inferred verified.

GEN-EXPERIMENT-001: serial expert/virtual passes, inputs/contexts/weights
resident, uniform seeded top-k without replacement. No speculative overlap.
X/H broadcast and all 64 physical tree links run cycle by cycle. Staging is
guarded against overwriting X/XS operands still queued in RRAM returns;
small generic column groups cannot rely on the native >=9-word distance.
Output is
segmented to <=10 KiB, with two reservations and explicit ideal external
consumer release on next cycle (same as prior experiment). BF16 single-shard
output, FP32 EP partials. NPU layer critical path is max of parallel shard
service; K3 visit times are summed as a serial visitation policy. All-layer
NPU contribution is the sum over actual dense/MoE layer counts, not TPOT.

Original native integration and all historical results remain unchanged.

2026-11-14 timing correction: final-Y traffic shares rev4/drain_leaf_timing.py.
Written-slot first handshake and subsequent beat intervals are 7 cycles; each
queued packet starts its read only after the previous packet completes. Tree
acceptance represents yb_ready, with original finite credits and output buffers.
The seven-cycle source matches native BF16 DRAIN component evidence. Applying
that schedule to generic FP32, padded or segmented traffic remains conditional;
it does not establish generic RTL or full bus-launcher calibration.

