# RRAM FFN Chip — Tile Arithmetic Cells (draft v0.2)

Date: 2026-10-07. Companion to `docs/data_bus.md` v0.12 (§9.1–9.5 tile datapath, FSMs, SRAM shapes),
`docs/architecture.md` v0.12 §4.4 (numeric contract) and `docs/chip_arch.md` v0.9 §5.6 (class formats).
v0.2 changes: user decisions of 2026-10-07 — all P5-x accepted as written (§10 is now "Decided choices" with a Status
column); P5-2 option (b) is the contract: each 32-k partial is the exact sum of the exact products with one RNE to FP32
(§3), implemented in `model/stored_word.py` `dot_exact`/`fp32_rne` and used by `model/numeric_check.py`.
v0.1: first interface contract for every tile arithmetic cell (plan_rtl_readiness Phase 5, G20).

Scope: the cell boundary only — ports, widths, latency parameters, throughput and the bit-accurate reference. A fake SV model
of each cell can be written from its table: the reference functions are short, pure and deterministic, and SystemVerilog
`real`/`$shortrealtobits`/`$exp`/`$tanh` reproduce them bit for bit. Physical multiplier/adder timing is not measured.
Design choices are listed as P5-x in §10 (decided, user 2026-10-07).

## 1. Conventions (all cells)

| Item | Rule | Reason |
|---|---|---|
| FP32 | IEEE 754 binary32, round to nearest even (RNE) on every operation, **subnormals kept (no flush-to-zero)**, overflow → ±inf | The reference `fp32()` (`model/numeric_check.py` line 23) is a binary32 RNE round of each double result, subnormals included |
| "fp32(a op b)" | Exact result rounded once to FP32 | Same as the reference; a fused multiply-add is **not** allowed where the reference rounds twice |
| BF16 cast | RNE: `bits + 0x7FFF + bits[16]`, then truncate (`bf16()`, line 27; equal to `reference_bf16()`, line 33) | One cast cell (§8) everywhere |
| Element packing | Element i of width w at word bits [i·w, (i+1)·w), little-endian (`model/stored_word.py` header, P3-1) | Same as the bus layouts |
| Decoded operand | Every weight/activation code decodes **exactly** to a BF16 bit pattern (§2) | E2M1, E4M3 (incl. subnormals 2^-9), INT4 −8..7 and BF16 are all BF16-representable; no rounding at decode |
| Products | Weight × activation products are kept exact inside the dot product (§3); they fit FP32 exactly for FP4/FP8/INT4 weights (checked over all code pairs) and for BF16 weights unless they overflow or fall below 2^-126 | 2–8 b × 4 b significands; the reference uses exact rationals (`Fraction`) |
| Out-of-contract values | E4M3 code 0x7F/0xFF, UE8M0 0xFF, FP32 overflow: the reference raises (`ValueError`/`OverflowError`); the cells follow §9 and set `ERR_STATUS.NUMERIC` | P5-5 |
| Clock | All cells on `core_clk`, fully pipelined, `in_valid`/`out_valid` with no backpressure (lockstep: any stall is common, data_bus §9.1) | Lockstep forbids per-tile stalls |

## 2. Decode cell (`dec`)

