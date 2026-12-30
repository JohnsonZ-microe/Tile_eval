# RRAM FFN Chip — Firmware Architecture (draft v0.3)

Date: 2026-10-07 (v0.1: 2026-10-07). Companion to `docs/chip_arch.md` v0.9 (hardware), `docs/data_bus.md` v0.12 (hub, tree, tiles),
`docs/arith_cells.md` v0.2 and `docs/regmap.md` (generated register map). Plan: `docs/plan_rtl_readiness.md` Phase 2 (G2, G3, G21 §6.7 step 2).

v0.3 changes: all P2 choices decided (user 2026-10-07; §14 now "Decided choices"). C1: WDT expiry is a whole-chip reset except the PCIe controller/PHY, `POF` and por-only status flops; the ROM cold-boots and the host must RESTORE (§3.1, §3.5, §4, §8.2, §10 R11). C2: warm boot only for deliberate CPU-only resets. C3: the driver rings `HOSTREG.ING_TAIL_DB` for every submission; no ring polling (§12). C4: single boot-loader and firmware images, no second image copy or attempt counter (§3, `SYSCTRL_FW.BOOT_CTL`, image header `sequence` reserved). C5: FW_UPDATE overwrites the single firmware image in place; the boot loader is JTAG-only. After a WDT boot firmware clears `POF.FENCE`/`POF.IN_GATE` (§3.5). Proposed markers removed.

v0.2 changes: aligned with chip_arch v0.8 (Phase 4): every register name resolved against `docs/regmap.md` (§13); PLIC source IDs and MSI-X vectors 3 (MBOX) / 4 (FATAL) in §9; fatal errors reach the host in hardware (P4-14), firmware no longer forwards them (§9, §10 R9); QSPI flash offsets, `BOOT_SRC` strap encoding and boot-loader copy B in §3; `CRG.SW_RST.CPU` is a self-clearing pulse; rpgm macro recovery through `RPGM.MACRO_OP`; driver API points at the chip_arch §5.2.1–§5.2.6 host protocol; `HUB.VALIDATE_STATUS.DONE` is W1C (PLIC 18).

v0.1 changes (2026-10-07): first version. Firmware split, TCM map, boot flow, state machine, MBOX protocol, validation handshake,
quiesce/ingress-stop contract, WDT, recovery, logging and the driver API. New registers: `spec/regs/{sysctrl_fw,hostreg_fw,mbox,wdt}.json`
and hub `0x14`/`0x18`/`0x60`–`0x70`.

Scope: what an RTL designer and a firmware writer need to start. Firmware code is not written. Register names are
`BLOCK.REGISTER[.FIELD]` as in `spec/regs/` and `docs/regmap.md` (block name in upper case; RPGM/TILE/NODE are per tile or node
window on APB-BUS). §13 lists the names this document uses per block. Choices first made here are the P2-n rows of §14,
all decided by the user on 2026-10-07.

## Decisions

| # | Decision | Status / source | Why |
|---|---|---|---|
| F1 | Firmware never touches the per-step data path; HDMA, hub and tiles serve steps alone | Decided (chip_arch §5.3, D16) | Firmware latency and crashes must not stall inference |
| F2 | RV32, no MMU/cache; code and data in TCM | Decided (D14) | Deterministic, small |
| F3 | Host sees only HOSTREG + MBOX SRAM (BAR0); firmware owns all other configuration | Decided (D15) | Driver needs rings, doorbells and status only |
| F4 | Boot: ROM copies boot loader from QSPI into TCM, CRC, jump; boot loader loads firmware; host load is recovery; no XIP | Decided (chip_arch §7, user 2026-10-07) | QSPI is required on every board |
| F5 | 64 KiB of DTCM holds the complete metadata image; expected CRCs live only there | Decided (chip_arch §6.7) | No extra SRAM |
| F6 | TABLE_VALID is set only by hardware through the validation completion handshake | Decided (chip_arch §5.6.3) | No software write path to RUN admission |
| F7 | Stop/abort FSMs live in the PGM hub; firmware only starts them | Decided (D10, chip_arch §6.8) | Exact fence timing |
| F8 | Three-op VALIDATE (DIR, FULL, COMMIT) with a firmware verdict register | Decided (P2-1, user 2026-10-07) | §5.6.3 needs a hardware/firmware split and one completion handshake |
| F9 | `HDMA.CTRL.ING_STOP` + `HDMA.STATUS.{ING,EGR,PGM}_IDLE` + `HUB.QUIESCE_STATUS` define the RUN→PGM drain | Decided (P2-3, user 2026-10-07) | Resolves chip_arch §6.7 step 2 (G21) |
| F10 | One outstanding MBOX request; 32-bit H2F doorbell carries the sequence number; 8 F2H cause bits | Decided (P2-4, user 2026-10-07) | Simplest race-free protocol; long work runs as asynchronous jobs |
| F11 | WDT expiry resets the whole chip except the PCIe controller/PHY, `POF` and por-only status flops; the host RESTOREs; deliberate CPU-only resets warm-attach | Decided (P2-7 changed C1, P2-8 changed C2, user 2026-10-07) | A hung firmware may have left the datapath inconsistent; the link survives so the host can recover |
| F12 | One boot-loader image and one firmware image in QSPI; a failed CRC falls back to host load; FW_UPDATE overwrites in place | Decided (P2-12 changed C4, P2-18 changed C5, user 2026-10-07) | Simplest flash layout; host load is the recovery path |
| F13 | The driver rings `HOSTREG.ING_TAIL_DB` for every submission; HDMA never polls the ring | Decided (P4-9 changed C3, user 2026-10-07) | The host CPU writes the doorbell after the GPU result is in host memory |

## 1. Hardware / firmware / driver split

| Function | Hardware | Firmware | Host driver/library |
|---|---|---|---|
| Per-step service (ING fetch, header check, passes, egress, completions) | All | — | Rings, descriptors, `HOSTREG.ING_TAIL_DB` (chip_arch §5.2.1–§5.2.3) |
| Model image compile, region stream table, expected CRCs, RAW_META_SCAN_EXPECT | — | — | All (chip_arch §6.7 step 1) |
| Programming orchestration, SCAN compare, metadata restore | Stop/abort FSM, SCAN CRC, interlocks | All sequencing | PROGRAM / RESTORE requests |
| Configuration and validation | Structural checks, TABLE_VALID, mode interlock | Metadata/CRC checks, verdict, register writes | — |
| Error handling | Sticky status, IRQ, admission rejects | Dispatch, recovery, logging | Recovery trigger, resubmission |
| Boot | ROM | Boot loader, firmware | Recovery load (BAR2) |
| Liveness | WDT (whole-chip reset) | Heartbeat, kick | Heartbeat monitor, CPU reset, RESTORE after WDT |

**Register ownership** (who writes in normal operation; D15 limits the host to HOSTREG and MBOX SRAM):

| Register group | Writer | Reader | Notes |
|---|---|---|---|
| `HOSTREG.*` ring/queue control, `HOST_IRQ_*`, `FATAL_CAUSE` W1C (chip_arch §5.7) | Driver | HDMA, driver | Driver registers only |
| `HOSTREG_FW.H2F_DB`, `.CPU_CTRL`, W1C of `.F2H_STATUS`/`.FW_STATUS`/`.H2F_STATUS.OVERRUN` | Driver | Hardware | §5.2, §10 |
| `HOSTREG_FW.FW_VERSION`..`.RESET_CAUSE` | — (views) | Driver | Same flops as `SYSCTRL_FW` |
| MBOX SRAM REQ slot, header `EVT_RD` | Driver | Firmware | §5.1 |
| MBOX SRAM header, RESP slot, event ring, BULK | Firmware | Driver | §5.1 |
| `MBOX.H2F_ACK`, `MBOX.F2H_DB` | Firmware | Hardware | §5.2 |
| `SYSCTRL_FW.*` | ROM, boot loader, firmware | Firmware, driver (views) | Reset by `por_n` only |
| `SYSCTRL.MODE`, `.PGM_STOP`, `.HOSTWIN_BASE`; `CRG.*`; `WDT.*`; `PLIC.*`; `CLINT.*`; `PVT.*`; `QSPI.*`; outbound ATU (APB-PCIE DBI) | Firmware (ROM: PLL, PCIe release, QSPI) | — | APB-SYS / APB-PCIE |
| `HDMA.CTRL` (`ING_STOP`, `PGM_EN`), `HDMA.PGM_STREAM[64]` | Firmware | HDMA | APB-DP 0x1000 |
| `HUB.*`, `HUB_TABLES.*`, `SCAN.*`, `PGM_HUB.*`, `TILE.*`/`RPGM.*`/`NODE.*` windows | Firmware | Hardware | APB-DP, APB-BUS |

## 2. Firmware memory map

| Region | AXI base | Size | Use |
|---|---|---:|---|
| ITCM firmware | `0x00_0100_0000` | 112 KiB | Firmware code + rodata (incl. 1 KiB CRC32C table). `FW_MAX_CODE` = 112 KiB |
| ITCM boot loader | `0x00_0101_C000` | 16 KiB | Boot loader copied here by ROM; dead after the firmware jump |
| DTCM metadata | `0x00_0110_0000` | 64 KiB | Complete metadata image (candidate or installed), F5 |
| DTCM data/bss | `0x00_0111_0000` | 24 KiB | Firmware state, job state, telemetry counters |
| DTCM manifest cache | `0x00_0111_6000` | 8 KiB | Region stream-table entries of the current region (≤ 64 × 24 B) plus look-ahead |
| DTCM MBOX copy | `0x00_0111_8000` | 4 KiB | Copied REQ (2 KiB) and RESP staging (2 KiB) |
| DTCM CRC/SCAN buffer | `0x00_0111_9000` | 4 KiB | One 2 KiB rpgm READ chunk, 256 B SCAN bank copy |
| DTCM log ring | `0x00_0111_A000` | 8 KiB | 512 × 16 B log records (§11) |
| DTCM reserved | `0x00_0111_C000` | 8 KiB | Boot-loader data during boot; spare after |
| DTCM stack | `0x00_0111_E000` | 8 KiB | Grows down from `0x00_0112_0000` |
| MBOX SRAM | `0x00_1000_0000` | 16 KiB | Host messages, §5.1 |
| HOSTWIN | CPU `0xC000_0000` | 1 GB | Host memory at `0x80_0000_0000 + SYSCTRL.HOSTWIN_BASE.BASE_38_30`; firmware reads manifests and the candidate metadata image here |

