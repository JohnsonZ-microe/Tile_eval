# RRAM FFN Chip — On-Chip Data Bus (draft v0.12)

Date: 2026-10-07. Companion to `docs/architecture.md` (§4 has the tile and striping details; §4.4 the numeric contract).
The numbers come from `model/noc_check.py`, `model/up_tree_sim.py`, `model/ffn_perf.py` and `model/pass_sched_sim.py`,
with R = 4 and 1 GHz unless noted.
Companions: `docs/architecture.md` v0.12, `docs/chip_arch.md` v0.9, `docs/firmware_arch.md` v0.3, `docs/arith_cells.md` v0.2, `docs/model_support.md` v0.9 Decisions M1–M24.

v0.12 changes: user decisions of 2026-10-07: every P3-x choice accepted as written (§11 now "Decided choices" with a Status column; inline Proposed markers removed), including the D-commit buffer (P3-11, counted in chip_arch v0.9 totals); the MAC 32-k partial is the exact sum of exact products with one RNE (arith_cells v0.2 P5-2(b), §9.1); companion versions updated.

Other change notes: [data_bus_history.md](data_bus_history.md). Active contracts remain here.

## 1. What the FFN computation needs from the bus

Every expert is striped across all 64 tiles, and all tiles process the same expert pass in lockstep (architecture.md §4.1):

| Phase | Weights each tile streams | Inputs each tile needs | Output each tile produces |
|---|---|---|---|
| GU (gate/up) | 36 gate + 36 up columns × 5120 k | **the full x** of the pass's R tokens | 72 × R sums → SwiGLU → **36 × R h values** |
| D (down) | 80 output columns × 2304 k | **the full h** (2304 × R) | **80 × R finished y columns**, accumulated locally |

So the bus has exactly three jobs, and none of them is tile-to-tile:

1. **Distribute x:** one source (the hub) sends the same data to all 64 tiles, as a broadcast.
2. **All-gather h:** every tile sends its 36-column slice up to the hub, and the hub broadcasts all 2304 columns back to every tile.
3. **Collect y:** each tile sends its 80 finished columns per token up to the hub, once per step.

### 1.1 Why there is no partial-sum reduction

How weights are split sets network traffic and arithmetic. V4.1 values below
come from `python3 model/noc_check.py --reuse 4 --batch 20`.

| Weight split | Traffic/pass (R=4) | Network adders |
|---|---:|---|
| gate/up/down split by k; reduce partial sums | 9.96 MB | FP32 |
| gate/up split by column, down by k; reduce y | 5.24 MB | FP32 |
| **gate/up/down split by column; all-gather h (chosen)** | **0.018 MB** | **None** |

The chosen split moves 284× less data than reducing y. The tree gathers
finished h slices per pass and finished y columns per step; it adds no partial sums.

## 2. Topology: one 4-ary tree, two directions, with the hub at the centre

The hub feeds four L2 quadrant nodes; each L2 feeds four L1 nodes, each with
four tiles (64 total). Down is broadcast; up is packet gather. Five SYNC
wires accompany every link (§5). Y completion is counted at egress. The
generated topology is in [data_bus.drawio](data_bus.drawio).

| Link | Down (broadcast) | Up (gather) | Count | Approx. length |
|---|---:|---:|---:|---:|
| Hub ↔ L2 (quadrant) | 512 b | 512 b | 4 | ~7 mm |
| L2 ↔ L1 (2×2 group) | 512 b | 256 b | 16 | ~3.5 mm |
| L1 ↔ tile | 512 b | 128 b | 64 | ~1.8 mm |

- **Down:** each node registers the flit and copies it to all 4 children. Every tile receives every flit in the same cycle,
  because every path has the same depth. There's no routing and no arbitration.
- **Up:** each node round-robins whole packets from its 4 children and passes them upward. Packets don't change in transit.
- **Why a tree instead of a mesh or ring:** the traffic is only one-to-all and all-to-one. A tree gives equal latency to every tile,
  which is what keeps them in lockstep. A mesh would need multicast support and adds latency variation between tiles.
  A ring's all-gather needs 63 hops.
- **Latency:** about 12 mm Manhattan from hub to tile. With a register about every 1.5 mm plus one per node, that's about **12 cycles
  one way**, which is negligible against a 2311-cycle intrinsic routed pass (§4.1).

### 2.1 Floorplan

The ~14.1 mm die has an 8 × 8 tile grid at ~1.6 mm pitch. Each RRAM area
sits above its tile. A ~1 mm central channel holds the hub and tree trunk;
PCIe sits at one edge. PLL0 and the PGM hub (APB-DP) sit beside the central hub;
the management CPU sits at a channel end (chip_arch §3, §4.2).
The placement sketch is below; [data_bus.drawio](data_bus.drawio) shows the tree topology.

```
   ┌──────────────── ~14.1 mm ────────────────┐
   │ T  T  T  T │ T  T  T  T │   8 × 8 tiles, ~1.6 mm pitch
   │ T  T  T  T │ T  T  T  T │   RRAM area i above tile i:
   │ T  T  T  T │ T  T  T  T │   1024b read + addr + SPI through bonds/TSVs
   │ T  T  T  T │ T  T  T  T │
   │────────── HUB + tree trunk ─────────────│   ~1 mm central cross channel
   │ T  T  T  T │ T  T  T  T │   hub, L2 nodes and trunk wiring
   │ T  T  T  T │ T  T  T  T │
   │ T  T  T  T │ T  T  T  T │   PCIe PHY at one edge; AXI 128b to hub
   │ T  T  T  T │ T  T  T  T │   PLL0 + PGM hub at centre; CPU at channel end
   └──────────────────────────────────────────┘
```

Wiring is about 100k mm of down wires and about 43k mm of up wires. The trunk needs roughly a 100 µm-wide routing channel per
direction, which fits in the central cross.

## 3. How weight layout sets the activation rate

The following read-order example is the V4.1 routed FP4 class. Generic class formats follow §9.1; the current FP8 shared
word counts and traffic are in §4.1. One 1024-bit RRAM word = **32 k × 8 columns of FP4**. The per-32-k weight scales for 16 words (16 × 8 bytes) are packed
into one **scale word** read before those 16 words, so 16 of every 17 reads carry weights (241 weights per cycle on average).

- **GU order (k-major, required):** the loop over k-blocks is outer and the loop over the 9 column groups is inner. So each 32-value x block
  (× R tokens) is used for 9 cycles, and one `X` flit (64 k) for 18 cycles. The x FIFO and operand staging (§5) depend on this order.
  - Demand is 32 × R bytes every 9 cycles, about **14 B/cycle** at R = 4.
  - The 72 GU columns are gate 0–35 followed by up 0–35. Column group 4 holds gate 32–35 and up 0–3.
- **D order:** the loop over 72 k-blocks is outer and the loop over the 10 column groups is inner. Each 32-value h block is used for 10 cycles.
  h is read from the local h buffer, so D puts no load on the bus.
- **Cycles per pass:**
  - GU: 1440 data words + 90 scale words = **1530 cycles**
  - D: 720 + 45 = **765 cycles**

### 3.1 Operand formats at the bus/tile boundary

Bus and tile view only; the full numeric contract (rounding, clamps, reference revision) is `docs/architecture.md` §4.4.

| Stage | Where | Format / rule | Why |
|---|---|---|---|
| x | GPU → ingress → `X`/`XS` | FP8 E4M3, one UE8M0 scale per 32 k (160 scales/token); `XS` = 64 one-byte scales | Matches the reference `act_quant` (32-block, UE8M0) |
| GU | tile | Class-selected weight decode and scale rule (§9.1), FP32 accumulate + BF16 gate/up bias, RNE → BF16 | Bias precedes the GU output cast and activation |
| Activation | tile | BF16 GU sums promoted to FP32; generic ACT (§9.2); WPLACE=h multiplies the lane weight before RNE → BF16 | V4.1 ACT is its SwiGLU clamp; other models select registers |
| h on the bus | H_UP / H | BF16, unchanged | Fixed decision |
| h quantizer | tile, on H arrival | Per 32 values: FP8 E4M3 + UE8M0; stored in fixed h buffers | Same activation path for all weight classes |
| D → y | tile | FP32 D sum, bias and placement/cast order in §9.3; FP32 y combine | VACC_FP32 controls the per-chunk cast, not wire precision |
| Y_UP | tile → egress | Ordinary BF16; EP BF16/FP32 via PARTIAL_Y_FMT, segmented per §4.4 | Independent output-format register |

- **Quantizer capacity is an ASSUMPTION to validate:** pipelined at 32 BF16 (one `H` flit, one block) per cycle with ~4 cycles
  latency, i.e. at least the `H` arrival rate. **h readiness** for D(p) includes the conversion and h-buffer write tail.
- V4.1 routed weights are FP4; shared weights are FP8 E4M3 + UE8M0/32 (M7). Generic class formats follow `model_support.md` §3.1.

## 4. Pass schedule (software-pipelined)

§4.1 gives current peak traffic and scoped isolated bus checks. The phase control/prefetch contract and bounded-model results
are in §4.5. M17 (user 2026-10-03) accepts assumed intrinsic OVERHEAD 16 and warm STEP_EDGE 0.
Cold class startup is defined in §4.5. A later class
may need a context reload; its uncovered wait depends on the work and overlap.
The scoped example in §4.5 distinguishes this wait from cold startup.
Explicit resource waits and phase-local bias reads in §4.6 are separate.

The RRAM port reads one word per cycle, so GU and D of the same pass can't overlap. The sequencer therefore issues
**GU(p+1) before D(p)**. In steady state the order is GU(p) → D(p−1) → GU(p+1), so the all-gather of h(p) normally overlaps
D(p−1), which uses no bus. Only at pipeline start (GU(0) → GU(1) back to back) does the h(0) burst overlap a GU pass:

```
 RRAM/MAC: | GU(0) | GU(1)            | D(0)                   | GU(2) | D(1)                   | GU(3) ...
 bus down: | x(0)  | h(0) bc + x(1)   | h(1) bc + x(2) prefix  | x(2)  | h(2) bc + x(3) prefix  | ...
 bus up:   |       | h(0) slices      | h(1) slices            |       | h(2) slices            |
   pipeline start: h(0) burst overlaps GU(1) (X starved);  steady state: h(p) burst overlaps D(p−1)
   last H of h(p) leaves the hub 557 cycles after GU(p) ends (n_tok = 4, simulated; at tiles 569); D(p) starts ≥ 1530 cycles later
```

- **Two h buffers per tile:** h(p) is being read by D(p) while h(p+1) arrives.
- **GU lookahead is bounded by the h banks:** the sequencer issues GU(p) only when h bank (p mod 2) is free, i.e. D(p−2) has
  finished reading it. If D(p) is held (§4.2), GU(p+1) may run but GU(p+2) waits, so the sequencer is at most one GU ahead of D.
- **Step boundary:** the last pass D(last) follows GU(first) of the next micro-batch. Ingress is double-buffered, so the pipeline
  never drains between steps. `STEP_BEGIN` / `STEP_END` in `CMD` only mark the step's first and last pass.
- **Drain overlap:** the y accumulators have two banks, so step s drains from one bank while step s+1 accumulates in the other (§4.2).

### 4.1 Bus load (hardware R = 4)

**Timing scope:** §4.1 uses the current routed-FP4/shared-FP8 formats and accepted 16-cycle intrinsic overhead.
Its isolated NoC/up-tree examples retain their stated zero activation/quantizer latency and FP4 prefix scope.
§4.5 gives the full bounded sequencer results. The old 64-cycle overhead is a historical analytical comparison only.

V4.1 uses FP4 routed weights and FP8 shared weights. H = 5120 and I = 2304 for both classes.
A full four-token logical pass has the same bus bytes for either class, but FP8 takes longer to stream.
`python3 model/noc_check.py --model deepseek-v4.1-flash --visit routed --reuse 4 --batch 20` and the same command with
`--visit shared` produce the counts below. `model/ffn_perf.py` supplies the accepted intrinsic timing constants.

| Pass class | GU stored words / cycles | D stored words / cycles | Intrinsic GU+D cycles | x / h demand averaged over GU | Total down demand / 512 b capacity |
|---|---:|---:|---:|---|---|
| Routed, FP4 | 1530 | 765 | 2311 | 13.89 / 12.05 B/cycle | 26.02 B/cycle / 40.65% |
| Shared, FP8 | 2970 | 1485 | 4471 | 7.15 / 6.21 B/cycle | 13.40 B/cycle / 20.94% |

Intrinsic cycles include 16 cycles/logical pass, with no bias, extra D sweep or resource wait. Rates above use GU stored-word
cycles as their denominator and include both CMDs; they are peak sizing averages, not measured instantaneous traffic.

| Traffic | Per full four-token logical pass | Packet-rounded root serialization lower bound |
|---|---:|---:|
| x broadcast, FP8 + UE8M0 scales | 21,248 B | 332 down flits |
| h broadcast, BF16 | 18,432 B | 288 down flits |
| Command, GU CMD + D CMD | 128 B | 2 down flits |
| **Down total** | **39,808 B** | **622 down flits** |
| h slices up, per tile | 288 B | 18 leaf phits |
| h slices into hub | 18,432 B | 320 root cycles |

- The x row counts bus bytes: a token takes 83 flits = 5312 B, of which 5280 B is content (5120 B FP8 + 160 B scales); the
  32 B difference is the padded upper half of the third `XS` flit (21,248 B on the bus vs 21,120 B content per pass at R = 4).
- Root cycles are **serialization lower bounds** with per-width packet rounding (tile 1 phit/beat, L1 2, L2 4; a half-full
  beat still costs a cycle): H_UP = 128/192/256/320 cycles for n_tok = 1/2/3/4, Y_UP = 192 cycles per token
  (`python3 model/noc_check.py --reuse 4 --batch 20`). Simulated completion with link, arbitration and repacking effects:
  last H_UP beat at the hub at 146/213/281/348 cycles for n_tok = 1/2/3/4, 1.09–1.14× the bound
  (`python3 model/up_tree_sim.py`; t = 0 = slices ready at every tile).

The 512-bit width has about 2.46× headroom against the routed GU sizing average at hardware R = 4.
Hardware B_max is 64, reduced by fixed-buffer geometry for H > 5120 (§8.1); larger R/B model rows are analytical sizing only.

**The h broadcast is a burst, not a steady stream.** The 12.05 B/cycle routed figure above is an average over GU. In practice the hub
cuts through: it emits each 32-value block, in D order, as soon as its covering slices have arrived (§8), so h(p) occupies the
down tree at up to 64 B/cycle right after GU(p) ends. The last `H` of h(p) leaves the hub
557 cycles after GU(p) ends at n_tok = 4 and reaches the tiles at 569 (`python3 model/up_tree_sim.py`, D-order emission,
196/316/437/557 for n_tok = 1–4; SwiGLU/quantizer latency taken as 0, not modelled). H outranks X only
while an H flit is ready.
- **Steady state:** GU(p) is followed by D(p−1), which uses no bus, so the h(p) burst normally overlaps D(p−1) and does not
  starve the x stream of GU(p+1).
- **Pipeline start** (GU(0) → GU(1) back to back) is the X-starvation case: the h(0) burst can hold X off for up to 72 × n_tok
  cycles at the start of GU(1). The x FIFO must then already hold the pass-1 prefix in the mandated order (§5): 4 `XS(0)` +
  16 idx × 4 `X` = 68 flits at R = 4, within the 128-entry FIFO. Prefill/prefix check (operand readiness, pop bandwidth,
  sync[0] round trip of 24 cycles; `python3 model/noc_check.py --reuse 4 --batch 20`, t = 0 = first RRAM read of GU(1)):
  | H burst model (n_tok = 4) | X resumes | prefix needed | delivered at t = 0 | min occupancy | GU(1) stall |
  |---|---:|---:|---:|---:|---:|
  | H back-to-back for 72·n_tok cycles | 288 | 68 | 132 | 64 | 0 |
  | simulated D-order emission | 558 | 125 | 132 | 72 | 0 |
  | conservative bound (last slice + 72·n_tok) | 637 | 147 | 132 | 0 | 41 cycles, once |
  At n_tok = 1 every model needs ≤ 14 entries and never stalls. A pipeline-start stall is a one-off lockstep stall of all tiles
  (performance, not correctness).
- **Steady state check** (same command, t = 0 = first cycle after GU(p)): the tile holds a full FIFO plus staging (140 entries
  at n_tok = 4) when GU(p+1) starts, so GU(p+1) never stalls. With 2 `Y_UP` tokens queued ahead of `H_UP` at every tile
  (worst case allowed by the 2 egress buffers), the last H reaches the tiles at 947 cycles, past the 765-cycle D(p−1) gap, but
  that FIFO content still covers it (0 stall cycles). Tiles send up packets in the order they become ready.

y drain at a 20-token step is 205 KB. Its on-chip serialization lower bound is 192 cycles per token (simulated:
192.0 cycles per token in steady state; B = 20 completes 3,875 cycles after `DRAIN(0)` vs the 3,840-cycle bound,
`python3 model/up_tree_sim.py`), far below the ~3,250 cycles per token PCIe needs, so the drain is paced by egress.

At B = 20, the three-step seed-1 V4.1 work list in §4.5 has 360 routed token memberships in 323 passes: **1.11 tokens/pass**.
The 60 shared memberships use 15 four-token passes. This is uniform random routing, not a measured router trace.
Actual traffic for that case is below the full-R peak; the widths are sized for the peak.

### 4.2 y banks: ownership, validity and release

The bank is named explicitly on every operation, never inferred from step-boundary state, so D(last, s) cannot land in step s+1's bank.

