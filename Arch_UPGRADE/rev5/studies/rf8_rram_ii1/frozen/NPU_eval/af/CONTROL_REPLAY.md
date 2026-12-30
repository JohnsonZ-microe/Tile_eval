# Input-driven CTX control front end

Date: 2026-11-13. Sources: current `tile_ffn_v4.sv` registered CTRL and STATUS
queue, `pe4_sched.sv` context storage, `pe4_bus.sv` launch/credit rules.

`control_replay.py` connects ContextReplay, StatusReplay and BusReplay. All
context read data comes from writes to the model's own banks, not from observed
DUT values. Only raw CMD/CTRL inputs and returned link credits are required
for this control-path subset; task occupancy is still an external input.

The update order uses old state: upstream samples the old STATUS head; STATUS
samples old context contents; then the pending CTRL write updates the bank.
This preserves registered boundaries instead of making a new reply visible to
the upstream output on the same edge it enters the reply queue.

## A concrete sequence

For a newly constructed, already-active model with six initial credits:

| Edge | Event |
|---|---|
| E0–E16 | 16 class writes plus mode write received, one per edge |
| E17 | Mode commits; following mode-read request received |
| E18 | Register value captured into STATUS queue |
| E19 | STATUS accepted by upstream launch register, credit debited |
| E20 | Earliest next CMD in this test, after observing the model's local reply |

This is local tile control timing, not hub round-trip startup latency: external
wire/tree delays and collection of 64 replies are absent. If no credit remains,
the reply waits; a returned credit cannot be used until the next edge. The
test checks six formats and both context banks, busy-rejected writes followed
by reads, long credit stalls and cancellation of pending reads by reset.

## Explicit remaining boundaries

- No sticky ERR_STATUS, ALARM generation, non-CTX registers or DRAIN control.
- No raw X/H operands or independent slot scheduler; unsupported operations fail.
- Error names are event causes, not a prediction of registered error timing.
- No assumption that current RTL has valid reset contexts; unknown reads fail.
- Same-edge pending selected-context write/CMD remains explicitly unsupported.
- No auto-tuning of control overhead from this subset and no replacement of
  published AF timing snapshots.

Local AF regression: 72 tests passed. This composition is independently driven
but not yet matched against a new complete server trace. It is not full Tile
cycle calibration or a new VCS/DC result.

## Raw-input waveform cross-check — 2026-11-13

The model now also independently implements TILE_ID readback including its
registered init_done bit, with the actual six-bit tile ID limit. It does not
use observed register data or internal ready as inputs.

```
python -B NPU_eval/af/vcd_control_check.py Tile_eval/vcd/control_v4.vcd
```

For VCD SHA-256 `36feff23b4f60b2b0cad78a7fd34992b1e8783a22a50abd3bfe7dac40af846b1`,
336 rising edges match through the idle configuration/readback prefix: 16 CTX
writes, 74 replies, no drops, three sampled reset edges. Valid, payload,
sideband and reply-queue occupancy are compared every checked edge, including
idle output retention. The explicit boundary is before the first ALARM_MASK
write at timestamp 3365000 in the file's time units. The subsequent forced
numeric-error/W1C sequence is NOT checked, and the checker rejects a missing
boundary instead of accepting a truncated file. Input-write corruption and
output corruption both fail the cross-check.

This is stronger than the earlier queue-only check, which used observed reader
data and ready. It still proves only this imported idle prefix, not CMD compute,
slot scheduling, newer control probes, error-state behavior or current RTL source
equivalence. Local AF regression now has 73 passing tests.