The TCM split is P2-11 (user 2026-10-07; revisit after the first firmware build). Firmware must not place data in the boot-loader ITCM slice.

## 3. Boot

### 3.1 Boot flow

Hardware reset steps are chip_arch §3.2; the ROM/QSPI hardware is chip_arch §5.8 and §7. The ROM path depends on the
reset cause (`SYSCTRL_FW.RESET_CAUSE`, por-only):

| Cause | Reset scope | ROM | Firmware |
|---|---|---|---|
| POR | Everything | PLL0 + PCIe release + BAR/ATU defaults | Cold boot F1–F7 with metadata restore |
| WDT (C1) | Whole chip except PCIe controller/PHY, `POF`, por-only flops (§8.2) | PLL0 only (PCIe is live) | Cold boot F1–F5, then CONFIG; the host must RESTORE (§3.5) |
| SW_CPU, HOST_CPU (C2) | CPU subsystem only (`cpu_rst`) | Nothing (PLL and PCIe live) | Warm attach (§3.5) |

| Step | Code | Action | Registers |
|---|---|---|---|
| R1 | ROM | Record stage; read reset cause | `SYSCTRL_FW.BOOT_STATUS.STAGE`=0x01; `SYSCTRL_FW.RESET_CAUSE` |
| R2 | ROM | POR or WDT: program PLL0, wait lock, switch root mux. POR only: release PCIe core then app; default BAR/ATU | `CRG.PLL0_CFG`, `CRG.PLL0_STATUS.LOCK`, `CRG.CLK_SEL`, `CRG.SW_RST.PCIE_CORE`/`.PCIE_APP`=0, APB-PCIE DBI; STAGE 0x02/0x03 |
| R3 | ROM | Boot source: `SYSCTRL.STRAP.BOOT_SRC` (0 QSPI with host fallback, 1 host only, 2 QSPI only, 3 debug halt); `HOSTREG_FW.CPU_CTRL.BOOT_HOST`=1 forces host load | `SYSCTRL_FW.BOOT_STATUS.SOURCE`; BOOT_SRC=3: STAGE 0x08, park for JTAG |
| R4a | ROM (QSPI) | Soft reset + JEDEC ID; copy the boot-loader image (chip_arch §5.8 offset) to ITCM `0x0101_C000` with the QSPI CRC engine; check header and CRC; jump. Failure: BOOT_SRC=0 → R4b; BOOT_SRC=2 → halt with `BOOT_STATUS.ERR` | `QSPI.CMD`, `.ADDR`, `.LEN`, `.RXDATA`, `.STATUS`, `.CRC_CLR`, `.CRC`; STAGE 0x04, 0x05, 0x0F; ERR 0x02–0x04, 0x0D |
| R4b | ROM (host) | Signal host; wait for doorbell; check the firmware image header/CRC in TCM; ack; jump | STAGE 0x06; `MBOX.F2H_DB.CAUSE[3]` (BOOT); poll `MBOX.H2F_STATUS.PENDING`; `MBOX.H2F_ACK`; STAGE 0x07, 0x0F |
| B1 | Boot loader | Read the firmware image header (chip_arch §5.8 offset); copy code to ITCM `0x0100_0000`, data to DTCM; check CRC; arm WDT with `WDT_BOOT_TIMEOUT`; jump. Failure: host load as R4b (BOOT_SRC=0), halt (BOOT_SRC=2) | `QSPI.*` as R4a; `SYSCTRL_FW.BL_VERSION`; `WDT.LOAD`, `WDT.CTRL.EN`=1; STAGE 0x10–0x1F; ERR 0x05/0x06 |
| F1 | Firmware | Identify; set PLIC priorities/enables (chip_arch §8 defaults), CLINT tick, MBOX header; set READY | `SYSCTRL_FW.FW_VERSION`, `.FW_BUILD`, `.FW_STATE`={BOOT, READY=1}; `PLIC.PRIORITY[*]`, `PLIC.ENABLE[*]`, `PLIC.THRESHOLD`; `CLINT.MTIMECMP_LO/HI`; STAGE 0x20 |
| F2 | Firmware | Record the cause in the log, then W1C all `RESET_CAUSE` bits. SW_CPU/HOST_CPU: warm attach (§3.5). POR/WDT: continue | `SYSCTRL_FW.RESET_CAUSE`, `SYSCTRL.MODE.MODE`, `HUB.TABLE_VALID` |
| F3 | Firmware | Program the outbound ATU window (AXI `0x80_0000_0000 + x` → host `x`, chip_arch §5.2.1); release core reset; SRAM BIST on hub/tile buffers | APB-PCIE DBI (IP-specific, D13); `CRG.SW_RST.CORE`=0; MBIST (S2, deferred); STAGE 0x21, 0x22 |
| F4 | Firmware | Tree check: broadcast `CTRL` read of `NODE_ID` | `NODE.NODE_ID` through the APB-BUS all-nodes window `+0x7E×4 KiB`; STAGE 0x23 |
| F5 | Firmware | Macro ID read per area | `SYSCTRL.PGM_STOP.PGM_STOP`=0; `RPGM.RAW_CMD`, `RPGM.CTRL.START`, `RPGM.STATUS.DONE`, `RPGM.RAW_RX[0..1]` per tile; `SYSCTRL.PGM_STOP.PGM_STOP`=1, wait `SYSCTRL.PGM_STATUS.PGM_STOPPED`; STAGE 0x24 |
| F6 | Firmware | POR: metadata restore and validation: state RESTORE, chip_arch §6.7 "Metadata restore" + §6.4 here. WDT: skip; state CONFIG, event BOOTED {cause WDT}; the host sends RESTORE | STAGE 0x25–0x27 |
| F7 | Firmware | Valid: `SYSCTRL.MODE.MODE`=RUN, `HDMA.CTRL.ING_STOP`=0, state RUN, event BOOTED. Invalid or blank: state CONFIG, event BOOTED with `META_INVALID` | STAGE 0x28, 0x2F; `SYSCTRL_FW.BOOT_CTL.CONFIRMED`=1; `WDT.LOAD`=`WDT_TIMEOUT`, `WDT.CTRL.LOCK`=1 |

The driver arms its ring pair (`HOSTREG.RING_CTRL.ENABLE`) at any time; steps are admitted only once firmware has
cleared `HDMA.CTRL.ING_STOP` in RUN (visible to the host as `HOSTREG.RING_STATUS.FW_STOP`).

### 3.2 Image header (64 B, little-endian) (P2-12 changed C4, user 2026-10-07)

Used for the boot-loader image and the firmware image in QSPI (one of each, chip_arch §5.8 layout) and for the host-loaded
firmware in TCM. A firmware image is 64 B + code ≤ `FW_MAX_CODE` 112 KiB + data ≤ `FW_MAX_DATA` 24 KiB (§2).

| Offset | Field | Meaning |
|---:|---|---|
| 0 | u64 magic | `"RNPUFW01"` |
| 8 | u16 type, u16 header version | 1 boot loader, 2 firmware; version 1 |
| 12 | u32 version | MAJOR[31:24], MINOR[23:16], PATCH[15:0] (written to `SYSCTRL_FW.FW_VERSION`/`.BL_VERSION`) |
| 16 | u32 build ID | → `SYSCTRL_FW.FW_BUILD` |
| 20 | u32 reserved | Zero (was the image sequence number; single images, C4) |
| 24 | u32 code offset, u32 code bytes | Payload offsets from header start; code ≤ `FW_MAX_CODE` (firmware) or `BL_MAX` (boot loader) |
| 32 | u32 data offset, u32 data bytes | DTCM initial data ≤ `FW_MAX_DATA`; 0 for the boot loader |
| 40 | u32 load address, u32 entry | ITCM addresses |
| 48 | u32 payload CRC32C | Over code then data bytes, chip_arch §6.7a polynomial and conventions |
| 52 | u32 flags | Bit 0 SIGNED (reserved for chip_arch §10 item 1; 0 now) |
| 56 | u32 reserved, u32 header CRC32C | Header CRC over bytes 0–59 |

### 3.3 Single images, update and recovery (C4, C5, user 2026-10-07)

- One boot-loader image and one firmware image in QSPI. No second copy, no slot selection, no attempt counter.
- Boot loader or firmware header/CRC failure → host load (BOOT_SRC=0) or halt with `BOOT_STATUS.ERR` (BOOT_SRC=2).
- `FW_UPDATE` (§5.4): firmware reads the new image from host memory through HOSTWIN and checks its header and payload CRC
  before touching flash; then erases and programs the firmware image in place and read-back verifies it with the QSPI CRC
  engine (`QSPI.CMD`, `.TXDATA`, `.CRC_CLR`, `.CRC`). A power loss mid-update leaves a bad CRC; the next boot falls back to
  host load (BOOT_SRC=0), after which the host repeats FW_UPDATE.
- The boot loader is written only through JTAG/bring-up tools, never through MBOX (P2-18 changed C5).
- `SYSCTRL_FW.BOOT_CTL.CONFIRMED` is set when firmware reaches READY in RUN or CONFIG (diagnostic only).

### 3.4 Boot stage and error codes (`SYSCTRL_FW.BOOT_STATUS`)