| Item | Rule | Why |
|---|---|---|
| Bank select | The sequencer assigns `ybank[1]` per step and writes it into every `CMD`; a D pass writes the bank in its own `CMD` | Explicit owner; GU(first, s+1) before D(last, s) is harmless |
| Drain | `CTRL DRAIN` carries {`ybank`, `y_slot`, `segment`, local column range}; `Y_UP` identifies {bank, slot, segment} (§6.2) | Egress counts 64 packets per segment |
| Validity | Per tile, `V[2][64]` resettable flops (128 bits); y SRAM is never zeroed | Zero-on-first-write without a clear pass |
| D snapshot | Capture V once per lane at D start; set V after the last sweep commits | A token appears at most once per pass (distinct top-k), so one snapshot per pass is exact |
| V clear on drain | `DRAIN(bank, slot, segment)` reads its column range into the tile's up packet; `V` is cleared only after the last beat of the last segment is accepted by the tile's up-link output register (credit consumed) | From then on the lossless tree owns the data |
| V = 0 drain | Sends zeros and raises `ALARM` | Illegal for a dispatched token: it must have routed, dense or owned shared work; models without shared experts remain valid |
| V reset | Core reset, `sw_rst core` and coordinated abort clear all `V` | Clean state after a fault (`docs/chip_arch.md` §3) |
| Egress reserve | Egress reserves one 10 KiB buffer for a token ≤ 10 KiB; a larger token reserves both buffers until all its segments finish (§4.4) | Drains run serially behind DMA; a whole step is never buffered |
| GU while fenced | GU is not fenced directly, but lookahead is bounded by the h banks (§4) | GU never touches y |

- D snapshot: At D-pass start, `V_snap[lane]` = `V[ybank][slot(lane)]` for each of the n_tok lanes; all
  `H_COLS` writes across every D sweep use `V_snap` (write if 0, add if 1); `V` is set only after the final
  column of the final sweep commits
- **Capture fence:** Bank b is free only after egress captures the last beat of
  all 64 final-segment `Y_UP` packets for every token slot into reserved buffer
  space. Until then the hub holds the **first D CMD** targeting b. CMD receipt
  grants the new owner and latches {step_id, visit, H, output mode/length} at
  every tile on the same cycle, including broadcast/arbitration delay. Local
  final-Y handoff clears V but cannot grant bank reuse. DMA may finish later
  from retained egress descriptors. `DRAIN` issue alone does not free the bank.


### 4.3 Visit = step; contexts and metadata lifetime

One micro-batch visit is one step. M6: a chip holding N contiguous layers receives N separate visits, with a GPU round trip between
layers. An M12 layer has independent routed/shared steps and outputs; the chip never combines `y_lat` with `y_shared`.

| State | Latched fields / lifetime | Fence |
|---|---|---|
| Hub visit table | Up to 128 slots; `LAYER_SLOTS` = 64 or 128, default 64; each slot has per-class geometry, format, activation, layout and EP map | M15/M20: writes only in stopped PGM with TABLE_VALID=0, after inference queues/banks drain |
| Tile `CTX0/CTX1` | Small execution-context copies loaded with ordered CTRL writes, not a 128-entry table per tile | Context cannot be overwritten while a command awaits its latch; CMD waits for acknowledged context-copy completion |
| Pass | CMD names {layer slot, class, context}; the tile latches geometry, format, layout, modes and lane metadata before execution | GU/D use their own snapshots; later CTRL writes cannot change an issued pass |
| h bank | Visit slot, pass id, H/I geometry and quantizer format of its producing GU | Released after the matching D finishes reading; GU lookahead cannot cross a live h bank |
| y bank | Visit slot, step id, H_COLS, output precision/length, used-token slots and destination | Retained until final-segment capture for every used token (§4.2) |
| Reserved egress descriptor | Two entries; copies the common field list in chip_arch §5.2 before y-bank release | Lives until all DMA writes complete; new steps wait for a free descriptor entry; never fetches metadata from a reused bank |

M20's stopped configuration, validation and write locks are defined in chip_arch
§5.6.3. Runtime CTX0/1 copies use that frozen table; they are not reconfiguration.
STEP_BEGIN/END retain their meaning across a layer change. A pending last D uses the old
context while the next GU uses the new one. STEP_BEGIN on that GU latches new metadata into pass state only; it does not
change a still-owned old y bank. Bank reuse and metadata latching follow the capture fence (§4.2).
X credits are neither reset nor reseeded on the
switch: queued X/XS keep their order and each pop returns exactly one existing credit. Reusing an 8-bit `pass_id` is legal
only after its command, X stream and h gather/consumer have retired.

**Routed preparation (M23/U10).** Dedup, recipe matching, ID validation,
finite-pool allocation and common hub waits are defined in chip_arch §5.6.2.
For N valid ranked routed occurrences (duplicates/remote IDs included) and U
distinct global IDs, charge `prep = 1 + N + U` core cycles for EP or `1 + N`
for non-EP when N > 0; N = 0 bypasses preparation. Charge once with no
previous-visit overlap. First GU waits; pool-wait timing remains a model limit (§10).

### 4.4 D sweeps and segmented output with fixed SRAM

- D uses `ceil(H_COLS/80)` column sweeps. Each sweep owns at most 80 columns in the existing 80 × R FP32 accumulator RF.
  The h buffer is reread for each sweep. For 128-k formats and H_COLS > 80, the first sweep has 64 columns and the second
  the remainder (≤ 64), so 32/64-column scale groups do not cross the sweep boundary. For 32-k formats the boundary is 80.
  D weight/scale layout is sweep-major, then k-major. At most one 32-k scale word spans the boundary; the weight-scale
  hold registers retain it for the next sweep. Each RRAM word is read once. SRAM and the existing 80 × R final/shared accumulator RF do not grow;
  M18 applies each 32-k partial scale before the final-RF add (§9.1), with no extra block bank.
  Scale-first groups remain those of `chip_arch.md` §6; 128-k scales stay live across their four 32-k rows. Storage counts
  remain `matrix_words()`. Egress segmentation is independent of these compute-sweep boundaries.
- One V_snap per lane is captured at D start and held across all sweeps. V becomes 1 only after the final sweep commits.
  An extra sweep adds one MAC fill/drain pair to timing, for either BUS_FLOOR setting. It does not add stored words.
- M13: `PARTIAL_Y_FMT` is a stopped-PGM-only visit-slot register (M20), BF16 reset or FP32 for an EP visit (c > 1). It is independent of VACC_FP32.
  Ordinary c = 1 visits still emit BF16. The GPU sums EP outputs in FP32. BF16 partials add a documented rounding deviation;
  FP32 partials preserve the chip's FP32 combine and double output bytes.
- Let `e` be output bytes/element (2 or 4), `C = H_COLS`, and `S = min(floor(10240/(64*e)), floor(288/e))`: S = 80 BF16 or 40 FP32 columns/tile.
  Segment j covers the **local** range `[j*S, min((j+1)*S,C))` on every tile. There are `ceil(C/S)` segments, at most four.
  This preserves tile-major striping. A segment is not a contiguous global vector slice.
- Egress gathers all 64 tile packets for that range into ≤ 10 KiB reserved space. It writes each tile's contiguous piece at
  `token_offset + e*(tile_id*C + col_start)` in the destination vector. Adjacent tile pieces may be coalesced
  only when destination addresses are contiguous. For multi-segment outputs, each tile piece can be small
  (H=7168 first BF16 segment is 160 B/tile); PCIe TLP overhead is not modeled by the useful-link rate.
  Tile-group segments would coalesce more writes, but add subset/tail ownership and asymmetric payloads; this
  draft keeps common local-column segments for uniform lockstep control. Padding beyond logical H is dropped.
  DMA destination
  bounds cover exactly `n_tokens*H*e` bytes. Even a tile with zero logical tail columns sends one padded phit as completion;
  the hub uses the latched H/range to discard it.
- A token over 10 KiB reserves **both** existing 10 KiB buffers. Segment capture and DMA can use these buffers in turn, but
  another token cannot start until the final segment's DMA completes. A buffer cannot be overwritten until its own DMA
  completes. Egress may delay the next DRAIN while PCIe stalls. It counts 64 packets per {bank, slot, segment}.
- The last segment clears tile V only when its final up beat is accepted.
  Bank reuse follows the capture fence (§4.2); GU lookahead follows §4. No SRAM grows.
- For H = 7168 BF16, ranges are 80/32 local columns. For H = 8192 FP32 they are 40/40/40/8. Partial last packets incur the
  packet rounding in §6.2. Extra serialization, PCIe pacing and final-segment backpressure are checked by `python3 model/pass_sched_sim.py --check`.

### 4.5 Phase pipeline — M17 (user 2026-10-03)

M17 accepts this sequencer's analytical assumptions (user 2026-10-03).
`model/pass_sched_sim.py` exposes its assumed pipeline depths on the CLI.
Validation scope and physical limits are stated once in §10 items 3–5.

The earlier 64-cycle overhead comparison and validation tables are in
[data_bus_history.md](data_bus_history.md). Current assumptions are below.

**Command and read-port contract.**

- The hub builds `GU(0), GU(1), D(0), GU(2), D(1), ... , D(last)` across consecutive steps. The upcoming phase CMD can be
  issued while the current phase drains. The tile latches the full context at CMD receipt; two command slots support this
  bounded lookahead. CMD phase/pass id and explicit h/y banks prevent a last D from using the next step's context.
  UID-pool pressure may finish the prior visit's last D before admitting the
  next GU (chip_arch §5.6.2); this is common hub ordering, never a local stall.
- One RRAM read may issue per cycle. The current phase has priority until all its words have issued. Only then may the next
  acknowledged-command phase use otherwise idle read-port cycles. A commonly stalled current stream retains priority; it does not
  let future prefetch overwrite or bypass current words. No two phases read the same port in one cycle.
- `RRAM_LAT` is a parameter with legal range 1..min(4, `MAC_FILL`) (§4.7).
- M19 provisions `RRAM_LAT + 1` tagged slots for outstanding plus returned
  words. Depth `RRAM_LAT` suffices for steady one-word/cycle issue with same-cycle
  retirement. The extra slot is RTL margin, not a throughput requirement.
- Each slot holds one raw 1024 b word and its phase/word identity. A read issued
  at t returns at t+RRAM_LAT. Return delivery and old-owner consumption precede
  new-owner allocation on that edge. A new read cannot be consumed in its issue
  cycle. A scale changes live registers only when its own phase consumes it.
  Phase order and scale-first order are preserved.
- Queue data uses `128*(RRAM_LAT+1)` B/tile in flops, plus tags/control. Default depth is 2; each extra cycle adds 128 B/tile. This is separate from phase bias, weight scales and up slices. The complete state count is in §9.
- The phase can execute only when its CMD/context, operands, RRAM return and bank ownership are ready. All tiles apply the
  same deterministic fixed-latency rule. Local up credit availability does not decide phase eligibility; unstaged Y descriptors retain y-bank data; H always has a payload slot (§5). A missing X block causes a common stall. A pending D waits for the final quantized H
  write. Y-bank reuse follows the capture fence (§4.2); no bank-release CTRL is needed.
- SYNC done pulses carry ordered phase completion through the existing AND counters. They retire/check work and detect skew;
  they do not impose a per-phase round-trip barrier. The model asserts 64 independently recorded local start times (§10).

**M19 latency check.** `python3 model/pass_sched_sim.py --model deepseek-v4.1-flash --batch 1 --steps 1 --seed 1 --rram-lat 1`, repeated with latency 2 and 4. Each run includes the cold startup below and has zero RRAM-return stalls after prefetch.

| RRAM_LAT | Queue words | Queue data/tile |
|---:|---:|---:|
| 1 cycle | 2 | 256 B |
| 2 cycles | 3 | 384 B |
| 4 cycles | 5 | 640 B |

All three runs complete compute/capture/DMA at 18,465/18,694/21,945 cycles.

**Execution contexts.** Offsets, mode bits, loader tags and acknowledgment
demux are defined in chip_arch §5.6.1. The loader sends 17 ordered writes
and a read-back; all 64 sources must acknowledge before dependent CMDs.
A context cannot be overwritten while an issued command awaits its latch.
Pass/h/y state retains its snapshots, and X credits continue through copies.

**Assumptions accepted in M17 (user 2026-10-03).**

| Accepted term | Cost / scope |
|---|---|
| Intrinsic OVERHEAD | 16 cycles per logical GU+D pass, assumed 2×(4 fill + 4 drain); excludes resource waits |
| Additional D sweep | 8 cycles per extra sweep, assumed (4 fill + 4 drain); separate from stored words |
| Warm STEP_EDGE | Assumed 0 cycles per step with resident contexts and a continuous pipeline |
| Cold context + first CMD | First cold class 121 cycles; later class reload waits depend on available overlap |
| Geometry, format and transition constraints | Explicit X/H readiness, context miss, y/h-bank fence and segmented-egress waits; not folded into 16 |

**Scoped context example.**
`python3 model/pass_sched_sim.py --model qwen3-next-80b --batch 1 --steps 1 --seed 1 --json`
reports `context_wait_cycles=204`: the first-class startup in the table above
plus 83 uncovered later-class/command cycles. This is one isolated
B=1 case, not a universal startup or per-visit constant. Other batches and
available overlap change the measured aggregate. Its 11 preparation cycles
are charged separately; compute/capture/DMA complete at 2668/2765/4066 cycles.

Intrinsic calibration uses ideal X/H readiness and no drain for 1, 2 and 16 logical passes. Its slope/intercept separates
per-pass cost from cold startup. Real runs then use actual routing work lists, packet-rounded up-tree traffic, credits,
context ACKs and PCIe pacing. A cold continuous stream pays the startup term once; a stream with resident contexts has no warm step-edge charge. If a stream drains fully or a new
context is unavailable, the appropriate edge/context cost must be charged again.

The independent prediction uses work lists, stored-word counts and tree/buffer/DMA
recurrences, without observed scheduler waits. Adding observed waits instead is
an accounting check. Compute, final capture and DMA are separate endpoints;
bank release follows capture (§4.2), while descriptors survive through DMA (§4.3).

Run `python3 model/pass_sched_sim.py --check` for bias on/off across all six
weight formats and phase lifetimes. `python3 model/pass_sched_sim.py --suite --steps 3 --seed 1`
has 14 bias-free cases: V4.1, GLM-4.5 and Qwen3-Next at B=1/4/20/64,
H=7168 with two D sweeps, and one V4.1→Qwen3-Next transition.

Four current suite rows follow. Defaults are 1 GHz, link 3.15 GB/s, RRAM
latency 1, down/SYNC latency 12/11 cycles, activation/quantizer 4/4 cycles and the §4.5
pipeline assumptions.
Δ is measured minus independent prediction; reported contention/segment
residuals are not folded into OVERHEAD.

| Case | B | Passes | Compute (cycles) | Capture (cycles) | DMA (cycles) | Δ compute / capture (cycles) |
|---|---:|---:|---:|---:|---:|---|
| V4.1 | 20 | 338 | 814,002 | 872,978 | 879,251 | +0 / +0 |
| Qwen3-Next | 1 | 33 | 7,530 | 7,627 | 8,928 | +38 / +38 |
| Qwen3-Next | 20 | 519 | 115,063 | 138,675 | 141,180 | +39 / +39 |
| DeepSeek-V3.2, H=7168 | 20 | 387 | 1,115,164 | 1,211,403 | 1,212,704 | +0 / −20 |

Bias examples: `python3 model/pass_sched_sim.py --model gpt-oss-120b
--batch 4 --steps 3 --seed 1`, repeated with `--batch 20` or
`--transition-model deepseek-v4.1-flash`. Pre-U10 results are archived;
their command lines now include the newly charged preparation cost.

**Recurring service versus standalone completion.** The imported `model/pass_sched_sim.py::estimate_service()` takes actual
chip-local expert/token work. It expands virtual experts and R=4 passes, then uses three periodic visits to separate recurring
compute/output service from a final isolated H flush. Its occupancy is the maximum of recurring compute, capture, DMA and
fixed-buffer output bounds. Final standalone capture/DMA timestamps include the terminal drain and must not replace the
recurring occupancy in throughput calculations.

Reproduce service outputs with `python3 model/pass_sched_sim.py --service-example`.

**Sustained check (R8, 2026-10-07).** `python3 model/pass_sched_sim.py --sustained --jobs 4` runs 6 back-to-back micro-batches
(step 0 cold start excluded) through the full scheduler with its buffer-reuse checks active, and feeds the estimators the same routing.
V4.1 B = 16/20/24 (routed FP4 → shared FP8 class change every step): 211,527 / 264,553 / 307,758 cycles per micro-batch, equal to
`ffn_perf.step_cycles` and `estimate_service` (0.00%). Kimi-K3 alternating visits (routed H = 3584 ↔ shared H = 7168, geometry
change): 623,979 cycles per visit pair, equal to `ffn_perf` (0.00%).
- **Limitation (multi-visit layers):** per-visit `estimate_service` occupancy assumes the same visit repeats back to back. For the
  M12 shared visit with segmented output it serialises the output drain that really overlaps the next routed visit: 673,226 vs.
  623,979 cycles (+7.9% over the simulation, i.e. the simulation is 7.3% below it). `model_fit.py` sums per-visit occupancy, so
  its K3 layer service (model_support §5.6) is pessimistic by about this amount. The correct combination is
  `max(Σ_v standalone_compute_v + prep, Σ_v link_v, Σ_v wire_output_bound_v)`. Not applied: it changes the published §5 tables and
  the error is in the safe direction.

| Warm B=20, seed1 | Recurring compute | Standalone compute | Standalone capture / DMA | Terminal H flush |
|---|---:|---:|---:|---:|
| V4.1 | 272,064 cycles | 272,064 cycles | 331,040 / 337,314 cycles | 0 cycles |
| Qwen3-Next | 38,701 cycles | 38,776 cycles | 62,388 / 64,894 cycles | 75 cycles |

The repo example groups `build_work(preset,20,steps=1,seed=1)` memberships
by class/expert and calls `estimate_service(specs,20)` with warm contexts.
Empty contexts require reload; callers carry returned fingerprints, including
allocation/generation/mode. M12 visits use separate calls with their actual H.
EP calls include full delivered global headers and selected output precision.

Estimator limits are listed once in §10.

### 4.6 Phase-local BF16 bias (M18)

The physical virtual record stays **GU, D, bias tail**. Tail values are gate, up, down in tile column order, with zero final padding. `C_I=ceil(I_V/64)`, `C_H=ceil(H/64)`. Stored bytes are `2*(2*C_I+C_H)` and stored words are `ceil(bytes/128)`. Disabled bias has no tail or reads.