One instance decodes a 1024 b RRAM word per cycle; scale words go through the same cell to the scale-hold registers.

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid` | in | 1 | Word consumed this cycle (phase executor STREAM) |
| `in_word` | in | 1024 | RRAM word |
| `in_kind` | in | 2 | 0 weight, 1 scale, 2 bias (bias words bypass decode to the bias context, data_bus §4.6) |
| `wfmt` | in | 3 | `WFMT` enum: 0 fp4, 1 fp8, 2 fp8-f32, 3 fp8-bf16, 4 int4, 5 bf16 (chip_arch §5.6.1, `stored_word.WFMT_ENUM`) |
| `out_valid` | out | 1 | `DEC_LAT` after `in_valid` |
| `out_w` | out | 256 × 16 | Decoded weights as BF16 codes; element index = col·32 + k (cols per word: 8 fp4/int4, 4 fp8*, 2 bf16); unused elements 0 |
| `out_ncols` | out | 4 | 8 / 4 / 2 |
| `out_s` | out | 128 × 32 | Decoded scale entries: UE8M0 → 8 b exponent (zero-extended), BF16 → 16 b code, FP32 → 32 b; 128 / 64 / 32 entries per word |
| `err_nan` | out | 1 | E4M3 0x7F/0xFF or UE8M0 0xFF seen in this word → `ERR_STATUS.NUMERIC` |

| Parameter | Default | Note |
|---|---:|---|
| `DEC_LAT` | 1 | Part of the consume→RF path (§9) |

| Code | Decode (reference: `stored_word.py` lines 71–102) |
|---|---|
| E2M1 (4 b) | s = b3, e = b2:1, m = b0; e = 0 → m·0.5, else (1 + m/2)·2^(e−1); sign applied |
| E4M3 (8 b) | s = b7, e = b6:3, m = b2:0; e = 0 → m·2^-9, else (1 + m/8)·2^(e−7); e = 15, m = 7 is NaN (§9) |
| INT4 (4 b) | Two's complement −8..7 |
| BF16 (16 b) | Bit pattern unchanged (`code << 16` as FP32) |
| UE8M0 (8 b) | 2^(code−127); 0xFF is NaN (§9). The cell passes the exponent, not the value |

Throughput: 1 word/cycle = 256 FP4/INT4, 128 FP8 or 64 BF16 weights, or 128 UE8M0 / 64 BF16 / 32 FP32 scales.

## 3. MAC lane — 32-element dot product (`dot32`)

The MAC array is `DOT_UNITS` = 8 columns × R = 32 units per tile (256 weight lanes × R, architecture §4). Unit (col, lane)
computes one 32-k partial for one column and one token. FP8 words use 16 units, BF16 words 8.

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid` | in | 1 | Decoded word valid |
| `w[32]` | in | 32 × 16 | Decoded weights (BF16 codes) of this column, k = 0..31 |
| `a[32]` | in | 32 × 8 | E4M3 activation codes of this token's 32-k block (x operand staging or h bank row) |
| `tag` | in | `TAG_W` | {phase, sweep, k-block, column, lane} carried to the RF (data_bus §9.1) |
| `out_valid`, `out_p`, `out_tag` | out | 1, 32, `TAG_W` | FP32 partial, `DOT_LAT` later |

| Parameter | Default | Note |
|---|---:|---|
| `DOT_LAT` | 2 | §9 split of `MAC_DRAIN` |

Reference (P5-2(b), user 2026-10-07; `stored_word.dot_exact`/`fp32_rne`, lines 355–382, used by `stream_project`, line 316,
and `numeric_check.scaled_projection`, line 116):

```
p = RNE_fp32( Σ_{k=0..31} w[k] · a[k] )      # exact products, exact sum, ONE round to nearest even
                                             # exact zero → +0.0; tiny results keep subnormals; overflow → ±inf
```

The result is independent of summation order, so the RTL may use any adder tree, provided it is exact up to the final
rounding: e.g. align the 32 products to a fixed-point accumulator wide enough for the format's product exponent range
(FP8/FP4/INT4 × E4M3: every product is an integer multiple of 2^-18 with magnitude ≤ 448² < 2^18, so the 32-term sum is
< 2^23 and a 42-bit two's-complement accumulator is exact; BF16 weights need a wider accumulator or an exact
sticky-bit adder), then normalize and round once.
Padded k (beyond the matrix k) carries activation 0.0 with scale 1.0. Throughput: 1 partial/unit/cycle. The fake model can
compute the sum in a wide integer (or SV `real` only where it is provably exact) and round once.

