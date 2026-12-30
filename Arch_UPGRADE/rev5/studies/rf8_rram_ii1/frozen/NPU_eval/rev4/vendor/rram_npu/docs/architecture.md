# RRAM MoE-FFN Decode Accelerator — Architecture Overview (draft v0.12)

Date: 2026-10-07. Numbers come from `model/ffn_perf.py` (RRAM chip) and `model/system.py` (GPU + RRAM system)
(uniform random expert selection, 1 GHz, PCIe at 80% useful efficiency unless noted).
The attention-side sizing numbers (KV record sizes, scan pattern) are captured in §2.6 and `model/system.py`.
Companions: `docs/data_bus.md` (draft v0.12), `docs/chip_arch.md` (draft v0.9), `docs/model_support.md` (draft v0.9),
`docs/firmware_arch.md` (draft v0.3), `docs/arith_cells.md` (draft v0.2) and the generated register map `docs/regmap.md`.

v0.12 changes: RTL-readiness pass (2026-10-07, `docs/plan_rtl_readiness.md`): companion versions; host ring protocol now specified in chip_arch §5.2.1–§5.2.6 (§2.4, §9 item 2); user decisions of 2026-10-07: exact-sum 32-k partial (§4.4), companion versions.

Prior change notes: [architecture_history.md](architecture_history.md).

## 1. Scope and fixed decisions

| Item | Decision |
|---|---|
| Function | **FFN only**: routed, shared and dense layer classes. No attention, no KV cache, no LPDDR. |
| Attention | Runs on GPUs/NPUs with HBM (attention–FFN disaggregation). |
| Goal | Maximize tokens/s per chip, subject to a per-user decode-speed floor. |
| Context length | Does not affect this chip. It only changes how many GPUs are needed per RRAM chip. |
| Process / die | 22 nm, ~200 mm² logic die, RRAM dies stacked on top |
| RRAM | 10 GB, 64 areas, each with a 1024-bit read port and a SPI programming port. Write endurance is low, so it's treated as reprogrammable ROM. |
| Clock | 800 MHz–1 GHz, giving **6.6–8.2 TB/s** aggregate RRAM read bandwidth |
| Target model | DeepSeek-V4.1-Flash: 40 MoE layers, hidden 5120, 384 routed + 1 shared expert, top-6, expert intermediate 2304 |
| Weight format | Per class: FP4, FP8, FP8/FP32-scale, FP8/BF16-scale, INT4 or BF16. V4.1 uses routed FP4 E2M1 + UE8M0/32 and shared FP8 E4M3 + UE8M0/32: **7.255941120 GB per layer** (M7; `python3 model/pgm_check.py`). |
| Mapping | V4.1: one layer per chip, 40 chips. Generic models: N contiguous layers per chip, or c chips per oversized layer; every visit is a separate step and GPU round trip (M6, M12). |
| Deployment packing | Customer selects minimum chip count or lower occupancy with an explicit chip budget/target. Contiguous placement obeys capacity and the active 64/128 visit-slot limit. |
| RRAM read timing | Same as SRAM: one random-address 1024-bit read per area per cycle. Read latency is a parameter (`--rram-lat`, default 1 cycle). ECC is out of scope for this phase. |
| Host/fabric link | **PCIe Gen3 x4** (3.94 GB/s raw, about 3.15 GB/s useful per direction) — see §2.4 |
| Expert selection | Assumed uniform and random. No redundant copies of hot experts. |
| Power | Not constrained at this stage. The focus is functionality. |
| Per-user target | **40–50 tok/s per user** |
| Attention GPU | **RTX 5090** baseline. Other GPUs are presets in `model/gpus.json` (§2.6). |

## 2. System architecture

### 2.1 Link bandwidth decides the mapping

The two candidate mappings put very different loads on the link, and **with PCIe Gen3 that is the deciding factor**.

- **V4.1 layer pipeline:** chip *i* holds layer *i*. Each token crosses that layer chip's link **once**: 5.3 KB in (FP8 x, scales and
  routing header) and 10 KB out (BF16 y). At most 40 micro-batches compute at once (one chip job per chip). At the B = 20
  operating point about 80 micro-batches (~1,600 requests) circulate system-wide; the rest sit in GPU jobs, on links or in queues (§2.6).
- **Wide expert parallelism (EP):** each layer's experts are spread over all 40 chips. Each token goes to **about 5.6 chips per layer**.
  That's 5.6 times more link traffic, but a layer step uses all 40 chips at once, so per-user speed is higher.