| Phase | Tail byte interval | Context data bound |
|---|---|---:|
| GU | `[0,4*C_I)` | 144 B, at most 2 words |
| D | `[4*C_I,4*C_I+2*C_H)` | 256 B, at most 2 words |

Each phase reads the stored words intersecting its interval before its normal matrix stream. It extracts only
its own values into a compact phase context. A boundary word shared by GU/D is reread. A D interval can
intersect three stored words while extracted D data fits two context words. The same latency-sized raw queue
carries these reads; no other return storage is assumed. Bias service charges actual phase reads, separately
from stored tail size.

One phase context holds **at most 256 B/tile** (M18/U12). Ownership is {phase, pass_id}; the
context retires after that phase's bias operands and result commits. GU never retains down bias for a
later D. The next phase stages bias only after retirement; late returns cannot update a reused context.
Reset/abort invalidates context tags and valid bits. There is no cross-phase bias epoch or h-bank bias
ownership.

GU bias precedes its BF16 output cast and ACT. D rereads down bias for each phase; virtual_index=0 and CMD first=1 select its nonzero use, once per logical expert, under §9.3's WPLACE/VACC rules. Later chunks store zero down bias. Bias is shared by n_tok lanes. The complete flop count is in §9.

Reproduce sizing with `python3 model/pass_sched_sim.py --bias-sizing`; numerical order with `python3 model/numeric_check.py`; actual read counts/timing with `python3 model/pass_sched_sim.py --check`.

| Bias sizing case | Stored words | GU phase reads | D phase reads | GU / D selected bytes |
|---|---:|---:|---:|---:|
| gpt-oss H=2880 | 2 | 1 | 2 | 92 / 90 B |
| H=5120, I_V=2304 | 3 | 2 | 2 | 144 / 160 B |
| H=8192, I_V=2304 | 4 | 2 | 3 | 144 / 256 B |

### 4.7 Rules previously held only by the models (G12, v0.11)

These rules were implemented in the models before they were written here. They are now spec contracts; the models are
their reference implementations.

| Rule | Contract | Spec home | Model lines |
|---|---|---|---|
| Pipeline parameters | `MAC_FILL` 4, `MAC_DRAIN` 4, `ACT_LAT` 4, `QUANT_LAT` 4, `RRAM_LAT` 1, prefetch depth `RRAM_LAT + 1`, down 12, SYNC up 11, `TILE_Y_LAT` 1 cycles (defaults) | §4.5, arith_cells.md | `pass_sched_sim.py` 30–51 |
| RRAM_LAT range | 1 ≤ `RRAM_LAT` ≤ min(4, `MAC_FILL`); the first word must return within phase fill | §4.5, §9 | `pass_sched_sim.py` 46–48 |
| Context copy cost | 17 CTRL writes + 1 read; reuse only of a context with no pending CMD; replacement prefers empty, then one not needed by the next two ops; cold cost 121 cycles | §8.3 context loader | `pass_sched_sim.py` 359–386, 905–920, 1016–1019 |
| Command lookahead | At most two phase CMDs beyond the executing phase; first D for a bank withheld by the capture fence | §8.3 phase issue | `pass_sched_sim.py` 359–386 |
| Broadcast order | CMD > H > loader CTRL > DRAIN > X (PGM absent in RUN) | §8.3 arbiter | `pass_sched_sim.py` 406–432 |
| H emission order | Per pass in GU-completion order; block j-major, lane-minor; block j waits for tiles floor(32j/C_I)..floor((32j+31)/C_I), usable one cycle after their last beat; H reaches tile h buffers `down + QUANT_LAT` later | §8.3 h assembler | `pass_sched_sim.py` 388–400, 413–417; `up_tree_sim.py` 389–408 |
| DRAIN policy | After the step's last D retires, tokens in slot order; one reservation per token (1 or 2 buffers); ≤ 2 DRAINs pending at hub and tile; segment j+1 after segment j's DMA; bank release after all final segments captured | §8.3 egress | `pass_sched_sim.py` 316–352, 434–480, 567–582 |
| Y read vs D commit | Y read at DRAIN arrival + `TILE_Y_LAT`, yields to a commit in the same cycle | §9.5 | `pass_sched_sim.py` 482–517 |
| Up-tree arbiter timing | Packet-held RR, `rr` = grant + 1 after `last`, no bubble; ≤ 2 pops/cycle at nodes, 1 at hub; data S + 3, credit S + 1 | §5.1, §7.3 | `up_tree_sim.py` 167–229, 325–360 |
| Tile up bounds | ≤ 2 H, ≤ 2 Y, ≤ 2 STATUS, ≤ 6 queued; one started packet | §5, §9.4 | `up_tree_sim.py` 247–272 |

## 5. Flow control and lockstep

- **Down:** all tiles see identical flits at the same cycle and consume them with identical fixed timing, because RRAM reads have
  SRAM-like fixed latency. The tiles' x FIFOs therefore always hold the same amount.
  - The hub runs **credit-based flow control** (128 credits) against the tiles' x FIFO, which is identical in every tile.
  - Credits come back on the **SYNC tree**: each node passes a credit up only after all 4 children have returned it.
    This keeps the hub correct and also detects lockstep mismatches (for debug).
- **x FIFO (per tile):** **one shared arrival-order FIFO**, 128 entries × (512 b + 4 b sideband {`is_XS`, `lane[3]`}) = 8,256 B.
  There is no per-lane partition; the mandated send order below makes the aggregate hub credit exact, so a single-token pass
  or a lane-skewed burst can't exceed physical storage (a lane-0 burst is an illegal send order).
- **Mandated send order (x streamer), equal to the GU consumption order:**
  - Per pass, with H_KB=ceil(H/32), for g = 0..ceil(H_KB/64)−1: `XS(g)` for lanes 0..n_tok−1, then `X` idx 32g..min(32g+31, ceil(H/64)−1), idx-major, lane-minor. The final XS/X pads unused bytes; only logical H is consumed.
  - No X/XS interleaving across passes: every `X`/`XS` flit of pass p is sent before any of pass p+1. `CMD`, `H`, `CTRL` and
    `PGM` flits don't enter the x FIFO and may be interleaved by the broadcast arbiter.
- **Pop and staging:** the tile pops ≤ 1 entry per cycle, in order, into double-buffered operand staging: 2 × R × 64 B `X`
  registers + 2 × R × 64 B scale registers = 1,024 B at R = 4. One `sync[0]` pulse per physical entry popped (`XS` or `X`).
  For weight bits `wbits` and GU columns `2*C_I`, a 32-k row needs `G=ceil(2*C_I/(1024/(32*wbits)))` data
  words. Ignoring scale-word gaps, required X rate is `n_tok/(2*G)` pops/cycle, plus XS demand once per 32 X
  indices. Including stored scale reads, full-pass average demand is
  `n_tok*(ceil(H/64)+ceil(ceil(H/32)/64))/GU_words` pops/cycle. The generic demand can exceed one pop/cycle
  (Qwen3-Next); the scheduler must charge the resulting common operand stall. V4.1 FP4 has G=9 and X rate
  n_tok/18.
  The scale registers are double-buffered too, so `XS(g+1)` loads while group g is still in use and group boundaries cost no
  stall (a single scale buffer would stall about 2·n_tok cycles per boundary and lengthen the 1530-cycle GU pass).
- **Up:** **credit-based** on every link, because pipeline registers on the wires make a combinational ready impractical.
  Each node arbitrates round-robin per packet (§7). Tile payload storage is bounded:

  | Item | Bound / owner |
  |---|---|
  | Shared payload slots | 2 × 288 B, H_UP or Y_UP |
  | Dedicated H_UP slot (M22) | 288 B; GU never parks H_UP in an h bank |
  | Pending data descriptors | At most 2 H and 2 Y per tile |
  | Started leaf packet | At most one; holds its slot through accepted LAST |
  | Unstaged Y descriptor | Refers to its retained y bank |

  H staging has priority: use the dedicated slot, then a free shared slot. If
  needed, unstage an unlaunched Y and regenerate it from its retained y bank.
  Never evict H or a started packet. Keep FIFO launch order; staging priority
  does not reorder packets. Two h banks bound live H descriptors at two. A
  started Y can occupy only one shared slot. The other shared slot and dedicated
  slot can therefore hold both H payloads. GU always has parking space.

  Y reads require a shared-slot reservation and yield to D commit at the actual
  tile read edge. No tile may stall phase execution or H acceptance because of
  local up credits, payload slots, or bank-address hazards. A reservation fault
  raises an error; it never pauses one tile. Common waits belong to the hub
  schedule and common bank/operand readiness rules.

  The hub has 2 × 18,432 B BF16 h assembly and 2 × 10 KiB egress buffers. It paces
  Y with DRAIN and counts 64 packets per {ybank, y_slot, segment}. A token
  completes only after its final segment (§4.2).
- **Per-source order:** the up tree never reorders packets from one source (one FIFO per child, packet-held round-robin, in-order
  hub input FIFOs). The programming abort relies on this (§6.3).
- **SYNC bundle (5 wires per link):**
  - `sync[0]` is an AND-combined x-credit pulse: one per `X`/`XS` entry popped.
  - `sync[1]` is an AND-combined phase-done pulse (one GU and one D pulse per logical pass); its ordered retirement rule is §4.5.
  - `err` is an OR-combined sticky error line.
  - `pgm_busy` is a level, registered OR: any rpgm SPI operation active or unconsumed PROGRAM data in its buffer (`docs/chip_arch.md` §6.4).
  - `pgm_unsafe` is a sticky level, registered OR of the rpgms' `MACRO_UNSAFE` (POLL timed out with macro busy unknown).
  - `pgm_busy` and `pgm_unsafe` feed the programming stop FSM in the PGM hub (`docs/chip_arch.md` §6.8, D10).
- **Stalls:** if x isn't ready, **all tiles stall together**, because they all check the same FIFO state. No global stall wire is needed.

**Layout SYNC (5 b)** — `sync_out` of a tile, `sync_up` of a node, `sync_in[q]` at the hub

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 1 | `sync0` | x-credit pulse (AND-combined) |
| 1 | 1 | `sync1` | Phase-done pulse (AND-combined) |
| 2 | 1 | `err` | Sticky error level (OR) |
| 3 | 1 | `pgm_busy` | Level (OR) |
| 4 | 1 | `pgm_unsafe` | Sticky level (OR) |

### 5.1 Credit signalling and reset values (v0.11)

Each up link has one credit-return bus from receiver to sender, pipelined through the same number of wire stages S as the
data (`CH_STAGES` of the receiving node, §7.2). It carries the number of input-FIFO entries popped in that cycle: 2 bits
(0–2) into node inputs, whose 2:1 gearbox may pop two entries per cycle, and 1 bit into the hub, which pops at most one
(P3-7). Timing follows `model/up_tree_sim.py` lines 167–195 (`Link`): a beat launched in cycle c is poppable at the receiver
from c + S + 3 (launch register, S stages, input register, FIFO write); a pop in cycle c returns its credit to the sender's
counter in cycle c + S + 1. The round trip 2S + 4 equals the FIFO depth, so a link streams one beat per cycle.

| Link | S | Receiver FIFO (entries × bits) | Credit wire | Sender reset credits |
|---|---:|---|---:|---:|
| tile → L1 | 1 | 6 × (128 + 24) | 2 b | 6 |
| L1 → L2 | 2 | 8 × (256 + 24) | 2 b | 8 |
| L2 → hub | 4 | 12 × (512 + 24) | 1 b | 12 |
| hub x streamer → tile x FIFO | 12 down | 128 × (512 + 4), identical in all tiles | `sync[0]` AND tree, L_up = 11 | 128 |

- A credit counter never exceeds its reset value; a return that would exceed it sets tile `UP_CREDIT`, node `CREDIT_ERR` or
  hub `X_CREDIT` and is discarded. A beat arriving at a full FIFO is dropped with node `FIFO_OVF` / hub `UP_PROTO`.
- **Seeding:** credits are seeded only by reset. Sender counters reset to the receiver depth; FIFOs reset empty; the
  credit and data pipelines reset to idle. Both ends and the wires between them are in the same `core_clk` reset (D9,
  chip_arch §3), so no credit message is sent at start-up and nothing is in flight. No reseed exists outside reset; PGM
  `credit[a]` reseeding belongs to the PGM hub (chip_arch §6.8).

### 5.2 Reset, initialization and tree-ready handshake (v0.11)

| Step | Action | Condition to advance |
|---:|---|---|
| 1 | CRG asserts core reset (`por_n`, `sw_rst core` or the whole-chip `wdt_rst`, chip_arch §3.2 D17) on hub, nodes, tiles, rpgm and PGM hub core side | — |
| 2 | Release: `core_rst` is released through the balanced pipelined reset tree of chip_arch §3.2, `CORE_RST_STAGES` flops (default 4) along the clock H-tree with equal depth to every tile, node and the hub, so all of them leave reset in the **same** `core_clk` cycle (no skew; lockstep starts at reset) | — |
| 3 | Out of reset: credit counters at §5.1 values, SYNC counters 0, FIFOs empty, x credits 128, CTX tags invalid, V = 0, command slots empty, h/y owners clear, rpgm frozen, PGM stop FSM in `PGM_STOPPED`. SRAM contents are not cleared (V bits make y safe; h/x are written before read). Each tile/node sets `INIT_DONE` after `INIT_CYCLES` (parameter, default 0) | — |
| 4 | Hub tree-init FSM waits `TREE_INIT_CTRL.SETTLE` cycles (default 64 ≥ 12 down latency + margin; release itself has no skew) | Counter expires |
| 5 | It issues two loader-tag CTRL reads: 0x7E `NODE_ID` (offset 0x000) and 0x7F `TILE_ID` (offset 0x000) | — |
| 6 | It collects 20 + 64 replies (§6.3 reply rule); each reply needs `ID` = `src`, `INIT_DONE` = 1, `err` = 0 | All replies → `HUB_STATUS.TREE_READY` = 1. Missing/duplicate/bad reply or `CTRL_RD_TIMEOUT` → `HUB_ERR.TREE_INIT`, IRQ |
| 7 | While `TREE_READY` = 0 the sequencer, x streamer, PGM flit path and APB→CTRL bridge issue nothing (the bridge answers `PSLVERR`) | — |
| 8 | Firmware configures nodes/tiles/rpgm through the bridge (broadcast windows), then the visit table (firmware_arch §6.4) | — |

Recovery: `TREE_INIT_CTRL.RETRY` reruns steps 4–6 when `QUIESCE_STATUS` is all ones; otherwise `sw_rst core`. The handshake
uses only existing CTRL/STATUS paths and fails safe (a dead tile or node produces a timeout, never a false ready) (P3-8,
user 2026-10-07).

## 6. Flit and packet formats

### 6.1 Down flits (512-bit payload + 32-bit sideband)

Sideband fields: `type[3] | pass_id[8] | lane[3] | idx[10] | last[1] | rsvd[7]`

**Bit conventions (v0.11).** The `Layout` tables below are the bit-exact contract; `|` field lists are summaries.
Bit 0 is the LSB. In each table the first-listed field sits at bit 0 and fields follow in ascending LSB order.
Multi-byte values are little-endian; packed element i of width w occupies bits `[w*i+w-1 : w*i]` (same rule as the
RRAM word, `model/stored_word.py`). `{a, b}` concatenations are Verilog order (a is more significant). Every table is
checked for contiguity, overlap and total width by `python3 model/flit_check.py`. The bit order is P3-1 (user 2026-10-07).

**Layout DN_SB (32 b)** — down sideband

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 3 | `type` | 0 CMD, 1 X, 2 XS, 3 H, 4 CTRL, 5 PGM; 6–7 reserved |
| 3 | 8 | `pass_id` | CMD/X/XS/H: pass id. CTRL: request tag (§6.3). PGM: target tile 0–63 |
| 11 | 3 | `lane` | X/XS/H: token lane 0..n_tok−1 (4–7 illegal). Zero for CMD/CTRL/PGM |
| 14 | 10 | `idx` | X: 64-k index. XS: scale group. H: 32-value block. PGM: beat 0–31. Zero for CMD/CTRL |
| 24 | 1 | `last` | PGM: last beat of the chunk. Zero for other types |
| 25 | 7 | `rsvd` | Zero |

| Type (code) | Payload | Count |
|---|---|---:|
| `CMD` (0) | One fixed 512 b phase descriptor (layout below); class/context and virtual-expert flags plus explicit banks | 2 per logical GU+D pass; 1 for SCAN |
| `X` (1) | 64 FP8 E4M3 x values for token `lane`, k = 64·idx … 64·idx+63; final flit padded | ceil(H/64) |
| `XS` (2) | 64 UE8M0 scales per 32 k for token `lane`, group `idx`; final flit padded | ceil(ceil(H/32)/64) |
| `H` (3) | 32 BF16 h values for token `lane`, h index 32·idx …; final flit padded | ceil(I_v/32) |
| `CTRL` (4) | DRAIN with explicit segment/range, context register writes/read, counter clear, programming ops 4–8 | as needed |
| `PGM` (5) | 64 B of RRAM programming data for one tile (§6.3) | programming only |

**CMD payload packing** (bit widths; unused lane records and reserved bits are zero):

| Field group | Bits |
|---|---:|
| phase {GU,D,SCAN,reserved}[2], visit slot[7], class {routed,shared,dense,reserved}[2], context[1] | 12 |
| virtual-expert index[8], first[1], last[1], expert base word[21], n_tok[3] (1–4), ybank[1], hbank[1], STEP_BEGIN[1], STEP_END[1], global expert id[16] | 54 |
| Common-header padding | 30 |
| Four lane records: {y_slot[6], weight_FP32[32], is_shared[1], reserved[1]} | 160 |
| Compute: step_id[32] + reserved[224]; SCAN overlays all 256 b per §6.3 | 256 |
| **Total** | **512** |

