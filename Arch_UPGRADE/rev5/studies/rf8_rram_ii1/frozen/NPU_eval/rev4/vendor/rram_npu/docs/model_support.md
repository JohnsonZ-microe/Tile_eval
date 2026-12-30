# Model Support — Generic FFN/MoE Mapping (draft v0.9)

Date: 2026-10-07 (v0.1 2026-10-02).

v0.9 changes: MAC cell partial = exact sum + one RNE (P5-2(b), user 2026-10-07); companion versions.

Companions: architecture v0.12, chip_arch v0.9, data_bus v0.12, firmware_arch v0.3, arith_cells v0.2.
Prior change notes: [model_support_history.md](model_support_history.md).

Model presets: `model/models.json`. Every entry carries a `source` field (HF repo plus commit sha), and fields that were not
checked are marked `UNVERIFIED`.
Final numbers come from `python3 model/model_fit.py --uniform-formats native,fp4,fp8 --matrix
--comparison-budget-multiplier 1.25 --shared-comparison --trials 200` (full settings and latency scope in §5).
Single-model class overrides use `--wdtype`, `--shared-wdtype` and `--dense-wdtype`; `--wdtype` names routed storage only.
An absent class has no format. `ffn_perf.py` gives FFN-only estimates; `model_fit.py` adds the admitted visit/host-DMA costs.

## 1. Scope

- **Goal.** The chip should run the FFN/MoE layers of popular open MoE models, not only DeepSeek-V4.1-Flash. The survey covers
  GLM, Qwen, DeepSeek, Kimi, MiniMax and gpt-oss.
- **User assumption (2026-10-02).** The floating-point arithmetic cell supports several float types: weight formats, scale
  formats and their combinations.
- **Unchanged.** The chip is still FFN-only. The GPU still runs attention, the router, norms, residual and mHC stream mixing, and
  any latent-MoE projection.
- **Fixed decisions.** §7 links the retained proposal record. The user decided all of them on 2026-10-03 (M6–M11). The other
  specs (`architecture.md` v0.10, `data_bus.md` v0.9, `chip_arch.md` v0.6) now carry M6–M24.
- **Status of each feature:**
  - **Supported by the v0.4 datapath:** striping, padding, virtual experts (§4.2), and the routing header for top-k ≤ 6.
  - **Needs the generic cell:** the formats and activations in §3. That cell is assumed, not yet specified at RTL level.
  - **Specified generic support:** six per-class weight formats, configurable activation and bias, virtual experts, contiguous
    visits/chip, within-layer EP and the M12 routed/shared visits. No RTL is implemented.
  - **Deployment controls:** BF16/FP32 EP partials, minimum-chip/extra-chip packing and 64/128 active visit slots (§4.3).

## 2. Model survey (`model/models.json`)

| Preset | H | I (routed) | E / top-k + shared | MoE layers (+ dense) | Activation | Router (GPU) | Shared gate | Routing weight in reference | Expert bias | Reference weights | Reference activations |
|---|---|---|---|---|---|---|---|---|---|---|---|
| deepseek-v4.1-flash | 5120 | 2304 | 384/6+1 | 40 | SwiGLU clamp 10 | sqrtsoftplus+bias, norm, ×1.5 | — | h | no | FP4 E2M1 + UE8M0/32; shared FP8 + UE8M0 32×32 | FP8 + UE8M0/32 |
| deepseek-v3.2 | 7168 | 2048 | 256/8+1 | 58 + 3 (I 18432) | SwiGLU | sigmoid+bias, group 8/4, norm | — | output | no | FP8 + UE8M0 128×128 | FP8 + UE8M0 1×128 |
| kimi-k2 (K2-Thinking+) | 7168 | 2048 | 384/8+1 | 60 + 1 (I 18432) | SwiGLU | sigmoid+bias, norm | — | output | no | INT4 g32 + BF16; shared BF16 | BF16 |
| kimi-k3 | 7168 (experts 3584) | 3072 | 896/16+2 | 92 + 1 (I 33792) | SiTU-GLU β 4, linear β 25 | sigmoid+bias, norm | — | output | no | MXFP4; shared BF16 | BF16 |
| minimax-m2 | 3072 | 1536 | 256/8+0 | 62 | SwiGLU | sigmoid+bias, norm | — | output | no | FP8 + F32 128×128 | FP8 1×128 (granularity UNVERIFIED) |
| minimax-m3 | 6144 | 3072 | 128/4+1 | 57 + 3 (I 12288) | swigluoai (limit 7, α 1.702; form UNVERIFIED) | sigmoid+bias (UNVERIFIED) | UNVERIFIED | UNVERIFIED | UNVERIFIED | BF16 | BF16 |
| gpt-oss-120b / 20b | 2880 | 2880 | 128/4+0, 32/4+0 | 36 / 24 | gpt-oss GLU (limit 7, α 1.702, up+1, interleaved) | linear+bias, softmax over top-k | — | output | **yes** | MXFP4 | BF16 |
| glm-4.5 (also 4.6, 4.7) | 5120 | 1536 | 160/8+1 | 89 + 3 (I 12288) | SwiGLU | sigmoid+bias, norm | — | output | no | FP8 + F32 per channel | FP8 per token |
| glm-4.5-air | 4096 | 1408 | 128/8+1 | 45 + 1 (I 10944) | SwiGLU | sigmoid+bias, norm | — | output | no | FP8 + F32 per channel | FP8 per token |
| glm-4.7-flash | 2048 | 1536 | 64/4+1 | 46 + 1 (I 10240) | SwiGLU | sigmoid+bias, norm | — | output | no | BF16 | BF16 |
| glm-5 (5.0–5.3) | 6144 | 2048 | 256/8+1 | 75 + 3 (I 12288) | SwiGLU | sigmoid+bias, norm | — | output | no | FP8 + F32 128×128 | FP8 1×128 (UNVERIFIED) |
| glm-5.3-flash | 4096 | 2048 | 288/8+1 | 42 + 3 (I 12288) | SwiGLU clamp 10 | sigmoid+bias, norm | — | output | no | FP8 + F32 128×128 | FP8 1×128 (UNVERIFIED) |
| qwen3-30b-a3b | 2048 | 768 | 128/8+0 | 48 | SwiGLU | softmax, renorm | — | output | no | FP8 + F32 128×128 | FP8 1×128 (UNVERIFIED) |
| qwen3-235b-a22b | 4096 | 1536 | 128/8+0 | 94 | SwiGLU | softmax, renorm | — | output | no | FP8 + F32 128×128 | FP8 1×128 (UNVERIFIED) |
| qwen3-coder-480b | 6144 | 2560 | 160/8+0 | 62 | SwiGLU | softmax, renorm | — | output | no | FP8 + BF16 128×128 | FP8 1×128 (UNVERIFIED) |
| qwen3-next-80b | 2048 | 512 | 512/10+1 | 48 | SwiGLU | softmax, renorm | sigmoid scalar | output | no | FP8 + F32 128×128 | FP8 1×128 (UNVERIFIED) |
| qwen3.5-35b / 122b / 397b | 2048 / 3072 / 4096 | 512 / 1024 / 1024 | 256/8+1, 256/8+1, 512/10+1 | 40 / 48 / 60 | SwiGLU | softmax, renorm | sigmoid scalar | output | no | FP8 + BF16 128×128 | FP8 1×128 (UNVERIFIED) |
| qwen3.8-flash-next | 2560 | 640 | 512/10+1 | 48 | SwiGLU | softmax, renorm | sigmoid scalar | output | no | FP8 + BF16 128×128; shared BF16 | FP8 1×128 (UNVERIFIED) |
| qwen3.8-2.4t | 8192 | 2048 | 512/10+1 | 92 | SwiGLU | softmax, renorm | sigmoid scalar | output | no | FP8 + BF16 128×128; shared BF16 | FP8 1×128 (UNVERIFIED) |
| qwen3-32b (dense) | 5120 | 25600 | dense | 64 dense | SwiGLU | — | — | — | no | FP8 + BF16 128×128 | FP8 1×128 (UNVERIFIED) |

- **What varies across families:** H (2048–8192), I (512–3072), top-k (4–16), dense layers, shared-expert gates, activation
  variants, biases, and the reference formats.
- **What all of them share:**
  - a GPU-side router that reduces to (expert ids, weights) per token;
  - a gated (or GLU-like) FFN with column-separable gate/up and down projections;
  - y accumulation across experts.

  These shared traits are why one striped datapath can serve all of them.
- **Not in the presets:**
  - **Llama 4** multiplies the routing weight into the expert *input*, which is not linear-equivalent (§3.4). Its dims are also
    UNVERIFIED because the config is gated.
  - **Nemotron-3-Ultra** uses non-gated relu² in a latent MoE.
- **MTP layers** (V4.1 has 3, MoE E128 top-3) are draft-model layers for speculative decoding. They are not counted here.

## 3. Generic numeric contract

V4.1 stays the reference contract (`docs/architecture.md` §4.4). The generic contract below keeps its structure and makes
these items configurable per layer class:

| Configurable item | Options |
|---|---|
| Weight format | §3.1 |
| Activation function | §3.2 |
| Bias | §3.3 |
| Routing-weight placement | §3.4 |
| Shared gate | §3.4 |