40 chips, R=4, 100 µs/layer for attention and hops. Source: `python3 model/ffn_perf.py` (seed 1, 20 trials, 1
GHz). This table is a mapping comparison. Wide EP is an analytical reference; the supported generic c-chip
placement is in §2.3.1. Concurrent requests = system tok/s × per-token latency (Little's law).

| Link | Mapping | B | System tok/s | User tok/s | Concurrent requests |
|---|---|---:|---:|---:|---:|
| Gen3 x1 | pipeline | 32 | 76.9k | 48.4 | 1588 |
| Gen3 x4 | pipeline | 8 | 70.4k | 117.0 | 601 |
| Gen3 x4 | pipeline | 32 | 81.8k | 50.9 | 1607 |
| Gen3 x4 | wide EP | 32 | 26.9k | 192.7 | 140 |
| Gen3 x16 reference | wide EP | 32 | 38.5k | 207.0 | 186 |

**Decision: PCIe Gen3 x4 with a layer pipeline for V4.1.** x1 approaches its 76.9k tok/s outbound cap at B=32.
x4 leaves more margin. Wide EP increases dispatch and reduction traffic. Small c-chip groups remain supported
for oversized generic layers.

The RTX 5090 operating points at 40–50 tok/s/user use B=16–24 and deliver **74.7–78.2k system tok/s** (§2.6).
Hardware admission caps V4.1 at B=64. Larger B and other R values printed by ffn_perf are analytical sizing
experiments, not legal visits on this fixed-buffer R=4 design.

### 2.2 System diagram (V4.1 baseline)

```
            ┌──────────────── Attention pool (GPU / NPU with HBM) ────────────────┐
            │  embeddings, norms, attention + indexer, KV cache, router gate,        │
            │  residual adds, LM head                                               │
            └───────┬───────────────────────────────────────────────────┬───────────┘
                    │ per layer ℓ: FP8 x + expert ids/gates (5.3 KB/token)  │ BF16 y (10 KB/token)
                    ▼                                                     ▲
            ┌──────────────────────────── PCIe Gen3 switch fabric ─────────────────────────┐
            └───┬──────────┬──────────┬───────────────────────────────┬────────────────────┘
                ▼ x4       ▼ x4       ▼ x4                            ▼ x4
            ┌───────┐  ┌───────┐  ┌───────┐                       ┌───────┐
            │RRAM-0 │  │RRAM-1 │  │RRAM-2 │     . . .             │RRAM-39│
            │layer 0│  │layer 1│  │layer 2│                       │layer39│
            │384+1  │  │384+1  │  │384+1  │                       │384+1  │
            │experts│  │experts│  │experts│                       │experts│
            └───────┘  └───────┘  └───────┘                       └───────┘
   Micro-batch m runs attention(ℓ) on the GPU, then FFN(ℓ) on RRAM-ℓ, then attention(ℓ+1) … At B = 20, ~80 micro-batches
   circulate system-wide, but at most 40 are computing on chips (one per chip); the rest are on GPUs, links or in queues.
```

What goes where:
- **On the GPU side:** router gate, RMSNorm, residual adds, and all attention. The router output (6 expert IDs and 6 gate
  weights per token) travels with the token in the dispatch message.
- **On the chip:** the combine step (sum of the 6 gate-weighted routed experts plus the shared expert), so each token returns exactly one
  BF16 vector. The gate weight is applied to h inside SwiGLU, before the down projection, as in the reference code (§4.4).

### 2.3 Capacity per chip (pipeline mapping)

| Content | Size |
|---|---:|
| 384 routed FP4 experts of one layer | 7.219445760 GB |
| 1 shared FP8 expert | 0.036495360 GB |
| Layer total | 7.255941120 GB |
| **Total** | 10 GB |

There are no redundant copies of hot experts. Because each expert is striped across all 64 tiles (§4.1), expert selection can't
cause imbalance between tiles on a chip. The per-step time does vary with how many distinct experts the micro-batch selects;
the model's numbers include that variation.

Common regions are limited by area 0: 1,220,191 payload words/area, or 9.995804672 GB/chip. Matching metadata
tails in other areas stay unused; physical free bytes cannot all extend a common region. Source: `python3
model/metadata_check.py --capacity`.

Counts use `ffn_perf.layer_bytes()` and its class pass words after `configure(load_models()['deepseek-v4.1-flash'])`; source: `python3 model/ffn_perf.py`.

Possible later uses for the free space (not in the baseline):
- That layer's attention projection weights, if the GPU/RRAM split is revisited.
- A second model's weights.

### 2.3.1 Generic layer visits and customer packing

- **N layers per chip (M6).** Slots describe contiguous logical layers. Each ordinary layer is one visit, one
  step and one GPU round trip. Chip occupancy is the sum of all visit service demands assigned to it; layer
  latency is not chip occupancy.
- **c chips per layer (M6).** Routed experts are assigned to chips. A token is sent to each chip owning one of
  its selected experts. The GPU reduces the associated chip partials in FP32 after all required completions
  arrive.
- **Partial-y precision (M13).** The per-visit `PARTIAL_Y_FMT` register selects BF16 or FP32 EP partials. BF16
  casts the local FP32 combine before the GPU sum, so it adds rounding compared with the single-chip combine.
  FP32 bypasses that cast. This selector is independent of `VACC_FP32`. Ordinary single-chip output stays
  BF16.
- **Shared replication (M14).** Each c-chip group stores the ordinary shared class on every chip. Each token's
  shared computation runs only on the chip owning its first ranked routed expert. Ingress carries a
  shared-membership mask; an unselected replica adds nothing. Its weight capacity is charged on every replica
  chip.
- **Two visits per latent layer (M12).** Kimi-K3 routed work uses H = 3584, 896/top-16, with no appended
  shared work. A separate always-on shared-class visit uses H = 7168, fused I = 6144, split into three virtual
  experts of 2048. The leading dense layer (I = 33792) remains separate. The GPU runs the down/up projections
  and RMSNorm and adds y_shared after the routed result has been projected. y_lat and y_shared are distinct
  outputs and completion records.
- **K3 concurrency.** The two visits may run concurrently on disjoint chip sets; then layer latency is their
  maximum. On any reused chip, both service demands are charged. Each unique K3 weight region is counted once.
  GPU projection/RMSNorm cost is not yet modelled; per-layer `t_other` is charged once.
- **Packing modes (M16).** `min-chips` minimises chip count, then minimum busiest-chip service, then fewest
  class changes (between-visit/layer-kind transitions in variable contiguous partitions; M16). `occupancy`
  selects a feasible point using a customer chip budget or occupancy/throughput target. Both use contiguous
  placement and the same capacity, metadata and visit-slot admission checks. Extra chips are never selected
  silently.
- **Visit-table limits (M15).** Hardware provides 128 slots. `LAYER_SLOTS` enables 64 or 128, reset 64;
  changing it requires MODE=PGM and PGM_STOPPED, with an idle sequencer and empty queues (M20). Only selected
  slot/class execution contexts are copied to tiles. Persistent metadata must still fit the existing 64 KiB
  RRAM region; invalid images are rejected rather than increasing storage.
- **Admission (M23).** Dedup and parallel EP lookup are charged in full. The lookup, storage and
  per-step cycle contract are in `chip_arch.md` §5.6.2.
- **Up storage (M22).** Each tile has a dedicated 288 B H_UP slot in addition to the existing slots. GU never
  parks its slice in the h bank. Uncredited H broadcast admits no tile-local stall; the hub applies common
  flow control.
- **Buffers (M8).** y-acc, ingress and egress retain their fixed data_bus capacities. B_max follows the
  record/header and H_COLS limits in `docs/model_support.md` §5.8. Large-H D uses column sweeps; large outputs use
  segments. Wider EP partials change drain/link time, not SRAM capacity.

Final generic capacity, packing and occupancy tables are in model_support §5, generated by `model/model_fit.py` and `model/render_model_support.py`.

### 2.4 PCIe Gen3 x4 details

| Item | Value |
|---|---|
| Raw bandwidth | 8 GT/s × 4 lanes × 128/130 = 3.94 GB/s per direction |
| Useful bandwidth (80% after TLP/DLLP/DMA overhead) | ~3.15 GB/s per direction |
| Direction that saturates first | Outbound (10 KB/token) |
| Throughput cap from the link | ~308k tok/s |

Ingress serialization per step is 13.5 µs at B=8 and 54.0 µs at B=32; egress is 26.0 and 104.0 µs. Source: the
configured `ffn_perf.IN_BYTES`/`OUT_BYTES` and `link_bw(3,4,0.8)` used by `system.py`. This adds to per-user
latency
(40 layers × in + out). At the 20-token operating point that's about 4 ms of a 21 ms token, so small micro-batches are what keep users interactive.

Ring, descriptor and completion byte maps: `docs/chip_arch.md` §5.2.1–§5.2.6. The host CPU rings `HOSTREG.ING_TAIL_DB` for every submission; HDMA does not poll the ring (chip_arch D18, user 2026-10-07).

Function required from the chip:
- A PCIe **endpoint** whose DMA engine is the bus master for **both directions**, working on **descriptor rings in pinned host memory**,
  the same model as NVMe and NICs:
  - It polls or snoops the ingress ring for micro-batches that GPU kernels have written into host memory.
  - It writes y and a completion flag back to host memory, where GPU kernels poll for them.
  - The data path involves no CPU and no GPU peer-to-peer. This is required for GeForce GPUs (§2.7).
- GPUs that support peer-to-peer (P2P) writes may ring the HOSTREG ring doorbells in BAR0. They cannot push data into the ingress
  buffer: HDMA always fetches and header-checks ingress (chip_arch D15/D16).
- **Reference:** Gen3 IP is mature at 22 nm. Keeping the controller design lane-scalable (x4, x8, x16) leaves wide EP open for later.

### 2.5 How context length affects the attention pool (not this chip)

Context length changes only the GPU side: KV capacity and attention bandwidth. The RRAM chip is the same for every context length.
For example, 1,280 requests at 256K need about 278 GiB of KV, and at 32K about 35 GiB.

### 2.6 GPU attention pool: RTX 5090 (`model/system.py`)

**Attention-side model** (from DeepSeek-V4.1-Flash `config.json`):
- Attention weights are 134.6 M parameters per layer (q_lora 1280, grouped low-rank O with 8 groups × 1024, indexer, router).
  That's 5.4 GB in FP8 for 40 layers. The LM head is 662 M parameters (BF16).
- KV record sizes and scan lengths (from the DeepSeek-V4.1-Flash attention analysis, now captured in
  `model/system.py`): layer 20 does a full-context index scan; layers 2, 8 and 14 scan half the context;
  layers 24, 28, 32 and 36 rescan 16K candidates; every layer reads 512 selected entries plus a 128-entry sliding window.

**RTX 5090 inputs**, from NVIDIA's RTX Blackwell whitepaper, dense values:

| Item | Value |
|---|---|
| Memory | 32 GB GDDR7, 1792 GB/s |
| Tensor compute | FP8 419 TFLOPS, BF16 209.5 TFLOPS (FP32 accumulate), FP4 1676 TFLOPS |
| Host link | PCIe Gen5 x16 |

**Model assumptions** (all command-line parameters):

| Parameter | Value |
|---|---|
| Memory-bandwidth efficiency | 80% |
| Compute efficiency | 50% |
| Kernel launch overhead per layer job | 15 µs |
| One-way GPU↔RRAM hop | 10 µs |
| Maximum GPU busy fraction | 85% |
| Memory reserved per GPU | 2 GB |

**GPU pool organisation:**
- Layers are grouped into stages that match the KV-cache sharing groups: L0–7, L8–13, L14–19 and L20–39 (the last also runs the LM head).
- Each GPU in a stage owns whole micro-batches, meaning all of those requests' KV for that stage. So one GPU job reads a layer's weights once per micro-batch.
- The model sizes each stage's GPU count as the larger of its capacity need and its throughput need.

**Operating point** (40 RRAM chips, R = 4, Gen3 x4). All tok/s, latency and request figures in this section are **analytic
service-time bounds with zero queueing**: T_sys = B / max(t_r, t_in, t_out) (RRAM step, PCIe in, PCIe out; t_r sets it at every V4.1 point), and per-token latency is the sum of
per-layer service times (GPU job, RRAM step, link serialization, hops) with no waiting. Queueing and finite-buffer effects are an
covered only by the conditional operating point below. Source: `python3 model/system.py --gpu rtx5090 --ctx 8k,32k,128k --user-tps 45` (other rows: other `--user-tps`/`--ctx`). This table assumes 100% chip utilisation.

| Per-user target | Context | Micro-batch | System tok/s | Tok/s per user | Concurrent requests | RTX 5090s |
|---|---:|---:|---:|---:|---:|---:|
| ≥ 40 | 8K / 32K / 128K | 24 | 78.2k | 42.9 / 42.7 / 42.2 | 1823 / 1831 / 1853 | 23 / 23 / 24 |
| **≥ 45** | 8K / 32K | 20 | 76.3k | 48.3 / 48.1 | 1579 / 1586 | 28 |
| **≥ 45** | 128K / 256K | 20 | 76.3k | 47.6 / 46.9 | 1603 / 1627 | 29 |
| ≥ 50 | 8K / 32K / 128K | 16 | 74.7k | 55.7 / 55.5 / 54.9 | 1341 / 1347 / 1361 | 31 / 31 / 33 |

**Conditional operating point (assumed 80% headroom).** Source: `python3 model/system.py --gpu rtx5090 --ctx 8k,32k,128k,256k
--user-tps 45`; server and generic assumptions in `model/system_assumptions.json` (all UNVERIFIED). Every resource is held at
≤ 80% utilisation. Latency = service times + cross-server hops + token return + batch formation (1 × B/T) + queue delay
(0 µs per layer visit assumed). This is not a queueing proof.

| Context | B | System tok/s | Tok/s per user | Latency (ms) | Requests | RTX 5090s (FP4 attn) | Queue slack per visit |
|---|---:|---:|---:|---:|---:|---:|---:|
| 8K | 20 | 61.0k | 46.7 | 21.39 | 1305 | 23 (16) | 20.8 µs |
| 32K | 20 | 61.0k | 46.6 | 21.48 | 1311 | 23 (17) | 18.6 µs |
| 128K | 20 | 61.0k | 46.1 | 21.71 | 1325 | 23 (17) | 12.7 µs |
| 256K | 20 | 61.0k | 45.4 | 22.02 | 1344 | 26 (19) | 5.0 µs |

8K latency terms: GPU 5.46 + RRAM 10.49 + link 3.95 + hops 0.80 + cross-server 0.34 + return 0.02 + formation 0.33 + queue 0 ms.

- **Verdict: meets 45 tok/s/user at 8K–256K, conditional** on per-visit queue delay ≤ 12.7 µs (128K) / 5.0 µs (256K).
  Reason it is conditional: an open M/D/1 queue at 80% load would wait 524 µs per visit, so the target needs a fixed
  micro-batch circulation (closed loop), not independent arrivals. Fallback: B = 16, 59.8k tok/s, 53.1 tok/s/user, 29 GPUs (128K).
- **Bottleneck: the RRAM chip**, held at 80% of its 76.3k tok/s limit. Headroom costs 20% of throughput (61.0k vs 76.3k tok/s).
- Server arrangement (assumed): 4 servers × (8 GPU slots + 10 RRAM cards). Host DRAM, PCIe uplinks and NIC are aggregate
  per-server limits. Peak load: host DRAM ≤ 31.4 GB/s of 461 GB/s usable (6.8%), uplinks ≤ 15.7 of 202 GB/s/dir, NIC ≤ 5.5 of 50 GB/s/dir.
- Sensitivity (`--sensitivity`, 128K): host bandwidth ×0.5/×1.5 leaves B = 20, 61.0k tok/s, 45.9/46.1 tok/s/user. Hops 5 µs → 47.2
  tok/s/user; hops 20 µs → B = 16, 59.8k tok/s, 50.2 tok/s/user, 29 GPUs.
- Other targets (128K): ≥ 40 → B = 24, 62.6k tok/s, 40.9 tok/s/user, 22 GPUs; ≥ 50 → B = 16, 59.8k tok/s, 53.1 tok/s/user, 29 GPUs.

Per-token latency at the 20-token operating point (service times only, zero queueing):

| Component | Time |
|---|---:|
| RRAM FFN steps | 10.49 ms |
| GPU attention jobs | 5.46–6.09 ms (8K–256K) |
| PCIe Gen3 x4 serialization | 3.95 ms |
| Hops | 0.8 ms |
| **Total** | **~21 ms** |

**Micro-batches in flight** (derived from the model output above, not printed by it). By Little's law, circulating
micro-batches = N_req / B = 1579 / 20 ≈ 79 at 8K context (equivalently per-token latency / t_r = 20.7 ms / 262.2 µs ≈ 79).
Only 40 of them can be in a chip compute job at once (one per chip); the other ~40 are in GPU attention jobs, on PCIe links,
in hops or in queues.

Findings:
- **The RRAM chip sets system throughput.** It's about 76.3k tok/s at the 45 tok/s per-user target, whichever GPU is used. The GPU only changes how many GPUs you need.
- **The 5090 pool is limited by attention weight reads, not by KV.** Each layer job reads 135 MB of FP8 weights for about 20 tokens
  (about 94 µs), so GPU count barely changes between 8K and 256K context. At 256K, capacity alone would need only 15 GPUs.
  This is why the pool needs roughly 0.7 RTX 5090s per RRAM chip.
- **Main lever: FP4 attention weights on the 5090.** Running the attention projections in FP4 (`--attn-w-bytes 0.53 --proj-prec fp4`) cuts the pool to
  **17 GPUs at B=24 for 8K–128K, or 21 at B=20 for 256K**, delivering 78.2k or 76.3k tok/s respectively. It
  needs a quality check. A future RRAM chip could host the projections itself,
  but that raises link traffic about 3.5× and needs about Gen3 x16.
- **No GPUDirect RDMA on GeForce.** The 5090 is a GeForce card, which doesn't support GPUDirect RDMA as far as I know, so every
  GPU↔RRAM transfer bounces through host memory. That's **~95 GB/s** of host DRAM traffic at 76.3k tok/s, and a 10 µs hop assumption.
  With 29 GPUs and 40 RRAM cards this spans several servers, so the server and PCIe-switch topology becomes a system design item (assumed arrangement: §8 item 1).
- **Other GPUs:** with an `h200_sxm` preset (unverified numbers) and a 5 µs hop, the pool drops to 12 GPUs at 78.2k tok/s. The chip design doesn't change.

Extra runs: `python3 model/system.py --ctx 256k --user-tps 45`; `--attn-w-bytes 0.53 --proj-prec fp4 --ctx
8k,32k,128k,256k`; `--gpu h200_sxm --hop-us 5 --ctx 8k,32k,128k`. H200 inputs remain UNVERIFIED.

To model another device, add an entry to `model/gpus.json`, or override fields with `--gpu-set key=value`.

### 2.7 No PCIe P2P on the RTX 5090: impact of bouncing through host memory

- **GPU↔GPU P2P:** NVIDIA doesn't support it on GeForce, including the RTX 50 series. Community driver patches can unlock it, but they're unsupported.
- **GPUDirect RDMA:** third-party device ↔ GPU memory, which is the path this system would need. It's supported only on data-centre and professional GPUs,
  and the `nv-p2p` API is deprecated from CUDA 13.
- **Consequence:** every GPU↔RRAM transfer is written to pinned host memory and read back from it.

| Resource | Load at 76.3k tok/s | Bottleneck? |
|---|---|---|
| Host DRAM bandwidth | ~95 GB/s in total (each byte written once and read once). Conditional point (§2.6): 101 GB/s incl. the cross-server second bounce, ≤ 31.4 GB/s per server of 461 GB/s assumed usable | No; binds only below ~39 GB/s usable per server |
| Per-device PCIe | ~0.41 GB/s in and ~0.78 GB/s out per RRAM card; ~1.70 GB/s total per GPU averaged over 28 GPUs | No |
| Handoff rate | ~3815 micro-batches/s × 40 layers × 2 = **~305k handoffs/s** | **Yes, if the CPU is in the loop.** Keep it out with GPU-kernel ↔ chip polling on host-memory rings. |
| Latency per hop | Model sweep: 2 / 10 / 20 µs → 49.1 / 47.6 / 45.8 tok/s per user at 76.3k tok/s (128K). At 30 µs, B drops to 16 (74.7k tok/s, 33 GPUs). | Only above about 20 µs |

Source: `python3 model/system.py --ctx 128k --user-tps 45 --hop-us N`, N=2,10,20,30. Host and device traffic use the selected B, T_sys and exact record/output bytes.

Design rule: **hop latency ≤ ~10–20 µs, with no CPU on the data path.** GPUs with GPUDirect RDMA can use direct P2P, with HDMA
reading and writing GPU memory instead of host memory (set `gpudirect_rdma` and a lower `--hop-us` in the model); the chip supports both modes.

## 3. Chip top-level block diagram

> The complete internal architecture is in `docs/chip_arch.md` §2: AXI crossbar, APB chain, RISC-V, HDMA, PGM hub, clocks and address map.
> That diagram supersedes the CPU and programming boxes below. In particular, the SPI programmers now sit in each tile (rpgm),
> not in one central controller.

```
 ┌───────────────────────────────────── 22nm logic die (~200 mm²) ─────────────────────────────────────┐
 │                                                                                                        │
 │  ┌──────────────┐   ┌───────────────────────┐   ┌──────────────────────────────────────────────┐      │
 │  │ Host / fabric│   │ Ingress / dispatch     │   │ Step sequencer                               │      │
 │  │ PCIe Gen3 x4 │──▶│ - token msg parse      │──▶│ - builds expert work list per layer step     │      │
 │  │ endpoint, P2P│   │ - FP8 x + UE8M0 scales │   │ - groups tokens per expert, splits into      │      │
 │  │ DMA engines  │◀──│   (0.65 MiB, dbl-buf)  │   │   R-token passes                             │      │
 │  └──────┬───────┘   └───────────────────────┘   │ - broadcasts lockstep cmds to 64 tiles        │      │
 │         │           ┌───────────────────────┐   └──────────────────┬───────────────────────────┘      │
 │         │           │ Egress                 │◀─────────┐            │ cmd + expert base addr            │
 │         │           │ - drain tile y accums  │          │            ▼                                   │
 │         │           │ - BF16 Y_UP, DMA to    │   ┌──────┴────────────────────────────────────────────┐  │
 │         │           │   owning GPU           │   │ 4-ary tree, hub at die centre (docs/data_bus.md)   │  │
 │         │           └───────────────────────┘   │ down: 512b broadcast of CMD / x / h                │  │
 │         │                                        │ up: 128→256→512b gather of h slices + y; SYNC tree │  │
 │         │                                        └──┬─────┬─────┬───────────────────────────┬────────┘  │
 │         │                                           ▼     ▼     ▼                           ▼           │
 │  ┌──────┴───────┐                               ┌──────┐┌──────┐┌──────┐                 ┌──────┐        │
 │  │ Mgmt CPU     │                               │Tile 0││Tile 1││Tile 2│   . . . ×64     │Tile63│        │
 │  │ (RISC-V)     │                               └──┬───┘└──┬───┘└──┬───┘                 └──┬───┘        │
 │  │ boot, telem, │                                  │1024b  │       │                        │ read        │
 │  │ expert table │                                  │       │       │                        │             │
 │  └──────┬───────┘                                  ▼       ▼       ▼                        ▼             │
 │  ┌──────┴───────┐     64 × SPI            ═══════════ TSV / hybrid-bond to RRAM stack ════════════        │
 │  │ RRAM program │────────────────────────▶  RRAM area 0 … 63  (10 GB total, ~156 MB each)                 │
 │  │ ctrl: write- │                                                                                         │
 │  │ verify, remap│  clocks/PLL, PMU, JTAG/debug, thermal sensors, I2C/UART                                 │
 │  └──────────────┘                                                                                         │
 └────────────────────────────────────────────────────────────────────────────────────────────────────────┘
```

## 4. Expert striping and tile microarchitecture

### 4.1 Striping one expert across 64 tiles

Every expert is split evenly across all 64 tiles. All tiles therefore work on the same expert at the same time,
and routing skew never causes imbalance between tiles on a chip. Each tile holds 553k weights of every expert:

| Matrix | Split | Per-tile slice |
|---|---|---|
| gate, up (5120 × 2304 each) | by **intermediate column** | 36 columns × 5120 rows, for both gate and up |
| down (2304 × 5120) | by **output column** | 80 output columns × 2304 rows |

- A tile holds gate and up for the same 36 intermediate columns, so **SwiGLU runs locally**.
- Before the down projection, the 36-value slices from all tiles are all-gathered into the full h (2304 values per token).
- Each tile then produces **80 finished output columns**. No partial-sum reduction is needed.
- Per routed FP4 pass: gate/up reads 1530 words and down reads 765, total 2295 one-word issue cycles. Shared
  FP8 reads 2970 GU + 1485 D = 4455 words. These are word-stream times; intrinsic fill/drain and resource
  waits are separate. Source: `ffn_perf.pass_words(5120,2304,4,8/32)` and `(5120,2304,8,8/32)`.
  One RRAM word = 32 k × 8 columns of FP4, with one scale word per 16 weight words. The sequencer issues GU(p+1) before D(p),
  so the all-gather of h(p) is hidden (see `docs/data_bus.md` for the bus, flit formats and schedule).
  All tiles share one RRAM address, so the sequencer broadcasts a single expert base address.

### 4.2 Tile datapath summary

```
 X/XS -> x FIFO -> E4M3/UE8M0 operand staging ---+
 H -> tile quantizer -> two fixed h banks ------+-> MAC -> final FP32 RF
 RRAM -> tagged (RRAM_LAT+1)-word queue -> decode/scales --+
 GU phase bias -> GU cast -> ACT / WPLACE -> BF16 H_UP -> gather
 D phase bias -> D sweeps -> VACC/WPLACE -> fixed y banks -> Y_UP
 H_UP -> dedicated 288 B slot or a free shared slot --+-> up tree
 Y_UP -> retained y bank -> a free shared slot --------+
                 shared payload storage: two 288 B slots
```

- R = 4. The six class formats, ACT, bias and combine modes follow `data_bus.md` §9.
- M18 scales each 32-k partial before the final RF add. The 128-k format reuses its weight scale for four
  rows. No block-sum bank is added. Bias uses one phase-local context ≤256 B/tile, with no second context
  or cross-phase bias epoch (M18/U12).
- M19 gives RRAM prefetch depth = RRAM_LAT+1 words. The extra word is RTL margin; depth RRAM_LAT suffices
  with same-cycle reuse. M22 keeps GU slices out of h SRAM. H staging has priority over an unlaunched Y
  packet, which can be restaged from its retained y bank. DRAIN yields to D commit. No tile-local stall is legal.
- Fixed SRAM and the 80×R final/shared RF retain their capacities (M8). The single state budget is in `data_bus.md` §9; hub RF control storage is in `chip_arch.md` §5.6.
- M17 timing is assumed: 16 cycles/pass = 2×(fill+drain), 8 cycles/extra D sweep and warm STEP_EDGE=0. Cold
  startup is per class. Bias reads and resource waits are separate. These are bounded-model assumptions,
  pending RTL validation.
- Runtime CTX0/1 loads copy validated hub records. Configuration writes require MODE=PGM and PGM_STOPPED (M20).

### 4.3 MAC sizing: reuse factor R

R is the number of tokens each streamed weight is used for in one cycle. The MAC array is 256 weight lanes × R tokens.
Each expert sees about B × 6 / 384 = B / 64 tokens per step.

The hardware uses **R=4**. This sizing comparison uses `python3 model/ffn_perf.py`, accepted warm timing and
BF16 output. Other R values would require a different implementation and storage budget.

| R | Average FP4 payload MACs/cycle | TOPS at 1 GHz | B=32 chip tok/s | B=64 chip tok/s |
|---:|---:|---:|---:|---:|
| 1 | 15.4k | 30.8 | 54.5k | 54.5k |
| 2 | 30.8k | 61.7 | 73.0k | 82.5k |
| **4** | **61.7k** | **123.4** | **82.9k** | **100.8k** |
| 8 (sizing only) | 123.4k | 246.7 | 85.4k | 107.2k |

R=4 remains fixed. The nominal cell array is 256 lanes×R per tile. The average count above includes scale-word
reads: `ffn_perf.weights_per_cycle()` uses 1024/(4+8/32) payload weights/cycle per tile. B>64 values printed
by the analytical model do not fit the fixed V4.1 admission limit.

### 4.4 Numeric contract

The V4.1 contract follows HF `deepseek-ai/DeepSeek-V4.1-Flash` revision
`2cba9e42aa026125f3ed06c6d98c1db82f7ca027` (`inference/model.py`, `inference/kernel.py`, `config.json`). It fixes operation
order and rounding boundaries. Full bit parity remains unverified. Generic modes extend this contract per layer class
(`model_support.md` §3; `data_bus.md` §9).

| Step | V4.1 contract | Generic extension / reference |
|---|---|---|
| Activation quantization | Per 32 k: amax=max(max(abs(block)),1e-4); s=2^ceil(log2(amax/448)) stored UE8M0; q=E4M3(clamp(v/s,−448,+448)) | Same x/h quantization for every model (M3/M10); model.py:27–30,186–194; kernel.py:22–37,74–93,98–119 |
| Stored weights | Routed FP4 E2M1 + UE8M0/32; shared FP8 E4M3 + UE8M0/32 | Six class formats, 8/4/2 columns per 1024 b word; reference shared 32×32 scale replicated per column (M7) |
| GU | Decoded weight × E4M3 x; FP32 block partials, scales, FP32 accumulate; RNE → BF16 | BF16 gate/up bias added to FP32 sum before GU cast, then BF16 promoted to FP32 ACT; kernel.py:478–560 |
| Activation / routing placement | FP32: up clamp ±10; gate upper clamp 10; h=silu(gate)*up; h*=w; RNE→BF16 | Generic ACT below; WPLACE=h before final h cast, or WPLACE=y at D output; model.py:843–851 |
| Router and shared gate | Top-6 GPU weights after normalization and route_scale 1.5; shared w=1.0 | GPU supplies ranked (id,BF16 weight) entries (M1/M5); scalar shared gates use same lane path; model.py:825–826,850 |
| h gather and D input | BF16 on tree; each tile quantizes per 32 to E4M3+UE8M0; fixed 19,008 B h buffers at R=4 | I_v≤2304; model.py:851 |
| D / combine | FP32 D sum → BF16, then y_FP32+=it | WPLACE/VACC and bias order below; model.py:893,900,903 |
| Output | RNE BF16(y) | Ordinary BF16; EP BF16/FP32 selected by PARTIAL_Y_FMT, GPU sums FP32; model.py:904 |

For class weight scaling, each 32-k FP32 partial receives its activation UE8M0 scale and weight scale before
the final RF add (M18). A 128-k weight scale is retained across its four 32-k rows. This is equal in real
arithmetic to scaling their combined sum. FP32 rounding order differs. BF16 weights have no weight scale. The
numerical oracle follows the selected order (`python3 model/numeric_check.py`). Each 32-k partial is the exact sum of its 32 exact products rounded once (RNE) to FP32, independent of adder order (`arith_cells.md` v0.2 P5-2(b), user 2026-10-07). Full format throughput remains
an RTL assumption.

The generic FP32 activation uses class registers alpha, g_lo/g_hi, u_lo/u_hi, u_off, beta_g/beta_u:

```
g' = softclip(clamp(g,g_lo,g_hi),beta_g)
u' = softclip(clamp(u,u_lo,u_hi),beta_u) + u_off
h_c = g' * sigmoid(alpha*g') * u'
h_bus = BF16(w*h_c) if WPLACE=h else BF16(h_c)
```

`softclip(v,beta)=beta*tanh(v/beta)`, bypassed at beta=0. The V4.1 setting is alpha=1, g_hi=10, u_lo/u_hi=−10/+10,
u_off=beta_g=beta_u=0. gpt-oss uses alpha=1.702, g_hi=7, up±7 and u_off=1; the image compiler removes interleaving.
The selected SiTU register setting is beta_g=4, beta_u=25, alpha=1 with clamps disabled. MiniMax-M3's activation and
Kimi-K3 source/kernel parity remain UNVERIFIED; model_support §3.2 records the selected sigmoid(g') equation and the
earlier sigmoid(g) example.

For virtual chunk c, define h_c before placement/final BF16 cast; D_c(a) includes BF16(a), per-32 FP8/UE8M0 quantization and
the FP32 down sum. delta_c0=1 only for chunk 0; b_d is the BF16 down bias. y is FP32.

| Mode | VACC_FP32 = 0 | VACC_FP32 = 1 |
|---|---|---|
| WPLACE = h | y += BF16(D_c(w*h_c) + delta_c0*w*b_d) | y += D_c(w*h_c) + delta_c0*w*b_d |
| WPLACE = y | y += w*BF16(D_c(h_c) + delta_c0*b_d) | y += w*(D_c(h_c) + delta_c0*b_d) |

- GU reads gate/up bias; D reads down bias (M18). Each phase compacts the required values into a ≤2-word
  context, with ≤256 B/tile buffering and no second context. The concatenated stored bias tail
  stays unchanged; intersecting raw words are read per phase, so a shared boundary word is reread. No bias
  epoch spans GU and D (`data_bus.md` §4.6).
- Gate/up bias is added to FP32 GU before activation and before the GU BF16 output cast. Down bias appears only in chunk 0
  and never bypasses the specified BF16 cast. CMD first/last identify these virtual chunks.
- VACC_FP32=1 accumulates directly into y with no expert-local accumulator. This is a deviation from a reference that rounds
  the whole expert output once. VACC=0 with v>1 also rounds each chunk separately. Cancellation can expose both differences.
- VACC=0, v=1, WPLACE=h preserves the V4.1 combine/cast order. It does not prove end-to-end bit parity: the M5 BF16 routing
  header differs from FP32 reference weights, and conversion/kernel details remain open.
- PARTIAL_Y_FMT is independent of VACC_FP32. BF16 EP partials add rounding before GPU FP32 summation; FP32 partials preserve
  the on-chip FP32 combine and double output bytes. M12 routed/shared outputs remain separate through GPU projections/RMSNorm.
- V4.1 records remain 5312 B: x 5120 B + scales 160 B + routing header 32 B. The 32 B micro-batch header is separate bank control
  state. Bus x/scale padding still uses 80 X + 3 XS flits. Per-H record and batch limits are in data_bus §8.1.

**Shared-expert storage resolved (M7).** The reference shared expert uses FP8 E4M3 with UE8M0 scale per 32×32 block
(model.py:887; model.py:26 default_dtype=float8_e4m3fn). The image stores FP8 and replicates each block scale per column,
which preserves that weight/scale representation. The earlier v0.5 shared re-quantization proposal is
historical and has been removed. No shared-weight narrowing is needed for V4.1.

**Uncertainties and assumptions:**

- E4M3 mantissa rounding is assumed RNE; runtime/compiler behaviour need golden-kernel checks; the chip's 32-k partial is exact-sum + one RNE (P5-2(b)); the order across partials is fixed k-block order.
- Generic MAC decode, scale multiply, ACT and placement pipelines are assumed to sustain the v0.4 throughput. No area ratio
  is claimed. The shared FP8 pass has more words than routed FP4; final timing refresh uses the M17 timing assumptions and explicit bias/resource costs.
- h quantizer capacity is assumed 32 BF16 values/cycle with about 4 cycles latency. h readiness includes its write tail.
- Narrowing conversions and activation-format deviations versus other model references require per-model quality checks.

## 5. Dataflow for one layer step (one micro-batch)

1. **Dispatch.** The GPU writes the visit's FP8 x, per-32 UE8M0 scales and ranked routing header into pinned
   host memory. The chip's HDMA pulls a descriptor and records into its ingress bank. The descriptor names the
   visit slot and step; the per-bank 32 B header is control state. V4.1 records are 5312 B; generic records
   follow data_bus §8.
2. **Schedule.** The hub validates the visit, geometry, B_max and EP recipes. It builds class/expert-major
   R-token passes. Replicated shared work runs only for the token's first-ranked-expert home. A K3 routed
   visit never appends shared passes.
3. **Gate/up.** CTRL installs one of two class contexts before dependent CMDs. Each pass latches its visit,
   class, format, geometry, virtual index, mode and epoch. GU reads gate/up bias into a phase-local context; D
   later reads its down bias (M18). GU streams class-selected weights, accumulates FP32, adds bias, rounds to
   BF16 and runs FP32 ACT. WPLACE=h applies the routing/shared-gate weight before the h BF16 cast.
4. **All-gather.** Tiles gather BF16 h slices and broadcast the full chunk. Each tile quantizes h to E4M3 with
   per-32 UE8M0 scales in its fixed double buffer. The next GU can overlap this traffic, subject to CMD,
   credit, h-bank and slice ownership. Bias context ownership is phase-local (M18).
5. **Down/combine.** D uses the same latched class context. Large H uses column sweeps over the fixed 80×R RF.
   WPLACE/VACC and chunk-0 down bias obey §4.4. The step's FP32 y bank retains its owner through all passes
   and output segments.
6. **Egress.** Tiles emit BF16 y for a single-chip visit, or the selected BF16/FP32 EP partial. Large outputs
   reserve both existing egress buffers and drain by column range. The hub preserves visit/step/output
   association through final-segment capture and DMA completion. A new owner may reuse the y bank after
   capture (fence: data_bus §4.2); the old descriptor remains live until completion. HDMA writes pinned host memory; the GPU reads it
   and reduces EP partials in FP32.

Weight read counts are format-specific: V4.1 routed FP4 is 2295 words/pass; shared FP8 is 4455 words/pass. M17
assumes 16 cycles per logical GU+D pass = 2×(fill+drain), plus 8 cycles per extra D sweep. Warm STEP_EDGE is
assumed zero. Cold class startup, later reload waits and drained-restart costs are defined once in
`data_bus.md` §4.5. Bias reads and worklist preparation are separate costs.

## 6. On-chip SRAM (first estimate, R = 4, B_max = 64)

At 40–50 tok/s per user the operating micro-batch is 16–24 tokens (§2.6), so B_max is **64**. That still covers
about 21.7 tok/s per user at 8K, where the system reaches about 99.6k tok/s. Breakdown per `docs/data_bus.md` §8–9; sizes in bytes
are exact for R = 4, B_max = 64.

| Buffer | Size |
|---|---:|
| Hub ingress buffer: 2 × 64 tokens × 5312 B | 679,936 B (0.65 MiB) |
| Hub work list 16 KiB + h assembler 2 × 18 KiB (BF16) + egress 2 × 10 KiB | 73,728 B (0.07 MiB) |
| Tile buffers, existing accumulator RF and rpgm: 74,624 B/tile × 64; breakdown in `data_bus.md` §9 | 4,775,936 B (4.55 MiB) |
| **Hub + tiles** | **5,529,600 B (5.27 MiB)** |
| PGM hub staging (`docs/chip_arch.md` §6.3) | 16 KiB |
| RISC-V ITCM + DTCM + ROM | 272 KiB |
| MBOX, HDMA descriptor caches, PCIe controller buffers | ~48 KiB |
| **Chip total** | **~5,873,664 B (~5.60 MiB)** |

- Totals **include operand staging** (1,024 B per tile) and count the rpgm ping-pong **once**, in the tile row.
- The FP8 h buffer (§4.4) saves 17,856 B per tile (1.09 MiB per chip) versus BF16 storage (2 × R × 2304 × 2 B = 36,864 B);
  that is the main reason the total fell from the v0.4 figure (~6.7 MiB).
- Generic visits reuse these buffers. `B_max` follows the ingress-record and FP32 y-bank limits (model_support §5.8);
  D uses column sweeps and large outputs use segmented DMA (data_bus §4.4).
- The 32 B per-bank micro-batch header, hub visit table, two tile execution contexts and EP recipes are control registers, outside the SRAM rows. No SRAM growth is assumed.
- Added tile data flops and the hub RF control tables are accounted once in `data_bus.md` §9 and
  `chip_arch.md` §5.6. Register reports: `python3 model/metadata_check.py --tile-registers` and
  `--hub-registers`. They are outside this fixed data-SRAM subtotal; physical area and timing are unmeasured.
- Non-hub/tile rows (PGM hub, RISC-V, MBOX/HDMA/PCIe) are from `docs/chip_arch.md` §9; that table should show the same total.

## 7. RRAM programming path

Specified in `docs/chip_arch.md` (draft v0.9) §6:
- HDMA pulls each selected visit/class image region from pinned host memory and writes 2 KB chunks into the **PGM hub** (AXI slave, 64 per-area apertures,
  16 KB staging, credit table).
- The PGM hub sends each chunk as `PGM` flits down the existing broadcast tree to the target tile.
- Each tile's **rpgm** (2 × 2 KB ping-pong, page sequencer, simplified SPI master) programs its RRAM area.
- Verification is a CRC32C `SCAN` over the 1024-bit read port. ECC is out of scope for this phase.
- `docs/chip_arch.md` §6 defines the programming stop/abort protocol (drain, freeze, fence before `SCAN` or a mode change) and the
  host-reset fence for PCIe outbound traffic (PERST#/link loss).
- Every enabled visit/class has a bounded region and 64 per-area CRCs. PROGRAM/SCAN cannot cross region
  bounds. Updating one region preserves all others. The fixed 65,536 B metadata region in area 0 stores the
  directory, active visit/class records and EP recipes.
- Cold boot checks metadata, restores the hub table and EP maps, then SCANs every class region. RUN requires
  valid CRCs, geometry, maps and disjoint regions. An overflowing metadata image is rejected (chip_arch §6.7a;
  `python3 model/metadata_check.py`).
- Programming is off-line, before computation, with no speed requirement. `model/pgm_check.py` derives the
  default image from class-format weight bytes plus the fixed metadata region; its times are informational.

## 8. Open questions (ordered by impact)

1. **Server/PCIe topology (assumed baseline):** 4 servers × (8 GPUs + 10 RRAM cards); host DRAM, uplinks and NIC shared per server
   (`model/system_assumptions.json`, UNVERIFIED; accepted as the planning baseline, user 2026-10-07). Load ≤ 7% host DRAM, ≤ 8% uplink, ≤ 11% NIC; ±50% host bandwidth leaves the
   operating point unchanged; 20 µs hops push B to 16 (29 GPUs). Open: confirm the chassis, and that a fixed micro-batch
   circulation keeps per-visit waits below ~13 µs (§2.6).
2. **Attention weight precision on the GPU:** optional FP4 projections cut the conditional pool from 23–26 to 16–19 RTX 5090s (§2.6).
   Model quality is not validated; it stays an optional row, not the baseline (user 2026-10-07).
3. **Shared-expert precision (closed):** M7 stores the V4.1 shared expert as FP8 E4M3 with UE8M0/32. The
   reference’s 32 × 32 block scales are replicated per stored column. The old shared-FP4 deviation is
   resolved.
4. **Bit parity:** the §4.4 contract fixes formats, scales and rounding points, but E4M3 mantissa rounding (assumed RNE) and
   runtime behaviour are unproven. A golden model checked against the reference kernels must settle it (§9).
5. **Scale-byte layout (closed):** scale-first words share the same RRAM address space as their covered
   weights. Partial 128-k blocks retain full scale groups. Layout and counts are in chip_arch §6.2a.
6. **Numerics:** activation scaling is fixed to per-32 UE8M0 (§4.4). Open: FP32 accumulation versus wider fixed-point accumulation.
   Timing assumptions (MAC fill/drain 4/4, activation 4, quantizer 4, RRAM_LAT 1, down 12, SYNC 11, up-tree stages 1/2/4
   cycles) are unmeasured. Sensitivity (`python3 model/pass_sched_sim.py --sensitivity --jobs 4`, V4.1 B = 20): only MAC
   fill + drain is exposed, at about 2 cycles per pass (+0.083% layer time per cycle; +0.66% for 8 → 16). Activation, quantizer,
   down, SYNC, tile-Y and up-tree stages have 0% effect: the 577-cycle H path has 961 cycles of slack behind the next routed GU.
   RRAM_LAT 1 → 4 is hidden by M19 prefetch; RRAM_LAT > min(4, MAC fill) is outside the design.
7. **Engram modules (closed, user 2026-10-07):** not in the pinned V4.1-Flash config. Accepted baseline: GPU/host side, zero chip
   cost. Reason: RRAM capacity is used by the FFN, and the read path streams striped weights rather than random table lookups.
8. **Multi-model support:** M1–M24 are propagated into the visit, class, buffer and image contracts. Both EP
   output precisions, both table depths and both customer packing modes are supported. M17 accepts the assumed
   16-cycle intrinsic pass charge and explicit resource model. Final packing results are in model_support §5.
   Generic GPU/attention estimates are assumed per-visit costs only (§9 item 6).

## 9. Next steps

1. Implement and verify the specified tile and bus in RTL. The bounded cycle model checks timing and resource ownership; it is not a lockstep proof or a timing-closure result.
2. Implement the defined PCIe descriptor/ring protocol, doorbells, completions and error paths (byte maps: `docs/chip_arch.md` §5.2.1–§5.2.6; driver flow: `docs/firmware_arch.md` §12). Validate host-memory ordering on the target system.
3. Build a functional, bit-accurate C/Python reference of one layer step as the golden model for RTL. It must implement the §4.4
   contract exactly: per-32 `act_quant` (UE8M0 scale, E4M3 clamp/round) for x and h, FP4 × FP8 GEMM with per-32-k E8M0 scales and
   FP32 accumulate, BF16 rounding of GU and D outputs, FP32 SwiGLU with clamps and the routing weight before the BF16 cast, and
   y_FP32 += BF16 per expert. Check it against the reference kernels at the pinned revision.
   Status (2026-10-07): the bounded Python golden path exists: `python3 model/numeric_check.py` (`stored_word` in `--json`;
   word model `model/stored_word.py`) runs x record → stored RRAM words → decode → GU → ACT → h → D → FP32 y → BF16 output for
   all six formats, the generic mechanisms and two-chip EP, against hand values. It is not a C model and does not claim
   reference-kernel bit parity (R7 deferred). Upstream differences are listed in `model_support.md` §3.6.
4. Validate the assumed M17 pass timing and M19 prefetch in RTL. Resolve the bounded scheduler's remaining
   X/CTRL arbitration and mixed H/Y/STATUS contention limits (R8b, deferred to RTL). Sustained check
   (`python3 model/pass_sched_sim.py --sustained --jobs 4`): V4.1 B = 16/20/24 back-to-back micro-batches equal `ffn_perf` and
   `estimate_service` (0.00%); the K3 multi-visit limitation is in data_bus §4.5. §2.6 now gives a conditional 80%-headroom point
   with an explicit queue term; the remaining queue slack (5.0–20.8 µs per visit) must be shown by host-queue measurement.
5. Evaluate cut-through ingress: start expert passes before the whole micro-batch has arrived. It could hide part of the 4 ms per token spent on link serialization.
6. Generic end-to-end GPU estimates: `python3 model/system.py --generic` gives assumed per-model attention/KV, EP reduction and
   K3 projection/RMSNorm costs per layer visit (all UNVERIFIED). Multi-layer stage occupancy and per-model integration remain
   deferred (R10b).
