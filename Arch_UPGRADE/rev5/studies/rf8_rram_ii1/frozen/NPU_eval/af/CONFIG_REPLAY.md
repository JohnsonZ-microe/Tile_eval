# Raw native CTX/CMD decoding and reserved-format repair

Date: 2026-11-12. Sources: Rev4 `pe4_sched.sv` resolve_class/CMD latch and
`docs/SPEC.md` six supported formats. This is local implementation evidence;
new RTL has not been compiled or simulated here.

`config_replay.py` decodes two raw banks of 16 context words plus mode words
and a 512-bit CMD payload/8-bit pass ID. It validates native geometry, activation
preset, SFMT/SBLK matching, mode restrictions, phase/class, token count, first/last
and virtual index. It extracts format, bias, base address, 1–4 token mask,
bank selection, visit/expert/step IDs and all lane y-slot/weight fields.
Unvalidated reserved fields remain ignored as in the implementation; this is
not a promise that every bit has protocol-level validation. CMD admission when
slots are full, CTRL target filtering/writes, busy CTX rejection and cycle timing
are not handled by this pure decoder.

## Confirmed defect and correction

The prior context resolver did not require fmt <= 5. For reserved 6/7,
SFMT=0 and SBLK=0 could satisfy the remaining checks; `ncols_of` defaults to four.
A CMD could therefore allocate work for an unsupported weight format. Current
RTL adds the explicit range guard before deriving context legality. No valid
format, arithmetic operation, core latency or numerical golden is changed.

`tb_control_v4` now writes legal base geometry and activation words through the
real CTRL bus, checks all eight format codes, and submits CMDs for 6/7. It requires
both slots to stay invalid, no external-memory request or PE input, CMD_ILLEGAL
bit 2 to assert, and W1C to clear it. Alarms are masked during this directed case
so the existing STATUS scoreboard is not bypassed or taught an unexpected packet.
The new probes use no force; historical numeric-error probes remain unchanged.

## Local and server evidence

Python tests cover 128 format/SFMT/SBLK/BIAS combinations (12 legal), geometry
and activation mutations, modes, token counts 0–7, malformed commands, bank
selection and lane metadata. Source tests check that the guard and bus-driven
rejection probes exist; they are not HDL simulation evidence.

```
bash scripts/run_vcs.sh --test control --suite full --seed 817 --waves
bash scripts/run_vcs.sh --test tile --suite full --seed 817 --calibration-trace
```

Require clean exit zero and `PASS control ... context_cases=8 rejected_commands=2`,
then the ordinary strict Tile PASS plus RQ identity check. Return new manifests,
checks and compile/run logs. Historical PASS applies only to its old source hash;
do not transfer it to this repair. The independent full scheduler model remains
unfinished and full-system cycles remain uncalibrated.

## Busy-context repair — 2026-11-13

Static review found that context data writes were gated by `!run_active_any`,
but mode writes at 0x140/0x1c0 were not. Also `ev_ctxbusy` was only cleared,
never asserted, despite the documented busy-write rejection contract.
Both mode writes now use the active-task guard; any write into either CTX
range while active raises the event from its existing single sequential owner.

The control bench establishes a real GU CMD waiting for X/XS, without force,
then attempts writes to both banks' word zero and mode. Four probes require
unchanged contents, an undisturbed active CMD, no memory request, CTX_BUSY bit 15,
and successful W1C after each pulse. Reset cancels the waiting CMD at the end.
The new PASS marker additionally requires `context_busy_cases=4`.

This fix does not resolve simultaneous pending CTRL write and new CMD acceptance,
or context reset-validity semantics. They remain
explicit open lifecycle checks. Source tests passed locally; no VCS compile/run
has yet validated these changes. The current web snapshot records new source
hashes and does not reuse historical PASS for this repair.

## Unaligned write correction — 2026-11-13

The external STATUS read path already rejected unaligned offsets, but context
write ranges shifted the address right by two without checking low bits.
An idle write at 0x101 therefore modified the 0x100 word. The scheduler now
rejects all unaligned register writes before side effects and pulses REG_ADDR.
Aligned accesses retain their existing handling. A busy unaligned CTX write
reports REG_ADDR rather than also reporting CTX_BUSY.

Six real CTRL writes cover offsets +1/+2/+3 in both context banks, requiring
unchanged words, REG_ADDR bit 16 and successful W1C. The control PASS must include
`unaligned_cases=6` in addition to the format and busy counters. Four source
checks pass locally; actual HDL execution remains pending. This does not claim
complete unmapped/read-only address validation or simultaneous command/write
ordering correctness. No historical log or numerical golden was modified.

## Registered context-write component — 2026-11-13

`context_replay.py` now consumes raw Down CTRL/CMD values and models the extra
registered CTRL write stage: a write received at E0 updates CTX at E1. Target
filtering accepts the local ID or broadcast 127. At the commit edge it checks
the supplied old active-slot occupancy, alignment and bank/word/mode address.
Back-to-back writes retain their order; blocked writes do not alter storage.
Returned error names describe write/command causes, not sticky ERR_STATUS timing.

Frozen data_bus section 6.3's loader sequence writes 17 words, reads back the
mode word and waits for ACK before sending CMD. The component therefore refuses
to assign a definite result to a CMD simultaneous with a pending write to its
selected CTX; it reports the missing ordering barrier instead of inventing a
hardware bypass or changing control latency. The current hardware behavior for
that non-ACKed sequence remains an open robustness item.

The model does not reset context storage, matching the current RTL arrays;
initial values are unknown, not silently zero. CMD against an unwritten context
raises an explicit uncalibrated-state error. Reset cancels the pending write.
Active slots are still externally supplied, STATUS readback/ACK is not generated,
and non-CTX writes require the future full register-file model. Thus this is a
component replay, not independent whole-Tile admission prediction.

Local AF regression now passes 62 tests, including target filtering, E0/E1 writes,
busy/alignment protection, settled-context CMD, full-slot rejection, ordering
conflict and reset. No new server execution or cycle-calibration claim follows.