### 3.1 Stored weight formats (`ffn_perf.WFORMATS`)

- **RRAM word.** One word is 1024 b = 32 k × (32 / w_bits) columns, so 8 columns for FP4, 4 for FP8 and 2 for BF16.
- **Scales.** Each column has one scale per scale block along k. Scale words share the weight address space and precede the
  weight words they cover. They are not a separate scale plane (`chip_arch.md` §6.2a).
  - Stored words per pass = weight words + scale words + bias words. Sweep fill/drain is a timing cost, not image storage.
  - Scale overhead = scale_bits / (block × w_bits).

| `--wdtype` | Weight | Scale / block | bits/weight | Exact for these references |
|---|---|---|---|---|
| `fp4` | E2M1 | UE8M0 / 32 k | 4.25 | V4.1 routed experts; MXFP4 (gpt-oss, Kimi-K3 routed). MXFP4 *is* E2M1 + E8M0 per 32 |
| `fp8` | E4M3 | UE8M0 / 32 k | 8.25 | V4.1 shared expert (32×32 E8M0, replicated per column) |
| `fp8-f32` | E4M3 | FP32 / 128 k | 8.25 | 128×128 FP32 blocks (GLM-5, MiniMax-M2, Qwen3) and per-channel FP32 (GLM-4.x), replicated per column; DeepSeek-V3.2 128×128 UE8M0 is a subset |
| `fp8-bf16` | E4M3 | BF16 / 128 k | 8.125 | Qwen 128×128 BF16-scale releases |
| `int4` | INT4 | BF16 / 32 k | 4.5 | Kimi K2-Thinking+ INT4 g32. **Needs INT4 decode in the MAC cell.** Without it, INT4 values −8..7 are exact in E4M3, so storing them as FP8 with BF16/32 scales costs 8.5 b/weight |
| `bf16` | BF16 | none | 16 | BF16 references (GLM-4.7-Flash, MiniMax-M3, Kimi/Qwen3.8 shared experts) |

- **Quality deviations.** Any conversion to a narrower format than the reference is a per-model quality deviation.
  This covers FP8 → FP4 and BF16 → FP8/FP4. None of these conversions is validated. The V4.1 shared-expert conversion
  proposed in historical item 10 is closed: shared weights now retain their FP8 format (M7).
  The image compiler records the format of every layer class.
- **MAC cell.** It multiplies a {E2M1, E4M3, INT4, BF16} weight by an FP8 E4M3 x, forms each 32-k partial as the exact product sum with one RNE to FP32 (`arith_cells.md` P5-2(b), user 2026-10-07), then accumulates partials in FP32.
  - UE8M0 scale on both sides: exponent add, as in v0.4.
  - BF16 or FP32 weight scale: multiply each activation-scaled 32-k partial by the weight scale before its
    FP32 final-RF add (M18). All four rows of a 128-k block reuse that block's scale. No block-sum bank is
    added. This is equal in real arithmetic to scaling the four-row sum, but FP32 rounding differs. The
    numerical oracle models this order (`python3 model/numeric_check.py`). Tile state is accounted once in
    `data_bus.md` §9.
- **Activations.** The chip keeps one activation format: FP8 E4M3 + UE8M0 per 32 k. x is quantized on the GPU, h in the tile.
  - **Exact** only for the V4.1 reference.
  - **Deviation, finer-grained:** references with FP8 1×128 FP32 scales (DeepSeek-V3.2, GLM, Qwen, MiniMax-M2) use a scale
    that is not a power of 2. Per-32 UE8M0 is finer-grained but rounds differently.
  - **Deviation, narrower than reference:** BF16-activation references (gpt-oss, Kimi). §7 item P4-5 covers a BF16-x mode.

### 3.2 Activation unit (generalizes the V4.1 SwiGLU unit)

GU adds BF16 gate/up bias to the FP32 GEMM sum, rounds to BF16, then promotes that result to FP32 for ACT.
The activation datapath is FP32, per lane:

```
g' = softclip(clamp(g, g_lo, g_hi), β_g)
u' = softclip(clamp(u, u_lo, u_hi), β_u) + u_off
h  = g' · σ(α·g') · u'
h ×= w            (if placement = h)
h  → BF16
```

`softclip(v, β) = β·tanh(v/β)`. It is bypassed when β = 0, and `tanh(z) = 2σ(2z) − 1` reuses the sigmoid.

| Activation | Models | Register values |
|---|---|---|
| SwiGLU | Qwen, GLM, DeepSeek-V3, Kimi-K2, MiniMax-M2 | α = 1, no clamp, u_off = 0 |
| SwiGLU clamp | V4.1, GLM-5.3-Flash | α = 1, g_hi = 10, u = ±10 |
| gpt-oss GLU | gpt-oss, MiniMax-M3 (form UNVERIFIED) | α = 1.702, g_hi = 7, u = ±7, u_off = 1. Interleaved gate/up is a column order the image compiler undoes |
| SiTU-GLU | Kimi-K3 | α = 1, β_g = 4, β_u = 25: `g'=4·tanh(g/4)`, `u'=25·tanh(u/25)`, `h=g'·σ(g')·u'` |
| relu² (non-gated) | Nemotron-3-Ultra (not in presets) | Not covered: GU would carry up columns only. Needs a "no gate" mode; listed, not specified |

- **Assumptions.** One sigmoid (or exp) unit per lane, pipelined, used twice when soft-clip is on. The throughput is the v0.4
  SwiGLU throughput (36 × R lanes per pass). This is an assumption to size in RTL.
- **SiTU parity.** The table follows the selected generic ACT equations with α = 1 and β_g/β_u = 4/25. The earlier expanded
  example used `σ(g)` instead of `σ(g')`. Source/kernel parity remains UNVERIFIED; the selected equation is not a bit-parity claim.

### 3.3 Expert biases (gpt-oss)

- **Gate/up bias.** One BF16 value per GU column, added to the FP32 GU sum before the GU BF16 cast and activation.
- **Down bias.**
  - The reference computes `y += w·(W_d·h + b_d)`.
  - With the weight on h, the tile adds `w·b_d` per output column at the end of D, in virtual expert 0 only.
- **Storage.** 2·⌈I_v/64⌉ + ⌈H/64⌉ BF16 values per tile per virtual expert: 46 + 45 values for gpt-oss.
  They need ⌈2·(46 + 45) / 128⌉ = 2 extra RRAM words per tile per virtual expert for gpt-oss (182 B), in general
  ⌈2·(2·⌈I_v/64⌉ + ⌈H/64⌉) / 128⌉ words.

### 3.4 Routing weight, shared gate, router variants

- **All router variants run on the GPU:** softmax, sigmoid + bias, group-limited, renormalised, route_scale, and softmax over
  the top-k logits. The chip only sees (expert id, weight) per token.
- **Header layout.** Each entry is 4 B: a 16-bit expert id plus a BF16 weight, padded to 32 B.
  - Count routed top-k entries plus one entry only when a shared scalar gate is supplied. All unused entries are invalid.
    A visit with no routed entries still carries a zero-entry 32 B header.
  - Up to 8 entries fit 32 B; 9–16 entries need 64 B; 17 entries need 96 B. Top-k 8 with no shared scalar gate uses 32 B.
  - A token record is `H + H/32 + HEADER_BYTES`. At H = 5120, a 64 B header makes a 5344 B record and reduces B_max to 63.
    The micro-batch header occupies bank control registers, not token-record capacity (`data_bus.md` §8.1).
  - Records are packed without 64 B stride padding. A bank-side 64 B rotator aligns the start of each
    x/scale/header stream; no record straddles banks. This preserves the stated record admission limits.
  - The weight width is an open item. The V4.1 reference weight is FP32, which needs 6 B entries.
- **Shared-expert scalar gate** (Qwen3-Next / 3.5 / 3.8): `sigmoid(w_g·x)` per token, computed on the GPU. It is sent as the
  shared expert's lane weight instead of 1.0, using the same path as a routing weight.
- **Weight placement (accepted M11 mode bit).**
  - **`h`:** multiply in the activation unit before the h BF16 cast. This preserves the V4.1 reference placement.
  - **`y`:** `y_FP32 += w·BF16(D out)`, one FP32 multiply per output column per lane. It matches references that weight the
    output. Per-model parity still depends on activation precision, virtual chunks and the bias/cast rules below.
  - Without the `y` mode, `h` is mathematically equal for bias-free experts, but FP8 h quantization rounds `w·h`, not `h`.
- **Combine and casts.** For virtual chunk c, let h_c be the ACT result before placement/cast, and let `D_c(a)` include
  BF16(a), per-32 FP8/UE8M0 quantization and the FP32 down sum. `delta_c0` is 1 only for the first chunk; b_d is BF16 bias.
  The BF16 record weight w is promoted to FP32.

  | WPLACE | VACC_FP32 = 0 | VACC_FP32 = 1 |
  |---|---|---|
  | h | `y += BF16(D_c(w*h_c) + delta_c0*w*b_d)` | `y += D_c(w*h_c) + delta_c0*w*b_d` |
  | y | `y += w*BF16(D_c(h_c) + delta_c0*b_d)` | `y += w*(D_c(h_c) + delta_c0*b_d)` |

  Bias never bypasses the specified cast. VACC_FP32 = 1 adds directly to the FP32 y bank; it does not create an expert-local
  accumulator. It differs from a reference that rounds the complete expert output to BF16 once. VACC_FP32 = 0 with v > 1
  also has extra per-chunk rounding. v = 1, WPLACE = h, VACC_FP32 = 0 preserves the V4.1 combine/cast order.