**Layout CMD (512 b)** — phase command payload; lane record l (0–3) starts at bit 96 + 40·l

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 2 | `phase` | 0 GU, 1 D, 2 SCAN, 3 reserved |
| 2 | 7 | `visit_slot` | 0..LAYER_SLOTS−1 |
| 9 | 2 | `class` | 0 routed, 1 shared, 2 dense, 3 reserved |
| 11 | 1 | `context` | 0 CTX0, 1 CTX1 |
| 12 | 8 | `virtual_index` | 0..VSPLIT−1 |
| 20 | 1 | `first` | 1 iff virtual_index = 0 |
| 21 | 1 | `last` | 1 iff virtual_index = VSPLIT−1 |
| 22 | 21 | `expert_base_word` | 128 B word address of the virtual-expert record (GU at +0, D after GU, bias tail at BIAS_OFFSET) |
| 43 | 3 | `n_tok` | Binary token count: 1–4 for GU/D, 0 for SCAN; 5–7 reserved |
| 46 | 1 | `ybank` | y bank written by D (carried unchanged on GU) |
| 47 | 1 | `hbank` | h bank written by GU's H and read by D |
| 48 | 1 | `step_begin` | First GU CMD of the step |
| 49 | 1 | `step_end` | Final D CMD of the step |
| 50 | 16 | `global_expert_id` | Routed global id (debug/EP); zero for shared/dense |
| 66 | 30 | `rsvd_hdr` | Zero |
| 96 | 6 | `lane0_y_slot` | Token slot 0–63 in the y bank |
| 102 | 32 | `lane0_weight` | FP32 routing/shared weight (BF16 header value widened, M5) |
| 134 | 1 | `lane0_is_shared` | Lane is a shared-expert membership |
| 135 | 1 | `lane0_rsvd` | Zero |
| 136 | 6 | `lane1_y_slot` | As lane 0 |
| 142 | 32 | `lane1_weight` | As lane 0 |
| 174 | 1 | `lane1_is_shared` | As lane 0 |
| 175 | 1 | `lane1_rsvd` | Zero |
| 176 | 6 | `lane2_y_slot` | As lane 0 |
| 182 | 32 | `lane2_weight` | As lane 0 |
| 214 | 1 | `lane2_is_shared` | As lane 0 |
| 215 | 1 | `lane2_rsvd` | Zero |
| 216 | 6 | `lane3_y_slot` | As lane 0 |
| 222 | 32 | `lane3_weight` | As lane 0 |
| 254 | 1 | `lane3_is_shared` | As lane 0 |
| 255 | 1 | `lane3_rsvd` | Zero |
| 256 | 32 | `step_id` | Step identity; SCAN overlays bits 256–511 (§6.3) |
| 288 | 224 | `rsvd_compute` | Zero |

- **`n_tok` encoding:** plain binary count. Lanes l ≥ n_tok are unused and their records are zero. GU/D with n_tok 0 or
  5–7, SCAN with n_tok ≠ 0, phase 3 or class 3 is illegal (receiver rule below).

**Layout X (512 b)**

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 512 | `x[0..63]` | Byte j = FP8 E4M3 x at k = 64·idx + j of token `lane`; bytes with k ≥ H are zero |

**Layout XS (512 b)**

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 512 | `s[0..63]` | Byte j = UE8M0 scale of 32-k block 64·idx + j of token `lane`; blocks ≥ H_KB are zero |

**Layout H (512 b)**

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 512 | `h[0..31]` | Element j (16 b) = BF16 h at index 32·idx + j of token `lane`; indices ≥ I_v are zero |

**Down receiver rules (reserved codes).** Reserved bits are not checked (receivers ignore them; P3-2).

| Condition | Receiver | Action |
|---|---|---|
| `type` 6–7 | Tiles, nodes | Drop the flit (nodes still forward it); tile `ERR_STATUS.PROTO_TYPE`, node `ERR.PROTO_ERR` |
| CMD `phase` 3, `class` 3, illegal `n_tok`, or a CMD while both command slots are full | Tile | Drop the CMD; no slot, no sync[1] pulse; `ERR_STATUS.CMD_ILLEGAL`. All tiles drop identically, so the hub `SEQ_WDOG` (§8.3) ends the wait |
| X/XS/H `lane` ≥ n_tok of its pass, or X/XS out of the §5 order | Tile | Drop; `ERR_STATUS.X_ORDER` (X/XS) or `H_ORDER` (H) |
| CTRL `op` 9–15 addressed to this target | Tile, node | Drop, no reply; tile `PROTO_CTRL`, node `CTRL_ERR` |
| CTRL `target` 84–125 | — | Matches no receiver. The APB→CTRL bridge and loader never generate it (chip_arch §4.2 decode) |

All register fields named below (`ERR_STATUS`, `ERR`, `HUB_ERR`, …) are in `spec/regs/{tile,node,hub}.json` and rendered in
`docs/regmap.md`.

Geometry and formats come from the named CTRL context and are latched at CMD receipt (§4.3); they are not looked up later
from live registers. `first/last` name the first/final I chunk of one logical expert, not the step.
Validate first=(virtual_index=0) and last=(virtual_index=VSPLIT−1).
Last retires the logical-expert chunk sequence; it changes no arithmetic.
Down bias is applied only
on `first`, and VACC_FP32 is a latched class mode. Routing BF16 weights are widened to FP32 without restoring lost bits (M5).
Unused lane slots never update y. There are **two explicit phase CMDs per logical expert/token pass**, one GU and one D.
Both carry the same pass_id, step_id[32], h-bank and {visit, class, expert, chunk, lanes} identity; the phase distinguishes them. A separate
D CMD permits GU(p+1) lookahead while D(p) waits for its h bank. Each phase produces one ordered SYNC pass-done pulse; the
sequencer associates that pulse with its outstanding phase queue. pass_id is not reused until both phases and the h consumer
retire. STEP_BEGIN is asserted only on the first GU CMD of the step; STEP_END only on its final D CMD. A SCAN has one phase CMD and no GU/D pair.

**The hub re-packs h:** tiles produce 36-column slices, but D consumes 32-column blocks. The hub's h assembler collects all 64 slices
and broadcasts h in 32-value blocks, in D consumption order.

### 6.2 Up packets (phit = 128 bits; header in the sideband)

Each up beat carries 1, 2 or 4 phits (at the tile, L1 output or L2 output respectively) plus a **24-bit sideband**:
`type[2] | src[7] | tag[8] | last[1] | nphit[2] | rsvd[4]`.
- `src` is 0–63 for tiles, 64–67 for L2 nodes (0x40 + quadrant) and 68–83 for L1 nodes (0x44 + index); 84–127 are reserved.
- `tag` is the pass_id (`H_UP`), {`ybank[1]`, `y_slot[6]`, zero[1]} (`Y_UP`) or the subtype (`STATUS`).
- `Y_UP` uses reserved sideband bits [1:0] for `segment[2]`, leaving two reserved bits; width stays 24 b. Format and local
  range come from the bank's latched context and the outstanding DRAIN. No new header phit is added.
- `nphit` is the number of valid phits in the beat; only a packet's last beat can be partial.
- There is no header phit, and a beat never mixes two packets.
- **Partial last phit:** receivers derive valid bytes from the latched pass/bank and range. Padding is zero and counted as a
  phit. For H_UP the logical bytes/tile are `2*ceil(I_v/64)*n_tok`; for Y_UP they are `e*range_columns` (tail H trimmed).
  A zero-valid tail tile emits one zero phit so egress still observes 64 completions.

**Layout UP_SB (24 b)** — up sideband, H_UP and STATUS

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 2 | `type` | 0 H_UP, 1 Y_UP, 2 STATUS, 3 reserved |
| 2 | 7 | `src` | 0–63 tile, 64–67 L2, 68–83 L1; 84–127 reserved |
| 9 | 8 | `tag` | H_UP: pass_id. STATUS: subtype/request tag (§6.3). Y_UP: layout Y_TAG |
| 17 | 1 | `last` | Last beat of the packet |
| 18 | 2 | `nphit` | Valid phits in the beat minus 1 (1–4 phits; P3-3) |
| 20 | 4 | `rsvd` | Zero |

**Layout UP_SB_Y (24 b)** — up sideband, Y_UP

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 2 | `type` | 1 |
| 2 | 7 | `src` | Tile 0–63 |
| 9 | 8 | `tag` | Layout Y_TAG |
| 17 | 1 | `last` | Last beat |
| 18 | 2 | `nphit` | Valid phits minus 1 |
| 20 | 2 | `segment` | Egress segment 0–3 (§4.4) |
| 22 | 2 | `rsvd` | Zero |

**Layout Y_TAG (8 b)** — `{ybank[1], y_slot[6], zero[1]}`

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 1 | `zero` | 0 |
| 1 | 6 | `y_slot` | Token slot |
| 7 | 1 | `ybank` | y bank |

**Layout H_UP_PHIT (128 b)** — phit p of a tile's H_UP packet

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 128 | `e[0..7]` | Element i (16 b BF16) = packet element 8p + i. Element e = lane·C_I + c (lane-major), c = local h column, global h index t·C_I + c for tile t, C_I = ceil(I_v/64). Elements ≥ C_I·n_tok are zero |

**Layout Y_UP_PHIT_BF16 (128 b)** — phit p of a BF16 Y_UP packet (e = 2)

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 128 | `y[0..7]` | Element i = BF16 y of local column col_start + 8p + i; columns beyond the DRAIN count are zero |

**Layout Y_UP_PHIT_FP32 (128 b)** — phit p of an FP32 Y_UP packet (e = 4, EP only)

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 128 | `y[0..3]` | Element i = FP32 y of local column col_start + 4p + i; columns beyond the DRAIN count are zero |

**Up receiver rules.** A node or the hub drops a packet with `type` 3 (all beats through `last`) and sets node
`ERR.PROTO_ERR` / hub `HUB_ERR.UP_PROTO`. The hub drops STATUS tags 0xF4–0xFF with `UP_PROTO`. An H_UP whose tag matches no
armed h-assembly bank, or a Y_UP matching no outstanding DRAIN, is dropped with `HUB_ERR.H_UP` / `Y_UP`.

| Type (code) | Payload | Phits / tile |
|---|---|---:|
| `H_UP` (0) | One packet/pass: lanes 0 … n_tok−1, ceil(I_v/64) BF16 values each; padding stripped during assembly | ceil(2*ceil(I_v/64)*n_tok/16) |
| `Y_UP` (1) | One packet/token/segment: local output range, BF16 or FP32 selected by bank context | max(1,ceil(e*range_columns/16)) |
| `STATUS` (2) | Register read-back or event; subtype in `tag` (§6.3) | 1 |

**Packet-rounded serialization:** if a tile packet has P phits, its leaf/L1/L2-root beats are P/ceil(P/2)/ceil(P/4).
The hub's serialization floor is `sum_tiles ceil(P_tile/4)` cycles. For equal packet lengths this is `64*ceil(P/4)`.
Tail tiles can have fewer logical columns and smaller packets, including a one-phit empty completion; sum each tile's
rounded packet separately. Segmented Y sums the per-tile bound over all segments. Rounding is applied per packet at each
link, never after pooling payload bytes. Completion also includes wire latency,
credits and arbitration (`up_tree_sim.py`); this bound alone is not a lockstep proof.

### 6.3 Management and programming traffic (v0.3; stop/abort ops v0.4)

**`CTRL` payload** (first 64 bits of the flit; the sideband `pass_id` carries the `tag`):
`op[4] | target[7] | addr[12] | data[32] | rsvd[9]`

| `op` | Name | Fields / effect at the tile |
|---:|---|---|
| 0 | `DRAIN` | addr[6:0] = {ybank, y_slot}, addr[8:7] = segment; data[7:0] = local column start, data[15:8] = column count, data[16] = last segment. Target all tiles. Range/order must match latched bank context; V clears only after the last segment leaves (§4.4) |
| 1 / 2 / 3 | register write / register read / counter clear | `addr`, `data` |
| 4 | `PGM_FREEZE` | rpgm launches no new command (STREAM page, RAW, READ); active commands run to completion |
| 5 | `PGM_THAW` | Ends the freeze; legal only in PGM mode with no `SCAN` reservation held |
| 6 | `PGM_ABORT` | Per tile or broadcast: end SPI transfer, poll macro, discard slots and `READ_VALID`, enqueue `PGM_EVENT(ABORTED)` last |
| 7 | `MACRO_RECHECK` | RDSR; clears `MACRO_UNSAFE` if the macro reads not-busy |
| 8 | `MACRO_RESET` | Pulse the area's macro reset pin (if the RRAM macro has one), then RDSR as op 7 |

Ops 7/8 have no CTRL register address: firmware writes rpgm `MACRO_OP` (tile window 0x7FC, value 1 → op 7, 2 → op 8; chip_arch §6.4, P4-15) and the APB→CTRL bridge emits the op for that target or for all tiles (0x7F), with `addr` = 0 and `data` = 0. They are delivered under `STOP_ADMIT`. The tile (0x000–0x3FF, `tile.json`) and rpgm (0x400–0xFFF, `rpgm.json`) windows share each 4 KiB tile slot.

**Layout CTRL (512 b)** — the sideband `pass_id` carries the request tag

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 4 | `op` | Table above; 9–15 reserved |
| 4 | 7 | `target` | 0–63 tile, 64–83 node, 0x7E all nodes, 0x7F all tiles; 84–125 reserved |
| 11 | 12 | `addr` | Ops 1–2: byte offset in the target's 4 KiB window, bits [1:0] zero. Op 0: layout CTRL_DRAIN_ADDR. Ops 3–8: zero |
| 23 | 32 | `data` | Op 1: write data. Op 0: layout CTRL_DRAIN_DATA. Others: zero |
| 55 | 9 | `rsvd` | Zero |
| 64 | 448 | `rsvd_payload` | Zero |

**Layout CTRL_DRAIN_ADDR (12 b)** — `addr` of op 0, `{segment[2], ybank[1], y_slot[6]}`

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 6 | `y_slot` | Token slot |
| 6 | 1 | `ybank` | y bank |
| 7 | 2 | `segment` | Egress segment 0–3 |
| 9 | 3 | `rsvd` | Zero |

**Layout CTRL_DRAIN_DATA (32 b)** — `data` of op 0

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 8 | `col_start` | First local column of the segment |
| 8 | 8 | `col_count` | Local columns in the segment (≤ S, §4.4) |
| 16 | 1 | `last_segment` | 1 on the token's final segment (V clears after its last beat) |
| 17 | 15 | `rsvd` | Zero |

- `target`: 0–63 tile, 64–83 node, 0x7E all nodes, 0x7F all tiles. Nodes and tiles ignore targets that aren't theirs.
- Op 3 (counter clear) clears every saturating counter of the target (tile `CNT_*`, node `UP_*`, `SYNC_SKEW_MAX`,
  `CNT_*`); it does not clear sticky error bits, which are W1C register writes (P3-4).
- A read is answered by `STATUS` with the same `tag`. Broadcast reads are answered by every target.
- **Expected reply count (G21).** Each read requester (APB→CTRL bridge, hub context loader, tree-ready handshake) keeps,
  per outstanding tag, an 84-bit source bitmap and completes when every expected source has replied:

  | Read target | Replies expected | Expected `src` |
  |---|---:|---|
  | 0–63 | 1 | That tile |
  | 64–83 | 1 | That node |
  | 0x7F (all tiles) | 64 | 0–63 |
  | 0x7E (all nodes) | 20 | 64–83 |

  The context loader reads only CTX mode words in tiles, so it always expects 64 (0x7F); the tree-ready handshake (§5.2) issues
  one 0x7E and one 0x7F read. A reply from an unexpected or already-seen `src`, or a reply with no outstanding tag, is dropped
  with `HUB_ERR.STATUS_UNEXPECTED`. A requester waiting longer than `CTRL_RD_TIMEOUT` sets its error (`CTX_ACK`, `TREE_INIT`)
  and frees the tag. For the APB bridge (chip_arch §4.2) a broadcast read returns the OR of all reply data with `PSLVERR` if any
  reply has `err` = 1 or the count times out (P3-5); per-source values need unicast reads.
- Ops 4–6 are issued by the programming stop FSM and abort sequencer in the PGM hub, which own their timing and fences
  (`docs/chip_arch.md` §6.8; rpgm behaviour in chip_arch §6.4). Ops 7–8 (macro recovery) are issued by firmware through the APB→CTRL
  bridge and are the only rpgm *operations* that run through `PGM_FREEZE` / STOP_ADMIT; plain register reads/writes (ops 1–3)
  start nothing (`docs/chip_arch.md` §6.8). The down tree is in order **from the broadcast arbiter output**; since
  `CTRL` outranks `PGM` at the arbiter (§8), those sequences issue `PGM_FREEZE` / `PGM_ABORT` only after the PGM hub has no
  `PGM` flit pending at the arbiter.

**`PGM` flit:** sideband `pass_id` = target tile (0–63), `idx` = beat within the 2 KiB chunk (0–31), `last` = chunk end
(a short last chunk ends early, closed by length from `STREAM_LEN[a]`, `docs/chip_arch.md` §6.3; lengths are multiples of 128 B).
Payload = 64 B of the area's image stream, in order. Only the target tile's rpgm accepts it. `PGM` flits don't touch x credits
or SYNC pulses. **A frozen rpgm drops a `PGM` flit and sets an error** (in RUN mode every rpgm is permanently frozen).
A completed READ result sits in slot 0 with `READ_VALID` = 1 and does not count as `pgm_busy` (`docs/chip_arch.md` §6.4).

**Layout PGM (512 b)**

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 512 | `data[0..63]` | Byte j = image-stream byte 64·idx + j of the current 2 KiB chunk for area = sideband `pass_id` |

**Tile event order:** `PGM_CREDIT` and `PGM_EVENT` come from **one ordered per-tile event FIFO** feeding the tile's `STATUS`
path; there are no separate generators. Together with per-source order on the up tree (§5), every credit sent before an abort
arrives at the hub before `PGM_EVENT(ABORTED)`, so `ABORTED` is a credit fence: the PGM hub reseeds that area's credits only
when it arrives.

**`STATUS` subtypes** (`tag` field of an up packet whose type is `STATUS`; 1 phit):