| STAGE | Meaning | STAGE | Meaning |
|---|---|---|---|
| 0x01 | ROM start | 0x10 | Boot loader start |
| 0x02 | PLL locked | 0x11/0x12/0x13 | FW header ok / copied / CRC ok |
| 0x03 | PCIe released | 0x1F | Jump to firmware |
| 0x04 | QSPI copy of boot loader | 0x20 | Firmware start |
| 0x05 | Boot-loader CRC ok | 0x21/0x22 | Core released / BIST done |
| 0x06 | Waiting for host load | 0x23/0x24 | Tree ok / macro IDs ok |
| 0x07 | Host image CRC ok | 0x25/0x26/0x27 | Metadata read / valid / SCAN done |
| 0x08 | Debug halt (BOOT_SRC=3) | 0x31 | WDT boot complete; waiting for RESTORE |
| 0x0F | ROM jump | 0x28/0x2F/0x30 | RUN entered / READY / warm attach |

ERR: 0x01 PLL lock timeout, 0x02 QSPI timeout, 0x03 boot-loader header, 0x04 boot-loader CRC, 0x05 firmware header,
0x06 firmware CRC, 0x07 host image CRC, 0x08 BIST fail, 0x09 tree check fail, 0x0A macro ID, 0x0B metadata invalid
(non-fatal: CONFIG), 0x0C SCAN mismatch at boot (non-fatal: CONFIG), 0x0D no QSPI flash (JEDEC ID 0x00/0xFF).

### 3.5 Warm attach and WDT boot (P2-8 changed C2, P2-7 changed C1, user 2026-10-07)

**Warm attach** only after a deliberate CPU-only reset: `SYSCTRL_FW.RESET_CAUSE.SW_CPU` (`CRG.SW_RST.CPU`, incl.
FW_ACTIVATE) or `.HOST_CPU` (`HOSTREG_FW.CPU_CTRL.RST/HOLD`). The datapath, HDMA, PCIe, hub configuration and MBOX SRAM
survive (`cpu_rst` scope, chip_arch §3.2). A WDT never takes this path.

| Chip state found | Firmware action |
|---|---|
| `SYSCTRL.MODE.MODE`=RUN, `HUB.TABLE_VALID`=1 | Do not touch `CRG.SW_RST`, `SYSCTRL.MODE.MODE` or `HDMA.CTRL.ING_STOP`. Re-init PLIC/CLINT/MBOX header. Mark the DTCM metadata cache invalid (it is reloaded by §6.7 restore at the next configuration session). State RUN |
| `SYSCTRL.MODE.MODE`=PGM | `SYSCTRL.PGM_STOP.PGM_STOP`=1; wait `SYSCTRL.PGM_STATUS.PGM_STOPPED` up to `PGM_HUB.DRAIN_TIMEOUT`; on timeout `PGM_HUB.ABORT.ALL`=1, wait `PGM_HUB.ABORT_DONE[0..1]` all ones. The lost job is reported. State CONFIG (or ERROR if `SYSCTRL.PGM_STATUS.PGM_UNSAFE`=1) |
| `SYSCTRL.MODE.MODE`=TEST | State ERROR; host decides |

In every case: if `MBOX.H2F_STATUS.PENDING`=1, answer that request with status RESTARTED without executing it, then
`MBOX.H2F_ACK`; post event RESTARTED {reset cause, previous `FW_STATE`} and `MBOX.F2H_DB.CAUSE[3]`. STAGE 0x30.

**WDT boot.** Everything except the PCIe controller/PHY, `POF` and por-only flops was reset (§8.2): `SYSCTRL.MODE.MODE`=PGM,
`HUB.TABLE_VALID`=0, HDMA rings disarmed with `HOSTREG.QUEUE_EPOCH` incremented, MBOX doorbells cleared. RRAM contents
persist. Firmware runs F1–F5, then W1C `PCIE_SHELL.POF.FENCE` (with `POF.CAUSE_WDT`) and clears `PCIE_SHELL.POF.IN_GATE` so inbound host accesses resume (chip_arch §3.2 W1–W3), posts event BOOTED {cause WDT} with `MBOX.F2H_DB.CAUSE[3]`, sets STAGE 0x31 and waits in CONFIG.
The host (which already has MSI-X 4 with `HOSTREG.FATAL_CAUSE.WDT`) sends RESTORE (AUTO_RUN): full metadata restore,
SCAN of every installed region and validation (§6.4) before RUN, then re-arms its ring pair and resubmits (§12 `recover()`).

## 4. Firmware state machine

### 4.1 States (`SYSCTRL_FW.FW_STATE.STATE`)

| Code | State | Chip condition | Entered on | Exits to |
|---:|---|---|---|---|
| 0 | RESET | ROM / boot loader running | CPU reset, WDT chip reset, POR | BOOT |
| 1 | BOOT | Init F1–F5 | Firmware start | RESTORE (POR), CONFIG (WDT: host RESTORE required), RECOVER (warm attach), ERROR |
| 2 | RESTORE | MODE=PGM stopped; metadata read + validation | Boot F6, RESTORE command | RUN (valid, auto-run), CONFIG, ERROR |
| 3 | RUN | MODE=RUN, TABLE_VALID=1, `HDMA.CTRL.ING_STOP`=0 | Successful COMMIT + MODE=RUN | QUIESCE, RECOVER, ERROR |
| 4 | QUIESCE | RUN, `HDMA.CTRL.ING_STOP`=1, draining (§6.1) | PROGRAM, SET_MODE CONFIG, SESSION_OVERRIDE, RESTORE in RUN | CONFIG (then the job continues), ERROR (timeout) |
| 5 | CONFIG | MODE=PGM stopped, no job | Drain done; job ended without RUN | PGM, RESTORE, VALIDATE, TEST, RUN |
| 6 | PGM | Region streams active (chip_arch §6.7 steps 3–6) | PROGRAM job | VALIDATE, CONFIG (abort/fail), ERROR |
| 7 | VALIDATE | SCAN + VALIDATE ops (§6.4) | PROGRAM, RESTORE, override, SET_MODE RUN | RUN, CONFIG (fail), ERROR |
| 8 | ERROR | Needs host action (`pgm_unsafe`, quiesce timeout, hub fatal, boot failure) | Any | CONFIG (ERR_CLEAR / successful RESTORE or PROGRAM) |
| 9 | RECOVER | Link loss or warm attach in progress | `HDMA` LINK_LOST, `PCIE_SHELL.POF.FENCE`, CPU-only reset (C2) | RUN, CONFIG, ERROR |
| 10 | TEST | MODE=TEST | SET_MODE TEST (debug builds) | CONFIG |

`FW_STATE.JOB_ACTIVE`/`.JOB` show a running job; a job runs across QUIESCE→CONFIG→PGM→VALIDATE→RUN/CONFIG.
Every state change writes `SYSCTRL_FW.FW_STATE`, posts event STATE and writes `MBOX.F2H_DB.CAUSE[2]`.

### 4.2 Commands allowed per state

| Command | BOOT | RESTORE | RUN | QUIESCE | CONFIG | PGM | VALIDATE | ERROR | RECOVER | TEST |
|---|---|---|---|---|---|---|---|---|---|---|
| PING, GET_INFO, GET_STATUS, JOB_STATUS, TELEMETRY_READ, LOG_READ | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| PROGRAM | — | — | yes | — | yes | — | — | yes | — | — |
| RESTORE | — | — | yes | — | yes | — | — | yes | — | — |
| ABORT | — | yes | — | yes | — | yes | yes | — | — | — |
| SET_MODE RUN / CONFIG / TEST | — | — | CONFIG | — | RUN, TEST | — | — | — | — | CONFIG |
| SESSION_OVERRIDE | — | — | yes | — | yes | — | — | — | — | — |
| ERR_CLEAR | yes | yes | yes | yes | yes | yes | yes | yes | yes | yes |
| FW_UPDATE, FW_ACTIVATE | — | — | yes | — | yes | — | — | yes | — | — |

Anything else returns BAD_STATE. A second job while `JOB_ACTIVE`=1 returns BUSY (one job at a time).

## 5. MBOX protocol (P2-4, P2-5, user 2026-10-07)

### 5.1 MBOX SRAM layout (16 KiB at `0x00_1000_0000`, BAR0 + `0x600_0000`)

| Offset | Size | Owner (writer) | Contents |
|---|---:|---|---|
| 0x0000 | 256 B | Firmware (except `EVT_RD`) | Header, below |
| 0x0100 | 2 KiB | Driver | REQ slot: 32 B message header + ≤ 2016 B payload |
| 0x0900 | 2 KiB | Firmware | RESP slot: 32 B message header + ≤ 2016 B payload |
| 0x1100 | 4 KiB | Firmware | Event ring: 128 × 32 B records (§11) |
| 0x2100 | 7936 B | Firmware | BULK: LOG_READ / TELEMETRY_READ output |

Header: `+0x00` u64 magic `"RNPUMBX1"`; `+0x08` u16 layout version (1), u16 reserved; `+0x0C` u32 capability bits;
`+0x10..+0x2C` u32 {REQ off, REQ size, RESP off, RESP size, EVT off, EVT count, BULK off, BULK size};
`+0x30` u32 `EVT_WR` (firmware, free-running record index); `+0x34` u32 `EVT_RD` (driver); `+0x38` u32 `EVT_DROPPED`
(firmware; ring full drops the new record, the log keeps it). Firmware writes the header at F1 and on warm attach.

Message header (32 B, REQ and RESP):

| Offset | Field | Meaning |
|---:|---|---|
| 0 | u16 CMD | Command code (§5.4); echoed in RESP |
| 2 | u16 FLAGS | Bit 0 = response; others command-specific |
| 4 | u32 SEQ | Host sequence number; equals the H2F doorbell value; echoed |
| 8 | u32 LEN | Payload bytes (≤ 2016) |
| 12 | u16 STATUS | RESP only (§5.5) |
| 14 | u16 ERR_CODE | RESP only: validation code (§6.3) or firmware error code |
| 16 | u32 ERR_ARG | RESP only: [15:0] ID, [21:16] area, [24:22] ID kind, [25] area valid |
| 20 | u32 JOB_ID | RESP of an async command: job ID for events; else 0 |
| 24 | 8 B | Reserved zero |

### 5.2 Doorbells and acknowledge rule