- **Input weighting (Llama 4)** is not supported. It would need a different x per (token, expert), which multiplies ingress and
  bus x traffic by top-k.

### 3.5 Latent MoE and residual streams

- **Kimi-K3 latent MoE.** Routed experts run on x projected 7168 → 3584. The two shared experts (fused I 6144) run at the full
  7168.
  - The reference computes `y = up_proj(RMSNorm(Σ_e w_e·E_e(down_proj(x)))) + shared(x)`. So the routed sum cannot be added
    to the shared output on the chip: an RMSNorm and a projection sit between them.
  - **Decision M12 (user 2026-10-03, option C).** Each K3 MoE layer is **two chip visits**, using the M6 multi-visit machinery:
    - **Routed visit:** layer class with H = 3584. Input x_lat (3584 FP8 + scales + 64 B routing header); output y_lat
      (3584 values; BF16/FP32 EP partials selected per visit).
    - **Shared visit:** an always-on dense-like class with H = 7168 and I = 6144 (3 virtual experts of 2048). Input x (7168);
      output y_shared (7168 BF16). It has no routing weights.
    - The GPU does the router (on the full x), the down- and up-projections and the RMSNorm, and adds y_shared.
    - Neither visit needs the other's output: the shared visit needs x, the routed visit needs x_lat. So they can run
      concurrently on different chips.
    - All FFN weights stay in RRAM. Each visit stays within the fixed data_bus buffers under M8 (shared visit B_max 45 at H = 7168).
    - The cost is two link round trips per layer.
    - Rejected options:
      - (A) One visit with two inputs and two outputs: about 30 tokens maximum batch, 168 y columns per tile.
      - (B) Shared experts on the GPU: 367 MB BF16 per layer on the GPU side.
  - Each visit has its own table slot, record/header, B_max and output length. The shared visit retains the **shared**
    weight class; `--shared-wdtype` applies to it. The leading dense layer retains the dense class.
  - `model_fit.py` reports both colocated and disjoint placements. Colocated visits charge both service demands to shared
    chips. Disjoint layer latency is the maximum of routed/shared visits, but shared-pool chip occupancy adds all its visits.
    The per-layer t_other is charged once. GPU projection and RMSNorm time remains unmodelled.
- **mHC and attention residuals** (V4.1, GLM-5.3-Flash, Qwen3.8, Kimi-K3) mix streams on the GPU. The FFN still sees one H
  vector, so the chip is unaffected.

### 3.6 Stored-word golden check

`python3 model/numeric_check.py` (`--json`, field `stored_word`) runs the generic contract from stored RRAM words.
`model/stored_word.py` holds the logical word model: 1024 b words, scale-first layout, virtual-expert records with
bias tail, D sweeps, records/X/XS flits, EP recipes and egress segments. Read latency is a parameter (no pin timing).
Expected values are hand constants unless a row says otherwise.

| Fixture | Covers |
|---|---|
| Word counts | 600 (format, k, columns, phase) cases equal `ffn_perf.matrix_words`; hand layout strings for FP4 1+16 groups and both D sweep boundaries |
| Six formats | One fixture each: raw codes at hand-chosen bit positions, scale-word placement and decoded projection; 18 random cases against a float-domain reference |
| Input branch | H = 80: per-32 UE8M0/E4M3 codes, packed record (115 B), header padding, X/XS flit padding and tile unpack |
| Main path | 2 tiles, FP4, V4.1 order (WPLACE = h, VACC_FP32 = 0, clamp ACT): two experts, FP32 combine, final BF16 (y = 49.25, 292); RRAM_LAT 1 and 4 agree |
| Bias | Two virtual experts at stored addresses, nonzero down bias only in virtual expert 0 (all four modes); plus 4 random modes against `mode_reference` |
| Shared gate | Scalar gate entry as shared lane weight; WPLACE = y vs h give 4.8125 vs 4.875 |
| Wide H | D sweeps 80/20 and 64/36, boundary scale words read once; egress segments and offsets, padding dropped |
| M12 visits | Routed and shared visits on separate chips and regions; shared header with zero entries |
| Two-chip EP | Stride-2 recipes, rank-0 shared ownership (M14), BF16/FP32 partials, GPU FP32 reduction (258 vs 260) |

- **Model conventions not stated elsewhere:** element i of width w at bits [i·w, (i+1)·w), little-endian bytes;
  tile-major GU/h/output columns; the scalar-gate header entry follows the TOPK routed entries.
- **Differences from the upstream reference (listed, not resolved):** BF16 header routing weight (M5); per-chunk BF16
  rounding (VACC_FP32 = 0, v > 1) or no expert BF16 rounding (VACC_FP32 = 1); FP8 quantization of w·h for
  y-weighted references; M18 scale order; per-32 UE8M0 vs 1×128 FP32 activation scales; FP8 vs BF16 activations;
  cross-expert FP32 order follows the hub pass order; MAC FP32 order; BF16 EP partials; M14 shared add on one chip;
  unvalidated format conversion. The full list is in `--json` field `reference_differences`.

## 4. Mapping rules

### 4.1 Striping and padding (unchanged scheme)

- **GU.** k = H, with 2·⌈I_v/64⌉ columns per tile. The gate and up halves of a column sit on the same tile, so the activation
  stays local.
- **D.** k = I_v (h is all-gathered), with ⌈H/64⌉ output columns per tile.
- **Padding.** k pads to 32. Columns per tile pad to the word width (8 / 4 / 2).
  - `ffn_perf.pass_words()` includes the padding.
  - V4.1 routed matrices have no padding: 1530 GU + 765 D = 2295 read words at FP4. Fill/drain and resource waits are separate.

### 4.2 Virtual experts (I > 2304 or dense FFNs)

- **Rule.** The h buffer holds I ≤ 2304 per lane (2 × R × (2304 + 72) B). A wider FFN is cut along I into
  v = ⌈I/2304⌉ virtual experts of I_v = ⌈I/v/64⌉·64. For example, gpt-oss 2880 → 2 × 1472 and Qwen3-32B 25600 → 12 × 2176.
- **Exactness.** The split is exact in real arithmetic: gate/up columns are independent, and D partial outputs add into y.
  A biased expert adds its down bias in chunk 0 only; later chunks store zero down bias.
- **Rounding.**
  - With the V4.1 combine rule, each virtual expert's D output is rounded to BF16 before the FP32 add. That is v − 1 extra
    roundings relative to the reference.
  - Accepted M11: the class VACC_FP32 bit latches into CMD and accumulates chunk outputs directly into y in FP32. This
    bypasses per-chunk BF16 rounding but still differs from an unsplit reference that rounds the complete expert once.
- **Sequencing and routing.** One routed expert becomes v consecutive passes over the same token set. The routing header still
  names the real expert; the sequencer expands it.
- **Dense layers.** These are the leading dense layers of DeepSeek, Kimi and GLM, or a whole dense model. Each one is a single
  always-on expert split into virtual experts.
- **Dense layers dominate time.** Every token streams all of a dense layer's weights. A chip packed with dense and MoE layers by
  bytes can become the busiest chip. The final packing model balances busiest-chip service at each chip count (§5).

### 4.3 Layers per chip and chips per layer

| Case | Models (FP4) | Rule | Fixed-decision impact |
|---|---|---|---|
| One layer per chip | V4.1 native: routed FP4, shared FP8 | One visit/chip; the V4.1 shared expert keeps its reference format | M7 default; M6 retains the V4.1 layer pipeline |
| Several layers per chip | Most GLM, Qwen, MiniMax and gpt-oss presets | Contiguous visits share a chip; attention separates their GPU round trips. Slots carry class bases and visit IDs in CMD/header | M6/M20; validated contexts and bank ownership |
| Several chips per layer | Kimi-K3 routed region, Qwen3.8-2.4T; wider formats can add other models | Routed experts are assigned to chip homes. Shared weights are replicated and computed once per token. GPU sums chip partials in FP32 | M6/M13/M14 controls below |

- **Partial output (M13).** Per-visit `PARTIAL_Y_FMT` selects BF16 or FP32 for an EP visit. GPU reduction is FP32.
  BF16 adds a final local-output rounding; FP32 bypasses it and doubles output payload. This is independent of VACC_FP32.
  Ordinary single-chip output stays BF16.
- **Replicated shared placement (M14).** The home of the first-ranked routed expert executes the shared computation once
  per token. Other replicas skip it. M12's separate always-on shared visit does not replicate onto routed chips.
  The model also reports I-sharded placement as comparison evidence; it is not the selected deployment policy.
- **Packing objectives (M16).** Customers choose minimum chips, then minimum busiest-chip service, then fewest
  class changes (between-visit/layer-kind transitions in variable contiguous partitions; M16); or choose a
  larger chip budget/throughput target and minimize busiest-chip service within that constraint.
  These are host deployment choices. Each result respects capacity, metadata and active visit depth.
