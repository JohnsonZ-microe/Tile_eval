# ACT-FIXED-ROM-1: Rev5 programmable activation

The two existing CTX W8..W15 words are `alpha, g_lo, g_hi, u_lo, u_hi,
u_off, beta_g, beta_u`. They remain at CTX0 0x120..0x13c and CTX1
0x1a0..0x1bc. No loader registers, writable lookup tables, or new external
ports are introduced. Alpha/offset must be finite; betas finite and >=0
(either signed zero bypasses). Bounds may be infinite, but not NaN or
reversed. Invalid settings reject CMD with CMD_ILLEGAL; any active slot
blocks writes to either CTX with CTX_BUSY.

## Numerical contract

Bias additions always execute in FP32, followed by BF16 RNE and widening.
FP32 clamps produce qg/qu without re-quantizing the clamp values. Sigmoid
uses BF16_RNE(FP32(alpha*qg)). Soft(x,beta) bypasses for zero beta; otherwise
it is FP32(beta * tanh_ROM(BF16_RNE(FP32(x/beta)))). Up offset zero bypasses;
otherwise a separate FP32 addition follows softclip. Three separately rounded
FP32 products compute gate_soft*sigmoid, then *up_adjusted, then *weight;
the output is BF16 RNE. No FMA or pre-rounded reciprocal multiplication.
Special values and subnormals retain the ACT IEEE behavior, independent of
the finite-only Norm contract. NaN nonlinear results are canonical.

| Preset | alpha | gate bounds | up bounds | offset | beta_g/beta_u |
|---|---:|---|---|---:|---|
| SwiGLU | 1 | unbounded | unbounded | 0 | 0/0 |
| legacy clamp10 | 1 | -inf..10 | -10..10 | 0 | 0/0 |
| gpt-oss / MiniMax-M3 OAI | 1.702 | -inf..7 | -7..7 | 1 | 0/0 |
| Kimi K3 SiTU | 1 | unbounded | unbounded | 0 | 4/25 |

SiTU sigmoid uses qg, not beta_g*tanh(qg/beta_g). OAI adds 1 after up
clipping. New nonlinear-input BF16 rounding is intentional: this contract
does not promise FP32 model-kernel identity. GELU and FFN geometry changes
are outside this revision.

## Pipeline and storage

The exact legacy parameter tuple selects the 24-cycle path. Every other
legal tuple uses 64 cycles. Both accept four lanes every cycle (II=1).
Configuration is fixed throughout a batch and changes only after drain;
weights and biases are captured per input. Reset flushes all valid pipelines.
The scheduler already collects all 36 ACT outputs before HUP/retirement.

Cycle positions below are zero-based from the input capture edge:

| Event | Legacy | General |
|---|---:|---:|
| bias result / clamp | 7 / 8 | 7 / 8 |
| sigmoid address / response | 9 / 10 | 13 / 14 |
| divide result / tanh address / response | bypass | 37 / 38 / 39 |
| beta-scale result / offset result | bypass | 43 / 50 |
| tail multiply input edges | 11,15,19 | 51,55,59 |
| output edge (latency in cycles) | 23 (24) | 63 (64) |

Each FP32 divider has 29 registered stages: capture, decode, normalize/setup,
24 quotient-bit stages, RNE pack using remainder sticky, output. There are
eight dividers, 24 multipliers, and 12 adders in ACT. YACC remains 8/16/two banks.

The original sigmoid table is unchanged: 65536x32 bits = 256 KiB per lane;
four independent readers use 1 MiB total. Two CTX do not duplicate ROMs.
Tanh stores only positive BF16 codes 0x3980..0x417f: 2048x32 bits = 8 KiB.
Odd symmetry restores the sign; |x|<2^-12 returns x, |x|>=16 returns +/-1,
and NaN is handled separately. These bypasses preserve FP32-rounded tanh
for BF16 inputs, including signed zero. Gate and up require two readers per
lane: eight copies total 64 KiB. Total logical ACT ROM is 1,114,112 bytes;
no ACT table SRAM is added. Macro peripheral area/timing are not qualified.

## Reproduction and evidence

Generate/check with `tools/derive_sv.py`, `tools/gen_tanh_rom.py`, and
`tools/gen_activation_bench.py` (each supports `--check`). Generate stimuli
with `tools/gen_activation_vectors.py` and `tools/gen_activation_tile.py`.
The independent oracle uses exact rational FP32 primitives and evaluates
nonlinear functions without reading DUT tables. The ROM generator checks
100-digit references. `tools/evaluate_activation_precision.py` reports
sampled error against FP32-input nonlinear functions; this is not model accuracy.

`validation/activation-v1/inputs.json` is the new immutable replay input
ledger once published. Historical migration/source ledgers stay unchanged.
`tools/frozen_inputs.py` rejects changed or added sources/stimuli. The VCS
runner's `all` suite includes ACT units, full Tile activation/control replay,
three vector Tile indices, and the legacy STEP shadow. Both ROM paths are
passed explicitly. Python 3.6 frozen replay needs no NumPy/mpmath/pyslang.

Supplementary Verilator replay uses `scripts/run_verilator.py --suite all
--outdir /local/Products/new-run`. Products must be on Linux local storage.
VCS PASS, supplementary simulation, static/model checks, and PPA are separate
qualifications. Current recorded results are in `validation/activation-v1/evidence`.

### Issuer writeback portability

The derived scheduler computes the terminal `valid=0` in its local next-state
struct before a single issuer writeback. This preserves the original
nonblocking-assignment priority while avoiding mixed whole-struct/field
updates. Verilator 5.032 on the original pattern was observed issuing D
k-block 73 beyond the 72-block bound; the frozen baseline is not edited.
The ACT valid pipeline also discards legacy tags after its 24-cycle drain,
so a subsequent general batch cannot interpret old tags as 64-cycle work.