| `tag` | Meaning | Payload |
|---|---|---|
| 0x00–0x7F | APB→CTRL read-back, echoing the read tag | data[32], addr[12], error bit |
| 0x80–0xEF | Hub context-loader read-back | data[32], addr[12], error bit |
| 0xF0 `PGM_CREDIT` | One rpgm 2 KiB slot freed | area (= src) |
| 0xF1 `PGM_EVENT` | rpgm event, `code`: 0x00 `DONE`, 0x01 `ERR`, 0x02 `ABORTED`, 0x03 `UNSAFE` (POLL timeout with macro busy unknown); others reserved | code[8], ERR_ADDR[32], pages written |
| 0xF2 `SCAN_CRC` | SCAN region result | CRC32C[32], n_words[22], region_id[16]; remaining bits zero |
| 0xF3 `ALARM` | Sticky error detail (also asserted on `err`) | error bits |
| 0xF4–0xFF | Reserved; hub drops with `HUB_ERR.UP_PROTO` | — |

STATUS packets are one phit (128 b); the payload layouts follow. `src` in the sideband names the replying tile or node.

**Layout STATUS_REG (128 b)** — tags 0x00–0xEF

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 32 | `data` | Register value (zero on error) |
| 32 | 12 | `addr` | Echoed offset |
| 44 | 1 | `err` | Reserved/unaligned offset or refused access |
| 45 | 83 | `rsvd` | Zero |

**Layout STATUS_PGM_CREDIT (128 b)** — tag 0xF0

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 7 | `area` | Area = tile id (= `src`) |
| 7 | 121 | `rsvd` | Zero |

**Layout STATUS_PGM_EVENT (128 b)** — tag 0xF1

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 8 | `code` | 0x00 DONE, 0x01 ERR, 0x02 ABORTED, 0x03 UNSAFE; others reserved (PGM hub treats them as ERR) |
| 8 | 32 | `err_addr` | rpgm `ERR_ADDR` (area byte address of the first failed page) |
| 40 | 24 | `pages` | Pages written (saturating) |
| 64 | 64 | `rsvd` | Zero |

**Layout STATUS_SCAN_CRC (128 b)** — tag 0xF2

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 32 | `crc32c` | CRC32C over the n_words read words |
| 32 | 22 | `n_words` | Echoed from the SCAN CMD |
| 54 | 16 | `region_id` | Echoed from the SCAN CMD |
| 70 | 58 | `rsvd` | Zero |

**Layout STATUS_ALARM (128 b)** — tag 0xF3

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 0 | 32 | `err_status` | Tile `ERR_STATUS` or node `ERR` value when sent |
| 32 | 5 | `first_bit` | `ERR_FIRST.BIT` (node: lowest set bit) |
| 37 | 3 | `rsvd0` | Zero |
| 40 | 8 | `first_pass_id` | `ERR_FIRST.PASS_ID` (node: zero) |
| 48 | 80 | `rsvd1` | Zero |

**ALARM rule (P3-6).** A tile or node sends one ALARM when `ERR_STATUS & ~ALARM_MASK` goes from zero to non-zero, and drives
`err` while it is non-zero. No further ALARM is sent until firmware clears the unmasked bits (W1C), which bounds STATUS
traffic. Node `LOCKSTEP_ERR` drives `err_up` even when masked.

The hub demultiplexes by `tag`: `PGM_CREDIT` and `PGM_EVENT` go to the PGM hub, `SCAN_CRC` to the hub's 64-entry scan result table,
`ALARM` to the CPU interrupt, and register replies to the APB→CTRL bridge (tags <0x80) or hub context-loader (0x80–0xEF).

**`SCAN` phase:** one CMD with phase = SCAN. Its reserved 256 b payload overlay carries
`base_word[21] | n_words[22] | region_id[16] | reserved[197]` (base and count in 128 B words). n_words is nonzero and
`base_word + n_words <= words_per_area`; 22 b admits a full 2^21-word scan without wrapping the 21 b address.
The u16 region ID selects one installed class directory entry; 0xFFFF selects the dedicated metadata region. Hub validation
requires the entire range inside that region and the current candidate generation (`chip_arch.md` §6.5). Unused compute
header/lane fields are zero for SCAN.

**Layout CMD_SCAN (256 b at bit 256)** — SCAN overlay of CMD bits 256–511

| LSB | Width | Field | Meaning |
|---:|---:|---|---|
| 256 | 21 | `base_word` | First 128 B word |
| 277 | 22 | `n_words` | Word count, 1..2^21 |
| 299 | 16 | `region_id` | Class directory entry; 0xFFFF = metadata region |
| 315 | 197 | `rsvd` | Zero |

Every tile reads n_words from its own area at one word per cycle,
folds them into CRC32C, and sends `STATUS(SCAN_CRC)`. It then pulses `sync[1]` (pass done) like any other pass.
The sequencer issues `SCAN` only in stopped PGM (`MODE=PGM AND PGM_STOPPED`) with `pgm_unsafe` = 0 (`docs/chip_arch.md` §6.8, §5.5 mode interlock).

## 7. Tree nodes (L1 and L2)

### 7.1 Function

L1 and L2 nodes are one RTL module, `tree_node`. Only the parameters differ. The nodes are deliberately simple:
**no arithmetic, no routing tables, and no buffering on the down path.**