- **Visit depth (M15).** Hardware has 128 slots. `LAYER_SLOTS` selects 64 or 128 active slots, default 64. Tiles keep two
  execution contexts, not full table copies. Configuration writes require MODE=PGM and PGM_STOPPED (M20). Runtime
  execution-context loads only copy the validated hub table. Each K3 logical layer owns routed and shared
  slots; placement can put them on different chip pools.
- **Persistent metadata.** Only enabled visits/classes are serialized into the existing area-0 64 KiB region. Admission
  rejects oversized metadata independently of slot depth (`chip_arch.md` §6.7a). A 128-slot depth does not promise that
  every two-class population fits the fixed metadata region. Each slot enables at most two classes (M24).

- **Preparation (M23).** Every routed visit uses dedup; only EP visits use recipe lookup.
  `chip_arch.md` §5.6.2 owns both contracts. Models charge the full cost, with no overlap credit.
- **Hub control storage (M24).** Per-slot hardware storage keeps a 32 B packed header and at most two 64 B
  class records. The APB view remains separately aligned. Per-area expected CRCs remain in metadata/firmware.
  `python3 model/metadata_check.py --hub-registers` reports the allocation; `chip_arch.md` §5.6 defines its
  windows and validity masks.

## 5. Compatibility matrix and final model costs

Reproduce all tables in this section (the output directory is optional):

```bash
python3 model/model_fit.py --uniform-formats native,fp4,fp8 --matrix \
  --comparison-budget-multiplier 1.25 --shared-comparison --trials 200 \
  --output .model_outputs/model_support
```

Render with `python3 model/render_model_support.py .model_outputs/model_support/results.json`.

The run uses B = 20, R = 4, 1 GHz, seed 1, uniform top-k routing and PCIe Gen3 x4 at 80 % useful bandwidth.
Assumed OVERHEAD = 16 = 2×(fill+drain), STEP_EDGE = 0 and RRAM_LAT = 1 (M17).
Per-class startup and reload waits follow `data_bus.md` §4.5.
Each drained restart pays cold startup again. It is excluded from recurring packing service; cyclic
context reloads and resource waits remain charged there. Extra D sweeps cost
an assumed 8 cycles each (fill+drain). Bias data count once in image capacity; GU and D each read their own
phase bias words (M18). No final hardware timing or lockstep proof is claimed.

- **Format policies.** Native means `chip_formats` in `models.json`, not reference-native weights. Uniform FP4/FP8 override
  every present class; absent classes stay absent. Native equals uniform FP4 for 22 presets. V4.1 native keeps shared FP8.
  Uniform FP4 V4.1 is a comparison that converts its shared expert; it is not the M7 default. Plain FP8 uses UE8M0/32 scales;
  it does not imply the reference FP32/BF16 128-k scaling or reference activation precision.
- **Compatibility rows.** All 23 presets are shown under all three policies. They use BF16 EP partials, 64 active slots,
  replicated shared placement and minimum chips. K3 uses colocated visits here; both K3 placements are compared below.
  GB/main layer is unique stored FFN data including scale/grid/bias padding; it excludes preceding dense layers.
  K3 adds its routed and shared regions once. Packing counts the entire preset, including leading dense layers.
- **B_max.** The minimum admission limit across the preset's visits. K3 routed/shared limits are 64/45; its leading dense
  visit also admits 45. This column reports a buffer limit, not a throughput target.
- **Latency and occupancy.** The warm-context layer-completion lower bound includes host ingress serialization, admitted
  compute and final output DMA. It assumes the visited execution contexts are resident. Packed chips with more than two
  contexts cannot keep them all resident. These completion estimates omit their actual cyclic reload costs.
  Chip service is recurring demand on the busiest chip; a chip reused by several visits sums their demands and charges
  the actual cyclic context reloads. This cost is present in packing service only, not in the completion estimate.
  `user tok/s = 1 / sum_layers(layer_latency + t_other)`, with t_other = 100 µs charged once per logical layer.
  The reported user rate is an upper bound under that placeholder t_other and the warm-context assumption.
  `batch tok/s/chip = B / busiest_chip_service`. Layer completion and chip service are different measures.
  Generic attention/host scheduling and K3 GPU projection/RMSNorm costs remain unfinished. These are conditional model
  estimates; `system.py` still models V4.1 only.
- **Packing scope.** Minimum/extra-chip optima apply within the supported contiguous ordinary/shared-pool family.
  Oversized layers keep minimum-capacity dedicated EP groups; their residual capacity cannot hold neighboring visits.
  Budgets/targets optimize ordinary/shared-pool packing; they do not increase the EP group size c.
- **Preparation cost (M23).** Routed worklist formation charges one valid-bitmap clear cycle and one cycle
  per ranked-ID occurrence, including duplicates and remote IDs. EP additionally charges one parallel
  recipe comparison per distinct ID. Non-EP uses identity ownership; dense/shared-only visits skip this
  preparation. All costs are charged in full. Throughput assumptions are in `chip_arch.md` §5.6.2.

### 5.1 Native preset formats

| Preset | Present class formats | GB/main layer | Chips | B_max | Warm-context layer lower bound µs | Chip service µs | User tok/s upper bound | Batch tok/s/chip |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| deepseek-v4.1-flash | r=fp4, s=fp8 | 7.256 | 40 | 64 | 360.54 | 261.60 | 54.28 | 76454 |
| deepseek-v3.2 | r=fp4, s=fp4, d=fp4 | 6.013 | 58 | 45 | 505.86 | 750.14 | 27.58 | 26662 |
| kimi-k2 | r=fp4, s=fp4, d=fp4 | 9.008 | 60 | 45 | 539.54 | 524.62 | 25.81 | 38123 |
| kimi-k3 | r=fp4, s=fp4, d=fp4 | 15.793 | 185 | 45 | 553.21 | 393.35 | 16.51 | 50845 |
| minimax-m2 | r=fp4 | 1.925 | 13 | 64 | 172.06 | 563.51 | 59.29 | 35492 |
| minimax-m3 | r=fp4, s=fp4, d=fp4 | 3.880 | 29 | 53 | 366.24 | 495.27 | 36.40 | 40382 |
| gpt-oss-120b | r=fp4 | 1.825 | 8 | 64 | 162.06 | 531.92 | 106.00 | 37599 |
| gpt-oss-20b | r=fp4 | 0.456 | 2 | 64 | 114.16 | 701.63 | 194.55 | 28505 |
| glm-4.5 | r=fp4, s=fp4, d=fp4 | 2.018 | 23 | 64 | 265.84 | 668.04 | 29.99 | 29938 |
| glm-4.5-air | r=fp4, s=fp4, d=fp4 | 1.258 | 7 | 64 | 198.14 | 833.55 | 73.31 | 23994 |
| glm-4.7-flash | r=fp4, s=fp4, d=fp4 | 0.326 | 2 | 64 | 72.42 | 777.59 | 123.58 | 25720 |
| glm-5 | r=fp4, s=fp4, d=fp4 | 5.154 | 75 | 53 | 434.97 | 563.99 | 24.38 | 35462 |
| glm-5.3-flash | r=fp4, s=fp4, d=fp4 | 3.864 | 21 | 64 | 292.27 | 582.79 | 58.27 | 34318 |
| qwen3-30b-a3b | r=fp4 | 0.321 | 2 | 64 | 70.01 | 729.37 | 122.54 | 27421 |
| qwen3-235b-a22b | r=fp4 | 1.283 | 14 | 64 | 195.29 | 813.60 | 36.03 | 24582 |
| qwen3-coder-480b | r=fp4 | 4.011 | 31 | 53 | 444.71 | 639.61 | 29.61 | 31269 |
| qwen3-next-80b | r=fp4, s=fp4 | 0.857 | 5 | 64 | 78.01 | 381.95 | 117.03 | 52363 |
| qwen3.5-35b | r=fp4, s=fp4 | 0.429 | 2 | 64 | 67.73 | 558.42 | 149.05 | 35815 |
| qwen3.5-122b | r=fp4, s=fp4 | 1.288 | 7 | 64 | 138.62 | 553.08 | 87.31 | 36161 |
| qwen3.5-397b | r=fp4, s=fp4 | 3.429 | 30 | 64 | 222.64 | 286.76 | 51.66 | 69745 |
| qwen3.8-flash-next | r=fp4, s=fp4 | 1.521 | 8 | 64 | 115.13 | 391.94 | 96.84 | 51028 |
| qwen3.8-2.4t | r=fp4, s=fp4 | 13.717 | 184 | 39 | 466.78 | 285.55 | 19.18 | 70040 |
| qwen3-32b | d=fp4 | 0.221 | 2 | 64 | 235.09 | 4360.35 | 46.63 | 4587 |

### 5.2 Uniform FP4 comparison

