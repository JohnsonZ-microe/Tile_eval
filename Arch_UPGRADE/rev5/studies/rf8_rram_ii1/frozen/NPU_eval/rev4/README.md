# Rev4 tile → 64-tile NPU timing integration

Implementation: [npu_cycles.py](npu_cycles.py). Contract and limitations:
[SPEC.md](SPEC.md), NPU-REV4-INTEGRATION-001 revision 1.

This directory is the integration workspace in LNS_DSE. The external
`D:/HKUST/AFD_Arch/rram_npu-main/rram_npu-main` directory is unchanged.
`vendor/rram_npu` is a byte-preserving source snapshot of its Python models,
metadata and active architecture specifications, not a replacement model.
Every evaluation records source/snapshot SHA-256 and refuses a changed source.
The existing `Tile_eval/rev4/model/tile_cycles.py` is imported directly and
remains unchanged.

```powershell
python -m unittest discover -s NPU_eval/rev4/tests -v
python NPU_eval/rev4/evaluate.py --batches 1,4,20 --seed 1
```

The evaluator creates a new timestamped `reports/npu-rev4/` directory.
`--output <new-directory>` chooses a destination; existing directories are
rejected. `--buffer-hold N` exposes finite external output-consumer stalls.
Only Python standard-library dependencies are needed.

## What is integrated

- Original tile RRAM request/return queue, 36-cycle same-column occupancy,
  35-cycle PE commit, activation, H quantizer and Y accumulation timing.
- The target architecture's actual Tree/Node/Link cycle simulation for all
  64 leaves, including finite credits, pipeline stages, gearbox and arbitration.
- X FIFO with delayed credit returns and lane-complete operand readiness.
- Slice-dependent H gather/broadcast, replacing the standalone tile's
  synthetic GU+2 loopback and periodic upward credit return.
- Routed/shared expert grouping at R≤4; one final Y drain per token after
  accumulation across all experts; two egress buffer reservations.
- Recomputed rev4 image capacity: packed-scale image sizes from the old
  architecture model are not interchangeable with rev4 scale-first records.

## Scope agreed for this evaluation

All 23 frozen presets × batch 1/4/20. Preserve native rev4; reject other
geometries/activation modes rather than extend the tile or invent latencies.
Only DeepSeek-V4.1-Flash meets the current contract. The remaining 22 presets
have explicit reasons and null latency in every batch row.

Results are **cycle-stepped timing-model results for a conservative serial
pass schedule**, with resident weights/inputs/contexts, not the original
software-pipelined schedule or a whole-chip RTL cycle-exact proof. The tile
model's documented approximations remain. Hardware image compilation,
numerical 64-tile validation, GPU attention and host PCIe/DMA are outside this
experiment. Full-model TPOT is unknown, never inferred from profiler timing.

Initial results: [REPORT.md](../../reports/npu-rev4/20261102-native-serial-b1-b4-b20/REPORT.md)
(from this directory, use the repository's reports/npu-rev4 entry).
