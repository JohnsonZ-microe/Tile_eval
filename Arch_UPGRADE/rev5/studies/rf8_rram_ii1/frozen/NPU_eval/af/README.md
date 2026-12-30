# AF composition

This is a **conditional scheduling prediction**, not AF hardware measurement.
See `docs/specs/af-composition.md` for the frozen partition and evidence contract.

## Current status

See [AF current status](../../docs/AF_CURRENT_STATUS.md) for the active snapshot, latest archived goal-state, remaining identity inventory, Dense runtime preparation and RTL calibration. The document and `#/afd/status` are generated together by `npm run af:status:refresh`; `npm run af:status:check` verifies them without writing.

The current [semantic repair execution report](../../reports/af-composition/20261216-semantic-adapter-repair-v1/README.md) separates implemented candidates, CPU diagnostics and unresolved full qualification.

## Historical implementation notes — 2026-11-02

The evidence, reproduction and acquisition notes below describe the initial stage. They are preserved for provenance; use the current-status entry to determine later evidence and qualifications.

### Evidence at that time

207 model/batch/context cases have NPU + shared PCIe transport simulations.
No matching independent GPU-layer measurements are available yet. The existing
GPU operator diagnostics are Qwen3.5-9B, outside the 23-model preset set. The
2026-11-02 preflight found H100 at 99% utilization with other jobs. No competing
GPU experiment was started. All complete AF TPOTs/speedups remain absent.

## Reproduce

```powershell
python -m unittest discover -s NPU_eval/af/tests -v
python NPU_eval/af/evaluate.py --preflight reports/af-composition/preflight-20261102/preflight.json --output reports/af-composition/NEW_UNIQUE_RUN
python tools/export-af-dashboard.py --source reports/af-composition/NEW_UNIQUE_RUN
```

`--gpu-evidence PATH` imports independent measurements only when their binding
matches exactly. Supplied invalid or unmatched records fail, rather than silently
falling back to estimates. Source hashes and all assumptions are preserved.

## GPU acquisition

`collect_gpu.py --preflight` inventories local configs and GPU occupancy without
creating a CUDA context. `--measure --output NEW_DIRECTORY` is the local-checkpoint
full-wall runner, defaulting to Qwen3.5-35B-A3B; it never downloads weights and
refuses busy GPUs. This GPU path is prepared but has not run on the occupied H100.
It uses actual greedy routing; its results require route capture and a new NPU
replay before joining to an AF prediction. Do not relabel them synthetic-route data.

`measure_layers.py --jobs measurement-jobs.json --model MODEL --adapter REVIEWED.py
--output NEW_DIRECTORY` runs an explicit model-specific adapter over all 128 actual
context positions, one warmup and five measured repeats. The adapter interface is
documented in its module docstring. No production model adapters are currently
validated: generic attention-family guesses are deliberately not provided. Source
configs, GPU implementation, routing and conversion semantics must be checked when
adding one. A matching adapter is needed in addition to GPU availability.

Remaining work to obtain actual numerical speedups: implement/review model adapters,
acquire isolated GPU measurements, capture actual routes for whole-model validation,
replay NPU with those routes, then create a new composition snapshot. The current
collector and UI do not imply those experiments have completed.