| Direction | Writer action | Hardware | Receiver action |
|---|---|---|---|
| H2F | Driver: (1) wait `HOSTREG_FW.H2F_STATUS.PENDING`=0 and the previous RESP consumed; (2) write REQ; (3) read back the REQ LEN word (flushes the posted writes across AXI slaves); (4) write `HOSTREG_FW.H2F_DB.VALUE`=SEQ | If PENDING=0: latch VALUE into `MBOX.H2F_DB`, set PENDING (level to PLIC). If PENDING=1: ignore, set `H2F_STATUS.OVERRUN` | Firmware ISR: read `MBOX.H2F_DB`; copy REQ to DTCM; if REQ.SEQ ≠ doorbell → RESP BAD_ARG; write `MBOX.H2F_ACK.ACK`=1 (clears PENDING) |
| F2H | Firmware: write RESP / event record; read back its last word; write `MBOX.F2H_DB.CAUSE` | OR into `F2H_STATUS`; any bit 0→1 requests one MSI-X on vector 3 (MBOX, chip_arch §4.4); after a host W1C that leaves bits set, one more MSI-X | Driver ISR: read `HOSTREG_FW.F2H_STATUS`; W1C those bits **first**; then read RESP (match SEQ) and events `EVT_RD`..`EVT_WR`; advance `EVT_RD` |

- Width: H2F 32 bits (the request SEQ). F2H 8 cause bits: RESP, EVENT, STATE, BOOT, ERROR, 3 spare.
- Ack rule: `H2F_ACK` means "REQ slot copied"; the response is separate. The driver keeps at most one request outstanding
  (next write only after the RESP with the same SEQ). Long operations return ACCEPTED at once and finish as a job event.
- `OVERRUN` (PLIC 9) is a driver bug; firmware logs it and clears it with `MBOX.H2F_STATUS.OVERRUN` W1C. PENDING is PLIC 8.
- ROM and boot loader use the same doorbells for host load (R4b) and for the BOOT cause.

### 5.3 Typical sequences

- Synchronous: REQ → H2F_DB → (ISR, ACK) → RESP → F2H RESP.
- Asynchronous job: RESP STATUS=ACCEPTED, JOB_ID=n → events JOB_PROGRESS → event JOB_DONE {n, status, ERR_CODE, ERR_ARG}.
- ABORT of job n: synchronous RESP OK when the abort has been started; JOB_DONE(n) follows with STATUS=ABORTED.

### 5.4 Command set

| Code | Command | Kind | Payload (REQ) → result |
|---:|---|---|---|
| 0x0001 | PING | sync | Any bytes → echoed |
| 0x0002 | GET_INFO | sync | — → `SYSCTRL.CHIP_ID`, FW/BL version and build, MBOX layout, caps, `HUB.WORDS_PER_AREA`, `HUB.LAYER_SLOTS`, installed metadata generation |
| 0x0003 | GET_STATUS | sync | — → `FW_STATE`, `SYSCTRL.MODE.MODE`, `HUB.TABLE_VALID`, `SYSCTRL.PGM_STATUS.PGM_UNSAFE`, job ID/progress, last `HUB.VALIDATE_ERR`/`_ID`, `SYSCTRL_FW.FW_ERR` |
| 0x0004 | JOB_STATUS | sync | u32 job ID → state, regions done/total, current region, retries |
| 0x0010 | PROGRAM | async | u32 flags (bit0 PATCH, bit1 AUTO_RUN); u64 metadata image host addr; u32 used_bytes; u32 RAW_META_SCAN_EXPECT; u64 manifest host addr; u32 manifest entries; u16 region count n, u16 reserved; n × u16 region IDs to program (all regions when not PATCH). Manifest entry (24 B): u16 region ID, u8 area, u8 reserved, u32 RRAM byte address, u32 length, u32 reserved, u64 host address |
| 0x0011 | RESTORE | async | u32 flags (bit1 AUTO_RUN) → re-read and re-validate the installed image (chip_arch §6.7 restore) |
| 0x0012 | ABORT | sync | u32 job ID → abort started (§10 R2) |
| 0x0020 | SET_MODE | sync/async | u32 target: 1 RUN (async: VALIDATE then RUN), 2 CONFIG (async: QUIESCE), 3 TEST (debug builds only) |
| 0x0021 | SESSION_OVERRIDE | async | u16 count; count × {u16 slot (0xFFFF = global), u16 field (1 PARTIAL_Y_FMT, 2 LAYER_SLOTS), u32 value}; flags bit1 AUTO_RUN. Runs a new configuration session without reprogramming (§6.5) |
| 0x0030 | TELEMETRY_READ | sync | — → snapshot (§11.3) in RESP payload |
| 0x0031 | LOG_READ | sync | u32 first index, u32 max → records copied to BULK; RESP gives count and next index |
| 0x0032 | ERR_CLEAR | sync | — → clears `SYSCTRL_FW.FW_ERR`, `FW_STATE.ERROR`; ERROR → CONFIG if the cause is gone |
| 0x0040 | FW_UPDATE | async | u64 host addr; u32 bytes → image (§3.2) CRC-checked from host memory, then written over the single QSPI firmware image and read-back verified (§3.3) |
| 0x0041 | FW_ACTIVATE | sync | u32 bit0 NOW → RESP first, then reboot the CPU with the self-clearing pulse `CRG.SW_RST.CPU`=1; the boot loader loads the new image and firmware warm-attaches (C2), so RUN keeps serving |

The patch list in PROGRAM names whole class regions; other directory records stay (chip_arch §6.7 step 1).

### 5.5 Status codes (RESP.STATUS, JOB_DONE status)

| Code | Name | Code | Name |
|---:|---|---:|---|
| 0 | OK | 9 | ABORTED |
| 1 | ACCEPTED (job started) | 10 | HW_FAULT (block error; ERR_CODE = firmware code) |
| 2 | BUSY (job active) | 11 | TIMEOUT |
| 3 | BAD_STATE | 12 | FLASH (QSPI erase/program/verify) |
| 4 | BAD_CMD | 13 | NO_SPACE (`used_bytes` > 65,536 B or `FW_MAX_CODE`) |
| 5 | BAD_ARG | 14 | UNSAFE (`pgm_unsafe`=1) |
| 6 | BAD_LEN | 15 | RESTARTED (firmware restarted; request not executed) |
| 7 | HOST_ACCESS (HOSTWIN read error) | 16 | LINK_LOST |
| 8 | VALIDATION (ERR_CODE = §6.3 code, ERR_ARG = ID/area) | | |

## 6. Configuration and validation

### 6.1 Quiesce: RUN → stopped PGM (resolves chip_arch §6.7 step 2; P2-3, user 2026-10-07)

| Step | Firmware action | Register | Done when |
|---|---|---|---|
| Q1 | Stop admitting new micro-batches | `HDMA.CTRL.ING_STOP`=1 | — |
| Q2 | Wait for admitted ingress work | poll `HDMA.STATUS.ING_IDLE` | =1 |
| Q3 | Wait for the hub to consume published banks and drain y banks | poll `HUB.QUIESCE_STATUS` | SEQ_IDLE=ING_EMPTY=EGR_EMPTY=1 |
| Q4 | Wait for egress DMA and completion records | poll `HDMA.STATUS.EGR_IDLE` | =1 |
| Q5 | Enter a configuration session | `SYSCTRL.MODE.MODE`=PGM; wait `SYSCTRL.MODE.BUSY`=0 / `SYSCTRL.MODE_STATUS.COMMIT_DONE`; check `SYSCTRL.MODE_STATUS.MODE_ERR`, `HUB.ERR_STATUS.MODE_ERR` | MODE reads PGM; TABLE_VALID and masks cleared |

- Q1–Q4 must run in this order: after Q2 no new bank is published, so Q3 cannot be re-armed; after Q3 no new egress
  descriptor is created, so Q4 is final. Timeout over Q2–Q4: `QUIESCE_TIMEOUT` (default 100 ms) → ERROR, `ING_STOP` stays 1.
- Micro-batches the driver posted after Q1 stay in the ring. On return to RUN they are served, or rejected by the
  admission checks (`LAYER_SLOT`) if the new table no longer has their slot. The driver should hold submissions while
  `HOSTREG_FW.FW_STATE.STATE` ≠ RUN.

**HDMA contract** (implemented in `hdma.json`, chip_arch §5.2.6; firmware-owned, not host-visible; the host sees
`HOSTREG.RING_STATUS.FW_STOP`):

| Name | Semantics used by firmware |
|---|---|
| `HDMA.CTRL.ING_STOP` (reset 1) | No new descriptor read; a descriptor already read completes its input fetch and `ING_READY` (or reject record). Queued descriptors stay in the host ring. No effect on EGR, PGM, ring state or `QUEUE_EPOCH`. In PGM the mode interlock keeps ING/EGR off regardless |
| `HDMA.STATUS.ING_IDLE` | No descriptor or input read outstanding, no bank fill, no ING reject record pending. Stable only with `ING_STOP`=1 |
| `HDMA.STATUS.EGR_IDLE` | Tag table empty: no egress piece pending or outstanding, no EGR record pending |
| `HDMA.STATUS.PGM_IDLE` | Admitted-chunk count = 0, no PGM read or aperture write outstanding |

`HUB.QUIESCE_STATUS` (hub `0x70`, new; Phase 3 wires it from the sequencer, ingress and egress FSMs):
SEQ_IDLE = no queued visit, no pass in flight, no CMD or CTX load pending; ING_EMPTY = no published ingress bank left
unconsumed; EGR_EMPTY = no y bank awaiting DRAIN or a segment-free doorbell. Reset value 1 for all three.

### 6.2 VALIDATE ops (hub `0x14`/`0x18`/`0x60`–`0x6C`; P2-1, P2-2, user 2026-10-07)

