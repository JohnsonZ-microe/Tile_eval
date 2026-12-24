# Eight existing-GU Linear mappings

Current evidence: [qualification](evidence/qualification.json) and
[qualified replay](evidence/verilator-qualified/manifest.json). All eight
operators have mapped command/layout/collection programs; 12 mapping tests and
13 supplementary full-Tile cases pass (110 phits, 26 phases, 13 bank reuses).
At B=1 the testbench measures 10,748 local cycles per representative pass from
GU command to reusable resources, including cleanup; it excludes preload/CTX
and real Host/tree delays. VCS, whole-chip and model-quality qualification are
still pending. Intermediate replay evidence retains its original source bytes.

Developer entry: `mapping.py` builds storage/communication plans, full scale-first
weight words and a legal external-port command sequence; `collect()` validates
source/tag/last/padding and assembles all 64 Tile outputs. `quantize_input()` and
`quantize_weights()` expose the explicit converted-format numerical contract.
Only the eight listed DeepSeek-V4.1-Flash operators are admitted, with K <= 5120,
no bias, existing format 2 and BF16 output. `sources/` pins config and implementation
as data, never imported or executed. `indexer.wk` is present on four layers.

No RTL, hardware opcode, frozen source ledger or current model API is modified.
All development and validation programs remain in this canonical Rev5 study.
The report output belongs in the separate research workspace.

## Execution contract

- Preconditions: quiescent Tile, no vector lease or other command; H bank 0 free,
  Y bank 0 slots 0..3 reserved and invalid. No reset is used between projections.
- Zero gate matrix, identity ACT tuple, BIAS_EN=0 and route weights +1 produce
  BF16_RNE(up + 0). The existing FP32 +0 normalizes negative zero.
- GU exports H but retains H ownership. A zero-weight D consumes 72 zero H
  broadcasts per token to retire the bank. All segments share the same zero-D
  physical range [3000,4494), using D CMD.base=0.
- After D sync1, wait 2048 local cycles for YACC commit. DRAIN count=1 and
  last_seg=1 discards one zero Y phit per token and clears the scratch slot.
  Wait each output last; allow 8 final local cycles before reuse.
- Command files use `F` for actual 512+32-bit down packets. `S` waits the next
  sync1, `T n` waits n local clocks, `U` waits the next Y packet, `Q` performs the
  final eight-cycle fence. These are host interpreter actions, not new opcodes.
  The testbench observes private state only to assert legality; it never drives
  traffic from private state or forces DUT state.
- A plan maps global unsharded logical matrices. Grouped `wo_a` is eight
  independent 4096 x 1024 GEMVs, not one cross-group dense multiply.
- Residency budgets are explicit. Default 8192 words follows the current Tile
  simulation parameter. It is not the product's per-Tile RRAM capacity; the
  21-bit address field also does not establish physical capacity. Bigger logical
  matrices are placed in independent 64-Tile chip groups under the chosen budget.

## Reproduction

From `Arch_UPGRADE/rev5`:

```text
python -B -m unittest discover -s studies/gu_linear_mapping -p test_mapping.py -v
python -B studies/gu_linear_mapping/audit.py --operators all --rram-words 8192 --out <new-report-dir>
python -B studies/gu_linear_mapping/generate.py --out <new-vectors-dir>
```

Run on a **Linux-local complete source snapshot** (including this study), under
Products, in an existing configured simulator environment:

```text
python -B studies/gu_linear_mapping/run_rtl.py --tool vcs --out <new-local-result-dir>
python -B studies/gu_linear_mapping/run_rtl.py --tool verilator --out <another-new-local-result-dir>
```

The runner supports `--export <new-evidence-dir>` and copies evidence before exit.
The study bench is an independent entry; the old main `launch_vcs.csh` does not
automatically include it. Never compile on Dropbox/tsclient. Existing VCS PASS
does not qualify this new mapping. Use `audit.py --rtl-evidence <evidence-dir>`
to check exact source/stimulus hashes, coverage and critical-path conservation.

## Qualification boundaries

The matrix weights are synthetic, nonzero, and source-shape-correct. Thirteen
full-Tile cases cover all eight operators, first/last groups and segments,
partial N tails, two CTXs, 1..4 tokens, backpressure, D relocation and bank reuse.
Representative logical Tile weight windows run on physical Tile0; separate
host tests check every logical output across all 64 source IDs. This is not a
64-Tile hardware simulation or full checkpoint test.

Official FP8/UE8M0 32x32 weights or BF16 GEMM are not natively preserved by
the converted FP8/FP32-scale-per128 adapter. Input quantization and accumulation
order remain material numerical changes. Norm/RoPE/dynamic attention and FP32
model paths remain on A. Full model quality, physical tree/HUB/HDMA integration,
real checkpoint residency, calibrated total cycles, TPOT and speedup remain open.
