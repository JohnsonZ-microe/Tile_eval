# Shared Y control and bitmap composition

Scope: AF-ESTIMATE-001 revision 2, current `pe4_yacc.sv` control semantics.
`YControlReplay` composes CommitReplay and DrainReplay; neither changes
arithmetic golden or RTL. This is NOT a memory-data or numerical model.

Both FSMs evaluate old state. The commit CRD state and bank before the edge
drive DRAIN yield. A commit trigger cannot retrospectively add a yield on
its own acceptance edge. DRAIN commands sample the old vbit, and a commit
trigger snapshots all selected lanes' old vbit. Registered set/clear requests
are applied only afterward, with clear winning if they target the same bit,
exactly as the final two nonblocking assignments in the RTL's vbit writer.

## Reproducible boundary cases

1. An initially invalid slot completes its last-row write and valid set on
   relative E221 after a one-lane commit trigger E0. A DRAIN accepted at E221
   still sees invalid and enters the zero-output path, even though the vbit
   becomes valid after that edge. The model does not invent a bypass.
2. After populating bank 0 slot 4, start another one-lane commit at E0 and
   a one-row final-segment DRAIN at E213, ready always high. Last write request
   and last DRAIN handshake occur at E220; at E221 both set and clear apply.
   The final bit is clear. This is reproduced using ordinary model commands,
   not forced internal FSM state.

These are source-derived behaviors, not automatically confirmed RTL defects:
whether either command overlap is legal depends on the frozen ownership and
command-ordering contract. They require directed RTL tests and caller-lifetime
review before any change in priority, bypass or global serialization. The
historical yacc VCD lacks same-bank yield events and does not close these cases.
No data-loss or safe-overlap claim follows from control-only tests.

Four tests cover same-edge visibility, naturally scheduled set/clear collision,
same/different-bank pre-edge arbitration, snapshot semantics and reset. The
shared read-port pipeline, SRAM contents, partial-row data, csnap arithmetic,
commit buffer overwrite, and full scheduler ownership remain to be modeled.

```text
python -B -m unittest discover -s NPU_eval/af/tests -p test_y_control_replay.py
```

## Server same-bank/different-slot probe

Current `tb_yacc_v4.sv` now appends four packets to its existing 128-slot
regression. For each bank, it commits known lane-0 data into slot 0, then
starts DRAIN slot 0 concurrently with a commit into slot 1. Existing strict
payload, metadata, timeout and release checks are reused. The test requires
at least one yield separately on EACH bank, waits for slot 1 publication,
and drains slot 1 to check the concurrent commit did not lose its data.
No forced internals or relaxed comparisons are used.

This targets the shared-bank read-priority rule in frozen data_bus v0.12;
it intentionally avoids inventing permission to overwrite the SAME slot
while draining it. The same-slot cases above remain unresolved boundary
tests at model level. Data corruption during a legal shared-bank access
must fail the server probe, not be masked by changing expected values.

```text
bash scripts/run_vcs.sh --test yacc --suite full --seed 817 --waves
```

Required evidence: `CHECK yacc_overlap banks=2 packets=4 yields=<nonzero>`,
`PASS yacc packets=132`, exit 0, matching source manifest and full compile/run
logs. Historical `packets=128` results do not verify this new probe. Local
source tests only ensure probe wiring and strict checks remain present;
no local HDL compiler or new VCS run is claimed. No computation RTL changed.

Current runner additionally requires exactly one overlap marker with positive
yield count, followed by exactly one `PASS yacc packets=132 cycles=<positive>`.
It records overlap counts in the simulation manifest. Old 128-packet logs,
missing/zero/duplicate/reordered markers, FAIL lines and nonzero exits fail
acceptance. Ten local runner diagnostics tests passed using mock subprocesses;
these exercise evidence handling, not VCS or hardware correctness. The Rev4
development panel shows this probe separately from historical PASS results.
