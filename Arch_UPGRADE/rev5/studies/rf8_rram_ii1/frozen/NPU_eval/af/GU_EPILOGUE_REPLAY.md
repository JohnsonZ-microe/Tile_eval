# GU ACT and H_UP control timing

Scope: AF-ESTIMATE-001 revision 2, local model under development. Source:
`Tile_eval/rev4/rtl/pe4_sched.sv` P_ACT/P_ACTW/P_HUP and `pe4_act.sv`;
the ACT bias add uses `Tile_eval/rev3/rtl/pe3_float.sv` / `pe3_round.sv`.
No RTL, arithmetic reference or historical evidence is modified.

## ACT edge accounting

The current add consists of three front registers and four rounding
registers (seven, not the stale six-stage ACT comment). With ACT's input
register, valid shift and final multiply/cast path, an input sampled at E0
produces registered ACT output after E23. A scheduler samples it at E24.
The testbench `cycle + 24` convention counts the input edge as its first
tick: it is consistent with 23 edge intervals, not an additional cycle.

Read-only check performed on the existing `math_v4.vcd`:

- SHA-256: `925c4b947bdd39ce00132dbe3de3e74227b8dad296004a5858a503a4c126d29f`.
- 2902 rising edges; 240 ACT accepts and 240 valid outputs, no pending tail.
- Every valid output is at input+23; cancelled in-flight ACT count is zero.
- This checks valid timing/reset only. It does not establish arithmetic
  correctness, reset-in-flight coverage, current-source identity or full
  Tile cycle calibration. No VCS process was launched.

```text
python -B NPU_eval/af/vcd_act_timing_check.py Tile_eval/vcd/math_v4.vcd
```

## Isolated scheduler epilogue

`GuEpilogue(tokens)` starts when the final GU result has already been
captured and bias is ready. Tick `start=True` is relative E0:

| Event | Relative edges |
|---|---|
| ACT input, 36 columns | E1..E36 |
| ACT result sampled into H_UP buffer | E25..E60 |
| First H_UP source-valid/ready opportunity | E61 |
| H_UP packet length for 1/2/3/4 tokens | 5/9/14/18 beats |
| Last beat and registered SYNC1, no stalls | E65/E69/E74/E78 |

ACT output collection overlaps input submission; waiting until all inputs
finish before collecting would lose early outputs. The `hup_ready` argument
is supplied externally, not assumed to be a constant in the design. While
it is low, the beat index and last flag remain stable and completion cannot
occur. SYNC1 is emitted only on the last handshake, not on the last ACT
output. Reset cancels outstanding ACT/control state.

`gu_run_replay.run_gu` now composes the no-bias isolated GU phase, this
epilogue and BusReplay. It starts epilogue relative E0 on the same absolute
edge as the final result capture, not one edge later. Existing
`phase_replay.cycles` still ends at result capture; `run_gu.cycles` ends at
the final H_UP transmission / registered SYNC1. This composition assumes
no upstream traffic before H_UP, so initial upstream credit is six.

Its explicit synthetic receiver returns one credit `credit_delay` cycles
after each transmitted beat. `None` means no returns, not an unlimited
sink. At zero old credit, a credit arriving on an edge cannot fund a beat
on that same edge. The last beat need not wait for its credit to return:
GU completion is not complete-link credit quiescence. The bound is global,
covering both phase and epilogue; a stalled H_UP raises TimeoutError.

The source payload contains a beat-index diagnostic placeholder, NOT an
arithmetic H result. One explicit synthetic Y packet is now supported as
described below; STATUS competition, network model, bias arrival, slot
migration and overlapping computation are not included. This is
not full Tile throughput or a calibrated AF prediction.

For four tokens, credit delay 1 permits 18 consecutive transmissions. Delay
20 instead transmits groups of six at first-up offsets 0..5, 21..26 and
42..47, adding 30 credit-stall cycles. No credit returns still permits a
one-token five-beat packet; two tokens require nine beats and therefore
cannot finish with only the initial six credits.

Tests exercise six formats × four token counts, capture-to-first-up=61,
packet/SYNC conservation, delayed credit with no same-edge bypass, absent
returns, global timeout and invalid credit policy inputs. The synthetic
receiver is a sensitivity parameter, not measured network feedback.

## Explicit competing Y packet

`run_gu(..., y_arrivals=[60, 70, 71])` makes the three Y beats available
at these edges relative to final GU capture. Availability is not a forced
transmission: each beat stays valid until accepted. The final listed beat
is last. Lists must be nonempty, nonnegative, integer and strictly increasing.
Only one synthetic Y packet is modeled, not the real DRAIN source or buffer.

At relative E60 the Y packet can acquire the bus before H_UP becomes valid
at E61. Its empty interval E61..E69 does not release the packet lock; Y
transmits its last two beats at E70/E71, then H starts at E72. With one-cycle
credit return this causes 11 arbitration-stall cycles, not credit stalls.
When Y and H first become available together at E61, H wins the idle-bus
priority. GU may finish with the entire Y packet pending: `y_pending` records
that fact. GU completion must not be mistaken for global upstream quiescence.

Credit is returned for every transmitted H or Y beat. A locked Y packet
that exhausts credit cannot be bypassed by H; the global timeout remains
active. Diagnostic `arbitration_stalls` counts H-valid edges blocked without
`credit_stall`, including locked packet bubbles. `credit_stalls` counts the
bus-selected valid source at zero credit, not exclusively H. These counters
must not be summed indiscriminately with computation or producer stalls.

New directed tests check the lock across bubbles, H priority on simultaneous
arrival, pending competing traffic at GU completion, exhausted credit and
invalid availability lists. Payloads remain diagnostic indices; no data
correctness or full Tile scheduling acceptance is claimed.

Tests cover 1–4 token packet lengths, overlapping ACT inputs/outputs,
long H_UP stalls and recovery, and reset cancellation. Timing checker
negative tests reject early/late/missing output and truncated input tails.