## 4. Scale-apply cell (`sclap`)

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid`, `p`, `tag` | in | 1, 32, `TAG_W` | Partial from `dot32` |
| `a_scale_e` | in | 8 | UE8M0 activation scale of this token's 32-k block (x XS flit or h scale flops) |
| `sfmt` | in | 2 | `SFMT`: 0 ue8m0, 1 bf16, 2 fp32, 3 none |
| `w_scale` | in | 32 | Retained weight scale for (k-block, column): UE8M0 exponent, BF16 code or FP32 (scale-hold registers; 128-k scales reused for 4 k-blocks) |
| `out_valid`, `out_q`, `out_tag` | out | 1, 32, `TAG_W` | Scaled partial, `SCALE_LAT` later |

| Parameter | Default |
|---|---:|
| `SCALE_LAT` | 1 |

Reference (`stream_project`, lines 339–345):

| `sfmt` | Operation |
|---|---|
| ue8m0 | `q = fp32(p · 2^(ea−127) · 2^(ew−127))`: one rounding; an exponent add of (ea + ew − 254), exponent range −254..254, with RNE into subnormals and overflow to ±inf |
| bf16 / fp32 | `q = fp32(fp32(p · 2^(ea−127)) · W)`: two roundings, W = BF16-widened or FP32 scale |
| none (bf16 weights) | `q = fp32(p · 2^(ea−127))` |

Throughput: `DOT_UNITS` partials/cycle.

## 5. ACT / SwiGLU cell (`act`)

`ACT_LANES` = 36 × R = 144 identical lanes per tile (I_v ≤ 2304 → C_I ≤ 36 columns, data_bus §9.2). At GU DONE all C_I × n_tok
(g, u) pairs enter in one cycle; the BF16 results are ready for the H_UP launcher `ACT_LAT` cycles later.

| Port (per lane) | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid` | in | 1 | GU DONE |
| `g`, `u` | in | 32, 32 | Final RF FP32 gate/up sums |
| `gb`, `ub` | in | 16, 16 | BF16 gate/up bias from the phase bias context (0 when `BIAS_EN` = 0) |
| `w` | in | 16 | BF16 routing / shared-gate weight of the lane (1.0 when none) |
| `wplace_h` | in | 1 | `WPLACE` = h |
| `alpha`, `g_lo`, `g_hi`, `u_lo`, `u_hi`, `u_off`, `beta_g`, `beta_u` | in | 8 × 32 | FP32 class ACT registers (disabled clamp = ∓inf; beta 0 bypasses softclip) |
| `out_valid`, `h` | out | 1, 16 | BF16 h for the bus |

| Parameter | Default | Note |
|---|---:|---|
| `ACT_LAT` | 4 | = `Pipeline.activation` (`model/pass_sched_sim.py` line 35); internal stage split is free |

Reference (`numeric_check.tile_visit` lines 168–174 and `activation`, lines 93–107):

```
g1 = bf16(fp32(g + gb));  u1 = bf16(fp32(u + ub))                 # GU bias, BF16 boundary (data_bus §9.2)
sc(x, b) = b ? fp32(b * fp32(tanh(fp32(x / b)))) : x               # tanh in double, then FP32
g2 = sc(min(max(g1, g_lo), g_hi), beta_g)
u2 = fp32(sc(min(max(u1, u_lo), u_hi), beta_u) + u_off)
z  = fp32(alpha * g2)
s  = z >= 0 ? fp32(1 / (1 + exp(-z))) : fp32(exp(z) / (1 + exp(z)))   # double, then FP32
v  = fp32(fp32(g2 * s) * u2)
h  = wplace_h ? bf16(fp32(w * v)) : bf16(v)
```

Throughput: one (g, u) pair per lane per GU phase (pipelined: 1/lane/cycle). The fake model evaluates `tanh`/`exp` in SV
`real` (double) exactly as above. The real cell's transcendental accuracy is P5-3 (2 FP32 ULP, user 2026-10-07); data_bus §9.2's `tanh = 2·sigmoid(2z) − 1`
reuse is an implementation option that is not bit-equal to the reference.

## 6. h quantizer cell (`hquant`)

