# NPU-REV4-INTEGRATION-001, revision 1

- scope: rev4 tile integrated with the 64-tile NPU of architecture/data_bus v0.12.
- status: implemented timing experiment; not an RTL-verified whole-chip model.
- source: Tile_eval/rev4/docs/SPEC.md (RTL-TILE-FFN-004), CYCLE_MODEL.md;
  vendor/rram_npu/docs/{architecture,data_bus,arith_cells}.md.
- verification: tests/test_npu.py and result-directory checks.json.

## Architecture and partition

One core_clk domain, 64 tiles, 16 L1 and 4 L2 nodes. Use the frozen Tree,
Link and Node implementations, with wire stages 1/2/4, FIFO depths 6/8/12,
packet-held round robin, 128/256/512-bit upward paths and 512-bit broadcast.
Reuse rev4 RRAM issue/consume/commit and PE occupancy code directly. The
rev4 scale-first image layout supersedes the old packed-scale image layout;
capacity is recalculated, never taken from the old analytical throughput.

GU: H=5120, I=2304, 72 local columns. D: 80 local output columns.
H_UP from every tile must traverse the actual tree before its slice can
be broadcast; D waits for all broadcast H plus quantizer latency.
Y is accumulated over all routed/shared passes and drained only once per
token at the end of the layer step. No multiplication by 64 of compute time.

## Explicit experiment assumptions

- EXP-SERIAL-001: conservative serial GU/D expert-pass schedule, waiting for
  all Y commits and SYNC before the next pass. This is a legal restricted
  schedule, NOT the architecture's software-pipelined steady-state schedule.
  Report cold request completion under this schedule, never peak throughput.
- EXP-RESIDENT-001: weights, two class contexts, token routing and X vectors
  already resident at hub at cycle 0; setup and host/GPU time excluded, not zero.
- EXP-ROUTE-001: deterministic uniform top-k, without replacement per token;
  explicit seed, expert grouping, token IDs and pass sequence saved.
- EXP-SYMMETRY-001: identical 64 tile compute states compressed into one;
  all 64 physical up links are simulated. All X/H is broadcast, no tile-local
  timing divergence before GU output. Next D depends on common full H input.
- EXP-X-001: X/XS FIFO 128, one arrival and pop per cycle, down latency 12,
  SYNC credit latency 11. An operand becomes valid only after all active
  token lanes are present (stricter than standalone model's first-lane flag).
- EXP-Y-001: final DRAIN one packet/token/tile, 10 beats, beat spacing 7
  from the 2026-11-14 YACC waveform; first handshake is 7 cycles after leaf DRAIN acceptance. Queued commands wait for the prior packet to finish before starting their read. Tree acceptance models yb_ready as an explicit boundary assumption, not calibrated bus-launcher integration. No Y-write collision since all commits finished. Two output
  buffers. Default consumer frees a captured buffer next cycle (explicit
  ideal *external* sink); an optional finite buffer hold models backpressure.
- EXP-CLOCK-001: 1 GHz primary, same cycle counts also converted at 800 MHz.
- EXP-BOUNDARY-001: hub first CMD launch through final Y capture at hub.
  Host DMA, GPU attention, router, queueing, sampling and MTP are unknown /
  excluded; full-model TPOT is null. Layer-count multiplication is only an
  FFN contribution assuming the same synthetic routing at every layer.

## Support gate

No implicit padding, VSPLIT, EP, activation substitution, unknown bias or
shape scaling. Only presets meeting the complete rev4 fixed configuration
produce latency. All others get explicit rejection reasons and null latency.
Extension requires a separate model/spec revision, not relabeling estimates
as validated rev4 results. Source model metadata retains UNVERIFIED labels.

The standalone tile's documented approximations still apply. Therefore use
“cycle-stepped integrated timing model”, not “whole-chip RTL cycle-exact”.