| Preset | Present class formats | GB/main layer | Chips | B_max | Warm-context layer lower bound µs | Chip service µs | User tok/s upper bound | Batch tok/s/chip |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| deepseek-v4.1-flash | r=fp4, s=fp4 | 7.238 | 40 | 64 | 349.74 | 250.80 | 55.59 | 79746 |
| deepseek-v3.2 | r=fp4, s=fp4, d=fp4 | 6.013 | 58 | 45 | 505.86 | 750.14 | 27.58 | 26662 |
| kimi-k2 | r=fp4, s=fp4, d=fp4 | 9.008 | 60 | 45 | 539.54 | 524.62 | 25.81 | 38123 |
| kimi-k3 | r=fp4, s=fp4, d=fp4 | 15.793 | 185 | 45 | 553.21 | 393.35 | 16.51 | 50845 |
| minimax-m2 | r=fp4 | 1.925 | 13 | 64 | 172.06 | 563.51 | 59.29 | 35492 |
| minimax-m3 | r=fp4, s=fp4, d=fp4 | 3.880 | 29 | 53 | 366.24 | 495.27 | 36.40 | 40382 |
| gpt-oss-120b | r=fp4 | 1.825 | 8 | 64 | 162.06 | 531.92 | 106.00 | 37599 |
| gpt-oss-20b | r=fp4 | 0.456 | 2 | 64 | 114.16 | 701.63 | 194.55 | 28505 |
| glm-4.5 | r=fp4, s=fp4, d=fp4 | 2.018 | 23 | 64 | 265.84 | 668.04 | 29.99 | 29938 |
| glm-4.5-air | r=fp4, s=fp4, d=fp4 | 1.258 | 7 | 64 | 198.14 | 833.55 | 73.31 | 23994 |
| glm-4.7-flash | r=fp4, s=fp4, d=fp4 | 0.326 | 2 | 64 | 72.42 | 777.59 | 123.58 | 25720 |
| glm-5 | r=fp4, s=fp4, d=fp4 | 5.154 | 75 | 53 | 434.97 | 563.99 | 24.38 | 35462 |
| glm-5.3-flash | r=fp4, s=fp4, d=fp4 | 3.864 | 21 | 64 | 292.27 | 582.79 | 58.27 | 34318 |
| qwen3-30b-a3b | r=fp4 | 0.321 | 2 | 64 | 70.01 | 729.37 | 122.54 | 27421 |
| qwen3-235b-a22b | r=fp4 | 1.283 | 14 | 64 | 195.29 | 813.60 | 36.03 | 24582 |
| qwen3-coder-480b | r=fp4 | 4.011 | 31 | 53 | 444.71 | 639.61 | 29.61 | 31269 |
| qwen3-next-80b | r=fp4, s=fp4 | 0.857 | 5 | 64 | 78.01 | 381.95 | 117.03 | 52363 |
| qwen3.5-35b | r=fp4, s=fp4 | 0.429 | 2 | 64 | 67.73 | 558.42 | 149.05 | 35815 |
| qwen3.5-122b | r=fp4, s=fp4 | 1.288 | 7 | 64 | 138.62 | 553.08 | 87.31 | 36161 |
| qwen3.5-397b | r=fp4, s=fp4 | 3.429 | 30 | 64 | 222.64 | 286.76 | 51.66 | 69745 |
| qwen3.8-flash-next | r=fp4, s=fp4 | 1.521 | 8 | 64 | 115.13 | 391.94 | 96.84 | 51028 |
| qwen3.8-2.4t | r=fp4, s=fp4 | 13.717 | 184 | 39 | 466.78 | 285.55 | 19.18 | 70040 |
| qwen3-32b | d=fp4 | 0.221 | 2 | 64 | 235.09 | 4360.35 | 46.63 | 4587 |

### 5.3 Uniform FP8 comparison

| Preset | Present class formats | GB/main layer | Chips | B_max | Warm-context layer lower bound µs | Chip service µs | User tok/s upper bound | Batch tok/s/chip |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| deepseek-v4.1-flash | r=fp8, s=fp8 | 14.051 | 80 | 64 | 358.28 | 244.70 | 54.55 | 81734 |
| deepseek-v3.2 | r=fp8, s=fp8, d=fp8 | 11.672 | 117 | 45 | 517.80 | 751.68 | 26.80 | 26607 |
| kimi-k2 | r=fp8, s=fp8, d=fp8 | 17.485 | 121 | 45 | 551.37 | 384.40 | 25.27 | 52029 |
| kimi-k3 | r=fp8, s=fp8, d=fp8 | 30.656 | 369 | 45 | 583.33 | 469.58 | 15.73 | 42592 |
| minimax-m2 | r=fp8 | 3.737 | 31 | 64 | 276.05 | 433.15 | 42.89 | 46173 |
| minimax-m3 | r=fp8, s=fp8, d=fp8 | 7.533 | 57 | 53 | 590.38 | 895.80 | 24.72 | 22326 |
| gpt-oss-120b | r=fp8 | 3.536 | 18 | 64 | 259.75 | 407.89 | 77.22 | 49032 |
| gpt-oss-20b | r=fp8 | 0.884 | 3 | 64 | 167.75 | 896.58 | 155.62 | 22307 |
| glm-4.5 | r=fp8, s=fp8, d=fp8 | 3.917 | 45 | 64 | 421.13 | 680.51 | 21.13 | 29390 |
| glm-4.5-air | r=fp8, s=fp8, d=fp8 | 2.302 | 12 | 64 | 295.46 | 865.61 | 55.36 | 23105 |
| glm-4.7-flash | r=fp8, s=fp8, d=fp8 | 0.633 | 4 | 64 | 102.04 | 749.46 | 105.56 | 26686 |
| glm-5 | r=fp8, s=fp8, d=fp8 | 10.005 | 151 | 53 | 445.02 | 430.20 | 23.82 | 46490 |
| glm-5.3-flash | r=fp8, s=fp8, d=fp8 | 7.500 | 42 | 64 | 490.73 | 698.59 | 39.01 | 28629 |
| qwen3-30b-a3b | r=fp8 | 0.623 | 3 | 64 | 96.91 | 917.12 | 105.80 | 21807 |
| qwen3-235b-a22b | r=fp8 | 2.491 | 24 | 64 | 303.01 | 895.78 | 26.40 | 22327 |
| qwen3-coder-480b | r=fp8 | 7.786 | 62 | 53 | 740.90 | 616.00 | 19.18 | 32468 |
| qwen3-next-80b | r=fp8, s=fp8 | 1.664 | 8 | 64 | 110.96 | 426.98 | 98.75 | 46841 |
| qwen3.5-35b | r=fp8, s=fp8 | 0.834 | 4 | 64 | 91.73 | 519.32 | 130.39 | 38512 |
| qwen3.5-122b | r=fp8, s=fp8 | 2.501 | 16 | 64 | 210.78 | 453.66 | 67.04 | 44085 |
| qwen3.5-397b | r=fp8, s=fp8 | 6.657 | 60 | 64 | 354.70 | 275.31 | 36.65 | 72645 |
| qwen3.8-flash-next | r=fp8, s=fp8 | 2.606 | 16 | 64 | 159.39 | 329.04 | 80.32 | 60783 |
| qwen3.8-2.4t | r=fp8, s=fp8 | 26.627 | 276 | 39 | 566.95 | 371.37 | 16.30 | 53854 |
| qwen3-32b | d=fp8 | 0.414 | 3 | 64 | 352.39 | 5578.34 | 34.54 | 3585 |

### 5.4 Per-virtual-pass reads and efficiency

GU/D columns below are RRAM read words for one virtual chunk; one word consumes one read cycle at RRAM_LAT = 1.
The table uses the main routed class, or the dense class for Qwen3-32B. K3 shared is a separate row. Leading dense visits
and other shared classes are included in the latency/capacity tables above and the model's per-visit output.

`matrix_word_eff = (GU + D) / (GU + D + BIAS_READ_WORDS + 16 + 8*(D_SWEEPS-1))`.
The Bias words column counts stored words. `BIAS_READ_WORDS` counts phase reads: GPT stores 2 words but reads 3 per pass because GU and D reread their shared boundary word (M18).
This is the model's intrinsic matrix-word efficiency. It excludes bus/H readiness, contexts, bank fences and output waits.
Bias is listed separately and does not increase GU/D matrix counts. Virtual expansion repeats the chunk cost VSPLIT times.