One per tile, on the H flit input (data_bus §9.4 quantizer writer).

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid` | in | 1 | H flit accepted |
| `in_h` | in | 32 × 16 | BF16 h[0..31] (Layout H; indices ≥ I_v are 0) |
| `in_tag` | in | 13 | {bank 1, lane 2, idx 10} for the h data write |
| `out_valid` | out | 1 | `QUANT_LAT` after `in_valid` |
| `out_q` | out | 32 × 8 | E4M3 codes → h data row `idx`, lane write enable |
| `out_se` | out | 8 | UE8M0 scale code → h scale flops |
| `out_tag`, `err_nonfinite` | out | 13, 1 | — ; `err_nonfinite` → `ERR_STATUS.NUMERIC` (P5-5) |

| Parameter | Default | Note |
|---|---:|---|
| `QUANT_LAT` | 4 | = `Pipeline.quantizer` (line 36); architecture §4.4 "32 BF16 values/cycle, about 4 cycles" |

Reference (`numeric_check.quantize`, lines 75–90; `e4m3`, line 51 = `reference_e4m3`, line 57):

```
amax  = max(max_j |h[j]|, fp32(1e-4))
ratio = fp32(amax / 448);  (m, e) = frexp(ratio);  e -= (m == 0.5)     # e = ceil(log2(ratio))
q[j]  = E4M3(fp32(h[j] / 2^e))   # nearest of codes 0..0x7E, tie → even code, |x| > 448 → 448, sign copied (−0 → 0x80)
se    = e + 127
```

Divider-free equivalent (checked against the reference for every finite non-negative BF16: 0 mismatches, e ∈ [−22, 120]):
with A = max(amax, fp32(1e-4)) = 1.f · 2^E, `e = E − 8` if f ≤ 0.75 (A ≤ 1.75·2^E, i.e. 448·2^e ≥ A) else `E − 7`. So
`se` ∈ [105, 247] and never reaches the UE8M0 NaN code. `h[j] / 2^e` is an exponent subtract (values below 2^-10 become 0
after E4M3 rounding, so FP32 underflow is invisible). Throughput: 32 values (one flit) per cycle.

## 7. FP32 combine cell (`fcomb`)

Two uses of one FP32 add/multiply cell type: the final-RF accumulate (every scaled partial) and the D epilogue + y write.

**7a. Final-RF accumulate** (`DOT_UNITS` instances)

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid`, `q`, `tag` | in | 1, 32, `TAG_W` | Scaled partial |
| `rf_rd` | in | 32 | Current RF entry {column, lane} (+0.0 on the first k-block of a GU/D sweep) |
| `rf_wr_en`, `rf_wr` | out | 1, 32 | `RFADD_LAT` later |

Reference: `total[col] = fp32(total[col] + q)` in stream (k-block) order (`stream_project`, line 347). Forwarding resolves
back-to-back updates of one entry (data_bus §9.1).

| Parameter | Default |
|---|---:|
| `RFADD_LAT` | 1 |

**7b. D epilogue and y write** (commit buffer, data_bus §9.5 P3-11: one 8-word y row per cycle)

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `in_valid` | in | 1 | Commit-buffer row step |
| `d[8]` | in | 8 × 32 | Final RF D sums for 8 columns of one lane |
| `b[8]` | in | 8 × 16 | BF16 down bias (D bias context); forced +0.0 unless CMD `first` = 1 |
| `w` | in | 16 | BF16 lane weight (1.0 when none) |
| `wplace_h`, `vacc` | in | 1, 1 | Class mode bits (`WPLACE`, `VACC_FP32`) |
| `vsnap` | in | 1 | `V_snap[lane]`: 0 write, 1 add |
| `y_old[8]` | in | 8 × 32 | y row read (`tile_y_lat`) |
| `wen[8]`, `y_new[8]` | out | 8, 8 × 32 | y row write, word enables for the columns of the run |

| Parameter | Default | Note |
|---|---:|---|
| `EPI_LAT` | 1 | Bias/weight/cast stage, applied when the commit buffer is loaded (P5-1) |
| `YADD_LAT` | 1 | y read data → write; the y read itself is `tile_y_lat` = 1 (line 42) |

Reference (`numeric_check.tile_visit`, lines 176–186), per column:

```
h placement: v = fp32(d + fp32(w * b));  t = vacc ? v : bf16(v)
y placement: v = fp32(d + b);             t = fp32(w * (vacc ? v : bf16(v)))
y_new = vsnap ? fp32(y_old + t) : fp32(+0.0 + t)                   # −0 becomes +0 (P5-4)
```

The adds always execute (b = +0.0 when not first), so signed-zero results match the reference. Throughput: 8 columns of one
lane per cycle.

## 8. BF16 cast cell (`bf16c`)

| Port | Dir | Width | Meaning |
|---|---|---:|---|
| `x` | in | 32 | FP32 |
| `y` | out | 16 | BF16 code = (`x_bits` + 0x7FFF + `x_bits[16]`)[31:16] |

| Parameter | Default | Note |
|---|---:|---|
| `CAST_LAT` | 0 | Combinational; inside the latency of the stage that uses it |

Instances: GU bias boundary and h output (§5), D epilogue with `VACC_FP32` = 0 (§7b), BF16 Y_UP output (`PARTIAL_Y_FMT` /
output cast on the Y read path, within `tile_y_lat`). Reference: `bf16()` line 27. ±inf stay ±inf; finite values above the
largest BF16 round to ±inf (RNE); NaN inputs stay NaN (reference undefined, §9).

