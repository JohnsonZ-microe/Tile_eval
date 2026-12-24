# Arch_UPGRADE / Rev5 implementation contract

Revision 1, 2026-12-22. Source: user's approved Rev5 plan. Scope: single Tile
RTL plus HUB/tree/HDMA reference models, not full-chip RTL or PCIe hardware.

| ID | Confirmed requirement | Implementation / verification |
|---|---|---|
| R5-001 | Preserve original Rev4 and previous extension prototype | source_manifest.json and hash checks |
| R5-002 | Same YACC 8 multipliers + 16 adders, physical sharing | pe5_yacc; structure/elaboration check; STEP regression |
| R5-003 | BF16/FP32 ADD, two-pass RMSNorm, three-pass LayerNorm | pe5_norm; finite input contract, FP32 intermediate sum |
| R5-004 | Main A, streaming residual, sum B, fused output A | two-bank exclusive ownership, one row at a time |
| R5-005 | Local RAW_FP32 gamma/beta in RRAM | two 128-B parameter registers, shared read-port lease |
| R5-006 | Fixed local/tree reduction; independent token/group/epoch | eight-lane pair tree then row accumulation; 64-slot HUB model |
| R5-007 | Division, sqrt, inverse separately rounded FP32 | HUB model, no FMA or pre-rounded reciprocal multiply |
| R5-008 | Legacy STEP unchanged; vector type 6/7 down, 3 up | pe5_bus and pe5_vec_link; shared physical credits |
| R5-009 | 64-B ING, opcode at 0x25; 32-B ordered EGR | HDMA model only, no hardware DMA/CDC implementation |

All requirements are confirmed. Implemented and verified states are recorded
separately in results/verification.json. No frequency, PPA or throughput
qualification is inherited. BF16 uses RNE; FP32 operations are separately
rounded with subnormals retained. Nonfinite operands/results invalidate the
operation. An epsilon must be positive finite. Both banks, parameter reader
and shared arithmetic stay leased until transactions drain and RELEASE arrives.

Only one vector operation/token/group is live per Tile. D is 1..327680,
local width is ceil(D/64), valid count is clipped to the actual global range.
Padding is neither added nor counted in D. Legacy STEP retains its native
80-column/10-row shape; vector support does not generalize the FFN engine.

## Programmable ACT extension

ACT-FIXED-ROM-1 extends CTX W8..W15 with fixed sigmoid/tanh ROM and FP32 arithmetic. See [ACTIVATION.md](ACTIVATION.md) for the numerical and 24/64-cycle contracts. Vector finite-input rules above do not apply to ACT.

## Raw GU partial-sum export

GU-RAW-FP32-1 adds CTX mode bit 2 for serialized, unbiased raw UP snapshot export, bypassing ACT and H/D ownership. It preserves FP32 partial sums for K-split BF16 Linear; native FP32 model operations and default cross-chunk merging stay on A. PE formats and fixed geometry are unchanged. See [GU_FP32_EXPORT.md](GU_FP32_EXPORT.md) for the capability signature, packet format, restrictions and separate qualification.
