# Generic FFN/MoE mapping onto 64-tile NPU chips

This is the extension requested on 2026-11-02: all 23 presets, batch 1/4/20,
without the native H=5120 / I=2304 gate. Attention remains entirely on GPU.
Original tile code, native-only integration, external architecture directory
and historical results are unchanged.

```powershell
python -m unittest discover -s NPU_eval/generic/tests -v
python NPU_eval/generic/evaluate.py --batches 1,4,20 --seed 1
```

Results go into a new `reports/npu-generic/<timestamp>/` directory. An explicit
`--output` must name a new directory. No third-party Python dependencies.

## Mapping

- H follows the model/visit. NPU GU columns are split across 64 tiles.
- I is split into balanced, 64-aligned virtual chunks <=2304, with explicit
  masks and accumulation. Shared and dense classes retain their own shapes.
- D output columns are swept through the existing 80 physical PE columns.
  A sweep cannot reuse them until its Y commit is complete.
- X/XS storage is protected even for narrow GU groups; H uses actual
  64-leaf credit-based gather and slice-dependent broadcast.
- Final output is segmented to two finite 10 KiB buffer reservations.
- All weights are resident per layer. Layers over 10 GB use whole-expert
  EP shards on multiple **64-tile chips**; shared experts are not replicated.
  This does not imply arbitrary networks fit into one 10 GB chip.
- Kimi-K3 has separate latent routed (H=3584) and shared (H=7168) visits;
  its projections, RMSNorm and final combine remain on GPU.
- Dense-only Qwen3-32B is mapped as 64 always-on dense FFN layers.

## Reading latency

[SPEC.md](SPEC.md) records NPU-GENERIC-CYCLES-001 revision 1, numeric
limitations, hardware extensions, scheduling and timing assumptions.

The simulation advances cycle by cycle, retaining rev4 RRAM/PE restrictions
and physical network credits. Generic ACT and combine timing are explicit
**conditional scenarios**, not RTL measurements: ACT defaults to 24 cycles,
SiTU to 72, with II=1 under a provisioned pipeline assumption. Set
`--act-latency` and `--situ-latency` for sensitivity experiments.

Unknown MiniMax-M3 bias produces both false/true scenarios. Its unknown
activation details/shared gate/WPLACE remain flagged; the resulting interval
is not a bound over every possible implementation.

Latency is resident input → captured output at chip hubs, with serial passes.
Within an EP visit, chips operate concurrently and its NPU critical path is
the maximum chip service time. K3 visits are summed under serial visitation.
All-layer NPU contribution includes dense and MoE layer counts. GPU attention,
latent work, EP combination, PCIe, scheduling and full TPOT stay unknown.

The `dedicated_pipeline_chips` field gives a feasible one-shard-set-per-layer
deployment, not minimum-chip contiguous packing. See `results.json` for the
exact placements, capacities, token/expert/chunk worklists and timing profiles.

[Initial full report](../../reports/npu-generic/20261102-all-presets-b1-b4-b20/REPORT.md).