| `HUB.VALIDATE.OP` | Precondition (else FAIL, code) | Hardware checks (§6.3 codes) | Result on pass |
|---|---|---|---|
| 1 DIR | Stopped PGM, TABLE_VALID=0, not LOCKED (MODE_ERR / SEQUENCE) | Directory records `0..HUB.REGION_COUNT−1`: REGION_BOUNDS, REGION_OVERLAP, class enum and count (CLASS_CONFIG) | `HUB.DIR_VALID` bits set |
| 2 FULL | As DIR | All DIR checks, then LAYER_SLOT, CLASS_CONFIG, EP_MAP, RECORD_CONFIG; slot `REGION_FIRST` points at DIR records of matching slot/class (REGION_BOUNDS) | `SLOT_VALID`, `RECIPE_VALID` set; `VALIDATE_STATUS.LOCKED`=1 (table, directory, recipe, bounds windows locked) |
| 3 COMMIT | `LOCKED`=1 (SEQUENCE) | `HUB.FW_VERDICT.CODE`=0 (else copied, SRC=2); MODE=PGM, `PGM_STOPPED`, `pgm_unsafe`=0, no SCAN reservation, `HUB.QUIESCE_STATUS`=all ones, `HDMA.STATUS.{ING,EGR,PGM}_IDLE`=1 (else MODE_ERR, SRC=3) | `HUB.TABLE_VALID`=1 |

- Op start clears DONE, FAIL and `VALIDATE_ERR`/`_ID`; hardware sets BUSY, then DONE (and FAIL). DONE is W1C and is PLIC source 18, so firmware
  may wait by interrupt or poll; writing OP while BUSY is ignored with `HUB.ERR_STATUS.REG_ERR`. Timeout `VALIDATE_TIMEOUT` (default 10 ms).
- First error: hardware checks slots in ascending ID, then directory records, then recipes, and records the first failure in
  `HUB.VALIDATE_ERR` {CODE, SRC, ID_KIND, AREA_V, AREA} and `HUB.VALIDATE_ERR_ID.ID`. For COMMIT with a failing verdict
  it copies `HUB.FW_VERDICT`/`_ID`.
- A COMMIT failure leaves `LOCKED`=1 and TABLE_VALID=0; firmware fixes nothing in place but starts a new session
  (`SYSCTRL.MODE.MODE`=PGM), which clears all masks, LOCKED and the verdict.
- Writing a directory record clears that record's `DIR_VALID` bit (P2-2), so a SCAN never uses a bound changed after DIR.
- `FW_VERDICT` is the firmware half of the §5.6.3 handshake; firmware is trusted (it owns the configuration anyway).

### 6.3 Validation error codes (8-bit; `HUB.VALIDATE_ERR.CODE`, `HUB.FW_VERDICT.CODE`, MBOX ERR_CODE)

| Code | Name (chip_arch §6.7a) | Detected by | ID kind |
|---:|---|---|---|
| 0 | PASS | — | — |
| 1 | META_FORMAT | Firmware | metadata |
| 2 | META_CRC | Firmware | metadata or region (directory record CRC) |
| 3 | LAYER_SLOT | Hardware FULL | slot |
| 4 | CLASS_CONFIG | Hardware DIR/FULL | slot or region |
| 5 | REGION_BOUNDS | Hardware DIR/FULL | region |
| 6 | REGION_OVERLAP | Hardware DIR/FULL | region (the later of the pair) |
| 7 | EP_MAP | Hardware FULL | recipe |
| 8 | RECORD_CONFIG | Hardware FULL | slot |
| 9 | IMAGE_CRC | Firmware (SCAN compare) | region + area, or metadata + area 0 |
| 10 | TABLE_INVALID | Firmware (mirror read-back ≠ DTCM image) | slot, region or recipe |
| 11 | MODE_ERR | Hardware COMMIT interlock / precondition | none |
| 12 | SEQUENCE | Hardware (op out of order) | none |

ID kind: 0 none, 1 slot, 2 region, 3 recipe, 4 metadata (region `0xFFFF`). Codes 0x80–0xFF are reserved for firmware-only
diagnostics in MBOX ERR_CODE and never written to `FW_VERDICT`.

### 6.4 Register-ordered configuration and validation sequence

Runs in stopped PGM after §6.1 (or at boot). DTCM holds the image being installed (candidate or restored).

| # | Firmware action | Registers |
|---|---|---|
| V1 | Software checks of the DTCM image: magic/schema, `used_bytes` ≤ 65,536 B, offsets, reserved/padding/tail zero, logical metadata CRC, directory record CRCs | → verdict code 1/2 kept for V9 (stop on failure) |
| V2 | Globals | `HUB.LAYER_SLOTS`, `HUB.WORDS_PER_AREA` |
| V3 | Directory | `HUB_TABLES.DIR[r].*` for r < count; `HUB.REGION_COUNT` |
| V4 | Directory validation | `HUB.VALIDATE.OP`=DIR; poll `HUB.VALIDATE_STATUS`; on FAIL read `HUB.VALIDATE_ERR`/`_ID`; `HUB.DIR_VALID` |
| V5 | (PROGRAM only) programming, §7 | — |
| V6 | Visit table and recipes | `HUB_TABLES.SLOT[s].*` (header + enabled class windows), `HUB.SLOT_COUNT`; `HUB_TABLES.RECIPE[k].*`, `HUB.RECIPE_COUNT` |
| V7 | SCAN metadata prefix and every installed class region; compare area 0 with RAW_META_SCAN_EXPECT and class regions with the 64 DTCM CRCs | `SCAN.SCAN_CMD_BASE`, `SCAN.SCAN_CMD_NWORDS`, `SCAN.SCAN_CMD_REGION`, `SCAN.SCAN_CMD.START`; check `SCAN.SCAN_STATUS.REFUSED`; wait `SCAN.SCAN_ALL_VALID.ALL_VALID` (PLIC 12); read `SCAN.SCAN_CRC[0..63]`; W1C `SCAN.SCAN_ALL_VALID.ALL_VALID`; `SCAN.SCAN_STATUS.SCAN_ERROR` → §10 R5 |
| V8 | Structural validation and lock | `HUB.VALIDATE.OP`=FULL; poll; `HUB.SLOT_VALID`, `HUB.RECIPE_VALID`, `VALIDATE_STATUS.LOCKED` |
| V9 | Mirror read-back of all written table/directory/recipe registers against DTCM; write the first firmware error (V1, V7, V9) or pass | `HUB_TABLES.*` reads; `HUB.FW_VERDICT`, `HUB.FW_VERDICT_ID` |
| V10 | Commit | `HUB.VALIDATE.OP`=COMMIT; poll; `HUB.TABLE_VALID`; on FAIL report `HUB.VALIDATE_ERR`/`_ID` in MBOX |
| V11 | Enter RUN (if AUTO_RUN or SET_MODE RUN) | `SYSCTRL.MODE.MODE`=RUN; wait `SYSCTRL.MODE.BUSY`=0; check `SYSCTRL.MODE_STATUS.MODE_ERR`; `HDMA.CTRL.ING_STOP`=0; `FW_STATE`=RUN |

SCAN needs only `DIR_VALID` (chip_arch §6.5), so V7 may precede V8. IMAGE_CRC cannot be skipped (§5.6.3).

### 6.5 Session overrides (P2-14, user 2026-10-07)

SESSION_OVERRIDE patches the DTCM copy (slot `HUB_TABLES.SLOT[s].EP.PARTIAL_Y_FMT` or `HUB.LAYER_SLOTS`), then runs
§6.1 (if in RUN), a new session (`SYSCTRL.MODE.MODE`=PGM) and V2–V11 without V5. The persistent metadata in RRAM is not
changed; the override is lost at the next RESTORE or reboot. All current-session SCAN checks run again (chip_arch §6.7a).

## 7. Programming orchestration

The flow is chip_arch §6.7 (steps 1–7), §6.7a and §6.8; this section only maps it to firmware states and registers.

| chip_arch §6.7 step | Firmware state | Registers |
|---|---|---|
| 1 PROGRAM request | RUN/CONFIG/ERROR | MBOX REQ (§5.4); read candidate metadata and manifest through HOSTWIN (`SYSCTRL.HOSTWIN_BASE.BASE_38_30`) into DTCM; V1 before any quiesce; failure → RESP VALIDATION/NO_SPACE, chip unchanged |
| 2 Quiesce, stopped PGM, DIR_VALID | QUIESCE → CONFIG | §6.1 Q1–Q5; §6.4 V2–V4 |
| 3 Bounds of every stream vs region and `WORDS_PER_AREA`; area-0 metadata reserve | PGM | Firmware compare of manifest entries with `HUB_TABLES.DIR[r]` |
| 4 One class region at a time, all 64 areas | PGM | `RPGM.ADDR`, `RPGM.LEN`, `RPGM.CTRL.MODE`=STREAM per tile (APB-BUS; broadcast window `+0x7F×4 KiB` for common `RPGM.SPI_CFG`/`OPC`/`OPC_FLAGS`/`PAGE`/`POLL`/`POLL_TIMEOUT`); `PGM_HUB.STREAM_LEN[a]`; `HDMA.PGM_STREAM[a]` {ADDR_LO/HI, BYTES_LEFT, CTRL.VALID} (chip_arch §5.2.4); `HDMA.CTRL.PGM_EN`=1; `SYSCTRL.PGM_STOP.PGM_STOP`=0 |
| 5 Finish, stop, SCAN, compare | PGM → VALIDATE | `PGM_HUB.IRQ_STATUS.ALL_DONE` (PLIC 10), `PGM_HUB.EVT_DONE/EVT_ERR/EVT_ABORTED/EVT_UNSAFE`, `HDMA.PGM_DONE`/`PGM_ERR`; `SYSCTRL.PGM_STOP.PGM_STOP`=1; wait `SYSCTRL.PGM_STATUS.PGM_STOPPED`, `SYSCTRL.PGM_STATUS.PGM_UNSAFE`=0; SCAN as §6.4 V7; mismatch → §10 R5 |
| 6 Next selected region | PGM | Repeat step 4–5 |
| 7 Retained-region SCAN, metadata program, restore, full validation | VALIDATE | Metadata stream to area 0 as step 4; chip_arch §6.7 restore loop (`RPGM.CTRL.MODE`=READ + `START`, `RPGM.STATUS.READ_VALID`, `RPGM.SLOT0[0..511]` = tile window `0x800`–`0xFFF`); §6.4 V6–V11 |

