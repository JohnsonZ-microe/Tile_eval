# Native GU X/XS fill-control replay

Status: local component model and tests, not RTL-calibrated Tile timing.
Scope: AF-ESTIMATE-001 revision 2; source is current
`Tile_eval/rev4/rtl/pe4_sched.sv` staging fill engine and pop decision,
`pe4_staging.sv`, and `pe4_sram.sv`. Historical results are unchanged.

## Implemented behavior

`staging_fill_replay.StagingFill` models one active native GU pass, 1–4
contiguous token lanes. Input is the currently visible FIFO head, not a
new bus arrival. It does not supply an unbounded internal FIFO.

- Three groups: XS for every token, then 32, 32, and 16 X entries respectively,
  with token lanes varying inside each index. Total: 83 flits per token.
- X index 0/1 is immediately writable; later indices require issue block
  `>= 2*index-2`. XS group 2 requires issue block `>=64`.
- Pop acceptance tests expected kind/lane/index/pass. Only matching entries
  advance the sequence; final lane sets the corresponding popped bitmap.
- A matching pop at E0 registers a staging write that is applied at E1.
  `written` returns that previous-edge request, not the newly popped flit.
- `available(kb)` represents the RTL popped-bit issue gate only. It does NOT
  assert that both physical SRAM banks still contain every previous block.

## Storage timing and remaining integration

When the final lane pops at E0, its bitmap becomes visible after E0. A first
operand read can therefore be requested at E1, alongside the registered
write. The LAT=2 behavioral SRAM captures the address at E1, reads memory
at E2, and the scheduler samples at E3. This is not a same-edge array-read
and array-write collision for that write. Macro timing still needs separate
validation; no macro equivalence or area claim is made here.

The phase replay defaults to the historical ideal-ingress assumption for
compatibility. Explicit `ingress_interval=N` now enables `GuIngress`: the
existing BusReplay 128-entry FIFO, pre-edge issue progress, registered writes,
and per-kind/lane/bank resident-index checks at the actual SRAM array-read
edge. There is no FIFO fallthrough. Read checks precede same-edge writes,
matching nonblocking behavioral memory semantics. Completion requires ingress
send/pop/write conservation and all requested reads checked.

The producer offers one flit every N cycles and sends only if the pre-edge
local FIFO has space. This is an explicit synthetic input schedule, NOT a
calibrated hub/credit network. Full FIFO plus pop does not allow a same-edge
new write. Only native GU contiguous 1–4-token masks are supported; other
modes fail explicitly. Slot migration, reset cancellation, actual data values,
D-side H supply and complete Tile epilogues remain outside this integration.
No AF throughput snapshot is updated from these isolated tests.

### Explicit arrival replay for calibration

`run_phase(fmt, 0, mask=..., ingress_arrivals=[...])` accepts the exact
strictly increasing cycle of each valid native GU input flit. Cycle zero is
the start of this isolated phase, NOT an implicit reset-relative RTL cycle;
an RTL trace adapter must establish that origin explicitly. The sequence
still assumes legal generated kind/lane/index/pass order and does not yet
consume arbitrary raw payloads or malformed descriptors.

Unlike the synthetic interval producer, this mode does not consult FIFO
space to delay input. A scheduled write to a full FIFO fails explicitly,
including full-plus-pop semantics inherited from BusReplay. Missing/truncated,
duplicate, negative, noninteger schedules fail before simulation; arrivals
outside the global cycle limit produce a timeout rather than a successful
partial result. Periodic and explicit modes cannot be selected together.

The periodic result exposes `ingress.sent_cycles`, permitting the same actual
arrivals to be replayed independently of its FIFO-space oracle. Six-format
replay tests require identical total cycles, first/last accept, transaction
counts and operand requests. They prove deterministic replay, not independent
RTL agreement. Deliberately sending all 332 four-token flits in successive
cycles is rejected on FIFO overflow rather than silently throttled.

## Finite-ingress experiment

Four tokens, interval 1, no bias, cycle zero at the initial input offer:

These recorded counts end at the core's final visible commit. The subsequently
added scheduler-capture model preserves them as `core_cycles`; current `cycles`
also includes the next-edge final capture. This is an endpoint distinction,
not an extra core pipeline stage or a changed input schedule.

| Format code | Ideal ingress cycles | Finite ingress cycles | Producer blocked opportunities | Peak FIFO entries |
|---|---:|---:|---:|---:|
| 0 | 5776 | 5785 | 3042 | 128 |
| 1 | 5788 | 5797 | 3054 | 128 |
| 2 | 5790 | 5799 | 3057 | 128 |
| 3 | 5789 | 5798 | 3056 | 128 |
| 4 | 5777 | 5786 | 3044 | 128 |
| 5 | 7718 | 7727 | 4193 | 128 |

All rows send/pop/write 332 flits. These isolated scenarios have nine extra
startup cycles; the producer's blocked opportunities overlap computation and
must not be added to latency again. Format 0 at interval 100 instead takes
33190 cycles, demonstrating supply-limited operation. These are Python model
results, not measured hardware throughput or an RTL cycle match.

## Malformed-entry finding

The current scheduler's mismatched-pop branch asserts `ev_xorder` but does
not clear `stg_wr_x/stg_wr_xs`. A prior write therefore remains asserted
for an extra edge (or longer for consecutive malformed pops). The model
preserves this observed source behavior and a regression exposes it rather
than silently substituting a desired behavior. Repeated identical writes
alone do not prove numerical corruption. Interaction with overwrite/read
timing and pass cancellation requires an RTL-directed test before deciding
on a controller change. No RTL fix or VCS confirmation is claimed.

## Local evidence

Command from repository root:

```text
python -B -m unittest discover -s NPU_eval/af/tests -p test_*.py
```

This change: 83 tests passed, exit 0, 9.070 seconds. Four new tests cover
last-lane gating/write delay, all 1–4-token sequences and overwrite thresholds,
malformed-pop write retention, and inactive/invalid boundaries. These are
Python tests, not HDL compilation or simulation.