## 9. Latency budget and numeric errors

| Model parameter (`Pipeline`, `model/pass_sched_sim.py` lines 33–42) | Value | Cell composition (P5-1) |
|---|---:|---|
| `rram_lat` | 1 | RRAM read port; range 1..min(4, `mac_fill`) (data_bus §4.5) |
| `mac_fill` | 4 | START → first word consumed: RRAM return + word register; must be ≥ `RRAM_LAT` |
| `mac_drain` | 4 | Last word consumed → final RF valid is `1 + mac_drain` = 5 = `DEC_LAT` 1 + `DOT_LAT` 2 + `SCALE_LAT` 1 + `RFADD_LAT` 1 |
| `activation` | 4 | `ACT_LAT` (§5) |
| `quantizer` | 4 | `QUANT_LAT` (§6) |
| `tile_y_lat` | 1 | y read; BF16 cast combinational |
| (not modelled) | — | D commit: `EPI_LAT` + `YADD_LAT` per row, overlapping the next phase (data_bus §9.5, P3-11) |

A cell implementation may re-split stages only if each modelled sum stays equal; changing a sum means re-running
`python3 model/pass_sched_sim.py --check` with the new `Pipeline` value.

| Condition | Cell behaviour | Flag |
|---|---|---|
| E4M3 weight/activation code 0x7F/0xFF | Decodes to +0.0 | `ERR_STATUS.NUMERIC` |
| UE8M0 0xFF (weight scale) | Treated as code 127 (×1) | `ERR_STATUS.NUMERIC` |
| FP32 overflow / inf / NaN inside a datapath | IEEE propagation (no clamp) | None (visible in the output) |
| Non-finite h at the quantizer | Block scale code 247; ±inf → ±448, NaN → 0 | `ERR_STATUS.NUMERIC` |

## 10. Decided choices (user 2026-10-07)

The user accepted every row as written on 2026-10-07; P5-2 takes option (b).

| ID | Choice | Recommendation | Reason | Status |
|---|---|---|---|---|
| P5-1 | Latency split `DEC_LAT` 1 + `DOT_LAT` 2 + `SCALE_LAT` 1 + `RFADD_LAT` 1 = 1 + `MAC_DRAIN`; `MAC_FILL` ≥ `RRAM_LAT`; `ACT_LAT` 4, `QUANT_LAT` 4 with free internal split; `EPI_LAT` 1, `YADD_LAT` 1; BF16 cast combinational | Accept; revisit after synthesis | Matches the model's `Pipeline` sums so no model number changes | Accepted |
| P5-2 | 32-k dot product order: reference = sequential FP32 in k order. Real RTL would use an adder tree. Options: (a) keep the reference and build a sequential-equivalent cell, (b) change the reference to an exact sum of the (exact) products with one RNE to FP32, (c) define a fixed tree order in the reference | (b), with a `numeric_check.py` update | All products are exact, so (b) costs a wide fixed-point adder and gives order-independent results; (a) is impractical at 1 word/cycle | Accepted: option (b) |
| P5-3 | ACT transcendental accuracy: reference is double `exp`/`tanh` then FP32. Acceptance: real cell's `s` and softclip `tanh` within 2 FP32 ULP; h compared after the BF16 cast, allowing a 1-BF16-ULP difference only where the reference FP32 value is within 2 FP32 ULP of a BF16 rounding boundary | Accept | Bit-exact `exp` is too costly; the fake model is still bit-exact | Accepted |
| P5-4 | The V_snap = 0 y write stores `+0.0 + t` (normalizes −0) | Accept | Matches the reference's `y = fp32(0.0 + term)` | Accepted |
| P5-5 | Out-of-contract codes (E4M3 NaN, UE8M0 0xFF, non-finite h) decode/quantize to fixed values and set `ERR_STATUS.NUMERIC`; FP32 overflow propagates IEEE | Accept | The reference raises; hardware must stay deterministic and lockstep, and the ALARM path reports it | Accepted |
| P5-6 | Subnormals kept, no FTZ, in all FP32 cells | Accept | The reference keeps them; FTZ would break bit equality for small values | Accepted |
| P5-7 | Quantizer exponent by mantissa compare (f ≤ 0.75) instead of a divide | Accept | Checked equal to the reference for every finite BF16 | Accepted |