Job progress is posted as event JOB_PROGRESS after each region (§11). Retries per region: `PGM_RETRY_MAX` (default 2).

## 8. RUN supervision

### 8.1 Main loop

No per-step firmware work. A CLINT timer tick every `FW_TICK` (default 10 ms) runs, in order:

| Task | Registers |
|---|---|
| Poll sticky status without an IRQ path, log changes | `HUB.ERR_STATUS`, `SYSCTRL.MODE_STATUS.MODE_ERR`, `HDMA.ERR_STATUS`, `CRG.ERR`, `TILE.ERR_STATUS`/`NODE.ERR` (on ALARM) |
| Telemetry sample every `TELEM_PERIOD` (default 1 s) | `PVT.TEMP[0..3]`, `PVT.VOLT[0..3]`, `CRG.THROTTLE`, `HOSTREG.STAT_STEPS`/`STAT_REJECTS`, `TILE.CNT_GU`, `TILE.CNT_D`, `NODE.UP_PKTS`, `NODE.UP_STALL_CYC` (and other `CNT_*` counters) on request |
| Advance any job state machine one bounded step | per §7 |
| Heartbeat | `SYSCTRL_FW.FW_HEARTBEAT` += 1 |
| Kick (last, from the main loop only, never from an ISR) | `WDT.KICK.KEY`=0x4B49434B |

Any wait longer than `WDT_TIMEOUT`/4 (QSPI erase, SCAN, drain) is a job step that returns to the loop. Otherwise the CPU
sleeps (WFI) between interrupts.

### 8.2 Watchdog (`wdt.json`, APB-SYS `0x7000`; P2-6, P2-7 changed C1, user 2026-10-07)

| Item | Value / rule |
|---|---|
| Clock | `ref_clk` 25 MHz (independent of PLL0); APB side synchronized |
| Timeout | `WDT.LOAD` default 25,000,000 ticks = 1 s (`WDT_TIMEOUT`); boot loader uses `WDT_BOOT_TIMEOUT` (default 5 s) |
| Warning | `WDT.WARN` default 0.5 s remaining → PLIC 24; the ISR writes a post-mortem record (state, job, last log codes) into MBOX BULK, never kicks |
| Kicker | Write `WDT.KICK.KEY`=0x4B49434B; any other value sets `WDT.STATUS.BAD_KICK` and does not reload |
| Lock | `WDT.CTRL.LOCK` (RW1S) freezes CTRL/LOAD/WARN until `por_n` or expiry; firmware sets it at READY |
| Debug | `WDT.CTRL.DBG_PAUSE`=1 pauses the count while the debug module halts the CPU |
| Expiry | If `RST_EN`: assert the whole-chip `wdt_rst` (scope below); set `SYSCTRL_FW.RESET_CAUSE.WDT`, `WDT.STATUS.EXPIRED`, `HOSTREG_FW.FW_STATUS.WDT_EXPIRED` and `HOSTREG.FATAL_CAUSE.WDT`, which raises MSI-X vector 4 in hardware (chip_arch §8, P4-14); clear `CTRL.EN` and `CTRL.LOCK`. Not a PLIC source |
| Block reset | `por_n` only |

**`wdt_rst` scope (C1):** the whole chip except the items in the right column. Inference does not continue through a WDT.

| Reset by `wdt_rst` | Not reset |
|---|---|
| CPU subsystem (core, CLINT, PLIC, TCM controllers, M2), CRG clocking (PLL0 back to `ref_clk`), SYSCTRL (`MODE`→PGM, `PGM_STOP`→1), core domain (hub incl. `TABLE_VALID` and control RF, tree, tiles, rpgm), PGM hub, HDMA (rings disarmed, `QUEUE_EPOCH` incremented), HOSTREG ring/IRQ registers, MBOX doorbells, APB peripherals (PVT, UART, I2C, GPIO, TIMER, QSPI) | PCIe controller and PHY (link stays up; BAR/ATU kept) and their `CRG.SW_RST.PCIE_*` bits, `POF`; por-only flops: `SYSCTRL_FW` (incl. `RESET_CAUSE`), `HOSTREG.FATAL_CAUSE`, `HOSTREG.QUEUE_EPOCH`, `HOSTREG_FW.FW_STATUS` and `.CPU_CTRL`, WDT, straps, `MACRO_UNSAFE`; SRAM/TCM/MBOX SRAM and RRAM contents (not cleared) |

- An rpgm caught in `PROG`/`POLL` by the reset sets `MACRO_UNSAFE` (same backstop as `sw_rst core`, chip_arch §3.2); RESTORE
  then reports UNSAFE and §10 R3 applies.
- Deliberate CPU-only resets (`CRG.SW_RST.CPU` self-clearing pulse, `HOSTREG_FW.CPU_CTRL.RST/HOLD`, debug `ndmreset`) keep the
  `cpu_rst` scope of chip_arch §3.2 and warm-attach (§3.5).

### 8.3 Heartbeat and version

- `SYSCTRL_FW.FW_HEARTBEAT` increments once per `FW_TICK`; the driver samples `HOSTREG_FW.FW_HEARTBEAT` every
  `HOST_HB_PERIOD` (default 500 ms) and declares firmware stuck after `HOST_HB_TIMEOUT` (default 2 s) with no change and
  no `HOSTREG_FW.FW_STATUS.WDT_EXPIRED` (§10 R10). A WDT (1 s) normally fires first.
- Version: `SYSCTRL_FW.FW_VERSION`/`.FW_BUILD`/`.BL_VERSION` are written once per boot; `HOSTREG_FW.FW_VERSION`/`.FW_BUILD`
  are their host views. A host-loaded image writes the same registers.

## 9. Interrupt dispatch and host forwarding

PLIC IDs and default priorities are chip_arch §8 (P4-13); firmware writes `PLIC.PRIORITY[id]` and `PLIC.ENABLE` at F1,
takes interrupts with `PLIC.CLAIM`, clears the block's sticky bit, then completes the claim. MSI-X vectors (chip_arch §4.4):
0 CPL, 1 ING_ERR, 2 QUEUE are raised by HDMA; **3 MBOX** by `MBOX.F2H_DB`; **4 FATAL** in hardware from `HOSTREG.FATAL_CAUSE`.
Firmware never raises an MSI-X except through `MBOX.F2H_DB`, and never forwards a fatal cause (P4-14).

| PLIC | Source | Firmware handler | Host sees |
|---:|---|---|---|
| 1 / 2 | HDMA ING reject / ring error; EGR write error (`HDMA.IRQ_STATUS`, `HDMA.ERR_STATUS`) | Count, log; W1C | MSI-X 0/1 and error completions by hardware |
| 3 | HDMA PGM done / entry error (`HDMA.PGM_DONE`, `HDMA.PGM_ERR`) | Job step | JOB_PROGRESS / JOB_DONE |
| 4 / 5 | `HDMA.STATUS.LINK_LOST` / `PCIE_SHELL.POF.FENCE` | §10 R8 | MSI-X 2 after re-arm; event LINK_RECOVERED |
| 6 / 7 | `PCIE_SHELL.EVENT` link/BME / AER | Log; link-up ends R8 wait | Standard PCIe |
| 8 / 9 | `MBOX.H2F_STATUS.PENDING` / `.OVERRUN` | §5.2 / log + W1C | RESP via MSI-X 3 |
| 10 / 11 | `PGM_HUB.IRQ_STATUS` (ALL_DONE, ABORT_DONE / errors, `STREAM_OVF`, `DRAIN_TO`, `UNSAFE`, `RESEED_ERR`) | Job step; §10 R1–R4 | JOB_* events, ERROR on failure |
| 12 | `SCAN.SCAN_ALL_VALID` / `SCAN.SCAN_STATUS.SCAN_ERROR` | §6.4 V7 compare / §10 R5 | — |
| 13 | Tile/node ALARM (`TILE.ERR_STATUS`, `TILE.ERR_FIRST`, `NODE.ERR`, `RPGM.STATUS.ERR`) | §10 R4; log | Event ERROR |
| 14 / 15 / 16 | Hub lockstep / sequencer fault / ingress protocol (`HOSTREG.FATAL_CAUSE` LOCKSTEP / SEQ_FAULT / HUB_PROTO) | §10 R9 (no forwarding) | **MSI-X 4 by hardware**; event FATAL with detail |
| 17 | `HUB.ERR_STATUS` (configuration write refused) | Log; W1C | Event ERROR (inference unaffected) |
| 18 | `HUB.VALIDATE_STATUS.DONE` | §6.2 / §6.4 | — |
| 19 | Visit admission reject counted | Count only | Error completion by hardware |
| 20 | `SYSCTRL.MODE_STATUS` (`MODE_ERR`, `COMMIT_DONE`) | Mode-change step / log | Event ERROR on MODE_ERR |
| 21 | `CRG.ERR` (`SWRST_REFUSED`, `LOCK_TIMEOUT`, `THROTTLED`; PLL unlock) | Log | PLL unlock: **MSI-X 4 by hardware** |
| 22 / 23 | `PVT.STATUS.ALARM` / `.TRIP` | Log, telemetry / log | Event THERMAL / **MSI-X 4 by hardware** (`FATAL_CAUSE.THERMAL`) |
| 24 | `WDT.STATUS.WARN` | Log state snapshot; no kick | Expiry: **MSI-X 4 by hardware** |
| 25–31 | TIMER 0/1, UART, I2C, GPIO, `QSPI.STATUS` (done/timeout), OTP | Console, board management, FW_UPDATE / boot steps | — |
| 32 | HDMA internal AXI/tag error (`FATAL_CAUSE.HDMA`) | §10 R9 | **MSI-X 4 by hardware** |
| — | CLINT `MTIMECMP` timer | §8.1 tick | — |

