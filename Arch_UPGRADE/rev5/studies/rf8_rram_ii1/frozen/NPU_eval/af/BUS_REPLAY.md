# Input-driven bus replay

## Scope and source

The reference is the current `Tile_eval/rev4/rtl/pe4_bus.sv`, implementing the
frozen data_bus v0.12 subset. `bus_replay.py` consumes actual input flits,
FIFO-pop requests, source-valid/payload metadata and returned credits. It does
not consume expected outputs or predict the scheduler's choice of requests.
It is a component of the future full same-stimulus Tile replay, not a replacement
for that replay or proof of calibrated full-system latency.

`vcd_bus_check.py` samples inputs and combinational outputs before a rising-edge
timestamp, then compares registered outputs after all updates at that timestamp.
FIFO output metadata/data are compared only when nonempty. Upstream registered
payload/sideband are compared even during idle cycles, when they must hold.
Missing or unknown checked signals fail. Exact `tb_protocol_v4` hierarchy is used.
The parser targets this VCS digital VCD format, not arbitrary waveform formats.

## Local waveform evidence, 2026-11-12

Command from the repository root:

```
python -B NPU_eval/af/vcd_bus_check.py Tile_eval/vcd/protocol_v4.vcd
python -B -m unittest discover -s NPU_eval/af/tests -p test_*.py
```

Imported VCD SHA-256:
`9eb091f489e07c938a043fd078ce5476198311f150c4ebcec9fcf09712d234b8`.
The check passes 1,892 rising edges, including four sampled reset edges,
728 FIFO pops, 431 upstream beats, one overflow edge, 362 credit-stall edges
and two matching CTRL inputs. Counts are waveform observations, not new VCS runs.
The CLI emits model/checker hashes with the result. This does not establish that
the imported simulation source snapshot equals the current RTL.

Independent unit cases cover full+pop rejection, empty+push+pop without fallthrough,
more than three pointer wraps, packet-lock bubbles, no same-edge returned-credit
bypass, metadata packing, CTRL filtering and reset. Mutations of the imported
output payload, FIFO data, sync, credit and CTRL-valid must fail the checker.

## Over-return recovery correction — RTL verification pending

The frozen `NPU_eval/rev4/vendor/rram_npu/docs/data_bus.md` section 5.1 states
that a counter never exceeds its reset value and an overflowing return is
discarded. The former RTL could store seven (old credit six, return two, send
one); its no-send branch also saturated rather than discarding the return.
The former testbench reference repeated this behavior and lacked over-return
stimulus. New Python contract tests failed in four distinct state combinations
before the correction.

Current RTL and input-driven model discard the entire current return value if
old credit plus return exceeds six, report the same error pulse, and still
subtract a beat sent using old credit. No new credit bypass is introduced.
For example, old=5/return=2/send=1 produces four, not six; old=6/return=2/send=1
produces five, not seven. The error decision remains before send subtraction.
The arithmetic golden and frozen compute core are unchanged.

The protocol testbench now adds 42 cases (old credit 0..6, return 0..2, source
valid 0/1), establishing each old-credit state by reset and real transmissions.
It checks internal credit, ready/valid, payload/sideband, error assertion and
next-cycle clearing. Existing packet/FIFO checks remain. The 2-bit encoding
three is outside the specified 0..2 return range and is not claimed covered.

Local AF regression: 47 tests pass; two waveform-script tests pass. The imported
Protocol VCD still matches but contains no over-return evidence and cannot
validate this RTL fix. No local HDL compiler is available. Run on the server:

```
bash scripts/run_vcs.sh --test protocol --suite full --seed 817 --waves
bash scripts/run_vcs.sh --test tile --suite full --seed 817
```

Require a clean protocol PASS including `credit_cases=42`, clean Tile PASS,
exit code zero, and matching new source hashes. Return manifest, checks,
compile_protocol/run_protocol and compile_tile/run_tile logs first; a full
Tile VCD is unnecessary. Historical source snapshots and PASS remain historical.

## Remaining work

- Feed the same external stimulus into the complete scheduler/ownership replay.
- Add full Tile event comparison, reset cancellation and overlapping passes.
- Obtain current-source VCS trace evidence; this local replay is not fresh RTL validation.
- Keep network extensions and full-system cycle estimates explicitly uncalibrated.