| Function | Down (hub → tiles) | Up (tiles → hub) | SYNC |
|---|---|---|---|
| What it does | Registers the flit and copies it to 4 children | Packet-level round-robin merge of 4 children, then width doubling | AND-combines 4 children's `sync[0]`/`sync[1]` pulses; registered OR of their `err`, `pgm_busy` and `pgm_unsafe` lines |
| Flow control | None (the hub holds credits for the tiles' FIFOs) | Credit-based per input port; returns credits to its children | None (pulse counters) |
| Latency | Fixed 2 cycles, identical in every node, so every tile sees each flit in the same cycle | 3 cycles when uncontended (input FIFO, arbiter, gearbox/output register) | 1 cycle |
| Control | Snoops `CTRL` flits addressed to its node ID (still forwards them) | Injects `STATUS` packets | Raises a sticky `LOCKSTEP_ERR` if its children drift apart |

### 7.2 Parameters

| Parameter | L1 node (16 instances) | L2 node (4 instances) |
|---|---:|---:|
| Children | 4 tiles (2×2) | 4 L1 nodes |
| `DN_W` (down data + sideband) | 512 + 32 | 512 + 32 |
| `UP_IN_W` / phits per input beat | 128 / 1 | 256 / 2 |
| `UP_OUT_W` / phits per output beat | 256 / 2 | 512 / 4 |
| Wire pipeline stages to each child (`CH_STAGES`) | 1 (~1.8 mm) | 2 (~3.5 mm) |
| Wire pipeline stages to the parent (`PAR_STAGES`) | 2 | 4 (~7 mm to the hub) |
| Up input FIFO per child (= credit round trip 2·CH_STAGES + 4, §5.1) | 6 × (128 + 24) b | 8 × (256 + 24) b |
| Node ID (strap) | 0x44 + index (68–83) | 0x40 + quadrant (64–67) |

The same credit rule sizes the hub's four 512b input FIFOs: 2 × 4 + 4 = **12 entries** (§5.1; v0.10 counted 2S + 2 and rounded up).

### 7.3 Internal structure

The generated node schematic is in [data_bus.drawio](data_bus.drawio).
The paths and register rules below define its hardware behavior.

**Down path**
- `in_reg` captures each flit. Its value is copied into 4 `out_reg`s, one per child, each placed toward that child's direction.
  That's 2 flop stages and no FIFO.
- `DOWN_MASK[i]` (default 1111) forces idle on child i. It exists only for test and bring-up (for example, isolating a quadrant).
  In normal operation all 4 children must be enabled, because every expert is striped across all 64 tiles.
- The CTRL snoop decodes `CTRL` flits whose target matches `node_id` or 0x7E (all nodes): register writes, register reads (answered with `STATUS`)
  and counter clears. The flit is still forwarded, and tiles ignore targets that aren't theirs.

**Up path**
- Each child has an input FIFO sized for its credit round trip. The credit unit is **one FIFO entry = one input beat**
  (1 phit at L1, up to 2 phits at L2, full or partial). A child therefore starts with 6 credits (L1) or 8 credits (L2), the node
  returns one credit per entry popped, and a child may send a beat only while it holds a credit.
- The **round-robin arbiter** chooses among children that have a packet head waiting, and holds the grant until the `last` beat.
  A packet is never interleaved with another, and packets from one child leave in the order they arrived (one FIFO per child),
  so **per-source order is preserved** end to end (§5, §6.3).
- The **gearbox** packs 2 consecutive input beats of the same packet into one output beat (128→256 at L1, 256→512 at L2)
  and rewrites `nphit`. It **never waits** for a beat that isn't the packet's: a beat with `last` = 1 in the even position is sent
  alone, half full (`nphit` = 1 at L1, ≤ 2 at L2). The 3-cycle latency therefore holds for every packet length.
- The output side sends only while it holds credits from the parent's input FIFO.
- `STATUS` packets from the node's own CSR block join the arbitration with lowest priority.
- **Arbiter timing** (`model/up_tree_sim.py` lines 197–229 `Node.step`, 325–360 hub): each cycle, if the output holds a
  credit, a node without a grant scans children from `rr` upward and grants the first with a visible head beat. The granted
  child's FIFO is popped up to two beats per cycle until a pair or a `last` beat is formed; a lone non-last beat is held
  for its partner. On sending `last`, `rr` = grant + 1 and the grant clears, so the next packet can start the following cycle
  (no bubble). The hub root does the same over its four inputs, draining one 512 b beat per cycle.

**SYNC**
- There are two pulse channels. Per child and per channel, a 4-bit counter increments on each child pulse.
- When all 4 counters are non-zero, the node sends one pulse up and decrements all 4. Channels are independent.
- In lockstep the 4 pulses arrive in the same cycle, so each counter only ever holds 0 or 1. A counter reaching 8 means a child
  has fallen behind or failed, and sets `LOCKSTEP_ERR`, which drives `err` up.
- Counters saturate at 15 (no wrap). After `LOCKSTEP_ERR` the AND output is no longer trusted; the hub `SEQ_WDOG`/fatal IRQ
  path recovers by `sw_rst core`. `SYNC_SKEW_MAX` records the largest counter value seen (strict lockstep: 1).
- `err_up` = OR(children's `err`, own sticky errors).
- `pgm_busy` and `pgm_unsafe` (v0.4) are level wires: each node registers the OR of its 4 children (1 cycle per node, like `err`).
  The node keeps no sticky copy; `pgm_unsafe` is sticky at its source (the rpgm's `MACRO_UNSAFE`). They don't feed the pulse
  counters or `LOCKSTEP_ERR`. The programming stop FSM samples them only after its fence wait (`docs/chip_arch.md` §6.8).

**Node registers** (via `CTRL` / `STATUS`). Offsets, fields, access and reset values are in `spec/regs/node.json`
(rendered in `docs/regmap.md`; APB-BUS + n × 4 KiB, window 0x000–0x3FF).

| Register (offset) | Purpose |
|---|---|
| `NODE_ID` (0x000) | Strap ID, level, `INIT_DONE` (tree-ready handshake, §5.2) |
| `NODE_STATUS` (0x004) | Grant, round-robin pointer, parent credits, FIFO levels (debug) |
| `ERR` (0x008), `ALARM_MASK` (0x00C) | `LOCKSTEP_ERR`, `PROTO_ERR`, `FIFO_OVF`, `CREDIT_ERR`, `CTRL_ERR` (W1C); ALARM rule §6.3 |
| `DOWN_MASK` (0x010) | Test/bring-up only |
| `DN_EXTRA_DLY` (0x014) | L2 TEST-only: 0–3 extra down cycles per quadrant. Reset 0; RUN admission requires all quadrants 0 for strict lockstep |
| `SYNC_SKEW_MAX` (0x018), `SYNC_CNT` (0x01C) | Largest and current per-child SYNC counter values |
| `UP_PKTS[i]` (0x020), `UP_STALL_CYC[i]` (0x030), `UP_OUT_STALL` (0x040) | Per-child packets and stall cycles; output credit stalls |
| `CNT_SYNC0/1` (0x044/0x048), `CNT_CTRL` (0x04C) | Pulse and CTRL counters |

Counters are 32 b, saturate, and clear on CTRL op 3; errors clear by W1C write.

**Node ports** (`tree_node`, one module; parameters §7.2)

| Port | Dir | Width | Notes |
|---|---|---|---|
| `core_clk`, `core_rst_n` | in | 1, 1 | Pipelined core reset (§5.2) |
| `node_id`, `level` | in | 7, 1 | Straps |
| `dn_in_valid`, `dn_in_data`, `dn_in_sb` | in | 1, 512, 32 | From parent; no ready |
| `dn_out_valid[4]`, `dn_out_data[4]`, `dn_out_sb[4]` | out | 4 × (1, 512, 32) | One registered copy per child |
| `up_in_valid[4]`, `up_in_data[4]`, `up_in_sb[4]` | in | 4 × (1, UP_IN_W, 24) | From children |
| `up_in_crd[4]` | out | 4 × 2 | Credit return to child (§5.1) |
| `up_out_valid`, `up_out_data`, `up_out_sb` | out | 1, UP_OUT_W, 24 | To parent |
| `up_out_crd` | in | 2 at L1, 1 at L2 | Credit return from parent |
| `sync_in[4]`, `sync_out` | in, out | 4 × 5, 5 | Layout SYNC |

### 7.4 Sizing and timing check (R = 4)

| Event | L1 node | L2 node | Hub input |
|---|---|---|---|
| h slices after SwiGLU (all 64 tiles fire in the same cycle; 18 phits per tile) | 4 × 9 beats of 2 phits → **36 cycles** | 16 × 5 beats of 4 phits (last half full) → **80 cycles** | 64 × 5 beats, one beat/cycle (hub drains 64 B/cycle) → **320 cycles** |
| y drain, per token (10 phits per tile) | 4 × 5 beats → 20 cycles | 16 × 3 beats (last half full) → 48 cycles | 64 × 3 beats → **192 cycles** (PCIe needs ~3,250) |
| Down flit, every cycle | 2 cycles | 2 cycles | Hub → tile ≈ 12 cycles in total |

- All up-path cycle counts above are **serialization lower bounds** with per-width packet rounding (`python3 model/noc_check.py --reuse 4 --batch 20`);
  for n_tok = 1/2/3/4 the hub-input H_UP bound is 128/192/256/320 cycles. Simulated completion including FIFO depths, credits,
  wire stages and arbitration: H_UP last beat at the hub at 146/213/281/348 cycles, Y drain 192.0 cycles per token in steady
  state (`python3 model/up_tree_sim.py`, a bounded up-tree timing model, not a lockstep proof; t = 0 = h slices ready at
  every tile, Y from `DRAIN(0)` issue).
- **Down latency:** hub register 1 + 4 wire stages + L2 2 + 2 wire stages + L1 2 + 1 wire stage = **12 cycles**, the same for every tile.
- **SYNC up latency (L_up):** tile output register 1 + 1 wire stage + L1 1 + 2 wire stages + L2 1 + 4 wire stages + hub register 1
  = **11 cycles** (SYNC wires use the same `CH_STAGES`/`PAR_STAGES` as the data). The programming fence uses
  Q = L_down + L_up + 2 = 25 cycles (`docs/chip_arch.md` §6.8).
- The up path is limited by the hub's one-beat-per-cycle (64 B/cycle) drain, not by the nodes; half-full last beats cost a full
  cycle there. L2 → hub could be narrowed to 256b to save about 7k mm of wire, but each root beat would then carry only 2 phits;
  it stays at 512b (fixed) for gather capacity and headroom at hardware R = 4.
- **Storage:** L1 ≈ 3.6 kbit of FIFO plus about 3.3 k flops of down registers. L2 ≈ 9 kbit plus about 3.3 k flops. Both are small blocks
  that sit in the central channel (L2) and at 2×2 tile corners (L1).

## 8. Hub blocks

| Block | Function | Storage |
|---|---|---|
| Ingress buffer | Records have H B FP8 x + ceil(H/32) B UE8M0 scales + padded routing header (§8.1); separate 32 B bank-header control state | Record SRAM unchanged: 2 × 64 × 5312 B = 679,936 B; 2 × 32 B header control |
| Sequencer | Expands expert-major/virtual-expert work, splits into R-token passes, issues CMD with explicit banks/context; obeys §4.3 fences; SCAN interlock unchanged | work list ~16 KiB; M15/M21/M23/M24 hub control RF/flops per chip_arch §5.6.3 |
| x streamer | Emits X/XS in §5 order under continuous 128-credit accounting, using the pass's latched H | — |
| h assembler | Collects 64 H_UP, strips tile padding, repacks into 32-value H blocks in D order; emits each block once its covering slices arrive | 2 × 18,432 B BF16, unchanged; I_v ≤ 2304 |
| Broadcast arbiter | CMD > H > CTRL > X > PGM; H outranks X only while ready; execution waits for its context-copy fence | — |
| Egress | Reserves one/both token buffers, sends segmented DRAIN, counts 64 Y_UP/segment, issues tile-piece DMA writes; copies descriptor metadata before bank release (§4.3/§4.4) | 2 × 10 KiB, unchanged; reserved descriptor control state |
| UP gather in | 4 × 512b credit-based inputs (12-entry FIFOs), round-robin at 64 B/cycle, demultiplexed by packet type: `H_UP` → h assembler, `Y_UP` → egress, `STATUS` → PGM hub (`PGM_CREDIT`, `PGM_EVENT`) or hub loader / APB→CTRL bridge / CPU (the rest, §6.3) | 4 × 12 × 536 b |
| SYNC in | The root of the 5-wire SYNC tree: `sync[0]` credits → x streamer, `sync[1]` pass-done → sequencer, `err` → mgmt CPU interrupt, `pgm_busy` / `pgm_unsafe` → programming stop FSM in the PGM hub (`docs/chip_arch.md` §6.8; `pgm_unsafe` also mirrored in SYSCTRL, chip_arch §5.5) | — |

### 8.1 Micro-batch header and token record

The ingress descriptor names one 32 B micro-batch header followed by `n_tokens` records. DMA places the header in bank
control registers, outside the unchanged 339,968 B record capacity per bank. Header values are checked before any CMD.

| Byte offset | Field(s) | Width |
|---:|---|---:|
| 0 | version, flags, layer_slot (bit 7 zero), n_tokens (1–64) | 4 × 8 b |
| 4 | step_id | 32 b |
| 8 | output_bytes_per_token | 32 b |
| 12 | record_bytes, route_entry_count, reserved | 16 + 8 + 8 b |
| 16 | shared_token_mask (one bit per local token slot) | 64 b |
| 24 | logical_layer, visit_kind {ordinary=0,routed=1,shared=2,dense=3}, reserved | 16 + 8 + 8 b |
| 28 | reserved | 32 b |
| **Total** | Reserved bits/flags are zero for version 1 | **32 B** |

- Token record = `H + ceil(H/32) + header_bytes`. Records are packed without per-record padding. A bank-side
64 B rotator joins successive aligned SRAM beats into X/XS/header data. Record starts may be unaligned; record
stride and bank capacity remain unchanged. AXI uses byte strobes for partial tail beats. The rotator belongs
to the hub streamer, not every tile. x and scales precede the routing header. Header entries are 4 B:
  expert_id[16] + BF16 weight[16]. They retain global rank order; unused entries use invalid id 0xFFFF. The image bounds valid
  ids below 0xFFFF. `header_bytes = 32*max(1,ceil(4*entry_count/32))`: 1–8 entries use 32 B, 9–16 use 64 B, 17 use 96 B.
  A scalar shared gate uses one extra entry: entry index TOPK, after the ranked routed entries; its id field is ignored (write 0xFFFE)
  (convention user-confirmed 2026-10-07; checked by `model/stored_word.py`); V4.1 has six routed entries and no gate entry, so its record stays 5312 B.
- An EP record carries the complete ranked global routing list. The hub filters routed entries with its EP map. M14: ordinary
  shared weights are replicated, but each token's shared work runs once, on the home chip of its first-ranked global expert.
  `shared_token_mask` must match that rule; it is independent of whether a scalar shared gate is present. A record with neither
  local routed work nor owned shared work is rejected. A dense/shared-only visit marks all delivered tokens for always-on work.
- An M12 routed visit has H = 3584, top-16, no shared work and shared mask zero. The independent shared visit has H = 7168,
  one fused shared computation with I = 6144 split into 3 virtual experts of 2048; it uses the shared format class. Its routing
  header is 32 B with zero valid entries. Every delivered token runs that shared computation. Outputs retain separate visit ids.
- The rotator retains current and next aligned 64 B beats plus each live lane's
  residue/offset. After initial fill it emits one assembled 64 B beat/cycle
  with at most one new SRAM read/cycle. Arbitration pauses retain that state;
  the initial fill belongs to streamer admission. Packed strides do not grow.
- Admission checks run in this order; the first failing one is reported as the `STEP_REJECT` status of chip_arch §5.2.3
  (`detail` = failing field):

  | # | Check | Status |
  |---:|---|---|
  | 1 | MODE = RUN and `TABLE_VALID` | 0x05 `NOT_RUN` |
  | 2 | Layer slot < `LAYER_SLOTS`, slot/class valid (before reading geometry or starting lookup) | 0x06 `LAYER_SLOT` |
  | 3 | Header version/flags, record length, `in_len` = 32 + n_tokens × record bytes | 0x07 `RECORD_CONFIG` |
  | 4 | n_tokens in 1..B_MAX | 0x08 `BATCH_LIMIT` |
  | 5 | Header output bytes/token = H × e and `out_cap` ≥ n_tokens × H × e | 0x09 `OUTPUT_LENGTH` |
  | 6 | EP preparation (lookup) | 0x0A `EP_PREP` |
  | 7 | Shared-token ownership (M14) | 0x0B `SHARED_OWNER` |

  Context ACK and common bank fences come after these; they wait and never reject. Descriptor/header mismatches (0x01–0x04)
  are HDMA's and never reach the hub.
- The header's output length must equal `H*e` from the visit register, with e = 2 for ordinary visits and e = 2/4 for EP visits.
  The ingress descriptor length must equal `32+n_tokens*record_bytes`; the egress descriptor must reserve `n_tokens*H*e` bytes.
  An invalid slot/class, wrong header/length, shared-owner mismatch or excess B is rejected before execution.
- B_max formula and corner values are owned by model_support §5.8. FP32
  output changes drain time, not y-accumulator capacity; the two-buffer egress
  reservation handles larger outputs without more SRAM.

**Preset/visit record geometry.** Native formats, R=4. M12 routed and shared
visits have separate geometry. Values include exact scale/header bytes.
Reproduce with:

```bash
python3 -c 'import sys; sys.path.insert(0,"model"); import model_fit as m; [print(k,v,m.fit_row(p,None,4)) for k,p in m.ffn.load_models().items() for v,p in m.ffn.visit_presets(p)]'
```

| Preset / visit | H | Header | Record | B_max |
|---|---:|---:|---:|---:|
| deepseek-v4.1-flash; glm-4.5; qwen3-32b | 5120 | 32 B | 5312 B | 64 |
| deepseek-v3.2; kimi-k2; kimi-k3 shared | 7168 | 32 B | 7424 B | 45 |
| kimi-k3 routed | 3584 | 64 B | 3760 B | 64 |
| minimax-m2 | 3072 | 32 B | 3200 B | 64 |
| minimax-m3; glm-5; qwen3-coder-480b | 6144 | 32 B | 6368 B | 53 |
| gpt-oss-120b; gpt-oss-20b | 2880 | 32 B | 3002 B | 64 |
| glm-4.5-air; glm-5.3-flash; qwen3-235b-a22b | 4096 | 32 B | 4256 B | 64 |
| glm-4.7-flash; qwen3-30b-a3b | 2048 | 32 B | 2144 B | 64 |
| qwen3-next-80b; qwen3.5-35b | 2048 | 64 B | 2176 B | 64 |
| qwen3.5-122b | 3072 | 64 B | 3232 B | 64 |
| qwen3.5-397b | 4096 | 64 B | 4288 B | 64 |
| qwen3.8-flash-next | 2560 | 64 B | 2704 B | 64 |
| qwen3.8-2.4t | 8192 | 64 B | 8512 B | 39 |

These are buffer bounds, independent of the chosen weight class. They apply to each visit, not a combined latent/full-width
record. The host may choose a smaller B. Record bytes include exact scale bytes; the bank-side rotator handles records that cross 64 B beat boundaries.

### 8.2 Hub port list (v0.11)

All ports are on `core_clk` unless noted. The only hub clock crossings are the two-clock ingress/egress SRAMs, the `hub_db` page, the toggles and the `hub2hdma` async FIFO below (P3-9); APB arrives already on `core_clk` through the segment-tap async bridge (chip_arch §3).

| Port group | Dir | Width | Clock | Notes |
|---|---|---|---|---|
| `core_clk`, `core_rst_n` | in | 1, 1 | — | Core reset, root of the pipelined reset tree (§5.2) |
| `sys_clk`, `sys_rst_n` | in | 1, 1 | — | AXI side of ingress/egress SRAMs and doorbells |
| AXI slave S3 (AW/W/B/AR/R) | in/out | data 128, addr 40, id `AXI_ID_W` | sys | Ingress-bank writes (byte strobes), egress reads, doorbells at `0x2018_0000` (chip_arch §4.3, §5.6); ID width and outstanding depth per chip_arch G18 |
| APB slave (`psel`, `penable`, `pwrite`, `paddr[17:0]`, `pwdata[31:0]`, `prdata[31:0]`, `pready`, `pslverr`) | in/out | 32 data | core | Hub globals, tables, SCAN windows (chip_arch §5.6.3) |
| `dn_valid[4]`, `dn_data[4]`, `dn_sb[4]` | out | 4 × (1, 512, 32) | core | Identical registered copies to the four L2 links; no ready |
| `up_valid[4]`, `up_data[4]`, `up_sb[4]` | in | 4 × (1, 512, 24) | core | From L2 |
| `up_crd[4]` | out | 4 × 1 | core | Credit return (§5.1) |
| `sync_in[4]` | in | 4 × 5 | core | Layout SYNC; AND/OR across quadrants at the root |
| Bridge request: `br_req_valid/ready`, `br_op[4]`, `br_target[7]`, `br_addr[12]`, `br_data[32]`, `br_tag[7]` | in/out | — | core | From the APB→CTRL bridge (chip_arch §4.2); tags 0x00–0x7F |
| Bridge reply: `br_rsp_valid`, `br_rsp_tag[7]`, `br_rsp_data[32]`, `br_rsp_err`, `br_rsp_done` | out | — | core | Combined per §6.3 reply rule |
| PGM flit: `pgm_valid/ready`, `pgm_data[512]`, `pgm_tile[6]`, `pgm_idx[5]`, `pgm_last` | in/out | — | core | From the PGM hub; lowest arbiter priority |
| PGM ops: `pgm_op_valid/ready`, `pgm_op[4]`, `pgm_op_target[7]` | in/out | — | core | CTRL ops 4–6 from the stop FSM / abort sequencer |
| PGM events: `pgm_credit_valid`, `pgm_credit_area[6]`; `pgm_event_valid`, `pgm_event_area[6]`, `pgm_event_code[8]`, `pgm_event_err_addr[32]`, `pgm_event_pages[24]` | out | — | core | STATUS demux (tags 0xF0/0xF1) |
| `pgm_busy`, `pgm_unsafe` | out | 1, 1 | core | SYNC root levels to the PGM hub stop FSM and SYSCTRL mirror |
| `mode_run`, `mode_pgm`, `pgm_stopped`, `scan_hold` | in | 1 each | core | Mode interlock mirrors (chip_arch §5.5, §6.8); `scan_hold` refuses THAW while a SCAN is outstanding (out) |
| `hub_db` page (inside S3 decode, `spec/regs/hub_db.json`, chip_arch §5.2.5) | — | — | sys | `BANK[b]` header/step fields, `ING_READY`, `EGR_SEG_FREE[e]`, `DB_STATUS`; M1-only. `ING_READY` is checked in `sys_clk` against `BANK[b]`; a mismatch sets `DB_STATUS.PROTO_ERR` (and `HUB_ERR.ING_PROTO` after sync) and the bank stays with HDMA |
| Internal crossing `ing_ready_tgl[2]` | sys→core | 2 toggles | 2-flop sync | One toggle per accepted `ING_READY`; `BANK[b]` fields and header are stable until the bank is released |
| `ing_bank_release[1:0]` | out | 2 toggles | core→sys | Bank b back to HDMA: last GU X/XS of its step sent and header copied, or rejected at admission (C11) |
| `hub2hdma_valid`, `hub2hdma_ready`, `hub2hdma_data[71:0]` | out/in/out | 1, 1, 72 | sys read side | Read port of an async FIFO (`H2D_DEPTH` = 8 entries, P3-16) written in `core_clk`; entry types `EGR_PIECE` / `STEP_DONE` / `STEP_REJECT`, layouts in chip_arch §5.2.5 (C10). The egress and ingress FSMs push in event order, so pieces precede their `STEP_DONE` |
| Internal crossing `egr_seg_free_tgl[2]` | sys→core | 2 toggles | 2-flop sync | One per accepted `EGR_SEG_FREE[e]` whose `HD_TAG`/`STEP_LO` match entry e; carries {seg, buf} in a flop stable until the next toggle |
| `hub_fatal_lockstep`, `hub_fatal_seq`, `hub_fatal_proto` | out | 1 each | core (level) | PLIC 14/15/16 and `HOSTREG.FATAL_CAUSE.LOCKSTEP` / `SEQ_FAULT` / `HUB_PROTO` (chip_arch §8, hardware-direct). Sources: `HUB_ERR.LOCKSTEP`; any other fatal `HUB_ERR` bit (sequencer FAULT); `HUB_ERR.ING_PROTO`. Not gated by `HUB_ERR_MASK` |
| `hub_err_irq` | out | 1 | core (level) | PLIC 17: OR of `ERR_STATUS` (0x58) bits and the unmasked `HUB_ERR.TREE_INIT` |
| `hub_validate_irq` | out | 1 | core (level) | PLIC 18: `VALIDATE_STATUS.DONE` |
| `hub_reject_irq` | out | 1 | core (level) | PLIC 19: `REJECT_STATUS.PENDING` (hub 0x9C) |
| `quiesce[2:0]` | out | 3 | core | `{EGR_EMPTY, ING_EMPTY, SEQ_IDLE}` to `QUIESCE_STATUS` (firmware_arch §6.1) |

### 8.3 Hub FSMs (v0.11)

Each table lists states with entry condition, outputs and exit. All FSMs reset to their first state. Model references are to
`model/pass_sched_sim.py` unless noted.

**Ingress bank / step (one per bank, 2)**

| State | Entry | Outputs | Exit |
|---|---|---|---|
| EMPTY | Reset; bank released (HDMA owns it, `DB_STATUS.BANK_HDMA[b]`=1) | `ING_EMPTY` contribution 1 | `ing_ready_tgl[b]` → READY |
| READY | Doorbell crossed | Header in bank control flops | Sequencer picks the bank in arrival order → ADMIT |
| ADMIT | — | §8.1 checks 1–7 in order; latch `HD_TAG` from `BANK[b].INFO` | Pass → PREP; first failing check → REJECT |
| REJECT | — | Push `STEP_REJECT` {hd_tag, status 0x05–0x0B, detail} to `hub2hdma` (waits for space); set `REJECT_STATUS`, `CNT_REJECT`++ | Pushed → FREE |
| PREP | Admitted | Dedup/worklist build, `1+N(+U)` cycles (§4.3, lines 596–604) | Done → ACTIVE |
| ACTIVE | Work list ready | Passes available to ISSUE; x streamer reads records | All X/XS of the step's passes sent and metadata copied → FREE |
| FREE | — | Toggle `ing_bank_release[b]` | Next cycle → EMPTY |

**Phase issue (sequencer)** — builds `GU(0), GU(1), D(0), GU(2), … D(last)` across steps; lookahead two phase CMDs
(lines 359–386).

| State | Entry | Outputs | Exit |
|---|---|---|---|
| INIT | Reset | Nothing issued | `TREE_READY` → IDLE |
| IDLE | No phase pending | `SEQ_IDLE` = 1 when also no outstanding phase, CMD or context load | Next phase op exists and fewer than 2 issued-unexecuted → CHECK; SCAN request → SCAN |
| CHECK | Head op of the lookahead window | — | Context not resident/ACKed → WAIT_CTX (request loader); D whose y bank is owned by another step (capture fence, §4.2) or GU whose h bank (p mod 2) is live → WAIT_FENCE; else SEND |
| WAIT_CTX | Loader busy with this key | `CNT_WAIT`++ | ACK → CHECK |
| WAIT_FENCE | — | `CNT_WAIT`++ | Fence released → CHECK |
| SEND | — | CMD to arbiter (top priority); push op on the outstanding-phase FIFO; context reference +1 until CMD sent | Granted → IDLE |
| SCAN | `SCAN_CMD.START` with MODE=PGM, `pgm_stopped`, `pgm_unsafe`=0, no SCAN outstanding, range valid | One CMD phase=SCAN; `scan_hold`=1 | 64 SCAN_CRC + sync[1] → IDLE (`scan_hold`=0); refused start → `SCAN_STATUS.REFUSED` |
| FAULT | Any fatal `HUB_ERR` bit (§8.5) | Stops CMD/X/H/DRAIN; `hub_fatal_lockstep`/`hub_fatal_seq` | `sw_rst core` |

Retirement (concurrent): each `sync[1]` pulse pops the outstanding-phase FIFO head; an empty FIFO sets
`SYNC1_UNEXPECTED`. A retired D frees its h bank; a retired last D of a step starts egress for that step.

**x streamer**

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | No GU pass with X left | — | Next GU pass in issue order (may precede its CMD) → FILL |
| FILL | New pass | Latch pass H/n_tok and record pointers; rotator initial fill (§8.1) | Rotator primed → STREAM |
| STREAM | — | One X/XS per arbiter grant in §5 mandated order; credits −1 per entry | No credit or not granted → HOLD; last entry of the pass → IDLE |
| HOLD | — | Rotator state retained; `CNT_X_CREDIT_STALL`++ when credits = 0 | Credit and grant → STREAM |

Credits +1 per `sync[0]` pulse at the root, never above 128. X/XS of pass p+1 starts only after all of pass p (§5).

**h assembler (one per bank, 2)** — emission rule from lines 388–400 and `model/up_tree_sim.py` 396–408

| State | Entry | Outputs | Exit |
|---|---|---|---|
| FREE | Reset; all H emitted | `HBANK_ARMED`=0 | GU CMD with this hbank sent → ARMED |
| ARMED/GATHER | — | Latch pass_id, n_tok, I_v, C_I; clear 64-bit arrival map. Each H_UP beat (tag = pass_id) is written; the tile's bit sets after its `last` beat and is usable next cycle | First block ready → also EMIT |
| EMIT | Block j of lane l is next in order j-major, l-minor; tiles floor(32j/C_I)..floor((32j+31)/C_I) (capped at 63) all arrived | H flit request (priority over X only while ready) | All ceil(I_v/32)·n_tok H flits sent → FREE |

**Egress / DRAIN (per step on its y bank)** — lines 316–352, 482–517, 567–582

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | — | `EGR_EMPTY` contribution 1 | Step's last D retired and a free egress descriptor entry e → NEXT; entry e ← {`HD_TAG`, `step_id[15:0]`, token bytes} (no host address, P4-10) |
| NEXT | Token k = next slot in increasing order | — | k = batch → RELEASE; else → RESERVE |
| RESERVE | — | Need 1 buffer (token ≤ 10 KiB) or 2 (larger) | `EGR_FREE` ≥ need → DRAIN_SEG(0) |
| DRAIN_SEG(j) | — | CTRL DRAIN {ybank, slot, j, col_start, col_count, last} (≤ 2 DRAINs outstanding at hub and tile) | Sent → COUNT |
| COUNT | — | Write 64 tile pieces into the buffer (§4.4 placement); duplicate src → `Y_UP` error | 64 packets → POST |
| POST | — | Push `EGR_PIECE` {hd_tag, entry e, seg j, buf, src_off, len, dst_off = k × token bytes + segment offset, last_in_seg = 1, last_of_step} to `hub2hdma` | More segments: wait `egr_seg_free_tgl` for segment j → DRAIN_SEG(j+1). Final: token captured → NEXT (the matching `EGR_SEG_FREE` later frees its buffer) |
| RELEASE | All tokens' final segments captured | Clear hub y-bank owner (capture fence, §4.2); unblock withheld first D; push `STEP_DONE` {hd_tag, total_bytes} after the last `EGR_PIECE` | Entry e freed when every segment of the step is freed → IDLE |

Two tokens may be between DRAIN and capture at once (two buffers). The next token's DRAIN is issued as soon as its buffer
reservation succeeds; a multi-segment token posts DRAIN(j+1) only after segment j's DMA completes (model rule, conservative).

**Context loader** — lines 359–386, 905–920, 1016–1019

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | — | `CTX_LOADER_BUSY`=0 | Request for key K: choose a context with no pending CMD reference, not busy, preferring empty, then one whose key the next two ops do not need → WRITE |
| WRITE | — | 17 CTRL writes to 0x7F: 16 class words CTX+0x00..0x3C, then mode word CTX+0x40, one per CTRL grant | 17 sent → READ |
| READ | — | One CTRL read of CTX+0x40, next loader tag (0x80–0xEF; one outstanding) | Sent → ACK_WAIT |
| ACK_WAIT | — | Count replies (64 expected, §6.3); compare data with the written mode word | 64 good → DONE; mismatch/err/timeout → `CTX_ACK`, FAULT |
| DONE | — | Context marked ACKed with key K | → IDLE |

Cold cost (CMD can follow): 17 writes + 12 down + 1 + 79 ACK gather + 12 down = **121 cycles**
(`context_miss_cost()`, `python3 -c 'import sys; sys.path.insert(0,"model"); import pass_sched_sim as p; print(p.context_miss_cost())'`).

**Broadcast arbiter** (combinational grant, one flit per cycle)

| Priority | Source | Eligible when |
|---:|---|---|
| 1 | CMD | Sequencer SEND (context ACKed, fences clear) |
| 2 | H | An h-assembler block is ready |
| 3 | CTRL | Sub-order (P3-10): PGM-hub ops 4–6 > context loader > DRAIN > tree-init reads > APB bridge |
| 4 | X/XS | Streamer has an entry and credits > 0 |
| 5 | PGM | PGM hub flit pending |

The model uses CMD > H > loader CTRL > DRAIN > X (lines 406–432).

**Validation engine** (`VALIDATE` 0x14; firmware_arch §6.2–6.3, P2-1/P2-2 user 2026-10-07)

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | Reset; done | `BUSY`=0 | OP write: precondition fails → FAIL (MODE_ERR or SEQUENCE); OP=DIR/FULL → DIR; OP=COMMIT → COMMIT |
| DIR | — | Records 0..REGION_COUNT−1: bounds vs `WORDS_PER_AREA` and metadata, pairwise overlap, class enum; set `DIR_VALID[i]` per passing record | Done: OP=DIR → PASS; OP=FULL → SLOTS |
| SLOTS | — | Slots ascending: LAYER_SLOT, CLASS_CONFIG, RECORD_CONFIG, REGION_FIRST → matching DIR records | Done → RECIPES |
| RECIPES | — | EP_MAP structure/coverage; set `SLOT_VALID`, `RECIPE_VALID` | Done → PASS (`LOCKED`=1) |
| COMMIT | `LOCKED`=1 | `FW_VERDICT.CODE`=0 else copy verdict (SRC=2); interlocks MODE=PGM, `pgm_stopped`, `pgm_unsafe`=0, no SCAN, `QUIESCE_STATUS`=7, HDMA idle (SRC=3) | Pass → `TABLE_VALID`=1 → PASS |
| PASS / FAIL | — | `DONE`=1 (FAIL also `FAIL`=1, first error in `VALIDATE_ERR`/`_ID`) | → IDLE |

Check order and first-error capture follow firmware_arch §6.2; the first failing check stops the op. Any write to a directory
record clears that record's `DIR_VALID` bit.

### 8.4 Hub SRAM shapes (v0.11)

Data bytes are unchanged (753,664 B, chip_arch §9). Organizations follow P3-9 (user 2026-10-07).

| SRAM | Data | Organization (width × depth) | Ports / clocks | Access pattern |
|---|---:|---|---|---|
| Ingress record bank × 2 | 339,968 B each | 512 b × 5312 rows, 64 byte enables | 1W sys (128 b AXI beats as masked quarter-rows) + 1R core (512 b) | Streamer rotator ≤ 1 read/cycle |
| Bank header × 2 | 32 B each | Flops | W sys, R core after `ing_ready` | §8.1 |
| h assembly × 2 | 18,432 B each | 4 lane groups × 32 element columns, each 16 b × 72 rows | 1W1R per element column, core | A 512 b H_UP beat (32 elements) splits into ≤ 2 same-lane runs that hit distinct columns of ≤ 2 lane groups: 1 write cycle/beat. One H flit = one row of one lane group |
| Egress buffer × 2 | 10,240 B each | 4 sub-banks (16 B interleave) × 128 b × 160 rows, byte enables | 1W core (≤ 4 sub-banks/cycle) + 1R sys (128 b) | A 64 B Y_UP beat at a 16 B-aligned piece offset touches each sub-bank once |
| Work list | 16,384 B | 128 b × 1024 | 1R1W core | 16 B entry {global id, local id, owner, flags, token mask} (chip_arch §5.6.2) |
| Dedup index RF | 2560 B | 2 × (10 b × 1024) | 1R1W core | chip_arch §5.6.3 |
| Up input FIFO × 4 | 12 × 536 b | RF/flops | 1W1R core | §5.1 |

### 8.5 Hub registers

Hub bus-side registers are at hub globals 0x80–0xFC (`spec/regs/hub.json`): `HUB_STATUS` (TREE_READY, loader, credits,
outstanding phases), `HUB_ERR`/`HUB_ERR_MASK` (sticky protocol, lockstep and watchdog errors), `TREE_INIT_CTRL`, `SEQ_WDOG`,
`CTRL_RD_TIMEOUT`, `CTX_LOADER_STATUS`, `REJECT_STATUS` (0x9C; PLIC 19) and counters 0xA0–0xCC cleared by `HUB_CNT_CLR`.
`HUB_ERR` bits split into three fatal groups that drive the hardware-direct fatal wires (§8.2): `LOCKSTEP` →
`hub_fatal_lockstep`; `UP_PROTO`, `STATUS_UNEXPECTED`, `CTX_ACK`, `X_CREDIT`, `H_UP`, `Y_UP`, `SYNC1_UNEXPECTED`, `SEQ_WDOG` →
sequencer FAULT and `hub_fatal_seq`; `ING_PROTO` → `hub_fatal_proto`. `TREE_INIT` is not fatal (retry, §5.2) and goes to
`hub_err_irq`. `HUB_ERR_MASK` gates only `hub_err_irq`. The doorbell page is `spec/regs/hub_db.json` (chip_arch §5.2.5). `QUIESCE_STATUS` (0x70) and the
validation registers (0x14/0x18/0x60–0x6C) are owned by firmware_arch §6. SCAN requests use `SCAN_CMD_*` (`scan.json` 0x20–0x30).

## 9. Tile bus interface

| Port | Dir | Width | Notes |
|---|---|---|---|
| `core_clk`, `core_rst_n` | in | 1, 1 | Pipelined core reset (§5.2) |
| `tile_id` | in | 6 | Strap; equals up `src` and the rpgm area |
| `bc_valid`, `bc_data`, `bc_sb` | in | 1, 512, 32 | From L1; no ready (credit-managed at the hub); layout DN_SB |
| `up_valid`, `up_data`, `up_sb` | out | 1, 128, 24 | `H_UP`, `Y_UP`, `STATUS`; layouts UP_SB/UP_SB_Y |
| `up_crd` | in | 2 | Credit return from L1, 0–2 per cycle; reset credits 6 (§5.1) |
| `sync_out` | out | 5 | Layout SYNC: [0] x-credit pulse, [1] pass-done pulse, [2] `err` (sticky), [3] `pgm_busy` (level), [4] `pgm_unsafe` (sticky level; [3]/[4] from the rpgm, `docs/chip_arch.md` §6.4). All registered |
| `rram_clk` | out | 1 | Forwarded local `core_clk` (chip_arch §3) |
| `rram_rd_en`, `rram_rd_addr` | out | 1, 21 | One read per cycle, 128 B word address |
| `rram_rd_data` | in | 1024 | Valid `RRAM_LAT` cycles after `rram_rd_en` (parameter 1..min(4, MAC_FILL), default 1) |
| `spi_sclk`, `spi_cs_n`, `spi_io_o[3:0]`, `spi_io_oe[3:0]`, `spi_io_i[3:0]`, `rram_rst` | out/in | — | Driven by the tile's rpgm (`docs/chip_arch.md` §6.4) |

**Internal tile → rpgm split** (rpgm internals are chip_arch §6.4). The tile's CTRL decoder accepts a CTRL flit when `target`
= `tile_id` or 0x7F, and a PGM flit when sideband `pass_id` = `tile_id`:

| Flit / op | Address | Goes to |
|---|---|---|
| CTRL op 0 DRAIN | — | Tile Y engine |
| CTRL op 1/2 write/read | 0x000–0x3FF | Tile registers (§9.6); read reply STATUS_REG |
| CTRL op 1/2 write/read | 0x400–0xFFF | rpgm registers / slot-0 buffer; the rpgm returns the read data, the tile sends STATUS_REG |
| CTRL op 3 counter clear | — | Tile counters and rpgm counters |
| CTRL ops 4–8 | — | rpgm |
| PGM | — | rpgm ping-pong |

| Tile ↔ rpgm signal | Dir | Width | Notes |
|---|---|---|---|
| `rp_ctrl_valid`, `rp_ctrl_op`, `rp_ctrl_addr`, `rp_ctrl_data`, `rp_ctrl_tag` | tile → rpgm | 1, 4, 12, 32, 8 | Ops 1–8 for the rpgm |
| `rp_pgm_valid`, `rp_pgm_data`, `rp_pgm_idx`, `rp_pgm_last` | tile → rpgm | 1, 512, 5, 1 | No ready; a frozen or non-STREAM rpgm drops and flags |
| `rp_rd_valid`, `rp_rd_tag`, `rp_rd_data`, `rp_rd_err` | rpgm → tile | 1, 8, 32, 1 | Register read reply |
| `rp_evt_valid`, `rp_evt_ready`, `rp_evt_tag`, `rp_evt_payload` | rpgm → tile | 1, 1, 8, 128 | Head of the ordered event FIFO (PGM_CREDIT, PGM_EVENT) |
| `rp_busy`, `rp_unsafe`, `rp_err` | rpgm → tile | 1 each | `pgm_busy`, `pgm_unsafe`, `ERR_STATUS.RPGM` |

Tile storage for the bus:

| Buffer | Size |
|---|---:|
| x FIFO: one shared arrival-order FIFO, 128 × (512 b + 4 b sideband) (§5) | 8,256 B |
| Operand staging: 2 × R × 64 B `X` registers + 2 × R × 64 B scale registers | 1,024 B |
| h buffers: 2 × R × (2304 B FP8 E4M3 + 72 B UE8M0 scales) (§3.1) | 19,008 B |
| y accumulators: fixed 40,960 B; addressed as 2 × H_COLS × B_max(H) × FP32, plus `V[2][64]` = 128 flops (§4.2) | 40,960 B |
| Shared GU/D accumulator register file: 80 × R × FP32 | 1,280 B |
| rpgm ping-pong (programming only, `docs/chip_arch.md` §6.4) | 4,096 B |
| **Total, including operand staging** | **74,624 B per tile (72.9 KiB); 4.55 MiB across 64 tiles** |

The fixed data-buffer/final-RF subtotal excludes the following added flop data. Control tags, tile CTX records and validity bits are separate. No block partial bank is added (M18).

| Added flop state | Per tile (latency 1) | Across 64 tiles |
|---|---:|---:|
| Two added weight-scale hold registers | 256 B | 16 KiB |
| Raw prefetch queue, RRAM_LAT+1 words (M19) | 256 B | 16 KiB |
| Single phase-local bias context (M18/U12) | 256 B | 16 KiB |
| Two shared up payload slots | 576 B | 36 KiB |
| Dedicated H_UP slot (M22) | 288 B | 18 KiB |
| **Total added data flops** | **1632 B** | **102 KiB** |

Reproduce with `python3 model/metadata_check.py --tile-registers`. Every extra
RRAM latency cycle adds 128 B/tile (8 KiB/chip). Hub RF is in chip_arch §5.6.3;
physical limits are in §10.

### 9.1 MAC decode, scale apply and retained scale state

| Class format | Weight decode | Columns / 1024 b word (32 k) | Weight scale / k block |
|---|---|---:|---|
| fp4 | E2M1 | 8 | UE8M0 / 32 |
| fp8 | E4M3 | 4 | UE8M0 / 32 |
| fp8-f32 | E4M3 | 4 | FP32 / 128 |
| fp8-bf16 | E4M3 | 4 | BF16 / 128 |
| int4 | signed INT4 −8..7 | 8 | BF16 / 32 |
| bf16 | BF16 | 2 | none |

- The MAC multiplies decoded weights by E4M3 activation values. Each 32-k partial is the exact sum of its 32 exact products,
  rounded once (RNE) to FP32, so it is independent of adder-tree order (`docs/arith_cells.md` §3, P5-2(b), user 2026-10-07).
  Partials then add into the FP32 final RF in stream (k-block) order. x and quantized h always have UE8M0
  activation scales per 32 k (M3/M10). No BF16 x path is introduced.
- UE8M0 weight + activation scales use an exponent add on each 32-k FP32 partial. BF16/FP32 scales multiply
each activation-scaled 32-k partial before its final-RF add, including 128-k scale formats (M18). A 128-k
scale is retained and reused for its four 32-k rows. BF16 weights have no weight-scale operation. This avoids
a block bank. It is mathematically equal to scale-after-four-row sum, but FP32 rounding order differs;
`python3 model/numeric_check.py` models that order.
  Numeric note: `python3 model/numeric_check.py --json`, field
  `m18_rounding_comparison`, reports 172 differing cases among 300 valid
  non-unit-scale fixtures: maximum absolute difference 0.125, relative
  difference 4.89385e-06, and FP32-ULP-scaled difference 65.
  A separate hand cancellation fixture changes about 0.3 to 0.8.
  This measures rounding-order differences, not a hardware error bound.
- Three 1024 b weight-scale control registers (384 B/tile) retain all scales for the current block/sweep; 128-k scales remain
  live for all four 32-k rows. One existing register is reused; two added registers cost 256 B/tile, 16 KiB/chip of control
  state. These registers are separate from the existing 512 B/tile lane activation-scale operand staging (§9 storage table).
  They do not grow SRAM or the existing 80 × R final/shared accumulator RF. The third register covers 72/80 columns with
  FP32 scales.
- Final-RF updates carry {phase, sweep, k-row, column, lane} through commit.
  Fixed forwarding and issue spacing resolve read-after-write dependencies.
  Pending writes drain before GU/D or sweep reuse. No tile-local hazard stall
  is allowed. An unexpected dependency faults; any scheduled resource wait
  must be common to all tiles. The one-word/cycle rate assumes hazards resolve
  within its issue interval; physical multiply/add latency remains unmeasured.
- Layout and prefetch follow `chip_arch.md` §6.2a. INT4 decode is a required generic-cell feature. Throughput is an assumption:
  one 1024 b RRAM word per cycle and the same R = 4 token reuse, with fewer weight values per word for FP8/BF16.

### 9.2 Generic activation and GU bias order

GU first computes FP32 sums and adds the configured BF16 gate/up bias. It rounds each result to BF16, then promotes to FP32
for the activation. This preserves the V4.1 GEMM output boundary. Bias is zero when BIAS_EN = 0.

```
g' = softclip(clamp(g, g_lo, g_hi), beta_g)
u' = softclip(clamp(u, u_lo, u_hi), beta_u) + u_off
h_c = g' * sigmoid(alpha*g') * u'
h_bus = BF16(w*h_c) if WPLACE=h else BF16(h_c)
```

`softclip(v,beta) = beta*tanh(v/beta)`; beta = 0 bypasses it. `tanh(z) = 2*sigmoid(2*z)-1` reuses the sigmoid unit.
All parameters are FP32 class registers. A disabled clamp uses unbounded low/high limits. RNE is used for each BF16 cast.

| ACT preset | alpha | Gate clamp | Up clamp | u_off | beta_g / beta_u |
|---|---:|---|---|---:|---|
| SwiGLU | 1 | none | none | 0 | 0 / 0 |
| V4.1 / GLM-5.3-Flash clamp | 1 | upper 10 | −10 .. 10 | 0 | 0 / 0 |
| gpt-oss GLU | 1.702 | upper 7 | −7 .. 7 | 1 | 0 / 0 |
| SiTU-GLU selected generic form | 1 | none | none | 0 | 4 / 25 |

The image compiler undoes interleaved gate/up storage. MiniMax-M3's activation form and Kimi-K3 source parity remain
UNVERIFIED. The generic equations above select SiTU `sigmoid(g')` after softclip; the earlier `sigmoid(g)` expanded
example is historical. Source/kernel parity remains UNVERIFIED (`model_support.md` §3.2). One pipelined sigmoid unit per activation lane is assumed, reused for
softclip. Throughput equal to the v0.4 36 × R activation lanes/pass is an assumption for RTL sizing and timing.

### 9.3 Virtual-expert combine and y addressing

For chunks c = 0..v−1 of one expert, h_c is the FP32 activation value before routing placement and the final BF16 cast.
`D_c(a)` includes BF16(a), per-32 FP8/UE8M0 quantization, and the FP32 down sum. Matrix operands use the configured class decode;
bias operands are BF16. `delta_c0` is 1 only for chunk 0; b_d is the BF16 down bias. The lane routing/shared-gate weight w
is widened from its BF16 record field. Shared weight is 1.0 when no scalar gate is configured.

| Mode | VACC_FP32 = 0 (per-chunk BF16) | VACC_FP32 = 1 (direct FP32) |
|---|---|---|
| WPLACE = h | y += BF16(D_c(w*h_c) + delta_c0*w*b_d) | y += D_c(w*h_c) + delta_c0*w*b_d |
| WPLACE = y | y += w*BF16(D_c(h_c) + delta_c0*b_d) | y += w*(D_c(h_c) + delta_c0*b_d) |

- The bias never bypasses the specified BF16 cast. In h mode it is weighted; in y mode the outer weight includes bias.
  Down bias is applied only on the first chunk (CMD first = 1), once per logical expert. Gate/up bias applies to each chunk's
  own columns before activation. Each phase reads its own bias from the tail into the phase-local context (§4.6); D does not retain GU bias.
- VACC_FP32 = 1 writes chunks directly to the step's FP32 y bank. There is no expert-local accumulator. It is a deviation:
  a reference that rounds the whole expert output once to BF16 has different rounding, especially under cancellation.
  VACC_FP32 = 0 with v > 1 also has per-chunk rounding differences from that unsplit reference.
- VACC_FP32 = 0, v = 1, WPLACE = h preserves the V4.1 reference's combine/cast order. Header BF16-weight precision (M5) and
  conversion/FP32-kernel parity remain separate uncertainties; this statement does not claim end-to-end bit parity.
- y addressing uses `bank_base + 4*(token_slot*H_COLS + local_column)`. V_snap and final-sweep V commit follow §4.2/§4.4.
  The fixed 40,960 B y storage therefore limits B as H_COLS grows. No extra accumulator is added for virtual experts.
- PARTIAL_Y_FMT changes only the final EP Y_UP cast/width; it does not select
  these arithmetic modes. Pipeline throughput remains assumed (§10).

### 9.4 Tile FSMs (v0.11)

All 64 tiles run identical FSMs on identical inputs; no transition may depend on tile-local state that differs between
tiles (up credits, slot occupancy and bank-port conflicts only delay up packets, never a phase, §5). Model references
are to `model/pass_sched_sim.py`.

**CMD intake (two command slots, FIFO order)**

| State | Entry | Outputs | Exit |
|---|---|---|---|
| EMPTY | Reset; slot retired | — | CMD flit → CHECK |
| CHECK | Same cycle as arrival | Decode layout CMD; legality (§6.1 receiver rules) | Legal → LATCHED; illegal or both slots full → drop, `CMD_ILLEGAL` |
| LATCHED | — | Latch the named CTX record (geometry, formats, ACT FP32 registers, mode word), lane records, banks, ids. A D CMD that is the first for its y bank latches {step_id, visit, H, output mode/length} into that bank's owner register (capture-fence grant, §4.2). Context reference held until latch completes | Executor takes the slot → ACTIVE |
| ACTIVE | Phase executing | — | Phase DONE → EMPTY |

**Phase executor** (lines 584–623, 672–781)

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | — | — | Head slot LATCHED and ready: GU — its h bank free; D — its h bank `H_READY` and y bank owned by its step → START |
| START | — | D: capture `V_snap` per lane; GU: claim h bank; allocate the phase-bias context {phase, pass_id} | `MAC_FILL` cycles → STREAM |
| STREAM | — | Consume one returned word per cycle in address order: bias words → bias context; scale words → weight-scale hold registers; weight words → MAC (GU word waits for its staged X/XS block: common operand stall) | D column-sweep boundary → SWEEP_GAP; last word consumed → FLUSH |
| SWEEP_GAP | Extra D sweep | No consumption | `MAC_FILL + MAC_DRAIN` cycles → STREAM (lines 752–757) |
| FLUSH | — | MAC/scale/RF pipeline drains | `1 + MAC_DRAIN` cycles → DONE (line 781) |
| DONE | — | GU: final g/u sums to the ACT pipe (H_UP ready `ACT_LAT` later). D: y commit (§9.5), set V for the lanes, free the h bank. Both: `sync[1]` pulse, retire slot and bias context | → IDLE (the next phase may START the same cycle) |
| SCAN_RD | SCAN CMD | Read n_words from base_word, fold CRC32C | Last word → SCAN_DONE |
| SCAN_DONE | — | Enqueue STATUS_SCAN_CRC; `sync[1]` pulse | → IDLE |

**RRAM read issuer** (lines 643–670, M19): issues the current phase's next word while queue occupancy < `RRAM_LAT + 1`.
When the current phase has issued all words, it may issue the next LATCHED phase's words. Returns carry a {phase, pass, word}
tag; a consume-time mismatch sets `RRAM_TAG`.

**Bias loader** (§4.6)

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | — | — | START with BIAS_EN → LOAD |
| LOAD | — | Bias words are the first stream items; extract only this phase's byte interval | All phase bias words consumed → VALID |
| VALID | — | Bias operands to the GU epilogue / D epilogue | Phase DONE → IDLE (context retired; late data sets `BIAS`) |

**Quantizer writer** (per H flit)

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | — | — | H flit whose `pass_id` matches the owner of an h bank → QUANT; no match → drop, `H_ORDER` |
| QUANT | — | amax, UE8M0 scale, 32 × E4M3 (arith_cells.md), `QUANT_LAT` pipeline, one flit per cycle | → WRITE |
| WRITE | — | 32 FP8 into h data row `idx`, lane `lane`; scale byte into the scale flops | Count = ceil(I_v/32)·n_tok → `H_READY[bank]`=1; else IDLE |

**Y engine** (DRAIN; lines 482–517 and `model/up_tree_sim.py` 247–323)

| State | Entry | Outputs | Exit |
|---|---|---|---|
| IDLE | — | — | DRAIN (≤ 2 pending descriptors) matching the latched bank context → DESC; mismatch → drop, `DRAIN_ILLEGAL` |
| DESC | `TILE_Y_LAT` (default 1) after arrival | Descriptor queued in up-launch FIFO order | Shared payload slot reserved → READ |
| READ | — | Read the column range from the y bank; yields a cycle to a commit access on the same array (§9.5); FP32 → BF16 RNE if e = 2; V = 0 → zeros and `V0_DRAIN` | Range read → QUEUED |
| QUEUED | — | Payload staged | Head of launch FIFO → SEND. An H needing the slot may unstage it (→ DESC, reread later) |
| SEND | — | One beat per cycle while credits > 0 | `last` accepted → DONE |
| DONE | — | Last segment: clear `V[bank][slot]`; free slot | → IDLE |

**Up launcher.** One launch FIFO (≤ 6 entries: ≤ 2 H, ≤ 2 Y, ≤ 2 STATUS) in readiness order. H_UP uses the dedicated slot,
then a shared slot (M22); STATUS sources are register replies, the rpgm event FIFO head and ALARM, queued in arrival order.
A started packet keeps its slot through `last`.

**SYNC outputs (registered, 1 cycle)**

| Event | `sync_out` effect |
|---|---|
| x FIFO entry popped into staging | bit 0 pulse |
| Phase DONE or SCAN_DONE | bit 1 pulse |
| `ERR_STATUS & ~ALARM_MASK` ≠ 0 | bit 2 level |
| rpgm busy / `MACRO_UNSAFE` | bit 3 / bit 4 level |

### 9.5 Tile SRAM shapes and the y-bank port rule (v0.11)

Data bytes are those of the §9 storage table; organizations follow P3-9 (user 2026-10-07).

| SRAM / RF | Data | Organization | Ports | Access |
|---|---:|---|---|---|
| x FIFO | 8,256 B | 516 b × 128 | 1W1R | Push on X/XS arrival, pop ≤ 1/cycle |
| h data × 2 banks | 9,216 B each | 1024 b × 72 rows (4 lanes × 32 FP8); 4 × 256 b lane write enables | 1W1R | Quantizer writes one lane-block/cycle; D reads one row (all lanes) per k-block |
| h scales × 2 | 288 B each | Flops, 72 × 4 × 8 b | — | Written with the data row |
| y bank × 2 | 20,480 B each | 256 b (8 FP32) × 640 rows, 8 word enables | 1R1W per bank | Byte address `bank_base + 4*(slot*H_COLS + col)`; a run of 8 columns may straddle two rows |
| Final/shared accumulator RF | 1,280 B | 80 × R FP32 flops | Multi-port flops | §9.1 |
| Operand staging, up slots, prefetch queue, bias context, scale holds | §9 tables | Flops | — | — |

**D commit.** The model treats the D-to-y commit as one cycle at phase end (line 781). A physical y bank cannot read-modify-write
80 × n_tok FP32 values in one cycle, and lanes map to arbitrary token slots. Decided (P3-11, user 2026-10-07): a commit buffer
holding the final 80 × R FP32 values (+1,280 B flops/tile) is loaded at D DONE; it then performs one 8-word row
read-modify-write per cycle (write if `V_snap` = 0, add if 1) on the D's y bank, at most n_tok × (ceil(cols/8) + 1) rows,
overlapping the next phase. The next D DONE waits for an empty commit buffer (common to all tiles).

**D-commit vs Y-read rule.** On a given y-bank array the commit's read has priority over a Y read in the same cycle; the Y read
yields one cycle (`CNT_Y_YIELD`). Ordinary DRAINs read the bank of a step whose last D has committed, and the next owner's first D
waits for the capture fence, so same-bank collisions are rare; the rule makes them deterministic and identical in all tiles. A
yield delays only a Y packet, never a phase. The model applies the yield conservatively across both banks (lines 482–517).

### 9.6 Tile registers

Tile window 0x000–0x3FF (`spec/regs/tile.json`, rendered in `docs/regmap.md`); 0x400–0xFFF belongs to the rpgm (chip_arch §6.4).

| Offset | Register | Purpose |
|---|---|---|
| 0x000 | `TILE_ID` | ID strap, RRAM_LAT, INIT_DONE (tree-ready handshake) |
| 0x004 | `TILE_STATUS` | Phase, slots, banks, up pending, x FIFO level, pass id |
| 0x008 / 0x00C / 0x010 | `ERR_STATUS` (W1C) / `ALARM_MASK` / `ERR_FIRST` | Sticky errors (ALARM payload), mask, first error with pass id |
| 0x020–0x050 | `CNT_GU`, `CNT_D`, `CNT_SCAN`, `CNT_X_POP`, `CNT_H_IN`, `CNT_RRAM_RD`, `CNT_X_STALL`, `CNT_RRAM_STALL`, `CNT_UP_PKT`, `CNT_UP_CRD_STALL`, `CNT_Y_YIELD`, `CNT_SYNC1`, `CNT_CTRL` | 32 b saturating; CTRL op 3 clears |
| 0x080–0x0AC | `DBG_CMD[2]`, `DBG_HBANK`, `DBG_YBANK_STEP[2]`, `DBG_V[4]` | Debug snapshots |
| 0x100 / 0x180 | `CTX0_*` / `CTX1_*` | 16 class-record words + `CTX_VISIT_MODE` (chip_arch §5.6.1) |
| 0x200 / 0x280 / 0x300 | `REMAP_FROM[32]` / `REMAP_TO[32]` / `REMAP_CTRL` | Optional read-row remap (chip_arch §5.6, §6.5); row size `REMAP_ROW_WORDS` pending the RRAM team (P3-12) |

## 10. Open items

1. ~~Scale-word placement~~ **Decided:** scale words share the 1024-bit RRAM address space and precede their covered weights.
   FP4 uses one scale word per 16 weight words; generic format/group and sweep layouts follow `chip_arch.md` §6.2a.
2. ~~h format on the bus~~ **Decided (2026-09-30): BF16.**
3. **Global-wire timing at 1 GHz on the 7 mm trunk segments:** confirm register spacing with the 22 nm wire RC. The assumed
   down latency is 12 cycles; physical timing is not measured.
4. **RTL lockstep and datapath timing:** `model/pass_sched_sim.py` checks bounded phase ordering, step transitions, bank fences,
   credits, context ACKs and phase-local bias lifetimes. Its 64-tile start assertions and negative-skew tests are not a lockstep proof.
   RTL must validate common stalls, MAC forwarding and fixed issue spacing and format-specific multiply/add throughput.
5. **Analytical limits:** pipeline depths and ingress readiness remain assumptions. `up_tree_sim.py` is an isolated gather
   model; §4.1's prefix examples cover FP4. The full scheduler models CMD/CTRL/DRAIN arbitration and RRAM return latency,
   but the independent recurrence omits mixed H/Y/STATUS contention, exact X
   prefix/credit starvation and some context contention/startup overlap.
   Worklist-pool pressure waits are not simulated; inputs are normalized and
   ready. Neither model represents measured hardware.
6. **Option, not adopted:** assigning h columns to tiles in hub arrival order instead of tile order would bring the last H at
   n_tok = 4 from 557 to 356 cycles (`python3 model/up_tree_sim.py --hmap rr`). There is no timing need for it today.
7. **DMA transaction overhead:** column-range output uses scattered tile-piece
   writes. The useful-link model omits TLP headers and short-write efficiency.
   Measure these costs before treating its output service as sustained PCIe throughput.

## 11. Decided choices (user 2026-10-07)

Design choices made while writing the RTL contracts (plan_rtl_readiness Phase 3, v0.11). The user accepted every row as
written on 2026-10-07; they are part of the contract.

| ID | Choice | Recommendation | Reason | Status |
|---|---|---|---|---|
| P3-1 | Bit order of every Layout table: first field at bit 0, little-endian elements; STATUS/CMD field positions as tabulated (PGM_EVENT `pages` 24 b) | Accept | Matches the RRAM word convention in `model/stored_word.py`; one rule for all formats | Accepted |
| P3-2 | Reserved bits are ignored by receivers; only reserved codes (type/op/phase/class/n_tok/tag) are dropped with an error bit | Accept | Cheap receivers; codes, not padding, carry meaning | Accepted |
| P3-3 | `nphit` encodes valid phits minus 1 | Accept | A beat has 1–4 phits, which needs 2 bits only with an offset | Accepted |
| P3-4 | CTRL op 3 clears all counters of its target; sticky errors clear only by W1C | Accept | No address decode for clears; errors are never lost to a counter clear | Accepted |
| P3-5 | Broadcast register reads return the OR of all replies and `PSLVERR` on any error or missing reply | Accept | Status/error bits are naturally OR-combined; per-source values use unicast | Accepted |
| P3-6 | ALARM sent once per zero → non-zero transition of unmasked errors; `err` is the unmasked level; payload as STATUS_ALARM | Accept | Bounds STATUS traffic; the first error and pass id are kept for debug | Accepted |
| P3-7 | Credit return as a per-cycle count: 2 b into nodes, 1 b into the hub | Accept | Node gearboxes pop up to two entries per cycle (`up_tree_sim.py` `Node.step`) | Accepted |
| P3-8 | Tree-ready handshake: hub broadcast-reads `NODE_ID`/`TILE_ID` after `SETTLE` cycles and gates all traffic on `TREE_READY` | Accept | Uses existing paths; fails safe on a dead tile or node | Accepted |
| P3-9 | SRAM organizations (§8.4, §9.5) and the hub sys↔core crossing through two-clock ingress/egress SRAMs, the `hub_db` page and 2-flop-synchronized toggles | Accept; revisit with the memory compiler | Keeps byte counts; each access pattern is one cycle per beat | Accepted |
| P3-10 | CTRL sub-priority: PGM-hub ops > context loader > DRAIN > tree-init > APB bridge | Accept | Matches the model (loader before DRAIN); PGM ops occur only in PGM mode | Accepted |
| P3-11 | D-commit buffer of 80 × R FP32 (+1,280 B flops/tile, 80 KiB/chip) that drains one y row per cycle | Accept, or choose a 4-row/cycle y banking with common stalls | The model's one-cycle commit is not physically realizable; the buffer keeps the M17 16-cycle overhead | Accepted |
| P3-12 | Tile read-row remap registers `REMAP_FROM/TO[32]`, `REMAP_CTRL` with a `REMAP_ROW_WORDS` parameter | Accept; size rows with the RRAM team | chip_arch §5.6 names the remap but had no registers | Accepted |
| P3-13 | Tile, node and hub bus-side register maps, error-bit assignments, counters and defaults (`SEQ_WDOG` 2^22 cycles, `CTRL_RD_TIMEOUT` 4096, `SETTLE` 64) | Accept | Needed by firmware (firmware_arch §13) and RTL | Accepted |
| P3-14 | `SCAN_CMD_*` request registers and `SCAN_STATUS` in `scan.json` | Accept | No register could start a SCAN (firmware_arch §13) | Accepted |
| P3-15 | SYNC pulse counters saturate at 15 | Accept | No wrap after `LOCKSTEP_ERR`; recovery is `sw_rst core` | Accepted |
| P3-16 | `hub2hdma` async FIFO depth `H2D_DEPTH` = 8 × 72 b; producers wait for space | Accept | ≤ 2 egress entries × (2 tokens in capture + `STEP_DONE`) plus a reject fit; a full FIFO only stalls egress | Accepted |
| P3-17 | Hub fatal grouping (`LOCKSTEP` / sequencer FAULT bits / `ING_PROTO`) onto PLIC 14–16, `HUB_ERR.ING_PROTO` (bit 10), `REJECT_STATUS` (0x9C) and `CNT_REJECT` (0xCC) as the PLIC 19 level | Accept | chip_arch §8 names the sources but no hub register held the reject level or the ingress protocol bit | Accepted |
| P3-18 | Admission check numbering 1–7 ↔ status 0x05–0x0B, with output-length (`OUTPUT_LENGTH`) checked after `BATCH_LIMIT` | Accept | Aligns the §8.1 priority with chip_arch §5.2.3; earlier text grouped output bounds with B_MAX | Accepted |