All block errors stay sticky until firmware clears them; `HOSTREG.FATAL_CAUSE` and `HOSTREG.HOST_IRQ_STATUS` are cleared
by the host only. Firmware logs every error (§11), posts an event and keeps the last code in `SYSCTRL_FW.FW_ERR`.

## 10. Recovery playbooks (chip_arch §8.1 as code paths)

| # | Trigger | Code path | Registers |
|---|---|---|---|
| R1 | `PGM_HUB.IRQ_STATUS.DRAIN_TO` | First time for the job: resume (`SYSCTRL.PGM_STOP.PGM_STOP`=0), wait for the stream, stop again. Again: R2 for the area, reprogram the region from its start | `SYSCTRL.PGM_STOP.PGM_STOP`, `PGM_HUB.ERR_STATUS.DRAIN_TO`, `PGM_HUB.STOP_STATE` |
| R2 | ABORT command, or firmware abort of area set A | `PGM_HUB.ABORT_MASK[0..1]`=A, `PGM_HUB.ABORT.GO`=1 (or `.ALL`=1); wait `PGM_HUB.ABORT_DONE` bits of A (PLIC 10); `SYSCTRL.PGM_STOP.PGM_STOP`=1, wait `SYSCTRL.PGM_STATUS.PGM_STOPPED`; mark the regions' DIR records invalid in DTCM; TABLE_VALID stays 0; JOB_DONE ABORTED; state CONFIG | as listed |
| R3 | `RPGM.STATUS.MACRO_UNSAFE` / `PGM_HUB.EVT_UNSAFE[a]` | R2 for a; `RPGM.MACRO_OP.VAL`=1 (MACRO_RECHECK, tile window 0x7FC); if the macro has a reset pin, `RPGM.MACRO_OP.VAL`=2 (MACRO_RESET); still unsafe → state ERROR, status UNSAFE (power cycle needed) | `RPGM.MACRO_OP`, `RPGM.STATUS`, `SYSCTRL.PGM_STATUS.PGM_UNSAFE` |
| R4 | Page program fail (`PGM_HUB.EVT_ERR[a]`, `RPGM.STATUS.ERR`) | R2 for a; reprogram the region; repeat fail → spare-row remap; else job fails with region/area | `RPGM.ERR_ADDR`, `RPGM.STATUS.ERR_CODE`, `RPGM.CTRL.CLR_ERR`; `TILE.REMAP_FROM`/`REMAP_TO`/`REMAP_CTRL` |
| R5 | SCAN mismatch / SCAN_ERROR | Reprogram only that (area, region) up to `PGM_RETRY_MAX`; then remap; else JOB_DONE VALIDATION with IMAGE_CRC, `FW_VERDICT` never passes | `SCAN.SCAN_CRC[a]`, `HUB.FW_VERDICT` |
| R6 | Malformed descriptor/header | None (hardware rejects with an error completion) | Counters only |
| R7 | Malformed PROGRAM / image directory | Reply before quiesce (§7 step 1); after quiesce a DIR failure returns VALIDATION and RESTORE of the installed image | `HUB.VALIDATE_ERR`/`_ID` |
| R8 | Link loss (`HDMA.STATUS.LINK_LOST` PLIC 4, `PCIE_SHELL.POF.FENCE` PLIC 5) | RUN: `CRG.SW_RST.CORE` 1→0 (in-flight step discarded; then data_bus tree-ready/credit seeding); if `HUB.TABLE_VALID`=1 re-enter RUN (`SYSCTRL.MODE.MODE`=RUN checks), else RESTORE. PGM: `PGM_HUB.ABORT.ALL`=1, wait `PGM_HUB.ABORT_DONE`; job ends LINK_LOST with the list of SCAN-verified regions (host resubmits a PATCH, P2-13, user 2026-10-07). Then wait `PCIE_SHELL.LINK_STATUS.LINK_UP` and the app reset release, W1C `PCIE_SHELL.POF.FENCE` and causes; state RECOVER until done. The driver re-arms the ring pair (`HOSTREG.QUEUE_EPOCH` already incremented) | `PCIE_SHELL.POF`, `CRG.SW_RST.CORE`, `SYSCTRL.MODE` |
| R9 | Hub/HDMA fatal (PLIC 14/15/16/32; host already has MSI-X 4 and `HOSTREG.FATAL_CAUSE`) | No forwarding. `HDMA.CTRL.ING_STOP`=1; log; event FATAL with detail; state ERROR. Host RESTORE then runs `CRG.SW_RST.CORE` and `CRG.SW_RST.HDMA` (disarms the ring pair, increments `QUEUE_EPOCH`, chip_arch §3.2) and full validation; the driver re-arms rings as after link loss (P2-15, user 2026-10-07) | `HDMA.CTRL.ING_STOP`, `CRG.SW_RST.CORE`/`.HDMA` |
| R10 | Firmware stuck (heartbeat stale, no WDT expiry) or failed boot | Driver: `HOSTREG_FW.CPU_CTRL`={KEY=0xA5, RST=1} (CPU-only reset, warm attach). If `BOOT_STATUS.ERR` persists (bad QSPI image): {KEY, HOLD=1, BOOT_HOST=1}; load image via BAR2 into ITCM/DTCM; {KEY, HOLD=0, BOOT_HOST=1}; wait `F2H_STATUS.BOOT`; `H2F_DB`; then FW_UPDATE to repair flash. Clear BOOT_HOST after READY. With strap BOOT_SRC=1 the host always loads | `HOSTREG_FW.*` |
| R11 | WDT expiry (C1) | Hardware resets the whole chip except PCIe/`POF`/por-only flops and raises MSI-X 4 (§8.2). ROM cold-boots (no PCIe re-init); firmware waits in CONFIG (§3.5). Driver: read `HOSTREG.FATAL_CAUSE.WDT`, W1C it and `HOSTREG_FW.FW_STATUS.WDT_EXPIRED`; wait `HOSTREG_FW.FW_STATE.READY`; RESTORE (AUTO_RUN); re-arm the ring pair and resubmit micro-batches without a completion (new `QUEUE_EPOCH`); re-send any request lost with the MBOX state; read the post-mortem record with LOG_READ/BULK | `HOSTREG.FATAL_CAUSE`, `HOSTREG_FW.FW_STATUS`, `HOSTREG.QUEUE_EPOCH` |
| R12 | FW_UPDATE failure | Image CRC bad in host memory: status BAD_ARG, flash untouched. Flash program/verify failure or power loss: status FLASH / bad CRC at next boot → host load (§3.3), then FW_UPDATE again | `QSPI.STATUS.TIMEOUT`, `QSPI.CRC` |

## 11. Logging and telemetry

### 11.1 Log record (DTCM ring, 16 B, 512 entries)

u32 time (µs, `mtime`/25, wraps after 71 min); u16 code; u8 level (0 debug, 1 info, 2 warn, 3 error, 4 fatal);
u8 source (block ID); u32 arg0; u32 arg1. Overwrites the oldest. LOG_READ copies to MBOX BULK (≤ 496 records per call).

### 11.2 Event record (MBOX ring, 32 B)

u32 index; u16 type; u8 severity; u8 reserved; u64 `mtime`; u32 code; u32 arg0; u32 arg1; u32 arg2.

| Type | Event | Args |
|---:|---|---|
| 1 | BOOTED / RESTARTED | reset cause, boot stage, previous state |
| 2 | STATE | old, new state |
| 3 | JOB_PROGRESS | job ID, regions done, total |
| 4 | JOB_DONE | job ID, status, ERR_CODE, ERR_ARG |
| 5 | ERROR | code (§6.3 or firmware), ID/area word, block |
| 6 | FATAL | code, block |
| 7 | THERMAL | sensor, temperature (0.125 °C units) |
| 8 | LINK_RECOVERED | `POF` cause bits, new `QUEUE_EPOCH` |
| 9 | WDT_WARN (reported after the WDT boot from the MBOX BULK post-mortem record, if retained) | previous state, job |

### 11.3 Telemetry snapshot (TELEMETRY_READ payload)

u32 version; u64 `mtime`; u32 uptime (s); u32 `FW_STATE`; 4 × i16 temperature (0.125 °C); 4 × u16 voltage (mV);
u16 `core_clk` (MHz); u32 thermal-throttle count; counters (u32 each): admission rejects, HDMA errors, link losses,
WDT warnings, PGM retries, SCAN mismatches, validation failures, MBOX overruns; hub/tile counters copied from the
Phase 3 registers (G5/G10) as they are defined.

## 12. Host driver / library API

The step protocol (ring pair, 64 B ING descriptor, 32 B EGR completion with phase bit, `HD_TAG`, HDMA↔hub interface,
HDMA control) is chip_arch §5.2.1–§5.2.6 and HOSTREG is chip_arch §5.7; it is not repeated here. Firmware is not on that path.

| Call | Mechanism | Firmware involved |
|---|---|---|
| `open()` | Map BAR0; wait `HOSTREG_FW.FW_STATE.READY`=1; check MBOX magic; GET_INFO | Yes |
| `load_model(pkg, patch_regions)` | Host compiles image, metadata, manifest, CRCs into pinned memory (chip_arch §6.7 step 1); PROGRAM (AUTO_RUN); wait JOB_DONE | Yes |
| `restore()` | RESTORE (AUTO_RUN) | Yes |
| `set_override(list)` | SESSION_OVERRIDE | Yes |
| `arm()` | Ring setup and `HOSTREG.RING_CTRL.ENABLE` (chip_arch §5.2.1, §5.7) | No |
| `submit(visit)` / `poll()` | ING descriptor(s), then **always** write `HOSTREG.ING_TAIL_DB` for each submitted batch (C3; HDMA fetches only up to the doorbell tail and never polls the ring); EGR records; MSI-X 0/1 (chip_arch §5.2.1–§5.2.3). Hold while `HOSTREG.RING_STATUS.FW_STOP`=1 | No |
| `health()` | `HOSTREG_FW.FW_HEARTBEAT`, `.FW_STATE`, `.FW_STATUS`; `HOSTREG.FATAL_CAUSE` on MSI-X 4; TELEMETRY_READ; LOG_READ | Partly |
| `fw_update(img)` | FW_UPDATE, then FW_ACTIVATE NOW | Yes |
| `recover()` | §10 R8 / R11 driver side: re-enumerate if the link dropped, wait `FW_STATE` ∈ {RUN, CONFIG}, RESTORE if `HUB.TABLE_VALID` was lost (WDT), re-arm the ring pair, resubmit micro-batches without a completion in the new `HOSTREG.QUEUE_EPOCH`; §10 R10 for a stuck CPU | Yes |