| Preset / visit | H | I_v × VSPLIT | GU / D words FP4 | GU / D words FP8 | Stored bias words | D sweeps | Matrix-word eff % FP4 / FP8 | FP4 flags |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| deepseek-v4.1-flash | 5120 | 2304 × 1 | 1530 / 765 | 2970 / 1485 | 0 | 1 | 99.3 / 99.6 | — |
| deepseek-v3.2 | 7168 | 2048 × 1 | 1904 / 952 | 3696 / 1848 | 0 | 2 | 99.2 / 99.6 | buf |
| kimi-k2 | 7168 | 2048 × 1 | 1904 / 952 | 3696 / 1848 | 0 | 2 | 99.2 / 99.6 | buf |
| kimi-k3 / routed | 3584 | 1536 × 2 | 714 / 357 | 1386 / 693 | 0 | 1 | 98.5 / 99.2 | hdr act:situ_glu |
| kimi-k3 / shared | 7168 | 2048 × 3 | 1904 / 952 | 3696 / 1848 | 0 | 2 | 99.2 / 99.6 | buf act:situ_glu |
| minimax-m2 | 3072 | 1536 × 1 | 612 / 306 | 1188 / 594 | 0 | 1 | 98.3 / 99.1 | — |
| minimax-m3 | 6144 | 1536 × 2 | 1224 / 612 | 2376 / 1188 | 0 | 2 | 98.7 / 99.3 | buf bias:UNVERIFIED |
| gpt-oss-120b | 2880 | 1472 × 2 | 574 / 294 | 1114 / 570 | 2 | 1 | 97.9 / 98.9 | bias |
| gpt-oss-20b | 2880 | 1472 × 2 | 574 / 294 | 1114 / 570 | 2 | 1 | 97.9 / 98.9 | bias |
| glm-4.5 | 5120 | 1536 × 1 | 1020 / 510 | 1980 / 990 | 0 | 1 | 99.0 / 99.5 | — |
| glm-4.5-air | 4096 | 1408 × 1 | 816 / 374 | 1452 / 726 | 0 | 1 | 98.7 / 99.3 | — |
| glm-4.7-flash | 2048 | 1536 × 1 | 408 / 204 | 792 / 396 | 0 | 1 | 97.5 / 98.7 | h>D |
| glm-5 | 6144 | 2048 × 1 | 1632 / 816 | 3168 / 1584 | 0 | 2 | 99.0 / 99.5 | buf |
| glm-5.3-flash | 4096 | 2048 × 1 | 1088 / 544 | 2112 / 1056 | 0 | 1 | 99.0 / 99.5 | — |
| qwen3-30b-a3b | 2048 | 768 × 1 | 204 / 102 | 396 / 198 | 0 | 1 | 95.0 / 97.4 | h>D |
| qwen3-235b-a22b | 4096 | 1536 × 1 | 816 / 408 | 1584 / 792 | 0 | 1 | 98.7 / 99.3 | — |
| qwen3-coder-480b | 6144 | 1280 × 2 | 1020 / 510 | 1980 / 990 | 0 | 2 | 98.5 / 99.2 | buf |
| qwen3-next-80b | 2048 | 512 × 1 | 136 / 68 | 264 / 132 | 0 | 1 | 92.7 / 96.1 | x~bus h>D hdr |
| qwen3.5-35b | 2048 | 512 × 1 | 136 / 68 | 264 / 132 | 0 | 1 | 92.7 / 96.1 | x~bus h>D hdr |
| qwen3.5-122b | 3072 | 1024 × 1 | 408 / 204 | 792 / 396 | 0 | 1 | 97.5 / 98.7 | hdr |
| qwen3.5-397b | 4096 | 1024 × 1 | 544 / 272 | 1056 / 528 | 0 | 1 | 98.1 / 99.0 | hdr |
| qwen3.8-flash-next | 2560 | 640 × 1 | 255 / 107 | 413 / 207 | 0 | 1 | 95.8 / 97.5 | hdr |
| qwen3.8-2.4t | 8192 | 2048 × 1 | 2176 / 1088 | 4224 / 2112 | 0 | 2 | 99.3 / 99.6 | buf hdr |
| qwen3-32b | 5120 | 2176 × 12 | 1530 / 723 | 2805 / 1403 | 0 | 1 | 99.3 / 99.6 | — |

V4.1 native shared FP8 reads 2970 GU + 1485 D words per chunk, with 99.6 % matrix-word efficiency. It is not the uniform-FP4 shared pass.

| Flag | Meaning in the final model |
|---|---|
| x~bus | R=4 x demand during GU exceeds 80 % of the fixed 64 B/cycle broadcast tree |
| h>D | Isolated h arrival exceeds the stored-word D window; the timing model charges readiness/resource waits |
| buf | B_max is below 64 under the actual header/geometry limits; fixed buffers and segments are retained |
| hdr | Routing header exceeds 32 B after counting an optional shared scalar-gate entry |
| bias, act:… | Bias or activation modes beyond the original V4.1 path; generic-cell throughput/parity remains an assumption |

### 5.5 Customer packing modes and EP precision

The comparison budget is `ceil(1.25 * minimum_chips)`. The budget is an upper bound; the solver may leave chips unused
when more chips cannot reduce the family-limited bottleneck. It first minimizes busiest-chip service, then used chips,
then fewest class changes (between-visit/layer-kind transitions in variable contiguous partitions; M16). Fixed
dedicated EP groups, internal routed/shared work and geometry changes are not counted in that final
tie-break; their actual context reload cost remains part of service.

These are scenarios, not a selected customer deployment. Equivalent explicit runs use
`--packing-mode occupancy --chip-budget <N>` or `--packing-mode occupancy --occupancy-target-us <T>`.

| Native model (BF16, 64 slots) | Formats | min chips / service us | budget / selected / service us | max slots / metadata B |
|---|---|---:|---:|---:|
| deepseek-v4.1-flash | r=fp4,s=fp8 | 40 / 261.60 | 50 / 40 / 261.60 | 1 / 992 |
| deepseek-v3.2 | r=fp4,s=fp4,d=fp4 | 58 / 750.14 | 73 / 60 / 361.21 | 4 / 2144 |
| kimi-k2 | r=fp4,s=fp4,d=fp4 | 60 / 524.62 | 75 / 61 / 394.89 | 2 / 1376 |
| kimi-k3 | r=fp4,s=fp4,d=fp4 | 185 / 393.35 | 232 / 185 / 393.35 | 2 / 1056 |
| minimax-m2 | r=fp4 | 13 / 563.51 | 17 / 16 / 450.81 | 5 / 2176 |
| minimax-m3 | r=fp4,s=fp4,d=fp4 | 29 / 495.27 | 37 / 30 / 482.93 | 4 / 2144 |
| gpt-oss-120b | r=fp4 | 8 / 531.92 | 10 / 9 / 425.54 | 5 / 2176 |
| gpt-oss-20b | r=fp4 | 2 / 701.63 | 3 / 3 / 467.75 | 12 / 4864 |
| glm-4.5 | r=fp4,s=fp4,d=fp4 | 23 / 668.04 | 29 / 23 / 668.04 | 5 / 3200 |
| glm-4.5-air | r=fp4,s=fp4,d=fp4 | 7 / 833.55 | 9 / 9 / 647.52 | 7 / 5408 |
| glm-4.7-flash | r=fp4,s=fp4,d=fp4 | 2 / 777.59 | 3 / 3 / 522.76 | 24 / 17568 |
| glm-5 | r=fp4,s=fp4,d=fp4 | 75 / 563.99 | 94 / 76 / 310.06 | 4 / 2144 |
| glm-5.3-flash | r=fp4,s=fp4,d=fp4 | 21 / 582.79 | 27 / 22 / 426.42 | 5 / 2880 |
| qwen3-30b-a3b | r=fp4 | 2 / 729.37 | 3 / 3 / 486.25 | 24 / 9472 |
| qwen3-235b-a22b | r=fp4 | 14 / 813.60 | 18 / 16 / 697.37 | 7 / 2944 |
| qwen3-coder-480b | r=fp4 | 31 / 639.61 | 39 / 31 / 639.61 | 2 / 1024 |
| qwen3-next-80b | r=fp4,s=fp4 | 5 / 381.95 | 7 / 7 / 267.36 | 10 / 7616 |
| qwen3.5-35b | r=fp4,s=fp4 | 2 / 558.42 | 3 / 3 / 390.89 | 20 / 14976 |
| qwen3.5-122b | r=fp4,s=fp4 | 7 / 553.08 | 9 / 8 / 474.07 | 7 / 5408 |
| qwen3.5-397b | r=fp4,s=fp4 | 30 / 286.76 | 38 / 30 / 286.76 | 2 / 1728 |
| qwen3.8-flash-next | r=fp4,s=fp4 | 8 / 391.94 | 10 / 10 / 326.62 | 6 / 4672 |
| qwen3.8-2.4t | r=fp4,s=fp4 | 184 / 285.55 | 230 / 184 / 285.55 | 1 / 1024 |
| qwen3-32b | d=fp4 | 2 / 4360.35 | 3 / 3 / 2997.74 | 32 / 12544 |

EP shared placement uses replicated weights with first-ranked-expert ownership (M14); sharding is a comparison.
Payload kB are decimal, summed across chips for one B=20 visit. The partial size applies separately to
chip→host and host→GPU. GPU reduction is FP32 for both formats. FP32 doubles payload; output DMA can
increase completion latency while service stays compute-bound.

