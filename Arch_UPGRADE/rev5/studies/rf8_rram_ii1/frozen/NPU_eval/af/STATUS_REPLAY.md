# STATUS reply timing component

Source: `tile_ffn_v4.sv` registered CTRL decode and two-entry stf queue,
with `pe4_bus.sv` registered upstream output. No RTL was changed for this model.

`status_replay.py` takes raw CTRL read requests, a register-reader callback,
downstream ready and an optional ALARM payload. Read at E0 creates a pending
request; E1 samples register data into the reply queue; the earliest free-credit
upstream acceptance/output register update is E2. Its connection to BusReplay
is tested explicitly. New same-edge entries cannot bypass the empty queue.

Queue capacity is tested before pop. Full+pop drops the incoming reply and
retains the old second entry. `dropped` is a model diagnostic, not a claim that
RTL reports an error. ALARM has priority and must not pop an ordinary reply.
Invalid/unaligned addresses return data zero and err=1 without invoking the
register reader. Known mapped registers with unknown data are not silently zeroed.

## Imported waveform evidence — 2026-11-13

```
python -B NPU_eval/af/vcd_status_check.py Tile_eval/vcd/control_v4.vcd
```

SHA-256: `36feff23b4f60b2b0cad78a7fd34992b1e8783a22a50abd3bfe7dac40af846b1`.
352 rising edges checked; 74 enqueued and 74 consumed replies, zero drops,
three sampled reset edges. A mutated output payload is rejected by the checker.
This imported waveform does not contain the newly added CTX format, busy-write
or alignment probes and cannot validate their RTL fixes.

Register values, ALARM generation and downstream ready are observed inputs for
the VCD check, not independent predictions. Therefore this proves queue timing
and payload/tag transport for that file, not register-file correctness, loader
ACK collection, full Tile cycle calibration or current-source equivalence.
Full+pop/drop and reset-with-pending are local synthetic tests, not coverage
claimed from the imported file. No remote simulation or plugin installation ran.