## 13. Register names used (resolved against `docs/regmap.md`, 2026-10-07)

| Block (spec/regs) | Registers / fields used here |
|---|---|
| `sysctrl` | `CHIP_ID`; `STRAP.BOOT_SRC`; `MODE.MODE`, `MODE.BUSY`; `MODE_STATUS.MODE_ERR`, `.COMMIT_DONE`; `PGM_STOP.PGM_STOP`; `PGM_STATUS.PGM_STOPPED`, `.PGM_UNSAFE`; `HOSTWIN_BASE.BASE_38_30` |
| `sysctrl_fw`, `hostreg_fw`, `mbox`, `wdt` | All registers (this document) |
| `crg` | `PLL0_CFG`, `PLL0_STATUS.LOCK`, `CLK_SEL`, `THROTTLE`, `SW_RST.{CORE, HDMA, CPU (self-clearing pulse), PCIE_APP, PCIE_CORE}`, `ERR` |
| `hdma` | `CTRL.ING_STOP`, `CTRL.PGM_EN`; `STATUS.{ING_IDLE, EGR_IDLE, PGM_IDLE, LINK_LOST}`; `ERR_STATUS`; `IRQ_STATUS`; `PGM_DONE`, `PGM_ERR`; `PGM_STREAM[64].{ADDR_LO, ADDR_HI, BYTES_LEFT, CTRL}` |
| `hostreg` | `RING_CTRL.ENABLE`, `RING_STATUS.FW_STOP`, `QUEUE_EPOCH`, `ING_TAIL_DB`, `HOST_IRQ_STATUS`, `FATAL_CAUSE.{LOCKSTEP, SEQ_FAULT, HUB_PROTO, WDT, THERMAL, PLL_UNLOCK, HDMA}`, `STAT_STEPS`, `STAT_REJECTS` |
| `hub` | `LAYER_SLOTS`, `TABLE_VALID`, `SLOT_COUNT`, `REGION_COUNT`, `RECIPE_COUNT`, `VALIDATE`, `VALIDATE_STATUS`, `WORDS_PER_AREA`, `SLOT_VALID`, `RECIPE_VALID`, `DIR_VALID`, `ERR_STATUS`, `FW_VERDICT`, `FW_VERDICT_ID`, `VALIDATE_ERR`, `VALIDATE_ERR_ID`, `QUIESCE_STATUS` |
| `hub_tables` | `SLOT[128].*` (incl. `EP.PARTIAL_Y_FMT`), `RECIPE[64].*`, `DIR[177].*` |
| `scan` | `SCAN_CMD_BASE`, `SCAN_CMD_NWORDS`, `SCAN_CMD_REGION`, `SCAN_CMD.START`, `SCAN_STATUS.{SCAN_ERROR, REFUSED}`, `SCAN_ALL_VALID.ALL_VALID`, `SCAN_CRC[64]` |
| `pgm_hub` | `STOP_STATE`, `ABORT.{GO, ALL}`, `ABORT_MASK[2]`, `ABORT_DONE[2]`, `EVT_DONE/EVT_ERR/EVT_ABORTED/EVT_UNSAFE[2]`, `ERR_STATUS.DRAIN_TO`, `DRAIN_TIMEOUT`, `IRQ_STATUS`, `STREAM_LEN[64]` |
| `rpgm` (tile window + 0x400) | `CTRL.{MODE, START, CLR_ERR}`, `SPI_CFG`, `OPC`, `OPC_FLAGS`, `PAGE`, `POLL`, `POLL_TIMEOUT`, `ADDR`, `LEN`, `RAW_CMD`, `RAW_RX[2]`, `STATUS.{DONE, ERR, ERR_CODE, READ_VALID, MACRO_UNSAFE}`, `ERR_ADDR`, `MACRO_OP.VAL` (tile 0x7FC), `SLOT0[512]` |
| `tile`, `node` | `TILE.ERR_STATUS`, `TILE.ERR_FIRST`, `TILE.REMAP_FROM/REMAP_TO/REMAP_CTRL`, `TILE.CNT_*`; `NODE.NODE_ID`, `NODE.ERR`, `NODE.UP_*` (Phase 3 still editing; names as of this date) |
| `pcie_shell` | `POF.{FENCE, CAUSE_*}`, `LINK_STATUS.LINK_UP`, `EVENT` |
| `plic`, `clint`, `pvt`, `qspi` | `PLIC.PRIORITY`, `.ENABLE`, `.THRESHOLD`, `.CLAIM`; `CLINT.MTIMECMP_LO/HI`; `PVT.STATUS`, `PVT.TEMP[4]`, `PVT.VOLT[4]`; `QSPI.CMD`, `.ADDR`, `.LEN`, `.TXDATA`, `.RXDATA`, `.STATUS`, `.CRC_CLR`, `.CRC` |

Unresolved: the outbound ATU and BAR/ATU defaults are in the PCIe IP's DBI space (APB-PCIE, vendor-specific, D13);
SRAM BIST control is deferred (S2).

## 14. Decided choices (user 2026-10-07)

| ID | Choice | Status | Reason |
|---|---|---|---|
| P2-1 | VALIDATE ops DIR/FULL/COMMIT; hardware does bounds/structure/class/EP/record checks, firmware does META_*, IMAGE_CRC and mirror compare and reports through `HUB.FW_VERDICT`; COMMIT checks interlocks and sets TABLE_VALID | Accepted | Matches §5.6.3 split; one hardware handshake keeps TABLE_VALID without a software write path |
| P2-2 | Writing a directory record clears its `DIR_VALID` bit | Accepted | Prevents SCAN against a bound changed after DIR validation |
| P2-3 | `HDMA.CTRL.ING_STOP` (reset 1, admitted descriptors complete) + three HDMA idle bits + `HUB.QUIESCE_STATUS`; drain order Q1–Q5 | Accepted | Defines chip_arch §6.7 step 2 and the RUN-entry "HDMA idle" precisely |
| P2-4 | Doorbells: H2F 32-bit = SEQ, one outstanding request, ACK after copy, OVERRUN flag; F2H 8 W1C cause bits, MSI-X 3 on 0→1 and re-send after a partial clear; read-back before each doorbell | Accepted | Race-free with no ordering assumption across AXI slaves |
| P2-5 | MBOX SRAM layout, message header, command and status codes | Accepted | Fits 16 KiB; long work as async jobs keeps one slot sufficient |
| P2-6 | WDT on `ref_clk`, 1 s timeout, 0.5 s warning, key kick, LOCK, expiry clears EN, por-only block reset | Accepted | Survives PLL failure; cannot be disabled by accident after READY |
| P2-7 | WDT reset scope | Changed (C1): whole-chip reset except PCIe controller/PHY, `POF` and por-only status flops; MSI-X 4; ROM cold-boots, host RESTOREs | A hung firmware may leave the datapath inconsistent; the live link lets the host recover |
| P2-8 | Warm boot (ROM skips init, firmware warm-attaches, pending request RESTARTED) | Changed (C2): only for deliberate CPU-only resets (`HOSTREG_FW.CPU_CTRL.RST`, `CRG.SW_RST.CPU`, FW_ACTIVATE); never after a WDT | Firmware reboot/update must not drop the link or the served model |
| P2-9 | `SYSCTRL_FW` reset by `por_n` only; `HOSTREG_FW` status registers are views of the same flops | Accepted | Boot stage and reset cause survive CPU and WDT resets; no copy logic |
| P2-10 | `HOSTREG_FW.CPU_CTRL` {HOLD, RST, BOOT_HOST} with KEY=0xA5 | Accepted | Host recovery (D15 allows host CPU reset) without stray-write resets |
| P2-11 | TCM split: ITCM 112 KiB firmware + 16 KiB boot loader; DTCM 64 KiB metadata + 24/8/4/4/8/8/8 KiB | Accepted; revisit after the first firmware build | Keeps the decided 64 KiB metadata |
| P2-12 | Image header and flash images | Changed (C4): single boot-loader and firmware images; no second copy, sequence or attempt counter; CRC failure → host load (if BOOT_SRC allows) else halt; header kept with `sequence` reserved | Simplest layout; host load is the recovery path |
| P2-13 | Link loss during PGM ends the job (LINK_LOST + verified-region list); host resubmits a PATCH | Accepted | No firmware-held resume state across a host reboot |
| P2-14 | Session override = new configuration session with full current-session SCAN, no reprogram, not persisted | Accepted | Reuses the only validation path |
| P2-15 | Hub fatal error: hardware raises MSI-X 4; firmware stops ingress, logs and enters ERROR; host RESTORE resets core + HDMA and revalidates | Accepted | Lost steps are recovered like a link loss |
| P2-16 | Parameter defaults: `FW_TICK` 10 ms, `TELEM_PERIOD` 1 s, `QUIESCE_TIMEOUT` 100 ms, `VALIDATE_TIMEOUT` 10 ms, `WDT_BOOT_TIMEOUT` 5 s, `HOST_HB_PERIOD` 500 ms, `HOST_HB_TIMEOUT` 2 s, `PGM_RETRY_MAX` 2 | Accepted | Unknown values are named parameters |
| P2-17 | `HUB.QUIESCE_STATUS` at hub `0x70` | Accepted | Hub drain state was not visible to firmware |
| P2-18 | Boot loader not updatable through MBOX; firmware update | Changed (C5): FW_UPDATE CRC-checks the staged image, then overwrites the single firmware image in place; power loss → bad CRC → host load; boot loader JTAG/bring-up only | No second slot to write into; host load already covers a broken image |