| EP model / formats | partial | replica / shard service us | replica / shard host ingress kB | replica / shard partial host→GPU kB |
|---|---|---:|---:|---:|
| deepseek-v4.1-flash r=fp8,s=fp8 | bf16 | 244.70 / 243.15 | 208.79 / 212.48 | 402.48 / 409.60 |
| deepseek-v4.1-flash r=fp8,s=fp8 | fp32 | 244.70 / 243.15 | 208.79 / 212.48 | 804.97 / 819.20 |
| deepseek-v3.2 r=fp8,s=fp8,d=fp8 | bf16 | 352.26 / 350.18 | 295.92 / 296.96 | 571.43 / 573.44 |
| deepseek-v3.2 r=fp8,s=fp8,d=fp8 | fp32 | 352.26 / 350.18 | 295.92 / 296.96 | 1142.87 / 1146.88 |
| kimi-k2 r=fp8,s=fp8,d=fp8 | bf16 | 384.40 / 382.62 | 295.55 / 296.96 | 570.72 / 573.44 |
| kimi-k2 r=fp8,s=fp8,d=fp8 | fp32 | 384.40 / 382.62 | 295.55 / 296.96 | 1141.43 / 1146.88 |
| glm-5 r=fp8,s=fp8,d=fp8 | bf16 | 302.20 / 300.42 | 253.83 / 254.72 | 489.80 / 491.52 |
| glm-5 r=fp8,s=fp8,d=fp8 | fp32 | 302.20 / 300.42 | 253.83 / 254.72 | 979.60 / 983.04 |
| qwen3.8-2.4t r=fp4,s=fp4 | bf16 | 285.55 / 284.25 | 340.31 / 340.48 | 655.03 / 655.36 |
| qwen3.8-2.4t r=fp4,s=fp4 | fp32 | 285.55 / 284.25 | 340.31 / 340.48 | 1310.06 / 1310.72 |
| qwen3.8-2.4t r=fp8,s=fp8 | bf16 | 371.37 / 369.44 | 502.29 / 510.72 | 966.82 / 983.04 |
| qwen3.8-2.4t r=fp8,s=fp8 | fp32 | 371.37 / 369.44 | 502.29 / 510.72 | 1933.64 / 1966.08 |

### 5.6 Kimi-K3 placement, depth and output precision

K3 routed H=3584 and shared H=7168 visits share a logical layer; the leading dense layer is separate.
Colocation sums both visit demands on a routed-group chip. Disjoint pools permit concurrent visits but
sum every resident visit's service. Both round trips are charged; unique weights count once. t_other counts once
per logical layer. The shared single-chip output stays BF16 when routed EP output selects FP32.

| K3 formats / placement | partial / slots | min chips / service us | warm-context layer lower bound µs | budget / selected / service us | max slots / metadata B |
|---|---|---:|---:|---:|---:|
| r=fp4,s=fp4,d=fp4 / colocated | bf16 / 64 | 185 / 393.35 | 553.21 | 232 / 185 / 393.35 | 2 / 1056 |
| r=fp4,s=fp4,d=fp4 / disjoint | bf16 / 64 | 186 / 4636.74 | 376.44 | 233 / 216 / 295.83 | 47 / 18304 |
| r=fp4,s=fp4,d=fp4 / colocated | fp32 / 64 | 185 / 393.35 | 605.07 | 232 / 185 / 393.35 | 2 / 1056 |
| r=fp4,s=fp4,d=fp4 / disjoint | fp32 / 64 | 186 / 4636.74 | 428.30 | 233 / 216 / 295.83 | 47 / 18304 |
| r=fp4,s=fp4,d=fp4 / colocated | bf16 / 128 | 185 / 393.35 | 553.21 | 232 / 185 / 393.35 | 2 / 1056 |
| r=fp4,s=fp4,d=fp4 / disjoint | bf16 / 128 | 185 / 9225.87 | 376.44 | 232 / 216 / 295.83 | 93 / 35968 |
| r=fp4,s=fp4,d=fp4 / colocated | fp32 / 128 | 185 / 393.35 | 605.07 | 232 / 185 / 393.35 | 2 / 1056 |
| r=fp4,s=fp4,d=fp4 / disjoint | fp32 / 128 | 185 / 9225.87 | 428.30 | 232 / 216 / 295.83 | 93 / 35968 |
| r=fp8,s=fp8,d=fp8 / colocated | bf16 / 64 | 369 / 469.58 | 583.33 | 462 / 369 / 469.58 | 2 / 1088 |
| r=fp8,s=fp8,d=fp8 / disjoint | bf16 / 64 | 370 / 4765.90 | 382.99 | 463 / 392 / 469.58 | 48 / 18688 |
| r=fp8,s=fp8,d=fp8 / colocated | fp32 / 64 | 369 / 469.58 | 634.65 | 462 / 369 / 469.58 | 2 / 1088 |
| r=fp8,s=fp8,d=fp8 / disjoint | fp32 / 64 | 370 / 4765.90 | 434.58 | 463 / 392 / 469.58 | 48 / 18688 |
| r=fp8,s=fp8,d=fp8 / colocated | bf16 / 128 | 369 / 469.58 | 583.33 | 462 / 369 / 469.58 | 2 / 1088 |
| r=fp8,s=fp8,d=fp8 / disjoint | bf16 / 128 | 370 / 4765.90 | 382.99 | 463 / 392 / 469.58 | 48 / 18688 |
| r=fp8,s=fp8,d=fp8 / colocated | fp32 / 128 | 369 / 469.58 | 634.65 | 462 / 369 / 469.58 | 2 / 1088 |
| r=fp8,s=fp8,d=fp8 / disjoint | fp32 / 128 | 370 / 4765.90 | 434.58 | 463 / 392 / 469.58 | 48 / 18688 |

### 5.7 Findings and limits

- **V4.1 shared FP8 is now the default.** Native storage is 7.255941120 GB/layer; uniform FP4 is 7.238246400
  GB/layer. At B=20, native warm-context layer completion is at least 360.54 µs and busiest-chip service is
  261.60 µs; the uniform-FP4 comparison gives 349.74 µs and 250.80 µs under the same scope. The difference
  preserves shared precision under M7.
- **Short passes still expose bus waits.** Qwen3-Next FP4 has 136 GU + 68 D words. Intrinsic matrix-word
  efficiency is 92.7 %. Its R=4 x demand is 62.12 B/cycle, near the 64 B/cycle tree. The isolated bus/H floor
  gives 243 cycles versus 220 intrinsic cycles. Reducing overhead does not remove these resource waits.
- **deepseek-v3.2 packing:** minimum 58 chips has 750.14 µs busiest service. Budget 73 uses 60 chips and gives
  361.21 µs. Dense-layer service can dominate a capacity-minimum deployment.
- **gpt-oss-20b packing:** minimum 2 chips has 701.63 µs busiest service. Budget 3 uses 3 chips and gives 467.75 µs. Fewer visits per chip reduce the bottleneck.
- **qwen3-32b packing:** minimum 2 chips has 4360.35 µs busiest service. Budget 3 uses 3 chips and gives 2997.74 µs. Dense-layer service can dominate a capacity-minimum deployment.
- **K3 visit capacity is a customer trade-off.** FP4 disjoint LAYER_SLOTS=128 packs 93 visits on one shared-pool chip: 185
  chips, 9225.87 µs busiest service. LAYER_SLOTS=64 uses 186 chips and 4636.74 µs. The budget comparison uses 216
  chips and reduces service to 295.83 µs. Fewer chips do not imply higher throughput. These K3 service figures sum per-visit
  occupancy and are pessimistic by about 7% for colocated visits (data_bus §4.5, sustained check).
- **Buffer limits depend on the exact header.** H=5120 admits 64 tokens with a 32 B header and 63 with a 64 B
  header. Larger H and a 96 B header can reduce B further (§5.8). B=20 fits every tested visit; wide-H D uses fixed-RF sweeps.
- **Quality and area.** Per-32 activation scaling, chunk casts, routing-weight width and SiTU/source parity
  remain deviations or verification gaps (§3–4). Generic MAC/scale/ACT throughput and 128-k update hazards
  need RTL timing and area checks. The completion and user-rate assumptions are stated once in §5.

### 5.8 Buffer admission

**Admission with fixed buffers.** y-acc is 40,960 B/tile, ingress is 2 × 339,968 B and egress is 2 × 10,240 B.
`B_max = min(64, floor(40960/(2*H_COLS*4)), floor(339968/RECORD_BYTES))`. Egress uses segments and does not reduce B.
The micro-batch header lives in control registers. D uses the existing 80 × R final/shared RF for D column sweeps.

| H | H_COLS | Record B: header 32 / 64 / 96 B | B_max: header 32 / 64 / 96 B |
|---|---:|---:|---:|
| 5120 | 80 | 5312 / 5344 / 5376 | 64 / 63 / 63 |
| 6144 | 96 | 6368 / 6400 / 6432 | 53 / 53 / 52 |
| 7168 | 112 | 7424 / 7456 / 7488 | 45 / 45 / 45 |
| 8192 | 128 | 8480 / 8512 / 8544 | 40 / 39 / 39 |

Reproduce the table: `python3 -c 'import sys; sys.path.insert(0,"model"); import model_fit as m; [print(m.record_limits(h,s)) for h in (5120,6144,7168,8192) for s in (32,64,96)]'`.

- **H = 5120 with a 64 B header:** B fit is 63 instead of 64 because the record is 5344 B. Smaller H may still admit B = 64.

## 6. Hardware and register parameters for generic support

| Parameter | Scope | v0.4 value | Generic range | Where |
|---|---|---|---|---|
| `H_COLS` = ⌈H/64⌉, `H_KB` = ⌈H/32⌉ | per layer class | 80, 160 | 32–128, 64–256 | sequencer, y-acc addressing, x streamer |
| `I_V`, `VSPLIT` | per layer class (routed, shared, dense) | 2304, 1 | 64–2304, 1–15 | sequencer expansion, h buffer |
| `WFMT` routed / shared / dense | per enabled layer class | FP4 + UE8M0/32 | §3.1 table; absent classes have no format | MAC cell decode, scale-word pitch |
| `SBLK`, `SFMT` | per layer class | 32, UE8M0 | 32 or 128; UE8M0 / BF16 / FP32 | scale apply |
| `ACT` α, g_lo/g_hi, u_lo/u_hi, u_off, β_g, β_u | per layer class | SwiGLU, clamp 10 | §3.2 | activation unit |
| `BIAS_EN` | per layer class | 0 | 0/1 | §3.3 |
| `WPLACE` | per layer class, latched per CMD | h | h or y | §3.4 |
| `VACC_FP32` | per layer class, latched per CMD | — | 0/1 | §4.2 virtual-expert accumulate without BF16 rounding |
| `TOPK`, header entries | per visit | 6, 32 B | 0–16 routed entries plus optional shared gate; 32/64/96 B | ingress record layout |
| `SHARED_GATE_EN` | per layer | 0 | 0/1 | shared lane weight from header |
| Class base/stride/bias offset and visit slot | per chip | one layer | 128 hardware slots, 64/128 active | hub table, tile CTX0/CTX1, CMD and micro-batch header |
| `PARTIAL_Y_FMT` | per EP visit | BF16 | BF16 or FP32 | segmented Y_UP and output DMA; GPU FP32 sum |
| Packing objective | host deployment | one V4.1 layer/chip | minimum chips or extra-chip budget/target | `model_fit.py`; capacity, slots and metadata constrain both |

Buffer admission and the header-size corners are defined in §5.8.

- **x FIFO, h buffer and operand staging do not depend on H.**
  - The x prefix check (`noc_check.py`, R7) depends on GU column groups per tile. Generic runs use `--model`, `--hidden`,
    `--inter` and class formats. It reports the required credit prefix; the fixed FIFO is not resized.

## 7. Accepted proposals

The proposal/cost record and previous change notes are retained in
[model_support_history.md](model_support_history.md). Current contracts and decisions follow below.

## Decisions

| # | Decision | Reason |
|---|---|---|
| M1 | The router stays on the GPU; the chip consumes (id, weight) pairs | Every router variant (softmax, sigmoid+bias, group-limited, renorm, scale) reduces to this |
| M2 | Wide FFNs are split along I into virtual experts of ≤ 2304, 64-aligned | Exact in real arithmetic (y accumulates); keeps the h buffer size |
| M3 | Activations stay FP8 E4M3 + UE8M0/32 for all models (BF16 x is a proposal, P4-5) | One x path, bus format and ingress record; finer than 1×128 references |
| M4 | Model numbers come from `model/model_fit.py` / `ffn_perf.py --model`. In v0.1 the default `ffn_perf.py` and `system.py` output is unchanged (M7 will change the V4.1 default; see the plan) | Repo convention; V4.1 baseline stays reproducible |
| M5 | The routing header uses 4 B entries (16-bit id + BF16 weight), padded to 32 B | Top-6 fits the v0.4 32 B; FP32 weights are an open item |
| M6 | A chip holds N ≥ 1 contiguous layers (layer table, layer id in records and CMD); a layer > 10 GB spans c chips (expert parallelism inside the layer, partial y reduced on the GPU). V4.1 stays 1 layer per chip, ~40 chips | User 2026-10-03 (P4-1). 20 of 23 presets fit several layers per chip at FP4 |
| M7 | Stored weight format is per layer class (routed, shared, dense): `fp4`, `fp8`, `fp8-f32`, `fp8-bf16`, `int4`, `bf16` (§3.1). The V4.1 shared expert is stored FP8 E4M3 + UE8M0/32, matching the reference; this resolves item 10 | User 2026-10-03 (P4-2). V4.1 cost: 7.26 vs 7.24 GB per layer |
| M8 | H-dependent buffers keep their v0.4 sizes. B_max(H) = min(64, y-acc limit, ingress limit), e.g. 45 at H = 7168 and 39 at H = 8192 (§6) | User 2026-10-03 (P4-3). Avoids ~2.0 MB SRAM; B = 20 does not bind |
| M9 | Reduce the fixed per-pass overhead (64 cycles today) by overlapping the pass sync and fill with the next GU. R = 4 and the 512b tree stay | User 2026-10-03 (P4-4). Pass efficiency is 76 % at I = 512 |
| M10 | No BF16 x mode for now | User 2026-10-03 (P4-5 deferred) |
| M11 | Routing-weight placement is a per-layer mode `WPLACE` ∈ {h, y} (V4.1: h); `VACC_FP32` makes the virtual experts of one expert accumulate in FP32 without the per-chunk BF16 rounding | User 2026-10-03 (P4-6) |
| M12 | Kimi-K3 latent MoE runs as two chip visits per layer: routed (H 3584, input x_lat, output y_lat) and shared (dense-like class H 7168, input x, output y_shared); the projections and RMSNorm stay on the GPU | User 2026-10-03 (option C). Keeps all FFN weights in RRAM and fits v0.4 buffers per visit; the routed sum cannot be combined with the shared output on the chip |
| M13 | EP visits select BF16 or FP32 partial output with PARTIAL_Y_FMT, reset BF16; ordinary single-chip output is BF16; GPU reduction is FP32; independent of VACC_FP32 | user 2026-10-03 (ASK-1). Lets the deployment choose output rounding versus link traffic |
| M14 | Ordinary shared weights are replicated across the EP group; each token computes shared work once on the chip owning its first-ranked routed expert; M12 retains a separate shared visit | user 2026-10-03 (ASK-2). Avoids another chip visit while preserving one shared contribution per token |
| M15 | Select 64/128 active visit slots, reset 64; hub holds the table, tiles keep two contexts | user 2026-10-03 (ASK-3). Supports deeper packed deployments without a full table at every tile |
| M16 | Minimum chips, then minimum busiest-chip service, then fewest class changes; or explicit chip budget/occupancy target. Class changes mean between-visit/layer-kind transitions in variable contiguous partitions | user-confirmed 2026-10-03 (ASK-4/U9). Fewer context reloads |
| M17 | Assume 16 cycles/logical pass = 2×(fill+drain), 8 cycles/extra D sweep = fill+drain, and warm STEP_EDGE=0. Cold class-context startup and bias/resource waits are separate | user 2026-10-03 (ASK-6). Accepts bounded-model pipeline assumptions; these are not measured hardware timings |
| M18 | No 128-k block bank; scale each 32-k partial before final RF add. One phase-local bias context ≤256 B/tile; no second context or cross-phase epoch | user 2026-10-03 (U1); amended 2026-10-04 (U12). Removes unused bias state; FP32 rounding order differs |
| M19 | Keep prefetch depth RRAM_LAT+1. Depth RRAM_LAT suffices with same-cycle slot reuse; the extra word is deliberate RTL margin (8 KiB/chip) | user 2026-10-03 (U2/U6). Hides read latency and gives margin for RTL implementation |
| M20 | All model configuration writes are legal only outside RUN. No runtime single-slot reconfiguration. Per-visit CTX0/CTX1 loads from the hub table remain legal | user 2026-10-03 (U3). Separates configuration from inference |
| M21 | MAX_RECIPES=64; state lookup latency/structure, hub control-storage size and APB-DP windows | user 2026-10-03 (U4). Bounds hardware recipes and makes the control interface reviewable |
| M22 | Add one dedicated 288 B H_UP slot per tile (18 KiB/chip); GU never parks its slice in the h bank. No tile-local stall is allowed anywhere | user 2026-10-03 (U5). Protects uncredited H broadcast and strict lockstep |
| M23 | All routed visits: direct-indexed 1024-entry dedup/context (≈1.4 KiB), N_GLOBAL≤1024. EP only: 64 parallel recipes in 1 KiB flops, power-of-two strides, 1 cycle/distinct ID including remote rejection. Charge both in full; no overlap | user 2026-10-04 (U10). Bounds admission cost |
| M24 | Expected area CRCs stay in firmware/metadata for comparison. Keep the 256 B SCAN-result bank. At most two class records/slot; target about 26 KB hub RF | user 2026-10-03 (U8); amended 2026-10-04 (U11). Bounds storage and retains burst results |

M1–M12 retain their original wording and evidence. M4's v0.1 default-output statement and M9's 64-cycle/76 %
figures are historical. Current defaults include M7 shared FP8 and the M17 costs in §5. The historical baseline uses
`python3 model/ffn_perf.py --shared-wdtype fp4 --overhead 64 --rram-lat 1 --step-edge 0 --timing-profile legacy`.

## Open items

1. Validate quality for every narrowing format conversion (§3.1), and for per-32 UE8M0 activations versus 1×128 FP32 references.
2. Size the generic activation unit and the MAC-cell format decode in RTL. Throughput is assumed equal to v0.4.
3. Extend the bounded NoC/pass models to RTL verification. `noc_check.py` and `up_tree_sim.py` now accept generic geometry
   and formats; their results are serialization/prefix and cycle-model evidence, not a lockstep proof.
4. Per-model t_other: attention cost and KV size per model on the GPU side (`model/system.py` is V4.1-only).
5. Verify the MiniMax-M3 activation form and routing fields, the Kimi-K3 activation format, and the Llama 4 dims (all
   UNVERIFIED in `model/models.json`).
