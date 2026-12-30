# RRAM FFN Chip — Internal Architecture (draft v0.9)

Date: 2026-10-07 (v0.1: 2026-09-30). Companion to `docs/architecture.md` v0.12 (system view, tile datapath), `docs/data_bus.md` v0.12 (hub, tree, tiles bus), `docs/firmware_arch.md` v0.3 (boot, firmware, host protocol software), `docs/arith_cells.md` v0.2 (arithmetic cells) and `docs/model_support.md` v0.9 (generic model contract).
This document covers everything else on the die: the PCIe endpoint and DMA, the RISC-V management subsystem, the AXI
interconnect, the APB register chain, the address map, clocks and resets, and the RRAM programming path.
Programming-time numbers come from `model/pgm_check.py`.

Timing assumptions are defined in data_bus §4.5; bounded-model scope is in
data_bus §10 items 3–5;
phase-local bias reads are in data_bus §4.6. Resource waits remain separate.

v0.9 changes: user decisions of 2026-10-07 applied: P4-1…P4-15 decided (§11, Status column); WDT expiry is a whole-chip reset except PCIe/`POF`/por-only status, followed by a cold boot and host RESTORE (C1, D17; §3.2, §7, §8, §8.1); CPU-only resets keep the warm path (C2); ring tail doorbell required, ring polling and `POLL_EN`/`POLL_INTERVAL` removed (C3, D18; §5.2.1, §5.7); single boot-loader and firmware images, no A/B (C4, D19; §5.8, §7); P4-2 clocking decided (D1 now root/2); P3-11 D-commit flops folded into §9 totals; companions data_bus v0.12, firmware_arch v0.3, arith_cells v0.2.

Other change notes: [chip_arch_history.md](chip_arch_history.md). Active contracts remain here.

## 1. Decisions in this document

| # | Decision | Why |
|---|---|---|
| D1 | One 128-bit AXI4 crossbar at `sys_clk` (root/2, P4-2) connects PCIe, DMA, CPU, hub buffers and the programming hub | 6.4–8 GB/s is at least 2× the PCIe Gen3 x4 rate; the compute datapath never touches AXI |
| D2 | Four APB segments; APB→CTRL reaches tree/tile registers (§4.2) | The tree already reaches every tile with fixed latency; a second 64-stop APB chain would duplicate it |
| D3 | AXI-slave PGM hub sends staged data over the broadcast tree (§6.3) | No new long wires. The tree has 64 GB/s, about 20× what PCIe can deliver |
| D4 | HDMA pulls the image; debug host push remains available | A host CPU pushing a full chip image through MMIO is slow and ties up a core. HDMA fetches only for areas that have buffer space, so nothing stalls |
| D5 | One **rpgm** (RRAM programmer: 2 × 2 KiB buffer plus a simplified SPI master with a page sequencer) sits in each tile footprint, next to its RRAM area's SPI bond pads | SPI wires stay about 100 µm long instead of up to 10 mm |
| D6 | Programming is verified by **CRC over the 1024-bit read port** (tile `SCAN` command), not by SPI read-back | A 113 MB layer image per area scans in about 0.9 ms, versus about 20 s over SPI |
| D7 | L2→hub up-link stays 512b (user, 2026-09-30) | — |
| D8 | Off-line programming only, no speed target (user 2026-09-30) | Weights are loaded when a new model is installed, every few weeks, before any computation. No area is ever read while it is being programmed |
| D9 | **One synchronous `core_clk` domain** for the hub, tree, all 64 tiles and the rpgm (user, 2026-10-01) | The bus's lockstep needs deterministic latency. NVIDIA's shipping GPUs also keep all GPCs on one domain; its GALS research chips depend on handshaked interfaces with variable latency (§3) |
| D10 | PGM hub owns stop/abort FSMs (§6.8) | Core-clock local completion signals and exact fence timing |
| D11 | A **PCIe outbound fence (`POF`)** between crossbar S6 and the controller's AXI slave terminates outstanding host accesses on PERST#/DL_Down/FLR (§5.1) | Ends every accepted AXI burst legally without relying on unspecified PCIe-IP behaviour, and no stale response can alias a reused AXI ID |
| D13 | PCIe controller IP choice deferred; it is modelled as **one inbound AXI master + one outbound AXI slave** (user 2026-10-07) | Most market Gen3 x4 IPs present this interface, so the shell RTL does not depend on the vendor |
| D14 | RISC-V core: open-source or home-grown RV32, **no MMU and no cache** (user 2026-10-07) | Firmware runs from TCM and is never on the data path |
| D15 | BAR0 exposes only the **host register window (HOSTREG)**: driver-related configuration and flag registers; the rest of APB is not host-reachable (user 2026-10-07) | The driver needs rings, doorbells and status, not chip configuration; firmware owns the rest |
| D16 | **No direct GPU push** into the ingress buffer; ingress is always HDMA-fetched and header-checked (user 2026-10-07) | A direct push would bypass the descriptor/header check before ING_READY |
| D12 | STREAM_LEN closes the tail; page-bounded PROG waits for complete payload (§6.3/4) | Works for HDMA pull and host push with no end-of-stream doorbell; never wraps a NOR-style page and never splits one page into two program commands |
| D17 | **WDT expiry is a whole-chip reset** except the PCIe controller/PHY, `POF` and por-only status; MSI-X 4 first, then a cold boot and host RESTORE (user 2026-10-07, C1; §3.2, §7, §8.1) | A hung firmware may have left any block inconsistent; only the link and the cause record must survive |
| D18 | **Ring doorbell required:** the driver writes `ING_TAIL_DB` per submitted batch; HDMA never polls the ring (user 2026-10-07, C3; §5.2.1) | No idle PCIe read traffic; the host CPU writes the doorbell after the GPU result is in host memory |
| D19 | **Single boot-loader and firmware images** in QSPI flash; no second copy, no A/B slots; failure falls back to host load (user 2026-10-07, C4; §5.8, §7) | Host load already recovers a bad image; A/B adds selection logic without a need |

D10 keeps stop/abort logic beside core-clock staging, credits, SYNC and
the arbiter. SYSCTRL at the die edge only starts it; remote ownership would
need extra CDCs and would obscure the exact Q-cycle fence.

## 2. Top-level block diagram

The generated block diagram is in [chip_arch.drawio](chip_arch.drawio).
![Complete chip internal architecture](img/chip_arch_p1.png)

PCIe connects host memory to the sys-clock AXI crossbar through inbound
master and fenced outbound slave ports. HDMA moves data to the hub buffers
or PGM apertures. The management CPU uses ROM, ITCM/DTCM and MBOX.
Four APB segments reach system, PCIe, datapath and tree/tile registers.
Core-clock hub/tree/tile paths carry compute and PGM traffic. Each tile
has an RRAM read port and a local rpgm SPI port to its stacked area.
Clock domains and crossings are specified below.

## 3. Clocks and resets

| Clock | Frequency | Source | Used by |
|---|---|---|---|
| `root_clk` | PLL0 output (800–1000 MHz) or `ref_clk` | Glitch-free mux `CRG.CLK_SEL.ROOT` (§3.1) | Divider chain only |
| `core_clk` | `root_clk / CORE_DIV`; 800–1000 MHz with `CORE_DIV` = 1 | CRG core divider (throttle, §3.1) | Hub, sequencer, tree, tiles, rpgm, PGM hub output side |
| `sys_clk` | `root_clk / 2` (400–500 MHz; equals core/2 when `CORE_DIV` = 1) | CRG fixed divider | AXI crossbar, RISC-V, TCMs, HDMA, MBOX, HOSTREG, hub AXI port, PGM hub AXI side, QSPI controller |
| `apb_clk` | sys / 4 (100–125 MHz) | CRG fixed divider, edge-aligned with `sys_clk` | APB segments, slow peripherals, PLIC, CLINT bus side |
| `pcie_clk` | 250 MHz | PCIe PHY (100 MHz refclk) | PCIe controller, 128b datapath; async bridge to `sys_clk` |
| `ref_clk` | 25 MHz | Crystal | PLL reference, root clock before PLL lock, `mtime`, WDT counter, strap latch |
| `spi_sclk` | `core_clk / (2 · (DIV + 1))`, ≤ 125 MHz | rpgm divider | SPI to each RRAM area |
| `qspi_sclk` | `sys_clk / (2 · (QDIV + 1))`, ≤ 50 MHz (≤ 25 MHz in the boot ROM) | QSPI controller divider (§5.8) | Boot flash |
| `tck` | ≤ 50 MHz | JTAG | Debug module, DFT |

**One synchronous `core_clk` domain for the hub, the tree and all 64 tiles.** The bus relies on lockstep:
- Down flits have no ready signal.
- The hub keeps credits against one virtual x FIFO for all 64 tiles.
- Every node adds fixed latency.
- SYNC counters expect all four child pulses in the same cycle.

Separate asynchronous tile domains would make latencies variable and break all of these.

What makes a single domain practical on a ~14 mm die:
- **No long single-cycle paths.** Every inter-node link is register-to-register (CH_STAGES / PAR_STAGES, data_bus.md §7.2),
  so each timing path only sees the skew between neighbouring flops, not die-wide skew.
- **Clock distribution:** a balanced H-tree from PLL0 at the die centre, which is also where the hub sits. Each tile gets a
  local grid or tree, with a skew target of about 50–80 ps at 1 GHz.
- **RRAM interface:** each tile forwards its own local `core_clk` across the bond to its RRAM area with the read address,
  and read data returns after `RRAM_LAT`. This is a short, tile-local source-synchronous interface, so it isn't affected by die-level skew.
- **SPI** isn't a separate domain. `spi_sclk` is generated by a divider inside the rpgm, and MISO is sampled in `core_clk`.
- **Power:** one core voltage domain. Clock gating per block (tile MAC array, h buffer, rpgm, PGM hub), with no DVFS per tile.

**Fallback (physical-design contingency only; the baseline is D9) if the die-wide tree can't close timing:** cut `core_clk` into 4 mesochronous quadrant trees driven by the same PLL,
with a small bisynchronous FIFO on each hub↔L2 link (down, up and SYNC). The FIFO latency is fixed after reset, so each
quadrant runs a constant 1–2 cycles behind or ahead of the others. The design tolerates this:
- the hub collects h slices and credits by AND, so it simply waits for the latest quadrant;
- SYNC counters already allow up to 7 pulses of skew before `LOCKSTEP_ERR`.

Only the hub has to absorb the offset. Tiles within a quadrant stay strictly in lockstep.

### 3.1 CRG: PLL, dividers, clock switch, throttle

Register map: `crg` in `docs/regmap.md` (APB-SYS + 0x2000).

| Item | Contract | Parameter (default) |
|---|---|---|
| PLL count | **One** core PLL (PLL0); the PCIe PHY has its own PLL inside the IP. `sys_clk`/`apb_clk` are dividers, so no second PLL is needed. *P4-1, user 2026-10-07* | — |
| PLL0 | Integer-N, `F_out = 25 MHz × FBDIV / (REFDIV × POSTDIV)`; defaults give 1000 MHz. Spread spectrum off. Lock detect to `CRG.PLL0_STATUS.LOCK`; loss of lock sets `PLL_UNLOCK` (fatal, §8) | `REFDIV` 1, `FBDIV` 80, `POSTDIV` 2; VCO range and lock time from the PLL vendor: `PLL_LOCK_US` (50 µs), ROM lock timeout `PLL_LOCK_TO` (1 ms) |
| Root mux | Glitch-free 2:1 mux (`ref_clk`, PLL0) before the divider chain: disable the old source on its falling edge (2-flop synchronizer per side), then enable the new one. Reset selects `ref_clk`. The ROM switches after lock. All derived clocks keep their ratios across the switch. *P4-1, user 2026-10-07* | Switch time ≤ 4 cycles of the slower clock |
| Core divider | `CORE_DIV` ∈ {1, 2, 4}. Changes take effect at a common low phase, so the whole `core_clk` domain (hub, tree, every tile) sees the same new period: lockstep is preserved. Every `core_clk` boundary is already an async crossing (§3.3), so the sys:core ratio may change. *P4-2, user 2026-10-07* | — |
| Fixed dividers | `sys_clk` = root/2 and `apb_clk` = root/8 from one counter, so `apb_clk` edges coincide with `sys_clk` edges (synchronous ratio; §3.3) | — |
| Clock gates | One ICG per group, enables in `CRG.CLK_EN`: CORE (whole core domain), PGM (PGM hub core side and all 64 rpgm), HDMA, QSPI, PERIPH (UART, I2C, GPIO, TIMER). Block-local gating (MAC array, h buffer) stays inside the block (§3 power bullet) | Reset: all enabled |
| PVT throttle | Hardware: `PVT.STATUS.TRIP` (any temperature sensor above `PVT.TRIP_TH`) forces `CORE_DIV` to `CRG.THROTTLE.THR_DIV` within 8 `ref_clk` cycles and sets `THROTTLE.ACTIVE` + IRQ. Firmware may force the same state (`THROTTLE.FORCE`). Release is firmware-only: clear `PVT.STATUS.TRIP` (W1C, refused while above the trip threshold), then write `THROTTLE.CLR`. Programming slows with `spi_sclk`; no speed target (D8). *P4-2, user 2026-10-07* | `THR_DIV` 2 |

### 3.2 Resets

| Reset | Source | Scope | Assert / release |
|---|---|---|---|
| `por_n` | Power-on reset pad (board supervisor) | Everything, including `MACRO_UNSAFE`, straps, OTP shadow | Async assert; per-domain sync release (§3.2 sequence) |
| PCIe PERST# | Pad | PCIe controller and PHY (AXI side included). Also a **host-reset event** (below). The chip core keeps running, so firmware survives a host reboot | Async, inside the IP |
| Host-reset event | PERST#, DL_Down or FLR; exclusions below | `POF` fences AXI and requests `pcie_app_rst`; HDMA quiesces; firmware coordinates the abort | — |
| `pcie_core_rst` / `pcie_app_rst` | `CRG.SW_RST` bits 5/4; `pcie_app_rst` also from `POF` | Controller + PHY / controller AXI (app) side and `POF` | Sync release in `pcie_clk` (IP) |
| `core_rst` | `CRG.SW_RST.CORE` (reset value 1) | Hub, tree, tiles, rpgm, PGM hub core side | Async assert. Release goes through a **balanced pipelined reset tree** along the clock H-tree, `CORE_RST_STAGES` (4) flops from root to every tile, so every tile and node leaves reset in the **same** `core_clk` cycle (lockstep) |
| `sw_rst[*]` (others) | `CRG.SW_RST` | Map below | 2-flop sync release in the target domain (`RST_SYNC_STAGES` = 2) |
| `cpu_rst` | `CRG.SW_RST.CPU`, `HOSTREG_FW.CPU_CTRL.RST/HOLD` (D15, `docs/firmware_arch.md` §10 R10), firmware-update activate, debug `ndmreset` (deliberate CPU-only resets, user 2026-10-07 C2; the WDT never uses this path) | RV32 core, CLINT `mtimecmp`, PLIC, CPU-side TCM controllers (contents kept), M2 port. Asserted only after M2's outstanding bursts complete (≤ 2 R + 2 W, §4.1; the M2 port gates new requests first). Not reset: `mtime`, debug module, SYSCTRL/SYSCTRL_FW, CRG, WDT, HOSTREG/HOSTREG_FW, MBOX, HDMA, PCIe, datapath (`docs/firmware_arch.md` §8.2) | 2-flop sync release in `sys_clk`; cause recorded in `SYSCTRL_FW.RESET_CAUSE`; the ROM takes the warm path (§7), RUN and the link are kept |
| `wdt_rst` | Watchdog expiry (`wdt`, APB-SYS + 0x7000, `docs/firmware_arch.md` §8.2). **Whole-chip reset** (user 2026-10-07, C1) | **Reset:** core domain (hub, tree, tiles, rpgm; `TABLE_VALID` lost), PGM hub, HDMA (rings disarmed, `QUEUE_EPOCH` incremented), CPU subsystem, AXI crossbar, CRG clocking (`PLL0_CFG`, `CLK_SEL` → `ref_clk`, `CORE_DIV`, `THROTTLE`; the ROM reprograms PLL0) and the other `SW_RST` bits (`CORE` = 1), SYSCTRL (MODE, PGM_STOP, `HOSTWIN_BASE`), HOSTREG ring/IRQ registers, MBOX doorbells, APB peripherals (OTP shadow reloads as R1). **Not reset:** PCIe controller and PHY (link stays up; `SW_RST.PCIE_APP/PCIE_CORE` keep their state), `POF` (fenced, below), `SYSCTRL_FW` (including `RESET_CAUSE`), `HOSTREG.FATAL_CAUSE` and `HOSTREG.QUEUE_EPOCH` (por-only, so the increment survives), `HOSTREG_FW.FW_STATUS`/`CPU_CTRL`, the WDT itself, straps (`SYSCTRL.STRAP`), `MACRO_UNSAFE` | Assert sequence W1–W3 below; release as R1–R2; the ROM then cold-boots (§7) |
| JTAG `trst_n` | Pad or `por_n` | DTM and debug module | Sync release in `tck` |

- Host-reset event: PERST# assert, DL_Down (link failure, hot reset received, link disable) or FLR of the
  function. **Not** ASPM L0s/L1 entry or exit, LTSSM Recovery that returns to L0 without DL_Down, or a
  speed/width change.
- **WDT expiry (C1).** W1: the WDT sets `HOSTREG.FATAL_CAUSE.WDT` (hence `HOST_IRQ_STATUS.FATAL`), `POF` enters `FENCED`
  with `CAUSE_WDT`, and the shell gates inbound M0 requests (`POF.IN_GATE`; answered `SLVERR`, a completer abort to the host).
  W2: CRG waits for the shell's acknowledge of the MSI-X vector 4 request (C5 handshake) or `WDT_MSIX_TO` (256 `ref_clk`
  cycles), so the host is told before the CPU side resets. W3: `wdt_rst` asserts for 16 `ref_clk` cycles; the root mux returns
  glitch-free to `ref_clk` and PLL0 powers down; release follows R1–R2 (`sys_clk` = 12.5 MHz until the ROM relocks PLL0). The ROM runs a cold firmware boot with
  `RESET_CAUSE.WDT` = 1; firmware clears `POF.FENCE` and `POF.IN_GATE` (W1C), then reports `READY`. Because `TABLE_VALID` is lost,
  the host must RESTORE: firmware re-validates (RRAM contents persist; full SCAN) before `RUN`. Inference does not continue
  through a WDT expiry. An rpgm reset in `PROG`/`POLL` sets `MACRO_UNSAFE[a]` as for `sw_rst core`.
- Host-reset event action: nothing is reset directly. `POF` enters `FENCED` and asks `rst_ctrl` (the CRG reset controller) for
  `pcie_app_rst`; HDMA quiesces and sets `LINK_LOST` (§5.1, §5.2). Firmware then runs the coordinated abort (§5.2).

**`CRG.SW_RST` bit map** (1 = held in reset; P4-3, user 2026-10-07).

| Bit | Name | Reset value | Scope | Guard |
|---:|---|---:|---|---|
| 0 | `CORE` | 1 | Hub, tree, tiles, rpgm, PGM hub core side | Rules below (HDMA PGM queue idle; in `PGM` after A1–A5) |
| 1 | `PGM` | 0 | PGM hub alone (staging, packer, credits) | Accepted only in stopped PGM; otherwise ignored, `CRG.ERR.SWRST_REFUSED` + IRQ |
| 2 | `HDMA` | 0 | HDMA queues and tag table. Disarms the ring pair (`RING_STATUS.ARMED` = 0) and increments `QUEUE_EPOCH` (kept across this reset), like a host-reset event; driver re-arms (`docs/firmware_arch.md` P2-15) | Firmware only with `HDMA.STATUS` ING/EGR/PGM idle or after `SW_RST.CORE`; not host-reachable |
| 3 | `CPU` | 0 | `cpu_rst` scope above (`FW_ACTIVATE` reboot, debug) | Self-clearing pulse; releases through the boot ROM (warm boot, C2) |
| 4 | `PCIE_APP` | 1 | Controller AXI (app) side, `POF` | ROM releases (§7); `POF` may also pulse it |
| 5 | `PCIE_CORE` | 1 | Controller core and PHY | ROM releases first (§7) |
| 6 | `QSPI` | 0 | QSPI controller (§5.8) | — |
| 7 | `PERIPH` | 0 | UART, I2C, GPIO, TIMER | — |
| 31:8 | — | 0 | Reserved | — |

Soft-reset rules (v0.2):
- `sw_rst core`: hub ingress/egress state, sequencer, tree, all tiles (x FIFOs, tile `V` bits, rpgm slots and `READ_VALID`)
  and the PGM hub core side (staging and packer emptied, `credit[a]` = 2, stop FSM → `PGM_STOPPED`). Both credit ends and the tree
  between them reset together, so no stale `PGM_CREDIT` survives. Firmware issues it only with the HDMA PGM queue idle
  (always true in `RUN`). In `PGM`, firmware issues it only after A1–A5 have completed for every area (`ABORT_DONE` all ones,
  §6.8). Backstop: an rpgm reset while its SPI engine is in `PROG` or `POLL` sets `MACRO_UNSAFE[a]`. `MACRO_UNSAFE[a]` is on `por_n` only, because a logic reset does
  not change the RRAM macro's state (§6.8).
- `sw_rst PGM` (PGM hub alone) and an ordinary credit reseed are accepted only in stopped PGM (§5.5); otherwise they are ignored and
  an error bit is set. Reason: with the tree live, a `PGM_CREDIT` still in flight would push a reseeded credit to 3 against 2 slots.
- After `por_n` or `sw_rst core` every rpgm is frozen and the stop FSM is in `PGM_STOPPED` (no logic transaction can be in
  flight; a macro left busy by the reset is caught by `MACRO_UNSAFE`, so `pgm_unsafe` still blocks `SCAN`/`RUN`).

**Reset sequence** (cold boot; §7 owns the boot flow):

| Step | Action | By |
|---|---|---|
| R0 | `por_n` low: every reset asserted, root mux on `ref_clk`, PLL0 powered down, QSPI pins tri-stated with pull-ups on CS# | Pad |
| R1 | `por_n` high: `ref_clk` domain released after 2 cycles; straps latched into `SYSCTRL.STRAP`; OTP shadow auto-load (`OTP_LOAD_CYC`, 2048 `ref_clk` cycles) | CRG |
| R2 | `sys`/`apb` domain resets released (sync, `root_clk` = `ref_clk`: `sys_clk` = 12.5 MHz); then `cpu_rst` released after OTP load done; the CPU fetches the reset vector at boot ROM `0x00_0000_0000` | CRG |
| R3 | After `por_n` or `wdt_rst` (CPU-only resets keep PLL0 locked and selected): program PLL0, wait `LOCK` (timeout `PLL_LOCK_TO`; on timeout stay on `ref_clk`, `SYSCTRL_FW.BOOT_STATUS.ERR` = 0x01), switch the root mux | Boot ROM |
| R4 | After `por_n` only (`RESET_CAUSE.POR` = 1; the link and its BAR/ATU setup survive `wdt_rst` and CPU-only resets): release `PCIE_CORE`, then `PCIE_APP`; program default BAR/ATU windows | Boot ROM |
| R5 | Boot source (§7) | Boot ROM / boot loader |
| R6 | Clear `SW_RST.CORE`; the pipelined reset tree releases every tile in the same cycle; tree-ready handshake (data_bus §5.2) and credit reset values (data_bus §5.1) follow | Firmware |

### 3.3 Clock-domain crossings

`sys_clk` and `apb_clk` come from one counter, so sys↔apb needs no synchronizer. `pcie_clk`, `core_clk` (after
`CORE_DIV`, §3.1), `ref_clk` and `tck` are treated as asynchronous to `sys_clk` and to each other. Every crossing:

| # | Signal / path | From → to | Kind | Synchronizer and rule |
|---:|---|---|---|---|
| C1 | PCIe inbound AXI (M0) and outbound AXI (S6 → `POF` → controller) | pcie ↔ sys | Multi-bit stream | The controller's AXI async bridge (vendor, D13) |
| C2 | Link state: `link_up`, `ltssm_state[5:0]`, speed, width, `cfg_bme`, `cfg_mse`, MSI-X enable / function mask | pcie → sys | Quasi-static levels | 2-flop per bit, sampled into `PCIE_SHELL.LINK_STATUS`; multi-bit fields are used only after `link_up` has been stable for 2 samples |
| C3 | `perst_n` | pad → sys | Async level | 2-flop in sys (host-reset event); PERST# resets the IP directly |
| C4 | `dl_down`, `hot_reset`, `flr_req` events, AER `err_cor/nonfatal/fatal` | pcie → sys | Pulses | Toggle synchronizer (pulse → toggle → 2-flop → edge detect); min spacing 4 `pcie_clk` cycles, guaranteed by the IP's event rate |
| C5 | `flr_done`, `msix_req` + `msix_vec[3:0]` | sys → pcie | Request | 4-phase req/ack handshake; vector held stable while `req` is high (§5.1) |
| C6 | `pcie_app_rst`, `pcie_core_rst` | sys (CRG) → pcie | Reset | Async assert, 2-flop sync release in `pcie_clk` |
| C7 | DBI / PHY register port (APB-PCIE) | apb ↔ pcie | APB | Inside the PCIe IP |
| C8 | Hub AXI port S3 (ingress write, egress read, doorbell page) | sys ↔ core | AXI | Async AXI FIFO bridge at the hub (`HUB_AXI_FIFO_DEPTH` 8 per channel) |
| C9 | PGM hub aperture data path | sys → core | Stream | Dual-clock staging SRAM; slot-valid/slot-free pointers Gray-coded, 2-flop |
| C10 | `hub2hdma` FIFO: egress pieces, step done/reject (§5.2.5) | core → sys | Records | Async FIFO, 72 b × `HUB2HDMA_DEPTH` (16), Gray pointers |
| C11 | `ing_bank_release[1:0]` (§5.2.5) | core → sys | Events | Toggle per bank, 2-flop + edge detect; a bank releases at most once per micro-batch (≥ hundreds of cycles apart) |
| C12 | HDMA ↔ PGM hub sideband: `STOP_ADMIT` | core → sys | Level | 2-flop. The PGM hub's S1→S2 exit waits 4 `sys_clk` cycles after asserting it, so HDMA has seen it before the admitted count is sampled |
| C13 | HDMA ↔ PGM hub sideband: `CANCEL[63:0]` | core → sys | Level vector | Held stable until the A1 wait completes; 2-flop per bit, consumer samples only after `cancel_valid` (2-flop) is high; `cancel_valid` asserted 2 core cycles after the vector settles |
| C14 | HDMA ↔ PGM hub sideband: admitted-chunk count total + per-area counts | sys → core | Counters | Each count changes by ±1 per sys cycle at most; total and per-area counts cross as Gray code, 2-flop. The PGM hub tests only "= 0" (A1, S2) |
| C15 | HDMA ↔ PGM hub sideband: `pgm_avail` | core → sys | Per-area events | `pgm_avail[a]` is computed on the **sys** side: −1 when a staging slot is allocated (sys, first beat), +1 per `credit_return_toggle[a]` (core → sys toggle, 2-flop); credit reseed (A5 / stopped reseed) crosses as a 4-phase handshake that loads 2. Credit returns per area are ≥ one slot drain (µs) apart. *P4-4, user 2026-10-07* |
| C16 | `SYSCTRL.MODE` request / commit | apb → core → apb | Handshake | 4-phase req/ack; the core-side mode controller evaluates the §5.5 interlock and returns accept or `MODE_ERR`. `SYSCTRL.MODE` reads the committed value |
| C17 | `SYSCTRL.PGM_STOP` | apb → core | Level | 2-flop |
| C18 | `PGM_STOPPED`, `pgm_unsafe`, stop-FSM state, `TABLE_VALID` mirrors | core → apb | Levels | 2-flop; the state field crosses as Gray code; read-only mirrors, never used for a hardware decision in apb |
| C19 | APB slaves in `core_clk` (hub, sequencer, SCAN, PGM hub registers, APB→CTRL bridge) | apb ↔ core | APB | APB async bridge at each segment tap (4-phase handshake on PSEL/PREADY, data held); configuration only |
| C20 | Interrupt sources in `core_clk` (hub, SCAN, PGM hub, SYNC `err`) | core → sys (PLIC, HOSTREG) | Levels | Source holds a sticky status bit until W1C; 2-flop at the PLIC gateway and HOSTREG |
| C21 | Interrupt sources in `apb_clk` | apb → sys | Levels | None (synchronous ratio) |
| C22 | `mtime` (64 b, CLINT) | ref → sys | Counter | Counter in `ref_clk`, Gray-coded, 2-flop into sys; `mtimecmp` compare in sys |
| C23 | WDT counter and `wdt_rst` | ref → sys | Counter / reset | WDT counts in `ref_clk`; its APB registers cross with a 4-phase handshake; `wdt_rst` async assert, sync release (owner: `docs/firmware_arch.md`) |
| C24 | Straps, OTP shadow | ref → sys | Static | Latched at R1, static afterwards; no synchronizer beyond the reset release |
| C25 | JTAG DMI (debug module ↔ DTM) | tck ↔ sys | Request | Handshake inside the debug module (RISC-V debug 0.13.2 DMI CDC) |
| C26 | `sw_rst[*]`, `cpu_rst`, `core_rst` release | apb/sys → target | Reset | Async assert, sync release in the target domain (§3.2) |
| C27 | `CRG.CLK_SEL`, `CORE_DIV`, `CLK_EN` | apb → root/core | Control | 2-flop into the glitch-free mux / divider / ICG enable in the target clock |
| C28 | `PVT.STATUS.TRIP` → throttle | PVT analog → root | Async level | 2-flop in `ref_clk` with 4-sample filter, then forces `CORE_DIV` (§3.1) |
| C29 | Async pads: GPIO in, UART RX, I2C SCL/SDA | pad → apb | Async | 2-flop; UART 16× oversampling; I2C 3-sample glitch filter |
| C30 | RRAM read port, rpgm SPI, QSPI pins | — | Not a CDC | Same-domain: forwarded tile clock (§3), divided `core_clk`, divided `sys_clk` |

The HDMA↔PGM hub sideband (C12–C15) carries only monotonic counts, stable vectors and per-area events, so no
multi-bit value is ever sampled mid-change.

## 4. Interconnect

### 4.1 AXI4 crossbar (128-bit data, 40-bit address, `sys_clk`)

| Master | Width | Can reach |
|---|---|---|
| M0 PCIe inbound (host → chip) | 128b | Only what the inbound ATU maps (§4.4): HOSTREG, MBOX, ITCM/DTCM, PGM apertures. Anything else → `DECERR` (D15/D16) |
| M1 HDMA | 128b | HUB buffers and HUB doorbells, PGM apertures, PCIe outbound, MBOX |
| M2 RISC-V system port | 32b → up-sized | Everything |
| M3 JTAG system-bus access | 32b | Everything (debug only) |

| Slave | Notes |
|---|---|
| S0 Boot ROM 16 KiB | Read only |
| S1 ITCM 128 KiB, DTCM 128 KiB | Second port, used for the firmware load and debug. The CPU has its own direct ports |
| S2 MBOX 16 KiB SRAM | Host↔firmware messages. Doorbells are on APB |
| S3 HUB buffers | Ingress (680 KB) write, egress (20 KiB) read. Async port into `core_clk` |
| S4 PGM hub apertures | Write only. Stream semantics (§6.3) |
| S5 AXI→APB bridge | 32-bit APB, 4 segments |
| S6 PCIe outbound | Host memory through the outbound ATU. Reached through `POF` (§5.1), which terminates every accepted burst with `SLVERR` on a host-reset event |

**AXI parameters (G18).** *ID widths, depths and the error mapping: P4-5 (user 2026-10-07).*

| Item | Contract |
|---|---|
| Master ID widths | M0 PCIe inbound `PCIE_IDW` (default 4, vendor), M1 HDMA 4, M2 CPU 2, M3 JTAG 1. The crossbar zero-extends each to 6 b |
| Slave-side ID | 8 b: `xID[7:6]` = **crossbar master index** (0 = M0 PCIe, 1 = M1 HDMA, 2 = M2 CPU, 3 = M3 JTAG), `xID[5:0]` = master ID. The PGM hub admission gate (§6.3) decodes `AWID[7:6]` = 1 for HDMA |
| HDMA IDs | `ID[3:2]` = queue (0 ING descriptor + input, 1 EGR data, 2 CQ record, 3 PGM); `ID[1:0]` = stream (PGM: chunk slot mod 4). Same ID ⇒ in-order |
| Outstanding (per master) | M0: 8 R / 8 W; M1: 32 R (≥ PCIe tags, §5.1) / 16 W; M2: 2 R / 2 W; M3: 1 / 1 |
| Outstanding (per slave) | S3 hub: 8 W / 8 R; S4 PGM hub: 8 W (one per staging slot); S5 APB bridge: 1 (APB is single-transfer); S6 `POF`: 32 R / 16 W; S0–S2: 4 / 4 |
| Bursts | INCR only (WRAP/FIXED → `SLVERR` at S3/S4/S5); ≤ 256 B per write and ≤ 512 B per read toward S6 (PCIe MPS/MRRS, §5.1); no 4 KiB crossing (AXI). APB bridge: single-beat, 32-bit aligned, full-strobe accesses only |
| `DECERR` | Crossbar default slave: unmapped address, or a master outside its reach column above. Write data is absorbed through `WLAST` |
| `SLVERR` | Slave-detected: ROM write, illegal burst type, APB `PSLVERR` (rejected start, write to a locked/read-only window), PGM admission/push timeout/`STREAM_OVF` (§6.3), `POF` `FENCED` (§5.1), HUB doorbell from a master other than M1 |
| Error to masters | CPU: load/store access fault. HDMA: error completion or `PGM_ERR` (§5.2), `ERR_LOG` keeps the address. PCIe inbound: the controller maps `DECERR` → UR and `SLVERR` → CA on reads; inbound write errors are dropped and counted in `PCIE_SHELL.IN_ERR` |

The AXI data path carries at most about 3.15 GB/s in each direction (the PCIe cap) plus a trickle of CPU traffic.
The token hot path is PCIe → HDMA → HUB ingress and HUB egress → HDMA → PCIe. The CPU is not on it.

### 4.2 APB chain

The AXI→APB bridge feeds a 5-way decoder (`addr[27:24]` = 0/1/2/3/4): four segments plus the HOSTREG tap (§5.7). Each segment is a **chain**: peripherals hang off an APB bus that is re-timed by
APB register slices wherever the segment crosses the die. Each slice adds one `apb_clk` of latency and removes all long combinational paths.

| Segment | Physical route | Slaves |
|---|---|---|
| APB-SYS | Die edge (pad ring side) | SYSCTRL, CRG/PLL, PVT sensors (4 temp + 4 voltage), OTP/eFuse, UART, I2C (SMBus), GPIO, TIMER, WDT, QSPI controller, CLINT, PLIC |
| APB-PCIE | PCIe corner | PCIe shell registers (`POF`, sideband status), controller DBI (config space, BARs, ATU, MSI-X), PHY registers |
| APB-DP | Die centre, next to the hub | HDMA, HUB (sequencer, visit/class table, EP maps, ingress/egress, arbiter), PGM hub, MBOX doorbells |
| APB-BUS | Die centre | **APB→CTRL bridge**: one 4 KiB window per tile (64), per tree node (20), plus broadcast windows |
| HOSTREG (tap) | Die centre, next to HDMA | Host-visible driver registers (§5.7, D15); reached by M0 and the CPU |

**APB sub-maps.** Offsets are from the segment base. Each listed window is one `spec/regs/` block (rendered in
`docs/regmap.md`); an access outside every window returns `PSLVERR`. APB-DP is in §5.6.3, APB-BUS below.
*APB-SYS and APB-PCIE placement: P4-6 (user 2026-10-07).*

| Segment + offset | Size | Block (`spec/regs/`) | Clock |
|---|---:|---|---|
| APB-SYS + 0x00_0000 | 4 KiB | SYSCTRL (`sysctrl`) | apb |
| APB-SYS + 0x00_1000 | 4 KiB | SYSCTRL firmware status (`sysctrl_fw`, `docs/firmware_arch.md`) | apb |
| APB-SYS + 0x00_2000 | 4 KiB | CRG (`crg`) | apb |
| APB-SYS + 0x00_3000 | 4 KiB | PVT (`pvt`) | apb |
| APB-SYS + 0x00_4000 | 4 KiB | OTP/eFuse (`otp`) | apb |
| APB-SYS + 0x00_5000 | 4 KiB | UART (`uart`) | apb |
| APB-SYS + 0x00_6000 | 4 KiB | I2C/SMBus (`i2c`) | apb |
| APB-SYS + 0x00_7000 | 4 KiB | WDT (`wdt`, `docs/firmware_arch.md`) | apb (counter in ref) |
| APB-SYS + 0x00_8000 | 4 KiB | GPIO (`gpio`) | apb |
| APB-SYS + 0x00_9000 | 4 KiB | TIMER (`timer`) | apb |
| APB-SYS + 0x00_A000 | 4 KiB | QSPI controller (`qspi`, §5.8) | apb (engine in sys) |
| APB-SYS + 0x20_0000 | 64 KiB | CLINT (`clint`): standard `msip` / `mtimecmp` / `mtime` offsets | apb (`mtime` in ref) |
| APB-SYS + 0x40_0000 | 4 MB | PLIC (`plic`): standard RISC-V PLIC offsets, one context (hart 0, M-mode), §8 | apb |
| APB-PCIE + 0x00_0000 | 4 KiB | PCIe shell (`pcie_shell`): `POF`, link/sideband status, FLR, MSI-X test (§5.1) | apb |
| APB-PCIE + 0x10_0000 | 1 MB | Controller DBI: vendor-defined (D13); not in `spec/regs/` | pcie (IP crossing) |
| APB-PCIE + 0x20_0000 | 1 MB | PHY registers: vendor-defined (D13) | pcie (IP crossing) |
| HOSTREG + 0x0000 | 4 KiB | Firmware-facing host registers (`hostreg_fw`, `docs/firmware_arch.md`) | sys |
| HOSTREG + 0x1000 | 4 KiB | Driver ring/queue/interrupt registers (`hostreg`, §5.7) | sys |
| APB-BUS + t × 4 KiB | 1 KiB / 3 KiB | Tile registers (`tile`, data_bus) / rpgm registers and slot-0 buffer (`rpgm`, §6.4) | core (CTRL) |

**APB→CTRL bridge.** An APB write to the window of tile t, offset o becomes a `CTRL` flit {op = WR, target = t, addr = o, data} and
completes when the flit is issued. An APB read becomes {op = RD, tag} and holds `PREADY` low until the matching `STATUS` packet
returns (about 12 + 30 core cycles). The broadcast windows (target 0x7F = all tiles, 0x7E = all nodes) write every tile or node with
one access. A broadcast read expects 64 replies (0x7F) or 20 (0x7E), one per source; the data returned is the OR of all replies,
and any reply with `err` = 1 or a missing reply (`CTRL_RD_TIMEOUT`) returns `PSLVERR` (data_bus §6.3 expected-reply rule, P3-5).
Per-source values need unicast reads. The bridge also answers `PSLVERR` without issuing anything while `HUB_STATUS.TREE_READY` = 0
(data_bus §5.2 step 7), and for targets 84–125, which match no receiver (data_bus §6.3). Firmware uses this for identical settings such as SPI clock divider, opcodes and page size, so configuring all
64 rpgm costs one write per register. While the stop FSM holds `STOP_ADMIT` (§6.8) the bridge answers rpgm start writes (`RAW`,
`READ`, mode = `STREAM`) with `PSLVERR`; `MACRO_RECHECK`/`MACRO_RESET` and ordinary register reads/writes still pass.

Register-slice count and placement are set during floorplanning, roughly one every 3 mm of segment length. The decoder uses `addr[27:24]`.

**Tile window layout (4 KiB):** `0x000`–`0x3FF` tile registers, `0x400`–`0x7FF` rpgm registers, `0x800`–`0xFFF` rpgm slot 0 buffer (read only,
used after an rpgm `READ`).

Why not a physical APB daisy chain through the 64 tiles: it would be a second 64-stop network of about 70 wires next to the tree,
and it would need its own verification. The tree already delivers `CTRL` to every tile. The APB bridge serves configuration/debug accesses. The hub context-loader also writes CTX0/1 during inference and charges its read-back latency before CMD issue (data_bus §4.5, M17).

### 4.3 Address map (40-bit AXI; the RISC-V sees the low 4 GB)

| Base | Size | Region |
|---|---:|---|
| `0x00_0000_0000` | 16 KiB | Boot ROM |
| `0x00_0100_0000` | 128 KiB | ITCM |
| `0x00_0110_0000` | 128 KiB | DTCM |
| `0x00_1000_0000` | 16 KiB | MBOX SRAM |
| `0x00_2000_0000` | 1 MB | HUB ingress buffer (680 KB used) |
| `0x00_2010_0000` | 64 KiB | HUB egress buffer (20 KiB used) |
| `0x00_2018_0000` | 4 KiB | HUB doorbells on the S3 AXI port: ingress bank ready and egress segment free (written by HDMA; step/visit tag checked) |
| `0x00_3000_0000` | 4 MB | PGM apertures: area a at `0x3000_0000 + a × 64 KiB` |
| `0x00_4000_0000` | 16 MB | APB-SYS |
| `0x00_4100_0000` | 16 MB | APB-PCIE |
| `0x00_4200_0000` | 16 MB | APB-DP; bounded sub-map in §5.6.3 |
| `0x00_4300_0000` | 64 KiB | HOSTREG: host-visible register window (D15). Driver-related registers only: + 0x0000 firmware page `hostreg_fw` (firmware status/version/heartbeat, MBOX doorbells, CPU reset; `docs/firmware_arch.md`), + 0x1000 `hostreg` (ring/queue control and status, host-facing interrupt and fatal status; §5.7). Rest reserved |
| `0x00_4400_0000` | 16 MB | APB-BUS: tile t at `+ t × 4 KiB`, node n (64–83) at `+ n × 4 KiB`, all tiles at `+ 0x7F × 4 KiB`, all nodes at `+ 0x7E × 4 KiB` |
| `0x80_0000_0000` | 512 GB | Host memory through PCIe outbound (the ATU adds the upper host address bits) |

The RV32 CPU can't issue 40-bit addresses. Its system port maps CPU `0xC000_0000`–`0xFFFF_FFFF` (1 GB) to
`0x80_0000_0000 + HOSTWIN_BASE`, where `HOSTWIN_BASE` is a 1 GB-aligned SYSCTRL register. Firmware uses the window for
small host accesses (reading a request, writing a log). Bulk data always goes through HDMA, which issues full 40-bit addresses.

### 4.4 PCIe BARs (endpoint, 64-bit, prefetchable where noted)

| BAR | Size | Maps to | Use |
|---|---:|---|---|
| BAR0 | 128 MB | HOSTREG + MBOX | Driver control, doorbells, status (D15) |
| BAR2 (prefetchable) | 16 MB | ITCM/DTCM, PGM apertures | Firmware load (recovery path); debug programming push. No ingress buffer or hub doorbells (D16) |

Inbound ATU windows (BAR offset → AXI address):

| BAR | Offset | Size | AXI address |
|---|---|---:|---|
| BAR0 | `0x000_0000` | 64 KiB | `0x00_4300_0000` (HOSTREG) |
| BAR0 | `0x600_0000` | 16 KiB | `0x00_1000_0000` (MBOX) |
| BAR2 | `0x000_0000` | 256 KiB | `0x00_0100_0000` (ITCM; DTCM follows at +1 MB in AXI, so this is 2 windows: ITCM at 0, DTCM at `0x010_0000`) |
| BAR2 | `0x080_0000` | 4 MB | `0x00_3000_0000` (PGM apertures) |

That is 5 inbound windows. Ingress, egress and the hub doorbells aren't exposed (D16); HDMA moves all step data. Other APB segments are reachable only from the CPU and JTAG (D15).

**MSI-X** (16 vectors). The table and PBA are implemented by the PCIe IP in BAR0 at `MSIX_TABLE_OFF` (default
`0x700_0000`) and `MSIX_PBA_OFF` (`0x700_1000`); they are PCIe capability structures, not chip registers (D15 still holds).
The shell raises a vector through the C5 request handshake (§5.1). *Vector assignment: P4-7 (user 2026-10-07).*

| Vector | Name | Raised by | Condition (HOSTREG status bit, §5.7) |
|---:|---|---|---|
| 0 | `CPL` | HDMA, hardware | A completion record with `flags.IRQ` = 1 was written (`HOST_IRQ_STATUS.CPL`) |
| 1 | `ING_ERR` | HDMA, hardware | A reject completion was written, or a ring error disarmed the ring pair (`ING_ERR`) |
| 2 | `QUEUE` | HDMA, hardware | Ring-pair state change: `LINK_LOST` recovery done, `QUEUE_EPOCH` incremented, firmware `ING_STOP` change (`QUEUE`) |
| 3 | `MBOX` | MBOX hardware on a firmware `MBOX.F2H_DB` write | Any `HOSTREG_FW.F2H_STATUS` cause bit 0→1, or a host W1C that leaves bits set (`docs/firmware_arch.md` §5.2) |
| 4 | `FATAL` | Hardware, directly | Any `HOSTREG.FATAL_CAUSE` bit (§8), including WDT expiry: no firmware in the path |
| 5–15 | — | — | Reserved; never raised |

A vector is requested on the rising edge of (status AND enable); the host clears the status bit (W1C) to re-arm it. The
PGM queue has no host vector: programming is firmware-orchestrated (§6.7) and reported through MBOX.

## 5. Blocks

### 5.1 PCIe endpoint

A licensed Gen3 x4 controller and PHY (mature at 22 nm), with a 128-bit datapath at 250 MHz. The vendor is not chosen (D13); RTL
treats it as one inbound AXI master and one outbound AXI slave plus a small sideband set (link state, PERST#/FLR events, MSI-X request).
- **Inbound AXI master:** host TLPs that hit BAR0/BAR2 appear as AXI transactions on the crossbar.
- **Outbound AXI slave:** HDMA and CPU accesses to `0x80_…` become MRd/MWr TLPs to host memory.
- Max payload 256 B, max read request 512 B, at least 32 outstanding non-posted tags.
- The controller's own DMA, if the IP has one, is not used. HDMA replaces it because the doorbell ring protocol and credit-aware
  programming modes below are not standard.

**Shell sideband (G19).** The RTL shell model is the two AXI ports plus these signals; a vendor wrapper maps the IP's
own names onto them. *Signal set and FLR auto-completion: P4-8 (user 2026-10-07).*

| Signal | Dir (shell view) | Width | Meaning / use | CDC (§3.3) |
|---|---|---:|---|---|
| `pcie_clk`, `perst_n` | in | 1, 1 | IP clock; PERST# pad (host-reset event) | C3 |
| `link_up` | in | 1 | Data-link up (DL_Active) | C2 |
| `ltssm_state` | in | 6 | LTSSM state, telemetry only | C2 |
| `link_speed`, `link_width` | in | 2, 3 | Negotiated Gen / lane count, telemetry only | C2 |
| `dl_down` | in | 1 pulse | DL_Down event (host-reset event) | C4 |
| `hot_reset` | in | 1 pulse | Hot reset received (host-reset event) | C4 |
| `flr_req` | in | 1 pulse | FLR of function 0 (host-reset event) | C4 |
| `flr_done` | out | 1 | Shell asserts after `POF` is `FENCED` with no owed beats, HDMA is quiesced and `pcie_app_rst` has pulsed; hardware completes FLR without firmware, well inside the 100 ms limit | C5 |
| `cfg_bme` | in | 1 | Bus Master Enable. While 0, HDMA issues no new outbound request (queues pause, nothing is dropped) and `POF` forwards nothing new | C2 |
| `cfg_mse` | in | 1 | Memory Space Enable, status only (the IP drops inbound TLPs itself) | C2 |
| `msix_en`, `msix_fn_mask` | in | 1, 1 | MSI-X enabled / function-masked; requests stay pending in the shell while either blocks | C2 |
| `msix_req`, `msix_vec`, `msix_ack` | out, out, in | 1, 4, 1 | 4-phase request of vector `msix_vec`; the IP applies per-vector mask/PBA and sends the MWr | C5 |
| `aer_cor`, `aer_nonfatal`, `aer_fatal` | in | 1 pulse each | AER events, counted in `PCIE_SHELL` and raised to the PLIC (§8) | C4 |
| `pcie_core_rst`, `pcie_app_rst` | out | 1, 1 | CRG resets (§3.2) | C6 |
| APB DBI/PHY port | APB slave | 32 | APB-PCIE + 0x10_0000 / 0x20_0000 (§4.2) | C7 |

**Host-reset event** (§3): PERST# assert, DL_Down (link failure, hot reset received, link disable) or FLR. ASPM L0s/L1 entry or
exit, Recovery that returns to L0 without DL_Down, and speed/width changes are **not** events: no TLP is lost in those.

**`POF` (PCIe outbound fence)**, `sys_clk`, between crossbar slave S6 and the controller's outbound AXI slave. It is an AXI
slave upstream and obeys every AXI handshake rule.

| State | Behaviour |
|---|---|
| `PASS` (normal) | Forwards AR/AW/W/R/B unchanged. Keeps per-ID ordered state for every accepted burst: reads → R beats still owed; writes → AW accepted, W beats still owed, B owed |
| `FENCED` (host-reset event) | Drop controller responses; complete accepted AXI bursts with SLVERR, then request app reset (rules below) |
| Exit `FENCED` → `PASS` | Only after the app reset has been asserted **and** released (controller holds no outbound state) **and** firmware clears `POF.FENCE` |

- `FENCED` (entered on a host-reset event): Stops forwarding in both directions and **drops every response
  from the controller**. Finishes each accepted read with `SLVERR` R beats for only the unreturned beats,
  through `RLAST`. For each accepted write it accepts and discards the remaining W beats and sends B =
  `SLVERR` only after `WLAST` is accepted (never on AW alone). New requests: read → full-length `SLVERR` R
  burst ending in `RLAST`; write → absorb W through `WLAST`, then B = `SLVERR`. Per-ID order holds: error
  responses for an ID go out in that ID's acceptance order, after any response already in progress for it.
  Requests `rst_ctrl` to assert the controller's AXI-side (app) reset (PERST# already resets it)


- Why a fence block: the controller IP's behaviour on outstanding AXI requests at DL_Down/FLR is not specified in this study.
  `POF` ends every burst itself, and because the controller is reset before traffic resumes, no late response can alias a
  reused AXI ID.
- Status: `POF.FENCE` (sticky, set on entry, firmware clears), cause bits {PERST, DL_DOWN, HOT_RESET, FLR, WDT} (WDT: §3.2 W1, with the inbound gate `IN_GATE`; the controller is not reset, so `FENCE` clears only after `wdt_rst` release and once the controller has returned a response for every burst `POF` terminated; late responses are absorbed by `POF`, so none aliases a reused AXI ID), count of bursts terminated
  (`pcie_shell` block, APB-PCIE + 0x0).

### 5.2 HDMA (host DMA engine)

The only bulk mover between host memory and the chip. All queues share one 128b AXI master port.

| Queue | Direction | Function |
|---|---|---|
| ING | host → HUB ingress | One ingress ring shared by all visit slots. Fetches the 32 B micro-batch header and the slot-sized token records into a reserved bank; validates the header before publishing readiness |
| EGR | HUB egress → host | One egress ring shared by all visit slots. Writes BF16 output, or register-selected BF16/FP32 EP partial output, as bounded column-range segments; publishes completion only after the final segment |
| PGM | host → PGM apertures | Credit-aware round-robin chunks, at most 8 in flight; stop/cancel rules below |

- PGM: 64-entry stream table {host_addr, bytes_left} (byte layout §5.2.4). It round-robins over areas with `pgm_avail[a]` >
  in-flight, fetches chunks of min(2 KiB, bytes_left) and writes each chunk to aperture a. At most 8 chunks in
  flight. **Admitted-chunk count:** +1 when a chunk's first MRd is issued, −1 when that chunk's last aperture
  write gets its B response or the chunk is dropped after a read error; exported to the PGM hub (total and per
  area). Under `STOP_ADMIT` it fetches no new descriptor and issues no new MRd; `CANCEL[a]` (abort A1, §6.8)
  also clears area a's table entry


**Step/visit contract (data_bus.md §8).** An ingress descriptor names {host input address, input length,
layer slot, step ID, output destination, output capacity, queue epoch}. Input length is `32 + n_tokens × RECORD_BYTES`.
The 32 B header carries the same layer slot and step ID, token count, per-token output length, record length, entry count,
logical layer, visit kind and shared-token mask. HDMA copies this header to bank control registers, outside the record SRAM.
It rejects a descriptor/header mismatch before issuing a pass.

The ING_READY doorbell names {bank, layer slot, step ID, `HD_TAG`} (§5.2.5); it publishes only a fully fetched and validated micro-batch.
Egress has two reserved descriptor entries, one per live y bank. The common field list is {layer slot, logical
layer, visit kind, step ID, destination, token offset, total output length, output format, segment index,
local column start/count, segment offset/length, queue epoch}. Before a y bank is released, egress copies
these fields into independent descriptor state.
That state lives through DMA completion. A new step waits for a free descriptor entry before it owns an output bank. Segment-free doorbells carry the reserved descriptor/segment tag, so a reused bank
cannot free a previous step's segment. The completion names {layer slot, step ID, total bytes, queue epoch, status}.
Byte encodings: §5.2.1–5.2.5; the hub-side descriptor entry keeps an `HD_TAG` and offsets instead of the host address (§5.2.5).

Output length is `n_tokens × OUTPUT_TOKEN_BYTES`; output capacity must cover it. For a normal one-chip visit,
`OUTPUT_TOKEN_BYTES = 2 × H`. For an EP partial visit it is `H × (2 or 4)`, selected by `PARTIAL_Y_FMT`.
Neither a format switch nor a layer switch may change an outstanding descriptor. Priority: EGR > ING > PGM.
The mode interlock (§5.5) means PGM never runs at the same time as ING/EGR.

**Host-reset event (§5.1).** HDMA:
1. stops issuing new requests on every queue;
2. waits until every outstanding request has completed. `POF` guarantees that each one does, some with `SLVERR`. Read data
   that returns with `SLVERR` is discarded; posted writes still queued in the controller are treated as lost;
3. clears every queue enable and the ring base/head/tail state, increments `QUEUE_EPOCH` (carried in every completion record,
   so the driver can detect stale records), sets `LINK_LOST` and raises an IRQ.

Queues restart only after the driver re-enumerates, rewrites ring state and re-enables them. Firmware and the CPU survive and
run the **coordinated abort**:
- `RUN`: the sequencer stops issuing, then `sw_rst core` (clears hub ingress/egress state, x FIFOs and tile `V` bits; the
  in-flight step is discarded).
- `PGM`: the abort sequence A1–A5 for all areas (§6.8), then `sw_rst core` if needed. Firmware restarts the affected areas from
  their start (or from the last `SCAN`-verified region).

#### 5.2.1 Ring pair layout (G13)

*Ring protocol: P4-9 (user 2026-10-07), changed by C3: the tail doorbell is required and HDMA never polls the ring. In-order
completion, no completion-head doorbell, HDMA-assigned bank and 39-bit host addresses are accepted as written.*

| Item | Contract |
|---|---|
| Rings | One **ING ring** (submission: 64 B descriptors, host → chip) and one **EGR ring** (completion: 32 B records, chip → host), both in pinned host memory. `N = 2^RING_SIZE_LOG2` entries each, `RING_SIZE_LOG2` = 4…12 (16–4096). Bases 4 KiB aligned |
| Host addresses | Every host address (ring bases, `in_addr`, `out_addr`) is < 2^39 (driver DMA mask 39 b). Firmware programs one outbound ATU window: AXI `0x80_0000_0000 + x` → host `x`. An address ≥ 2^39 → `BAD_DESC` |
| Producer | The host CPU (driver) writes descriptor bytes 0x00–0x3E, then (after a store fence) byte 0x3F with the phase bit, for one or more descriptors, then writes `HOSTREG.ING_TAIL_DB` = new producer index once for the batch. The GPU only produces the input data in host memory; the driver rings the doorbell after the GPU result is there (the RTX 5090 cannot write BAR0, no P2P) |
| Discovery | **Doorbell only** (C3): HDMA fetches only while `ING_HEAD` ≠ `ING_TAIL_DB`, never past the doorbell tail, and issues no speculative ring reads. The phase bit of each fetched descriptor is still checked (mismatch → `RING_ERR`). A tail outside the ring (≥ N) → `RING_ERR` |
| Phase | Expected phase starts at 1 after `RING_CTRL.ENABLE` and toggles each time `ING_HEAD` wraps. HDMA writes EGR records with phase 1 on the first pass and toggles on each wrap of `EGR_TAIL`. The driver zeroes both rings before enabling |
| Consumption | HDMA reads one descriptor at a time (64 B MRd), advances `ING_HEAD`, and never writes the ING ring |
| Completion order | Exactly one EGR record per consumed descriptor, written **in ING order** (rejects wait behind earlier steps). Record i therefore describes descriptor i; `sq_head` in the record returns ING slots to the producer |
| EGR flow control | No completion-head doorbell. Both rings have N entries and the producer reuses ING slot i only after consuming EGR record i, so the EGR ring cannot overflow |
| Write order | All output MWr of a step get their AXI B responses before HDMA issues that step's EGR record (one 32 B, 32 B-aligned write; same AXI ID, PCIe posted ordering). The phase byte is the record's last byte; the consumer reads the phase, fences, then reads the record |
| Arm / disarm | `RING_CTRL.ENABLE` 0→1 clears `ING_HEAD`, `EGR_TAIL` and the phase state. A host-reset event disarms the pair (§5.2 host-reset), increments `QUEUE_EPOCH` and requires re-arming |

#### 5.2.2 ING descriptor (64 B, little-endian)

| Byte | Field | Width | Rule |
|---:|---|---:|---|
| 0x00 | `in_addr` | 64 b | Host address of the 32 B micro-batch header; records follow. 64 B aligned |
| 0x08 | `in_len` | 32 b | `32 + n_tokens × RECORD_BYTES` (checked against the header, data_bus §8.1) |
| 0x0C | `step_id` | 32 b | Must equal header `step_id` |
| 0x10 | `out_addr` | 64 b | Output destination; 64 B aligned |
| 0x18 | `out_cap` | 32 b | Output capacity in bytes; must cover `n_tokens × OUTPUT_TOKEN_BYTES` |
| 0x1C | `queue_epoch` | 32 b | Must equal `QUEUE_EPOCH`; else reject `STALE_EPOCH` |
| 0x20 | `user_tag` | 32 b | Opaque; echoed in the EGR record |
| 0x24 | `layer_slot` | 8 b | Bit 7 zero; must equal header `layer_slot` |
| 0x25 | `opcode` | 8 b | 0x01 = STEP; any other value → `BAD_DESC` |
| 0x26 | `flags` | 8 b | Bit 0 `IRQ` (raise MSI-X vector 0 on completion); bits 7:1 zero |
| 0x27 | reserved | 8 b | Zero |
| 0x28–0x3E | reserved | 23 B | Zero; nonzero → `BAD_DESC` |
| 0x3F | `phase` | 8 b | Bit 0 = phase; bits 7:1 zero |

The ingress bank is not a descriptor field: HDMA assigns the next free bank (§5.2.5).

#### 5.2.3 EGR completion record (32 B, little-endian)

| Byte | Field | Width | Meaning |
|---:|---|---:|---|
| 0x00 | `step_id` | 32 b | From the descriptor |
| 0x04 | `total_bytes` | 32 b | Output bytes written (`n_tokens × OUTPUT_TOKEN_BYTES`); 0 on reject |
| 0x08 | `queue_epoch` | 32 b | `QUEUE_EPOCH` when the descriptor was consumed |
| 0x0C | `user_tag` | 32 b | From the descriptor |
| 0x10 | `sq_index` | 16 b | ING index of this descriptor |
| 0x12 | `sq_head` | 16 b | `ING_HEAD` after consuming it |
| 0x14 | `logical_layer` | 16 b | From the header; 0 if rejected before the header was read |
| 0x16 | `layer_slot` | 8 b | From the descriptor |
| 0x17 | `visit_kind` | 8 b | From the header (ordinary 0, routed 1, shared 2, dense 3); 0xFF if not read |
| 0x18 | `status` | 8 b | Code table below |
| 0x19 | `detail` | 8 b | Sub-code: first failing check index or field (status-specific); 0 on OK |
| 0x1A | reserved | 16 b | Zero |
| 0x1C–0x1E | reserved | 3 B | Zero |
| 0x1F | `phase` | 8 b | Bit 0 = phase; bits 7:1 zero |

| `status` | Name | Detected by | Meaning |
|---:|---|---|---|
| 0x00 | `OK` | — | Output complete |
| 0x01 | `BAD_DESC` | HDMA | Opcode, reserved bytes, alignment or address ≥ 2^39 |
| 0x02 | `STALE_EPOCH` | HDMA | `queue_epoch` ≠ `QUEUE_EPOCH` |
| 0x03 | `IN_READ_ERR` | HDMA | Input read returned `SLVERR`/`DECERR` |
| 0x04 | `STEP_HEADER` | HDMA | Descriptor/header mismatch: layer slot, step ID or `in_len` |
| 0x05 | `NOT_RUN` | Hub | MODE ≠ RUN or TABLE_VALID = 0 (data_bus §8.1 check 1) |
| 0x06 | `LAYER_SLOT` | Hub | Slot ≥ LAYER_SLOTS or invalid slot/class |
| 0x07 | `RECORD_CONFIG` | Hub | Header version/flags/record length |
| 0x08 | `BATCH_LIMIT` | Hub | `n_tokens` outside 1..B_MAX |
| 0x09 | `OUTPUT_LENGTH` | Hub | Output bytes/token or `out_cap` too small |
| 0x0A | `EP_PREP` | Hub | EP preparation failure (§5.6.2) |
| 0x0B | `SHARED_OWNER` | Hub | Shared-token mask violates M14 |
| 0x0C | `OUT_WRITE_ERR` | HDMA | An output write returned an AXI error; output incomplete |
| 0x0D | `ABORTED` | HDMA | Step discarded by a firmware abort while the link stayed up |
| 0x0E–0xFF | — | — | Reserved |

Hub codes 0x05–0x0B follow the admission priority of data_bus §8.1; the hub reports the first failing check.

#### 5.2.4 PGM stream table (firmware-owned)

The PGM queue has no host ring: firmware fills the stream table from the validated region stream table (§6.7 step 4).
64 entries at HDMA (APB-DP + 0x1000) + 0x400, 16 B stride, one per area a:

| Byte | Field | Width | Access | Rule |
|---:|---|---:|---|---|
| +0x0 | `host_addr[31:0]` | 32 b | RW | 128 B aligned (bits 6:0 read 0) |
| +0x4 | `host_addr[63:32]` | 32 b | RW | Bits 31:7 must be zero (address < 2^39) |
| +0x8 | `bytes_left` | 32 b | RW / HW | Multiple of 128 B; equals PGM hub `STREAM_LEN[a]`; decremented by each chunk's length when its last write gets B |
| +0xC | `ctrl` | 32 b | mixed | Bit 0 `VALID` (RW), 1 `ACTIVE` (RO), 2 `DONE` (RO), 3 `ERR` (RO), 4 `CANCELLED` (RO); 31:5 zero |

- Writing an entry clears its DONE/ERR/CANCELLED. With `HDMA.CTRL.PGM_EN` = 1 the queue round-robins over entries with
  `VALID` and `bytes_left` > 0 (chunk rules above). `DONE` sets when `bytes_left` reaches 0; when every `VALID` entry is
  `DONE`, `IRQ_STATUS.PGM_DONE` sets. A read error sets `ERR`, stops that entry and sets `PGM_ERR`; `CANCEL[a]` sets
  `CANCELLED` and clears `VALID`.
- Completion is the per-entry bits (bitmaps `PGM_DONE`/`PGM_ERR` mirror them); there is no completion record. The doorbell is
  `PGM_EN` itself.

#### 5.2.5 HDMA ↔ hub interface (HUB doorbell page and `hub2hdma`)

*The tag scheme and the single ordered `hub2hdma` FIFO: P4-10 (user 2026-10-07).* HDMA keeps a 4-entry
**step tag table** (`HD_TAG` 0–3) with the host fields {`step_id`, `layer_slot`, `user_tag`, `sq_index`, `out_addr`, `out_cap`,
`queue_epoch`, `logical_layer`, `visit_kind`}. The hub never holds a host address: it carries `HD_TAG` and byte offsets.
Tags are allocated in ING order, so EGR records are written in tag-allocation order. Up to 4 steps are live (2 ingress banks + 2
egress descriptor entries).

Ingress flow: HDMA owns bank b from reset or its last release; it writes the 32 B header into `BANK[b].HEADER` and the records
into the ingress buffer at bank b, checks descriptor vs header, writes `BANK[b]` fields, then writes `BANK[b].ING_READY`. On a
HDMA-detected mismatch it skips `ING_READY` and queues a reject record; the bank stays owned by HDMA.

HUB doorbell page (AXI `0x00_2018_0000`, S3, 32-bit registers; only M1 may write, others get `SLVERR`; block `hub_db`):

| Offset | Register | Fields |
|---:|---|---|
| 0x000 + b × 0x80 | `BANK[b].HEADER[0..7]` | 32 B micro-batch header copy (data_bus §8.1) |
| +0x20 | `BANK[b].STEP_ID` | `step_id[31:0]` |
| +0x24 | `BANK[b].INFO` | `layer_slot[6:0]`, `hd_tag[9:8]`, `sq_index[31:16]` |
| +0x28 | `BANK[b].IN_LEN` | `in_len[31:0]` |
| +0x2C | `BANK[b].OUT_CAP` | `out_cap[31:0]` |
| +0x30 | `BANK[b].EPOCH` | `queue_epoch[31:0]` |
| +0x40 | `BANK[b].ING_READY` (WO) | `layer_slot[6:0]`, `bank[8]`, `hd_tag[13:12]`, `step_id[15:0]` at [31:16]. Hub checks it against `BANK[b]`; mismatch → hub ingress protocol error (fatal, §8) |
| 0x100 + e × 0x10 | `EGR_SEG_FREE[e]` (WO), e = egress descriptor entry 0/1 | `seg[1:0]`, `buf[4]`, `hd_tag[9:8]`, `step_id[15:0]` at [31:16]; the hub frees the segment only if the tag matches entry e |
| 0x200 | `DB_STATUS` (RO) | `bank_owned_by_hdma[1:0]`, `egr_entry_busy[5:4]`, `proto_err[8]` |

Hub → HDMA (core → sys):

| Signal | Width | Meaning |
|---|---:|---|
| `ing_bank_release[1:0]` | 2 toggles | Bank b returns to HDMA (consumed by the last GU of its step, or rejected by admission) (C11) |
| `hub2hdma` FIFO | 72 b entries | One ordered FIFO (C10). `type[1:0]` at [71:70]: 0 `EGR_PIECE`, 1 `STEP_DONE`, 2 `STEP_REJECT` |

| `type` | Payload bits (LSB first) |
|---|---|
| `EGR_PIECE` | `hd_tag[1:0]`, `entry[2]`, `seg[4:3]`, `buf[5]`, `src_off[19:6]` (egress-buffer byte offset), `len[33:20]` (bytes, 1–10,240), `dst_off[65:34]` (offset from `out_addr`), `last_in_seg[66]`, `last_of_step[67]`, [69:68] zero |
| `STEP_DONE` | `hd_tag[1:0]`, `total_bytes[33:2]`, [69:34] zero |
| `STEP_REJECT` | `hd_tag[1:0]`, `status[9:2]` (0x05–0x0B), `detail[17:10]`, [69:18] zero |

HDMA checks `dst_off + len ≤ out_cap` (else `OUT_WRITE_ERR`, fatal to that step only), reads the piece from the egress
buffer through S3, writes it to `out_addr + dst_off`, and after the B responses of every piece with `last_in_seg` writes
`EGR_SEG_FREE`. `STEP_DONE` is pushed after the step's last piece, so HDMA writes the EGR record only after all of that
step's pieces have their B responses.

#### 5.2.6 HDMA control and status (firmware)

Register map: `hdma` (APB-DP + 0x1000). Names agreed with `docs/firmware_arch.md`:

| Register / field | Contract |
|---|---|
| `HDMA.CTRL.ING_STOP` (reset 1) | 1: stop admitting new ING descriptors (no new descriptor read). A descriptor already read completes its input fetch and `ING_READY` (or reject record). Queued descriptors stay in the host ring; nothing is lost |
| `HDMA.STATUS.ING_IDLE` | No descriptor read or input read outstanding, no bank fill in progress, no ING reject record pending |
| `HDMA.STATUS.EGR_IDLE` | Tag table empty: no egress piece pending or outstanding, no EGR record pending |
| `HDMA.STATUS.PGM_IDLE` | Admitted-chunk count = 0 and no PGM read or aperture write outstanding |
| `HDMA.CTRL.PGM_EN` | Starts/stops the PGM round-robin (§5.2.4). Ignored in `RUN` (PGM frozen) |

Firmware sets `ING_STOP` before any mode change out of `RUN` and clears it after entering `RUN` (§6.7 step 2, §7;
sequence in `docs/firmware_arch.md`). The host sees the state in `HOSTREG.RING_STATUS.FW_STOP`.

### 5.3 RISC-V management subsystem

- **Core:** RV32IMAC plus Zicsr/Zifencei, M and U modes, PMP, single-issue in-order, on `sys_clk`. Open-source (CV32E40P/Ibex class)
  or home-grown (D14). No MMU and no caches: code and data run from TCM.
- **Memory:** ITCM 128 KiB, DTCM 128 KiB, boot ROM 16 KiB.
- **Interrupts and debug:** CLINT (`mtime` from `ref_clk`, 25 MHz) and PLIC with 64 sources (source table §8), both on APB-SYS
  (§4.2; *P4-6, user 2026-10-07*); RISC-V debug module (0.13.2) on JTAG with system-bus access (M3). Reset vector: boot ROM `0x0000_0000`.
- **Role:** boot and bring-up, clocks and PCIe setup, RRAM programming orchestration and verify, visit/class table and EP-map restore,
  error handling, telemetry (PVT, counters), host mailbox. **It is never on the token data path.**

### 5.4 MBOX

16 KiB SRAM shared by host and firmware, plus doorbell registers on APB-DP + 0x3000 (`mbox`). SRAM layout and protocol:
`docs/firmware_arch.md` §5.1–§5.2.
- `H2F_DB` (32 b, the request SEQ): the host writes `HOSTREG_FW.H2F_DB`, the same flops as `MBOX.H2F_DB`. If
  `H2F_STATUS.PENDING` = 0 the value latches and PENDING (a level to PLIC source 8) sets; if PENDING = 1 the write is ignored and
  `OVERRUN` sets (PLIC source 9). One request is outstanding; firmware clears PENDING with `MBOX.H2F_ACK` after copying it.
- `F2H_DB` (8 cause bits: RESP, EVENT, STATE, BOOT, ERROR, 3 spare): a firmware write ORs into `F2H_STATUS`; the host clears bits
  by W1C. One MSI-X (vector 3, §4.4) per 0→1 transition, and one more after a host clear that leaves bits set.

### 5.5 System peripherals (APB-SYS)

| Block | Function |
|---|---|
| SYSCTRL | Chip ID, revision, boot straps (`STRAP.BOOT_SRC[1:0]`, §7), `HOSTWIN_BASE` (§4.3), chip mode (`RUN` / `PGM` / `TEST`; reset value `PGM`), `PGM_STOP` (start/release of the programming stop FSM in the PGM hub, §6.8), read-only mirrors of `PGM_STOPPED` and `pgm_unsafe`, scratch registers. Mode interlock: see the table below |
| CRG | PLL control and lock status, dividers, clock gates, per-domain soft resets |
| PVT | Temperature and voltage monitors. A thermal alarm interrupts the CPU; a thermal trip lowers `core_clk` in hardware |
| OTP/eFuse | Chip serial, trims, RRAM repair info if the RRAM team needs it |
| UART, I2C (SMBus), GPIO | Console, board management, straps and LEDs |
| TIMER | Two 32-bit down-counters on `apb_clk` with prescaler |
| SYSCTRL_FW | Firmware status, boot stage, reset cause, boot control (APB-SYS + 0x1000; `docs/firmware_arch.md`) |
| WDT | Watchdog on `ref_clk` (APB-SYS + 0x7000; `docs/firmware_arch.md` §8.2) |
| QSPI | Dedicated boot-flash controller (§5.8) |
| CLINT, PLIC | RISC-V timer/software interrupt and external interrupt controller (§5.3, §8) |

All register offsets, fields and reset values: `docs/regmap.md` (generated from `spec/regs/`).

**Mode interlock (v0.2).** `PGM_STOPPED` and `pgm_unsafe` are defined in §6.8; `pgm_unsafe` is a SYNC wire (data_bus.md §5).

**Stopped PGM** means `MODE=PGM AND stop_fsm=PGM_STOPPED`. The FSM also holds
`PGM_STOPPED` during RUN; that state alone does not permit configuration writes.

| Mode / transition | Hardware rule | Why |
|---|---|---|
| `PGM` | ING/EGR off; SCAN only while stopped and safe, with read-port reservation | No area is read while it is (or may still be) programming, including the last page's macro-busy time |
| `RUN` | TABLE_VALID required; configuration read-only; PGM stays frozen | Inference uses one frozen configuration |
| Out of `PGM` (to `RUN` or `TEST`); any → `RUN` | Leaving `PGM` requires `PGM_STOPPED`; entering `RUN` requires the `RUN` entry condition. Otherwise the `MODE` write is ignored and `MODE_ERR` is set | Stop protocol is the only way programming ends (§6.8) |
| `RUN` → `PGM` | Drain inference first; start stopped and clear TABLE_VALID/masks | Configuration is separate from inference |
| `TEST` | Explicit override: the stop FSM is bypassed and all interlocks are removed; firmware or the tester is responsible | Bring-up, DFT, debug |

- `PGM`: Only SCAN passes are accepted; its reservation/THAW interlock is in §6.5.
- `RUN`: Entry requires `PGM_STOPPED`, `pgm_unsafe` = 0, sequencer + HDMA idle, and `TABLE_VALID` (§6.7a).
  Configuration write locks follow §5.6.3. STOP_ADMIT and PGM_FREEZE remain held: PGM apertures return
  SLVERR, HDMA PGM and rpgm starts are disabled; THAW is refused
- `RUN` → `PGM`: Accepted only after queued visits, passes, h/y banks, egress descriptors and HDMA ING/EGR
  have drained. Configuration entry follows §5.6.3; firmware thaws explicitly for programming.


Configuration validation and write locks follow §5.6.3. Runtime CTX0/1 loads
copy the frozen table (§5.6.1); they are not reconfiguration.

### 5.6 Hub, tree and tiles

These are as specified in `docs/data_bus.md` v0.12. The hub holds the full visit table and EP-map recipes.
Tiles hold two CTRL-loaded execution contexts (`CTX0/1`), not a full table per tile. Each CMD latches
{context, layer slot, class, geometry, format, virtual-expert index, first/last virtual flags, h/y bank, token slots}.
Pass state and bank state copy the fields they still need before a context is reused.

- **Hub AXI port** (S3): HDMA writes ingress banks and reads egress segments. The ING_READY doorbell is on this same AXI port
  (`0x2018_0000`); it is not an APB or CPU action.
- **Broadcast arbiter:** CMD > H > CTRL > X > PGM.
- **Tile additions:** rpgm (§6.4), CRC32C on read data for SCAN, and optional per-tile 32-entry read-row remap. Remap adds one
  cycle when enabled.

### 5.6.1 Visit table and execution contexts

| Register/state | Contract | Reason |
|---|---|---|
| `LAYER_SLOTS` | M15: active depth 64/128, reset 64; hardware 128 slots. M20: writable only in stopped PGM after inference drains | Customer-selectable depth |
| `SLOT_VALID[128]` | Installed validated prefix; hardware sets it during stopped-PGM validation | No runtime per-slot reconfiguration |
| `TABLE_VALID` | Reset/entry to PGM clears it. Full validation in stopped PGM sets it once before RUN (§6.7a) | One immutable configuration for inference |
| `PARTIAL_Y_FMT` | M13: per visit 0=BF16 reset, 1=FP32, EP only; GPU reduction FP32. M20: stopped-PGM-only write | Independent of VACC_FP32 |
| `CTX0/1` | Two tile register contexts loaded by CTRL. Reuse only after all pending CMDs have latched and pass/bank state has copied its needed fields | Supports overlapping visits without 128 complete tile tables |

A slot is a **visit**. Ordinary MoE enables routed and optional shared with
one common H; dense enables only dense. M12 uses separate routed/shared slots
with independent records, outputs and B_max (data_bus §8.1). Each region is
programmed once; GPU projections, RMSNorm and combine remain outside the chip.

Each APB slot reserves a 256 B stride. Hardware stores a packed 32 B header
and at most two 64 B enabled class records (160 B/slot). APB exposes the header
inside a 64 B window; its upper 32 B and the third class window are reserved
zero, without RF allocation (§5.6.3). Physical area is unmeasured.

| Slot fields | Meaning |
|---|---|
| `LOGICAL_LAYER`, `VISIT_KIND`, `CLASS_MASK`, `GENERATION` | Layer identity, ordinary/routed/shared/dense visit, enabled classes, installed version |
| `TOPK`, `N_SHARED`, `SHARED_GATE_EN`, `N_GLOBAL` | Routing/header contract; N_GLOBAL derives from routed N_LOCAL or the referenced EP map, as defined below |
| `HEADER_BYTES`, `RECORD_BYTES`, `OUTPUT_TOKEN_BYTES`, `B_MAX` | Routing header = 32/64/96 B; record = H + ceil(H/32) + header; hub 64 B rotator handles packed record starts; lengths and buffer limit checked at admission |
| `EP_MAP_ID`, `REGION_FIRST`, `EP_PARTIAL`, `PARTIAL_Y_FMT` | EP mapping and directory references; partial output policy |

| Per-class fields (64 B) | Layout |
|---|---|
| Geometry (8 B) | H, H_KB, H_COLS, I_V: four u16 values; H_KB = ceil(H/32), H_COLS = ceil(H/64) |
| Format/mode (4 B) | WFMT[2:0], SFMT[4:3], SBLK_128[5], BIAS_EN[6], WPLACE[7] (0=h, 1=y), VACC_FP32[8]; remaining bits zero |
| Expansion/count (4 B) | VSPLIT and N_LOCAL: two u16 values |
| Addresses/counts (16 B) | RRAM_BASE, EXPERT_STRIDE, BIAS_OFFSET, CLASS_WORDS: four u32 word counts/offsets; word = 128 B |
| Activation (32 B) | Eight FP32 values: alpha, g_lo, g_hi, u_lo, u_hi, u_off, beta_g, beta_u; beta = 0 bypasses softclip |

N_GLOBAL has no separate serialized/APB field. Non-EP uses the routed class's
`Expansion/count.N_LOCAL`. EP uses
`max(global_first + (count−1)×global_stride)+1` over its referenced map's recipes
(§5.6.2), with exact coverage of `[0,N_GLOBAL)` and `1 <= N_GLOBAL <= 1024`.
The image builder checks this coverage against the model's routed expert count;
firmware derives the installed range from these persisted fields. Dense/shared-only
visits have no routed IDs or dedup work.

WFMT enum order is fp4, fp8, fp8-f32, fp8-bf16, int4, bf16. SFMT is UE8M0, BF16, FP32, none.
Only the six matching tuples in §6.2a are legal. B_max is the minimum of 64, the two-bank y capacity and the single-bank
ingress record capacity (model_support §5.8). FP32 partials use the same FP32 y SRAM; egress segments are smaller in columns.
A class with bias stores down bias only in virtual expert 0; later virtual experts store zero down bias.

The two tile execution contexts use byte offsets CTX0 = `0x100`, CTX1 = `0x180` in the tile-register window.
Each reserved 128 B context window has the 64 B class record at +`0x00`..+`0x3F` and `CTX_VISIT_MODE` at +`0x40`:
bit 0 EP_PARTIAL, bit 1 PARTIAL_Y_FMT, other bits zero. Legal values are
0/1/3 (ordinary BF16/EP BF16/EP FP32); value 2 is rejected. Persistent visit
EP flag bit 1 maps to CTX bit 0 and PARTIAL_Y_FMT flag bit 2 maps to CTX bit 1.
SHARED_GATE_EN flag bit 0 is not copied. Offsets +`0x44`..+`0x7F` are reserved zero. The mode word is
synthesized from the visit's common configuration; it does not enlarge the persistent 64 B class record.
The hub context-loader produces CTRL directly on core_clk, separate from the APB→CTRL bridge. Loader tags are
0x80–0xEF; APB tags are 0x00–0x7F. One loader read is outstanding at a time; its tag is reused only after all
64 source IDs reply. STATUS demux routes register replies by this partition. APB CTX writes during RUN are
refused; runtime loader copies from the frozen hub table are legal (M20).
The hub sends 17 ordered CTRL writes, then reads the mode word and checks all 64 STATUS acknowledgements before
issuing a dependent command (data_bus §4.5, M17). The first GU's STEP_BEGIN captures
pass metadata while an old y bank may still be owned. The first D CMD for a new owner is withheld until hub capture
releases that bank (capture fence, data_bus §4.2); its receipt latches the step/visit, output mode and geometry into the tile bank. Commands explicitly
carry step_id[32]. Context reuse cannot change any previously latched pass/h/y or reserved egress fields.

### 5.6.2 EP-map contract

EP maps describe **global real expert IDs**, before virtual expansion. Each 16 B recipe contains eight u16 fields:
{map ID, global first, count, global stride, owner chip, local first, local stride, flags}. For 0 <= j < count,
`global_id = global_first + j × global_stride` maps to `{owner_chip, local_first + j × local_stride}`.
Both strides are positive powers of two (M23). Mask and shift recover the range
index and local ID; stride 1 supports balanced contiguous partitions at any
legal chip count. Count = 1 represents an explicit exception. Flags are zero in
schema v1; unused map ID is 0xFFFF. Recipes are disjoint and cover the slot's range.
A non-EP slot maps IDs by identity without a recipe match cycle.

M21 bounds all installed maps to MAX_RECIPES=64. M23/U10 stores those 16 B
recipes in **1024 B of flops** and compares all active entries in parallel.
Mask/shift arithmetic produces one registered owner/local result per distinct
global ID in one core cycle. Zero or multiple matches fault; a remote match is
**not here** for local dispatch. VSPLIT expansion reuses the result and adds
the virtual index times `EXPERT_STRIDE`.

Each of two step contexts has a 1024-entry direct-index dedup table: 1024 valid
bits in flops and 1024 × 10-bit worklist indices in RF (1408 B/context). Check
`0 <= global_id < N_GLOBAL <= 1024` before indexing. The valid bitmap clears
in one edge; one ranked routed occurrence updates the table each following
cycle, with forwarding for consecutive equal IDs. Count duplicates and remote
IDs; exclude padding and scalar gates. A new ID allocates a worklist entry;
an existing ID updates that entry's token mask. This one-occurrence/cycle
controller throughput is a stated engineering assumption.

For N valid ranked routed occurrences and U distinct IDs, charge `1+N+U`
cycles for EP or `1+N` for non-EP. N=0 dense/shared-only steps bypass preparation.
Preparation begins after validated ING_READY. Each new ID requires a free
worklist entry. Models charge full preparation once for a ready normalized
worklist, with no prior-visit overlap. First GU waits for completion.

M14 replicates ordinary shared weights on every EP chip. The shared computation runs once per token, on
`owner_chip` of the **first ranked routed expert**. Every dispatched record retains the complete ranked global header;
filtering local routed work does not remove the rank-0 ID. The header's shared-token mask must match that owner rule.
With a shared scalar gate, its BF16 lane weight uses the normal shared entry. Without a gate, the shared lane weight is 1.
M12's separate shared visit is always-on and does not replicate its region on the routed chips.
M16 first minimizes chips, then busiest-chip service, then class changes
(between-visit/layer-kind transitions in variable contiguous partitions).
Fewer changes reduce context reloads. A customer may instead select an explicit
chip budget or occupancy target. Packing does not change these registers.

The existing 16 KiB worklist is a shared 1024-entry pool. Each 16 B entry holds {global ID[16], local ID[16],
owner chip[16], flags[16], token mask[64]}. Current and lookahead steps share this finite pool. After the
bitmap clear, each newly distinct ID allocates one entry; U need not be known
before dedup starts. Local entries retire after their last pass; remote entries
retire after admission completes. A pool wait is a common hub preparation wait.
No extra SRAM or two full worklist caches are assumed.

If both UID sets cannot coexist, the hub finishes the prior visit's last D
and retires its entries before admitting the next GU. This common ordering
choice changes neither tile-local eligibility nor lockstep. The scheduler does
not autonomously simulate pool reservation timestamps or this pressure-dependent
ordering; it charges full preparation once the caller's worklist is ready.

### 5.6.3 Hub control RF and APB-DP sub-map (M21/M24)

| Hardware table | Capacity | Control RF data |
|---|---:|---:|
| Visit headers and two class records | 128 × (32 + 2×64 B) | 20,480 B |
| Directory bounds/header mirror | MAX_CLASS_REGIONS=177 × 24 B | 4248 B |
| Dedup worklist indices | 2 × 1024 × 10 bits | 2560 B |
| **Control RF total** | Fixed hardware allocation | **27,288 B** |

Control RF is separate from the fixed data SRAM subtotal (§9). Two fixed class
positions per slot allow direct slot addressing without a pool allocator.
The 177-region metadata limit leaves at least 79 of 256 class positions unused
and zero. Per-area expected CRCs stay in firmware DTCM and persistent metadata.
Each physical directory mirror is 24 B: region/slot u16 IDs, then five u32
fields {base, n_words, class, generation, flags}. Its APB view retains a 32 B
stride with the last 8 B reserved zero; firmware alone validates directory CRCs.

SLOT_VALID[128], RECIPE_VALID[64] and DIR_VALID[177] use 369 bits, rounded to
47 B of mask flops. The existing SCAN result bank is 256 B plus an 8 B valid
mask (U11). Recipes add 1024 B of flops; two dedup valid bitmaps add 256 B.
These named masks/data total **1591 B of flops**, excluding scalar control state
and tags. The 177-region bound follows legal two-class slot masks and the 64 KiB
metadata capacity. Reproduce RF/mask sizing with
`python3 model/metadata_check.py --hub-registers`.

All offsets below are relative to APB-DP base 0x4200_0000. Unlisted bytes are reserved and reads return zero;
writes set a register error. Tables, bounds and validation configuration are writable only in stopped PGM with
TABLE_VALID=0 (M20). Successful validation locks those windows until the next configuration entry. An explicit
MODE=PGM write, including PGM→PGM, starts a new configuration session only after
inference drains, stop_fsm=PGM_STOPPED and no SCAN reservation is held; otherwise
it is rejected with MODE_ERR. A successful write clears TABLE_VALID and all
validation masks. This closes the post-validation write window without runtime slot
reconfiguration.

| Offset | Window size | Contents |
|---|---:|---|
| 0x0000 | 4 KiB | HUB globals; individual offsets below |
| 0x1000 | 4 KiB | HDMA globals (`ING_STOP`, idle status, errors, IRQ) and the PGM stream table (§5.2.4, §5.2.6); ring-pair registers are in HOSTREG (§5.7) |
| 0x2000 | 4 KiB | PGM hub configuration, STREAM_LEN and stop/event registers |
| 0x3000 | 4 KiB | MBOX doorbells |
| 0x4000 | 4 KiB | SCAN globals below; 64 CRC32C values at +0x100 with 4 B stride |
| 0x10000 | 32 KiB | 128 APB slots, 256 B stride; two class windows +0x40/+0x80; +0xC0 reserved |
| 0x20000 | 1024 B | 64 flop-held EP recipes, 16 B stride; fields in §5.6.2 |
| 0x30000 | 5664 B | 177 directory header/bounds records, 32 B stride; no expected area CRCs |

SCAN-global offsets: +0x00/+0x04 valid bitmap (RO), +0x08 ALL_VALID IRQ/status
(W1C), +0x0C issued region ID (RO), +0x10 issued n_words (RO). Only one SCAN is
outstanding. Firmware reads and compares a complete bank before issuing another
SCAN, whose issue clears the previous valid bits and all-valid status.

| HUB-global offset | Field |
|---:|---|
| 0x00 / 0x04 | LAYER_SLOTS / TABLE_VALID (read-only) |
| 0x08 / 0x0C / 0x10 | Installed slot / region / recipe counts |
| 0x14 / 0x18 | VALIDATE command / validation status |
| 0x1C | Advertised words/area; bounds-validation capacity input |
| 0x20..0x2C | SLOT_VALID[128], read-only bitmap |
| 0x30..0x34 | RECIPE_VALID[64], read-only bitmap |
| 0x40..0x54 | DIR_VALID[177], read-only six u32 words; unused high bits zero |
| 0x58 | Sticky MODE_ERR / REG_ERR / CONFIG_LOCK / EP_MAP / bounds error status |

Firmware loads candidate directory headers while stopped. Structural validation
sets DIR_VALID for bounded, disjoint class regions outside metadata. SCAN needs
DIR_VALID for its selected class region, not TABLE_VALID. Entering a new
configuration session clears every valid mask. CONFIG_LOCK rejects configuration
writes after validation; writes during RUN set MODE_ERR. Reserved writes set
REG_ERR. TABLE_VALID has no direct software-write path.

VALIDATE checks table structure, bounds, classes and recipes first. Firmware
then validates metadata and SCAN results. The validation completion handshake
carries success/failure for the full §6.7a check set. It sets TABLE_VALID only
on success with sequencer, HDMA and PGM stopped. Failure records the first error
and leaves TABLE_VALID clear. IMAGE_CRC cannot be skipped.

| Slot-header APB offset | Packed fields |
|---:|---|
| +0x00 | logical layer[16], visit kind[8], CLASS_MASK[8] |
| +0x04 | TOPK[16], N_SHARED[16] |
| +0x08 | HEADER_BYTES[16], B_MAX[16] |
| +0x0C / +0x10 | RECORD_BYTES[32] / OUTPUT_TOKEN_BYTES[32] |
| +0x14 | EP_MAP_ID[16], flags[16] |
| +0x18 / +0x1C | generation[32] / REGION_FIRST[16], reserved[16] |
| +0x20..+0x3F | Reserved zero; no RF data allocation |
| +0x40..+0x7F / +0x80..+0xBF | First / second enabled 64 B class record |
| +0xC0..+0xFF | Reserved; no third class record |

Enabled records follow enum order. Ordinary mask 0x03 places
routed then shared; masks 0x01, 0x02 and 0x04 place only routed, shared and dense,
respectively. An unused class window reads zero. Flags retain §6.7a's bit map.

### 5.7 HOSTREG: host-visible driver registers (D15)

HOSTREG (`0x00_4300_0000`, 64 KiB, BAR0 offset 0) is an APB tap in `sys_clk` beside HDMA. It holds driver registers only:
ring/queue control and status and host-facing interrupt/fatal status. The firmware page `hostreg_fw` at HOSTREG +
0x0000–0x0FFF (`docs/firmware_arch.md`) holds firmware version/state/heartbeat, boot status, reset cause, the host side of
the MBOX doorbells (`H2F_DB`, the same flops as `MBOX.H2F_DB`) and `CPU_CTRL` {HOLD, RST, BOOT_HOST, KEY}. Chip configuration is never here. *Register set: P4-11 (user 2026-10-07).*

| HOSTREG offset | Register | Function |
|---:|---|---|
| 0x1000 | `HOSTREG_ID` (RO) | Chip ID, revision, HOSTREG layout version (1) |
| 0x1010 / 0x1014 | `HOST_IRQ_STATUS` (W1C) / `HOST_IRQ_EN` | Bits `CPL`, `ING_ERR`, `QUEUE`, `FATAL` → MSI-X vectors 0/1/2/4 (§4.4) |
| 0x1018 | `FATAL_CAUSE` (W1C) | Hardware fatal causes (§8); any bit sets `HOST_IRQ_STATUS.FATAL`. Reset only by `por_n`, so it survives `wdt_rst` |
| 0x1020 / 0x1024 | `RING_CTRL` / `RING_STATUS` (RO) | `ENABLE` / `ARMED`, `FW_STOP` (= `HDMA.CTRL.ING_STOP`), `LINK_LOST`, `RING_ERR`, `BME` |
| 0x1028 | `QUEUE_EPOCH` (RO) | Incremented on every host-reset event (§5.2), `SW_RST.HDMA` and `wdt_rst`; reset only by `por_n` |
| 0x102C | `RING_SIZE_LOG2` | 4…12, both rings (§5.2.1) |
| 0x1030 / 0x1034 | `ING_BASE_LO` / `_HI` | ING ring base (4 KiB aligned, < 2^39) |
| 0x1038 / 0x103C | `EGR_BASE_LO` / `_HI` | EGR ring base |
| 0x1040 | `ING_TAIL_DB` | Producer index doorbell, **required** (C3): the driver writes it for every submitted batch; HDMA fetches only up to it |
| 0x1044 / 0x1048 | `ING_HEAD` / `EGR_TAIL` (RO) | HDMA consumer index / next EGR record index |
| 0x1050 | `RING_ERR_INFO` (RO) | Ring error code and index |
| 0x1060 / 0x1064 | `STAT_STEPS` / `STAT_REJECTS` (RO) | Completed and rejected step counters (wrap) |

Ring registers are writable only while `RING_STATUS.ARMED` = 0, except `ING_TAIL_DB` and `HOST_IRQ_*`.

### 5.8 QSPI boot-flash controller (G17)

A dedicated controller (not GPIO bit-banging) on APB-SYS + 0xA000, engine in `sys_clk`; no AXI window and no XIP
(boot ROM and boot loader copy through the RX FIFO). *Controller structure, pins and straps: P4-12 (user 2026-10-07);
flash layout changed by C4 to single images.*

| Item | Contract | Parameter (default) |
|---|---|---|
| Pins | `QSPI_SCLK`, `QSPI_CS_N`, `QSPI_IO[3:0]` (o/oe/i; IO2 = WP#, IO3 = HOLD# driven high in x1/x2 mode), `QSPI_RST_N` (flash reset, low while `por_n` low, `wdt_rst` or `SW_RST.QSPI`) | — |
| Command engine | One command per `CMD.START`: opcode (x1/x4 lanes), 0/3/4 address bytes, 0–31 dummy cycles, data phase in/out on 1/2/4 lanes, `LEN` up to 16 MB−1. `CS_N` high between commands for ≥ `CS_IDLE` | — |
| FIFOs | TX 64 B, RX 64 B, 32-bit APB access; the engine stalls `SCLK` when RX is full or TX empty (no overrun) | — |
| CRC | Hardware CRC32C (same polynomial/initial value/final XOR as §6.7a) over all RX data bytes since `CRC_CLR` | — |
| Clock | `qspi_sclk = sys_clk / (2 · (QDIV + 1))`; mode 0 or 3; RX sample delay 0–3 `sys_clk` | Reset `QDIV` = 9 (25 MHz at 500 MHz `sys_clk`, 0.625 MHz on `ref_clk`) |
| Timeout | Per-command timeout counter in `sys_clk`; expiry ends the command (`CS_N` high), sets `STATUS.TIMEOUT` and IRQ | `QSPI_TO` reset 2^20 `sys_clk` cycles (≈ 2 ms) |
| Flash | Any SPI NOR that supports 0x66/0x99 soft reset, 0x9F JEDEC ID and 0x03 read with 3-byte address. Minimum size `FLASH_MIN` | 2 MB |

**Flash layout** (byte offsets; every image starts with the 64 B image header of `docs/firmware_arch.md` §3.2, P2-12,
CRC32C per §6.7a):

| Offset | Size | Content |
|---|---:|---|
| 0x00_0000 | 64 KiB | Boot loader (`BL_OFF`), one image. Updated only by JTAG/bring-up tools, never through MBOX (C5) |
| 0x01_0000 | 64 KiB | Reserved (kept free so the firmware offset is unchanged from v0.8) |
| 0x02_0000 | 512 KiB | Firmware (`FW_OFF`), one image. The MBOX firmware update CRC-checks the staged new image, then rewrites this region in place: sector erase, page program, and a read-back verify through the controller's CRC engine (`QSPI.CRC`) (C5, `docs/firmware_arch.md` §3). A power loss mid-update leaves a bad CRC and the next boot falls back to host load |
| 0x0A_0000 | rest | Reserved; not read by the ROM or boot loader. Nothing is written at boot |

ROM checks on a boot-loader image: header CRC; header `type` = 1 (boot loader); data bytes = 0; code bytes ≤ `BL_MAX`
(16 KiB); load address = `BL_BASE` (ITCM `0x0101_C000`, P2-11); entry inside the code; payload CRC32C (computed by the
QSPI CRC engine during the copy); `flags.SIGNED` = 0 (signature hook, §10 item 1). There is no second copy, A/B slot, sequence selection or attempt counter
(C4); header fields used only for A/B are reserved (`docs/firmware_arch.md` §3.2).

## 6. RRAM programming subsystem

### 6.1 PGM data flow

HDMA pulls host image chunks into the AXI-slave PGM hub; debug host push uses
the same apertures. The hub has 16 KiB staging and each of 64 rpgm blocks has
2×2 KiB (272 KiB total). Credits bound occupancy. The packer sends addressed
PGM flits over the existing 512-bit broadcast tree to each local SPI engine.
HDMA, staging and rpgm contracts follow §§5.2, 6.3 and 6.4.
The buffers cover in-flight PCIe reads and keep SPI streams supplied, rather
than holding a layer. `python3 model/pgm_check.py` reports a 2 KiB chunk drain
of 417 µs versus a 42 µs PCIe refill of 64×2 KiB at its default settings.
Credits prevent overflow; these times are informational (D8).

### 6.2 Programming network choice

| Option | Wires across the die | Bandwidth | Cost |
|---|---|---|---|
| 64 SPI links from a central controller | ~640 (SCLK, CS#, 4×IO split into in/out/oe) × up to 10 mm, through the congested centre | SPI-limited | Long bidirectional timing on the MISO return path |
| New 32-bit programming tree | ~40 per link × 84 links | 4 GB/s | A second network to build and verify |
| **Existing broadcast tree (`PGM` flit)** | **0 new wires** | **64 GB/s** | One flit type, one STATUS subtype, one tile decode |

D3 uses the existing tree to avoid long SPI return paths or a second network.
PGM runs off-line (D8); its lowest arbiter priority cannot compete with inference.

### 6.2a RRAM class regions and scale-first layout

Every enabled class owns one non-overlapping region per visit in all 64 areas. Class geometry and padded word counts are
identical across areas; weights and CRC values differ. RRAM_BASE is the absolute per-area word address of its directory region, and each local
real expert owns VSPLIT consecutive virtual-expert records. A virtual record holds GU, then D, then the bias words.
`BIAS_OFFSET = GU_words + D_words`; `EXPERT_STRIDE = BIAS_OFFSET + bias_words` per virtual expert. Local real expert e, virtual chunk v starts at
`RRAM_BASE + (e × VSPLIT + v) × EXPERT_STRIDE`. No separate scale range is used.

| WFMT | Weight | SFMT / SBLK | Full weight-word group after one scale word | Scale entries/word |
|---|---|---|---:|---:|
| fp4 | E2M1 | UE8M0 / 32 k | 16 | 128 |
| fp8 | E4M3 | UE8M0 / 32 k | 32 | 128 |
| fp8-f32 | E4M3 | FP32 / 128 k | 32 | 32 |
| fp8-bf16 | E4M3 | BF16 / 128 k | 64 | 64 |
| int4 | INT4 | BF16 / 32 k | 8 | 64 |
| bf16 | BF16 | none | No scale words | — |

- k pads to 32; each matrix's tile columns pad to the 1024 b weight-word width (8/4/2 columns for 4/8/16 b weights).
  Padded weights and their scales are zero. Within a weight word, k increases inside each column; columns increase next.
  Element i of width w occupies word bits [i·w, (i+1)·w); multi-byte record fields are little-endian. GU/D tile column j of
  tile t is logical column t·C + j, and h index = t·C_I + j (the H-flit order), so per-32 h blocks follow the reference I order
  (conventions user-confirmed 2026-10-07; checked by `model/stored_word.py`).
- For 32-k formats, flatten scale entries in read order: k-block first, column next (column increases fastest).
  Pack the list into 1024 b scale words. Emit one scale word **before** all the weight words covered by its entries.
  A scale word may span successive k rows. This keeps FP4's established 1 + 16-word groups unchanged.
- For 128-k formats, each column-set scale word belongs to exactly one 128-k block. Emit it before its weights;
  retain it for the four 32-k rows. The physical stream stays k-major: in the first row, insert each column-set
  scale word just before that set's first weight word; later rows contain weights and reuse the retained scales. Thus
  different column-set groups may interleave in address order. The full-group ratios are counts, not a requirement for
  contiguous 1 + 32/64-word bursts. A final block with one, two or three rows still has the full column-set scale word.
  The last scale word's unused entries are zero. It does not borrow entries from another k block.
  Retained scale state and overwrite lifetime follow data_bus §9.1. The
  maximum 72-column GU or 80-column D needs 3 fp8-f32 or 2 fp8-bf16 words,
  from `ffn_perf.matrix_words(128,c,8,scale_bits/128,128)[1]`, c=72/80.
- GU reads k-major. D with H_COLS <= 80 uses one k-major sweep. For H_COLS > 80 (up to 128), 32-k formats use 80 columns
  then the remainder. The 128-k formats use 64 columns then the remainder. Each sweep is k-major. Both use
  ceil(H_COLS/80) sweeps and the same 80-column RF. The 64-column boundary aligns the 128-k formats'
  32/64-column scale sets; no scale word crosses those sweeps.
  For 32-k formats the flattened order is {sweep, k-block, column}; a boundary scale word is retained in the existing
  scale registers until its covered words in the next sweep are read. It is fetched once. This adds no SRAM.
- A short group contains only the covered weight words that exist. Group ratios in the table apply to full groups.
  Bias is outside the scale groups: BF16 gate bias, BF16 up bias, then BF16 down bias, each in tile column order.
  `bias_words = ceil(2 × (2 × ceil(I_V/64) + H_COLS) / 128)` when BIAS_EN; otherwise zero.
  Only virtual expert 0 has nonzero down bias. Unused bytes of the trailing bias word are zero.
  Phase read service, context lifetime and sizing command are in data_bus §4.6 (M18/U12).
- Physical counts must match `ffn_perf.matrix_words(k, columns, bits, scale_bits_per_w, scale_block)` exactly, plus
  the bias words. For 128-k formats scale count is ceil(k/128) × ceil(stored_columns × scale_bits / 1024).
  For 32-k formats it is ceil(ceil(k/32) × stored_columns × scale_bits / 1024).
  Prefetch belongs in the pass schedule, not in a second stored range. D sweep fill/drain cost does not add stored words.

Boundary check: k = 64, tile columns = 128 gives 64 weight words plus 4 fp8-f32 scale words, or 2 fp8-bf16 scale words.
Source: `python3 -c "import sys; sys.path.insert(0, 'model'); import ffn_perf as f; print(f.matrix_words(64, 128, 8, 32/128, 128), f.matrix_words(64, 128, 8, 16/128, 128))"`.

### 6.3 PGM hub

| Part | Function |
|---|---|
| AXI slave (128b, `sys_clk`) | 64 write apertures of 64 KiB. **Stream semantics:** a write anywhere inside aperture a appends to area a's stream, in arrival order; the address offset is ignored. Reads return 0. Only `INCR` bursts are allowed |
| Staging buffer | 8 slots × 2 KiB (16 KiB, dual-clock SRAM). A slot is allocated to (area, chunk) on the first beat. It **closes when it holds 2 KiB, or when area a's received byte count reaches `STREAM_LEN[a]`**, whichever comes first, so a short last chunk closes by itself (example below) |
| Credit table | 64 × 2-bit counters, reset to 2 (the rpgm slots). Sending a chunk decrements; `STATUS(PGM_CREDIT, src = a)` increments, except between abort A2 and `ABORTED(a)`, when it is ignored (§6.8). Reseed only in stopped PGM or by abort A5 |
| Flit packer (`core_clk`) | Turns a closed slot into ⌈bytes / 64 B⌉ `PGM` flits for tile a (32 for a full chunk), `last` on the final one (data_bus.md §6.3). Requests the broadcast arbiter one chunk at a time |
| Host-push guard | If a write targets an area with no credit, the slave holds `WREADY` low. After `PUSH_TIMEOUT` it returns `SLVERR` and sets an error bit. Only host pushes can hit this, because HDMA checks `pgm_avail` |
| Stop FSM and abort sequencer (`core_clk`) | §6.8 (D10) |

- `STREAM_LEN[64]` (32 b each, APB-DP): Total stream length per area. Firmware writes it from the same table
  it gives HDMA (and the rpgm `LEN`); writing it zeroes `bytes_rcvd[a]`. Must be a multiple of 128 B (one RRAM
  word, data_bus.md §6.3): bits [6:0] are read-only 0. A write beat that would take `bytes_rcvd[a]` past
  `STREAM_LEN[a]` gets `SLVERR` and sets `STREAM_OVF[a]`. Works the same for the HDMA pull and a host push,
  with no separate end-of-stream doorbell to order against the data
- `pgm_avail[a]` (2 b): `credit[a] − chunks of a in staging`. Wired to HDMA, which keeps its own per-area
  in-flight count and fetches a chunk for a only if `pgm_avail[a] − inflight[a] > 0`. A fetched chunk moves
  from in-flight to staging when its first beat is written. HDMA can therefore never over-fetch, even with 8
  chunks in flight
- Admission gate (`STOP_ADMIT`, §6.8): While `STOP_ADMIT` is set, an AW is accepted only if it comes from M1
  (HDMA), identified by the crossbar master-index bits `AWID[7:6]` = 1 (§4.1), **and** HDMA's admitted-chunk count is > 0.
  Host push (M0) and RISC-V/JTAG (M2/M3) writes get `SLVERR`. HDMA issues no new reads after `STOP_ADMIT`, so
  every M1 aperture write after it belongs to an already-admitted chunk and must not be rejected
- Registers (APB-DP): `CTRL` (enable, mode), `STREAM_LEN[64]`, per-area `bytes_rcvd`, `STREAM_OVF[64]`, event
  summary (64-bit done / error / aborted / unsafe), error log, `PUSH_TIMEOUT`, `DRAIN_TIMEOUT`, `ABORT` (area
  mask or all), stop-FSM state. `CHUNK_END` (force-close area a's open slot) is kept for `TEST`/debug only and
  is ignored outside `TEST`


**Tail example** (current V4.1 shared-FP8 class region: 4455 words × 128 B = 570,240 B per area).
Source: `ffn_perf.SH_PASS × 128` with default class formats. Each PROGRAM stream stays inside that class region (§6.2a):

| Case | `STREAM_LEN[a]` | Last chunk | Close trigger | Result |
|---|---:|---:|---|---|
| Short tail | 570,240 B | 896 B = 7 RRAM words (278 full chunks before it) | `bytes_rcvd` = `STREAM_LEN` after 896 B | 14 `PGM` flits; rpgm takes min(2 KiB, `LEN` − received) = 896 B; all 7 words programmed |
| Full last chunk | 65,536 B (the 64 KiB metadata region) | 2048 B (32nd chunk) | 2 KiB and `STREAM_LEN` reached on the same beat | One close, 32 flits; no empty extra chunk |

### 6.4 rpgm: per-area RRAM programmer (in each tile, `core_clk`)

A "simplified SPI controller": an SPI master plus a page sequencer that turns the data stream into page-program commands.
The RRAM is programmed like SPI NOR flash (D8). Opcodes and timings are registers, so the exact command set is a firmware
setting, not a hardware decision. The sequence is: `WREN` → `PROG addr data[page]` → poll `RDSR` until not busy → check the fail bit.

```
 PGM flits (512b, target == TILE_ID) ─▶ 2 × 2 KiB ping-pong ─▶ byte shifter ─▶ SPI shift reg ─▶ SCLK, CS#, IO[3:0] (o/oe/i)
                                          │ slot fully consumed → event FIFO → STATUS       ▲
                                  page sequencer FSM: IDLE → WREN → PROG(addr, n bytes) → POLL ─┘ → next PROG / DONE / ERR
                                  CTRL ops (data_bus.md §6.3): PGM_FREEZE/THAW, PGM_ABORT, MACRO_RECHECK, MACRO_RESET
                                  RAW engine: one register-defined command, ≤ 8 B out / 8 B in (ID read, trims, vendor ops)
                                  READ: SPI read of ≤ 2 KiB into slot 0, read by firmware through the tile's APB window
```

| Register | Function |
|---|---|
| `CTRL` | Enable, mode (`STREAM` / `RAW` / `READ`). Writing mode = `STREAM` clears `READ_VALID` and marks both slots empty. Abort is the `CTRL` op `PGM_ABORT` (§6.8) |
| `SPI_CFG` | Clock divider, CPOL/CPHA, lanes (1/2/4) for the data phase, CS# setup/hold/idle cycles, MISO sample delay |
| `OPC` | Opcodes for WREN, PROG, RDSR, READ, plus flags such as "WREN needed" and address bytes (3/4) |
| `PAGE` | Page size (64 B–2 KiB, power of 2), dummy cycles |
| `POLL` | Busy bit and polarity, fail bit, poll interval, timeout |
| `ADDR`, `LEN` | Area byte address and length, both 128 B aligned. STREAM: LEN equals PGM hub `STREAM_LEN[a]`; ADDR advances by each PROG's byte count. READ: LEN is at most 2 KiB, independent of STREAM_LEN |
| `RAW_CMD`, `RAW_TX`, `RAW_RX` | Single-command engine |
| `STATUS` | Busy (= this area's `pgm_busy`), done, error code, `ERR_ADDR` (first failed page), pages written, timeouts, `READ_VALID`, `FROZEN`, `MACRO_UNSAFE` |
| `MACRO_OP` (WO, tile window 0x7FC) | 1 = `MACRO_RECHECK`, 2 = `MACRO_RESET`: the APB→CTRL bridge turns a write here into CTRL op 7 / 8 (data_bus §6.3) for that target (or all tiles through 0x7F) instead of a register write; it passes under `STOP_ADMIT`. *P4-15, user 2026-10-07* |

Offsets, fields and reset values: `rpgm` in `docs/regmap.md` (rpgm registers at tile window 0x400–0x7FF, slot 0 at 0x800–0xFFF).

- **Events** go up as `STATUS` packets: `PGM_CREDIT` (a slot fully consumed) and `PGM_EVENT` with code 0x00 `DONE`,
  0x01 `ERR`, 0x02 `ABORTED` or 0x03 `UNSAFE` (data_bus.md §6.3). Both enqueue into **one ordered event FIFO** per rpgm; there are no
  separate generators, so the up tree delivers them to the hub in issue order (needed by abort A4/A5, §6.8).
- **Chunk fill:** the rpgm fills a slot to min(2 KiB, `LEN` − bytes received), so a short last chunk (§6.3 example) needs no marker.
- **Page rule (v0.2).** Each `PROG` covers n = min(`bytes_left`, `PAGE` − `ADDR` mod `PAGE`) bytes, so it never crosses a page.
  - Issued only when all n bytes are in the ping-pong; they may span the tail of one slot and the head of the other.
  - A slot's `PGM_CREDIT` is released only when its last byte has been shifted out on SPI (slot fully consumed).
  - No deadlock: n ≤ `PAGE` ≤ 2 KiB = one slot, so the bytes lie in the current slot's unconsumed tail plus the next slot. The
    next slot is either full, or empty with its credit already returned, so the hub can send it. `bytes_left` caps n at the end
    of the stream, so no `PROG` waits for bytes that will never come.
  - Hazard avoided: on SPI NOR a page program that crosses a page boundary wraps to the start of the same page and overwrites
    it. `ADDR` is not page-aligned in general (an expert slice is 2295 × 128 B = 293,760 B, so every other expert starts at
    128 mod 256), and chunks are not page-aligned either. One page is never split into two program commands, so partial
    re-program of a page is never needed.
  - Example (`ADDR` = 128, `PAGE` = 256 B, `LEN` = 256 B): `PROG` [128..255] (n = 128), then `PROG` [256..383] (n = 128).
    Exactly 128..383, no gap, no overlap, no byte beyond `LEN`.
- **`pgm_busy`** (this area's input to the SYNC OR wire, data_bus.md §5) = any SPI operation active (`WREN`, `PROG`, `POLL`
  including macro-busy polling, `RAW`, `READ`, `MACRO_RECHECK`, `MACRO_RESET`) **or** any unconsumed `PROGRAM` data in the
  ping-pong. A completed `READ` result held in slot 0 with `READ_VALID` = 1 is **not** busy. It is raised in the cycle the rpgm
  accepts a start or a `PGM` flit.
- **`READ` rules:** firmware may start `READ` only while the area is idle with hub `credit[a]` = 2; the rpgm also refuses it
  (error) unless both slots are empty and no operation is active. `READ` fills slot 0 and sets `READ_VALID`. A `PGM` flit that
  arrives outside `STREAM` is dropped with an error. The CTRL row above defines slot clearing. Boot may reach RUN
  with READ_VALID=1, which is not busy.
- **Freeze:** §6.8 owns the freeze/abort rules. A frozen rpgm rejects new
  PROG/RAW/READ and drops PGM flits; active commands complete within POLL timeout.
  Only MACRO_RECHECK/MACRO_RESET remain accepted.
- **Write-verify:** assumed to run inside the RRAM macro, reported by the fail bit. Chip-level verify is `SCAN` (§6.5).
- **Pins:** SCLK, CS#, and IO[3:0] as output, output-enable and input, to the hybrid-bond field above the tile.
  Unused IO lanes are tied off for x1 SPI.
- **Size:** 4 KiB SRAM plus about 3k gates of logic.

### 6.5 Verify: `SCAN`

The sequencer issues `CMD` with phase = `SCAN`, {base word[21], n_words[22], region ID[16]}. Region `0xFFFF` names the metadata reservation; class-region IDs satisfy `0 <= region_id < 177`. Compute class/visit fields are ignored for SCAN. The range must stay within that validated
class region in the structurally validated candidate directory (or the dedicated metadata region); TABLE_VALID is not required for SCAN, because SCAN establishes image validity. Base and length are in 128 B words. Firmware cannot SCAN across a region boundary.
Metadata SCAN uses the fixed reservation base and exactly `ceil(used_bytes/128)` words, covering its padded image prefix.
Every tile reads its own area through the 1024-bit port at
1 word per cycle, folds the words into CRC32C, and returns `STATUS(SCAN_CRC)`. All 64 areas are scanned in parallel:
113 MB per area takes about 0.9 ms.

**Firmware issue path.** Firmware starts a SCAN through the `scan` block (APB-DP + 0x4000, `spec/regs/scan.json`). It writes
`SCAN_CMD_BASE` (0x20, base word), `SCAN_CMD_NWORDS` (0x24) and `SCAN_CMD_REGION` (0x28), then `SCAN_CMD.START` = 1 (0x2C).
The issue clears `SCAN_VALID`/`SCAN_ALL_VALID` and latches `SCAN_REGION`/`SCAN_NWORDS`. `SCAN_STATUS` (0x30) shows `BUSY` until
the pass's sync and all 64 results, `SCAN_ERROR` (W1C) on a region/length mismatch or duplicate source, and `REFUSED` (W1C) when
the interlock below or the range check fails; a refused START issues no CMD.

**Interlock (v0.2):** the sequencer starts a `SCAN` only in `PGM` mode with the stop FSM in `PGM_STOPPED` and `pgm_unsafe` = 0
(§6.8). It then holds the **read-port reservation** until the `SCAN` pass is done; `THAW` is refused meanwhile. Otherwise the
`SCAN` CMD waits. Reason: `pgm_busy` covers the last page's macro-busy time, which the PGM hub staging and HDMA can't see.
In `TEST` the override removes this check.

The host's image package includes a CRC per (area, class region), stored in the directory (§6.7a). Firmware scans class
regions and compares their full-range CRCs. A diagnostic word-aligned subrange is compared only with a CRC computed from
that same source-image subrange, not the directory's full-region CRC; it cannot validate the whole region for RUN.
Firmware reprograms only failing regions. If a region keeps failing,
firmware can use a spare row through that tile's remap table. Each tile's table is independent and invisible to the sequencer,
which keeps broadcasting one address to all tiles.

`SCAN_CRC` results (data_bus.md §6.3) go into a 64 × 32-bit **scan result table** in the hub, with a 64-bit valid mask on APB-DP.
U11 retains this 256 B bank: 64 results arrive within tens of core cycles;
firmware draining would require a FIFO or tree backpressure. The bank accepts
each source once only when its returned region ID and n_words match the issued
request; mismatches set SCAN_ERROR. All 64 valid bits raise ALL_VALID and its IRQ.
Firmware then compares class-region results with expected CRCs held in DTCM.
Metadata compares **area 0 only** using the raw-prefix CRC contract in §6.7a,
not the logical header CRC.

### 6.6 Programming time (informational only; no requirement, D8)

`python3 model/pgm_check.py` reports the programmed V4.1 image and time
estimates. Its default routed-FP4/shared-FP8 payload is 7.255941120 GB;
the area0 65,536 B metadata image brings the total to 7.256006656 GB.
Area0 is the largest parallel image: 113,439,616 B. SPI/page timings
are placeholders; no programming-speed target follows from them.
All 40 V4.1 chips may program in parallel; generic packing uses its selected
chip count.

### 6.7 Programming flow (firmware)

1. **Host** compiles all enabled visit/class regions in §6.2a layout. It supplies a versioned metadata image (§6.7a),
   region IDs, bounded per-area {host_addr, RRAM address, length}, and CRC32C for each (area, class region).
   It posts PROGRAM through MBOX and H2F_DB. A patch names the classes it replaces; all other directory records remain.
2. **Firmware** validates the candidate directory and metadata size first. It then quiesces (`docs/firmware_arch.md` §6.1):
   sets `HDMA.CTRL.ING_STOP`, waits for `HDMA.STATUS.ING_IDLE`, then `HUB.QUIESCE_STATUS` all ones (hub 0x70), then
   `HDMA.STATUS.EGR_IDLE`, then writes `SYSCTRL.MODE` = PGM and enters PGM stopped (§5.5). Entering configuration clears
   read-only TABLE_VALID. Firmware loads candidate directory headers and validates
   their bounds into DIR_VALID before any bounded stream or SCAN.
   It clears PGM_STOP only when ready to program or for a metadata-restore READ (below).
3. It checks every address/length against the selected class region and the advertised per-area read-port capacity.
   All streams are 128 B aligned and contained in that region. Area 0's last 64 KiB is reserved for metadata.
   A host debug push uses the same validated region bounds; it cannot bypass them outside TEST.
4. It configures rpgm {ADDR, LEN}, PGM hub STREAM_LEN and HDMA from the **same** region stream table, then starts STREAM.
   Each selected area's completion is length-driven. No per-area end marker is needed (§6.3).
5. Hardware finishes the streams. Firmware sets PGM_STOP, waits for PGM_STOPPED and safe macros, then runs bounded SCAN.
   It compares all 64 region CRCs. Failure invalidates the candidate table; stop/abort recovery follows §6.8.
6. It repeats for the selected classes only. Their ranges may be reused in place, or relocated into verified free ranges.
   Neither programming nor SCAN crosses into another class region. Other layers and classes remain unchanged.
7. After all selected regions pass CRC, firmware also SCANs every retained installed region in the current session. Then it writes the complete new directory/table/EP-map metadata image into
   the reserved area-0 region, including its zero unused tail. The host computes RAW_META_SCAN_EXPECT from these actual
   serialized bytes, including the stored logical CRC and end padding. Firmware uses the SPI-validation path below to
   retain and validate the programmed metadata and zero tail in DTCM.
   Each read/copy iteration uses the stopped-PGM sequence below. It then
   restores candidate bounds/hub registers from DTCM and validates DIR_VALID. It SCANs the metadata prefix, compares area 0 with the
   raw expected CRC, requests complete validation (§6.7a), and enters RUN.
   An interrupted in-place patch may need reprogramming; no power-fail atomic update is promised by this single-copy layout.

**Metadata restore (boot or post-programming).** Reserve 64 KiB of the existing
128 KiB firmware DTCM for the complete metadata image. Its expected per-area
CRCs are already inside that image (at most 177 × 64 × 4 = 45,312 B); do not
allocate a second CRC copy. The other 64 KiB remains for firmware state/stack.
No extra hardware SRAM is added.

For chunks i=0..31, keep chip MODE=PGM and perform this sequence:
`metadata_base_bytes = 128×words_per_area − 65536` (§6.7a).

1. Clear PGM_STOP; wait for THAW/ACTIVE and rpgm0 FROZEN=0. Keep all PGM
   producers idle. With rpgm0 idle and hub credit[0]=2, write its mode=STREAM
   to clear READ_VALID and free both slots (§6.4).
2. Set rpgm0 ADDR=`metadata_base_bytes + i×2048` and LEN=2048; write its
   mode=READ, start SPI READ and wait for READ_VALID=1 and busy=0.
3. Set PGM_STOP; wait for PGM_STOPPED and pgm_unsafe=0. Copy the frozen slot0
   window (`0x800`–`0xFFF`) through APB into DTCM at offset i×2048.

Repeat until all 64 KiB is retained. THAW does not start a new configuration
session or clear validation masks; do not rewrite MODE=PGM between chunks.
Validate logical CRC, reserved fields, end padding and unused tail from DTCM,
and compute RAW_META_SCAN_EXPECT from its raw padded prefix. While stopped,
restore candidate directory bounds, visit/class records and recipes from DTCM,
then validate DIR_VALID. SCAN the metadata prefix and every installed class
region; compare area0 to RAW_META_SCAN_EXPECT and all class results to their
DTCM expected CRCs. Only complete validation sets TABLE_VALID and permits RUN.
Stored expected CRCs alone do not validate current RRAM. Programming speed
remains out of scope.

### 6.7a Persistent metadata and admission checks

The reserved metadata region is **65,536 B** (512 RRAM words), in the last word-aligned capacity of area 0.
All serialized integers are little-endian; FP32 activation values use their IEEE bit patterns. Padding/reserved fields are zero.
Only enabled slots and classes are serialized. Empty APB register space is not persisted.

| Record | Bytes | Contents |
|---|---:|---|
| Image header | 256 B | 8 B magic; u16 schema version, LAYER_SLOTS, slot count, class-region count, recipe count, reserved; u32 used bytes, slot offset, directory offset, map offset, metadata CRC32C, generation; u16 chip ID, reserved; u32 words/area. Remaining bytes reserved zero |
| Visit header | 32 B | u16 logical layer; u8 visit kind, class mask; u16 TOPK, N_SHARED, HEADER_BYTES, B_MAX; u32 RECORD_BYTES, OUTPUT_TOKEN_BYTES; u16 EP_MAP_ID, config flags; u32 generation; u16 REGION_FIRST, reserved |
| Enabled class | 64 B | Exactly the class fields in §5.6.1, ordered routed/shared/dense; disabled classes omitted |
| Class-region directory | 288 B | u16 region ID, slot ID; u32 base word, n_words, class enum, generation, flags, record CRC32C, reserved; then 64 u32 per-area payload CRC32C values |
| EP recipe | 16 B | Eight u16 fields in §5.6.2; recipes with the same map ID share a mapping across visit slots |

Visit-kind enums: ordinary = 0, routed = 1, shared = 2, dense = 3. Visit config flags: SHARED_GATE_EN[0], EP_PARTIAL[1],
PARTIAL_Y_FMT[2]; others zero. CLASS_MASK bits 0/1/2 enable routed/shared/dense. Legal masks are ordinary=0x01
or 0x03 (routed with optional shared), routed visit=0x01, shared visit=0x02, dense visit=0x04. Zero, mixed
dense/MoE, and other masks are rejected; disabled class records are omitted from metadata and zero in APB RF.
Slot IDs are implicit serialized indices
0..slot_count-1; the register's valid bitmap must match this installed prefix. Each slot's REGION_FIRST points to consecutive
class directory records in class order. Image offsets and records remain 16 B aligned. Enabled class records
immediately follow their visit header, in enabled routed/shared/dense order; their 64 B record length does not
imply 64 B physical alignment. APB class windows use the fixed 64 B offsets in §5.6.3. Ingress records are
packed; hub beat rotation handles unaligned record starts (data_bus §8.1).

All CRC32C operations consume stored bytes in ascending address order: least-significant byte first within each 128 B
RRAM word, matching the little-endian serialized image. Use reflected polynomial `0x82F63B78`, initial state
`0xFFFFFFFF`, and final XOR `0xFFFFFFFF`. There is no implicit word reversal or byte swap.

- **Logical metadata CRC:** covers exactly `used_bytes`, with its own four-byte field at header byte offset **36** zero.
  End padding and the unused reservation tail are excluded from this logical CRC, but must all be zero.
- **RAW_META_SCAN_EXPECT:** firmware/host software computes CRC32C over the actual raw image bytes from the fixed metadata
  base through `ceil(used_bytes/128) × 128 B`. This includes the **stored** logical CRC field and zero end padding; no field
  is zeroed for this raw CRC. It is a transient expected value, not a new register or persistent image field. Metadata CMD
  uses region ID `0xFFFF`, the fixed base and `n_words = ceil(used_bytes/128)`. Only area 0 is compared with this value.
- **Directory record CRC:** covers its 288 B with that record's own CRC field zero.
- **Class-region payload CRC:** covers exactly `n_words × 128 B` at the directory base, including weight, scale and bias
  padding. A diagnostic subrange needs its own matching raw-byte expected CRC.

On SPI validation, firmware rejects nonzero reserved fields, nonzero prefix end padding and any nonzero unused tail byte
through byte 65,535. The raw SCAN check verifies agreement between the SPI/source image and the read-port image prefix;
it does not replace the logical CRC, layout validation or full-tail zero check.

`used_bytes = 256 + sum_slots(32 + 64 × enabled_classes) + 288 × total_class_regions + 16 × recipe_count`.
Firmware must reject `used_bytes > 65,536 B` before programming. The 64/128 register depth is a maximum slot count,
not a promise that every legal visit population and EP map fits the fixed metadata area.
No SRAM or persistent-area growth is allowed. Metadata fit checks and supported-placement results come from
`model/metadata_check.py`; class-directory records remain per class even when two classes share a visit.

Sizing check: `python3 model/metadata_check.py`. Each EP recipe adds 16 B to the base metadata size.
Recipe count is bounded by both remaining 64 KiB and MAX_RECIPES=64 (M21).

| Check before TABLE_VALID/RUN | Rejection |
|---|---|
| Magic/schema, used bytes, offsets, reserved bits, logical header/directory CRCs, zero end padding and entire unused tail | META_FORMAT / META_CRC |
| LAYER_SLOTS is 64/128, slot_count <= LAYER_SLOTS, correct slot prefix and legal CLASS_MASK, matching logical-layer/visit IDs | LAYER_SLOT |
| H, H_KB, H_COLS, I_V, VSPLIT, format tuple, ACT values, bias offset and word counts match layout; I_V <= 2304, 64 aligned; routed N_GLOBAL is 1..1024 from §5.6.1; recipe_count <= MAX_RECIPES and region_count <= MAX_CLASS_REGIONS | CLASS_CONFIG |
| Regions nonzero, bounded by area capacity, disjoint across all installed classes, outside area-0 metadata reservation; table addresses match directory | REGION_BOUNDS / REGION_OVERLAP |
| EP recipes disjoint and cover [0,N_GLOBAL) exactly once with N_GLOBAL <= 1024; power-of-two strides, valid owner/local indices and matching local count; referenced map exists; recipe_count <= MAX_RECIPES | EP_MAP |
| Header/record/output lengths and B_MAX match data_bus §8.1/M8; replicated shared owner rule and M12 enabled classes hold | RECORD_CONFIG |
| Metadata prefix area-0 SCAN matches RAW_META_SCAN_EXPECT; each installed class-region SCAN matches all 64 directory CRCs for its current generation | IMAGE_CRC |
| Hub mirror reproduces validated table, directory and EP recipes; sequencer/queues idle, stopped PGM, no pgm_unsafe | TABLE_INVALID / MODE_ERR |

PARTIAL_Y_FMT/LAYER_SLOTS (M13/M15) follow §5.6.3. Persistent changes update
metadata header/visit flags; boot restores them. Session-only overrides apply
after parsing defaults and participate in all slot/output-length checks;
directory/class geometry must still match. Unchanged payloads need not be
reprogrammed, but all installed regions require the current-session SCAN checks above.

### 6.8 Programming stop, abort and macro-unsafe state (v0.2)

**Owner:** D10. SYSCTRL.PGM_STOP (reset 1) starts the stop; PGM hub ABORT starts
the abort. SYSCTRL mirrors PGM_STOPPED; §5.5 defines the SCAN mode guard.

**Wires and codes:** data_bus §§5, 6.3 define the PGM SYNC/CTRL/STATUS encodings.
HDMA sideband (`sys_clk`, synchronized): STOP_ADMIT and CANCEL[64] out;
admitted-chunk counts (total, per area) in.

**Stop FSM.** Used for `SCAN` start, any mode change out of `PGM`, and an ordinary credit reseed.

| State | Action | Exit |
|---|---|---|
| `ACTIVE` | Normal streaming (`PGM_STOP` = 0) | `PGM_STOP` set → S1 |
| S1 `STOP_ADMIT` | Block new producers; allow admitted traffic to finish | Immediately → S2 |
| S2 `DRAIN` | Drain admitted chunks/pages and credits | Empty pipelines, credit=2 and pgm_busy=0 → S3; timeout reports and stays |
| S3 `FREEZE` | Issue ordered PGM_FREEZE only after packer/arbiter PGM stages empty | → S4 |
| S4 `FENCE` | Wait Q = L_down + L_up + 2 core cycles from the `PGM_FREEZE` issue (L_down = 12-cycle down latency, data_bus.md §7.4; L_up = 11-cycle SYNC-wire latency, tile to hub root, data_bus.md §7.4; Q = 25 cycles), then sample | `pgm_busy` = 0 and `pgm_unsafe` = 0 → S5; otherwise → S2 |
| S5 `PGM_STOPPED` | In MODE=PGM, SCAN may reserve the read port and credit reseed / sw_rst PGM are allowed; a mode change may complete | `PGM_STOP` cleared, in `PGM` mode, no `SCAN` reservation held → broadcast `PGM_THAW`, clear `STOP_ADMIT`, → `ACTIVE` |

- S1 `STOP_ADMIT`: Block new producers at their sources only: the HDMA PGM queue fetches no new descriptor and
  issues no new MRd (issued reads complete normally); the PGM hub AXI slave admits only M1 writes of admitted
  chunks (§6.3 admission gate), others get `SLVERR`; the APB→CTRL bridge rejects new rpgm start ops (`RAW`,
  `READ`, mode = `STREAM`) with `PSLVERR`. Nothing is frozen: staging, packer, credits and the rpgm page
  engines keep running
- S2 `DRAIN`: Admitted HDMA chunks land in staging, the packer sends them under normal credits, each rpgm
  issues `PROG` for complete page payloads and returns credits as slots empty
- S2 `DRAIN`: All of: HDMA admitted-chunk count = 0, staging empty, packer idle with its output stage empty
  (no `PGM` flit pending at the broadcast arbiter), every `credit[a]` = 2, `pgm_busy` = 0 → S3.
  `DRAIN_TIMEOUT` expiry → set `PGM_DRAIN_TO` + IRQ, stay in S2 (nothing frozen, nothing lost)
- S3 `FREEZE`: Broadcast `CTRL PGM_FREEZE`, issued only once no `PGM` flit is pending at the packer output
  stage or the broadcast arbiter (guaranteed by S2). The arbiter reorders by priority (CMD > H > CTRL > X >
  PGM, data_bus.md §8), so the tree is in order only from the arbiter output: from there the freeze is behind
  every `PGM` flit and `CTRL` already issued. The buffers are already empty


- **Fence proof:** a start or `PGM` flit issued before S1 either reaches its tile before `PGM_FREEZE` (in-order tree) and raises
  `pgm_busy` in the cycle it is accepted, which is visible at the root within L_up, or arrives after the freeze and is dropped.
  Sampling at Q after the freeze therefore sees every pre-S1 start.
- **`DRAIN_TIMEOUT` recovery.** Expected cause: an incomplete stream (`bytes_rcvd` < `STREAM_LEN`), so a page payload is partial
  and its slot never frees. Firmware chooses (a) **resume**: clear `PGM_STOP` (clears `STOP_ADMIT`, back to `ACTIVE`), let the
  stream complete, retry the stop; or (b) **abort** the area (below).
- A persistent `pgm_unsafe` keeps S4 failing; `DRAIN_TIMEOUT` (counted from S1) then reports it, with `UNSAFE` in the event summary.
- `RUN` holds S5 with `STOP_ADMIT` and `PGM_FREEZE` permanently. `TEST` bypasses the FSM through its explicit override.

**Abort (per area a, or all).** Firmware writes PGM hub `ABORT`; hardware runs A1–A5 in order. Abort does not need the
programmer to go idle by itself and may start from any FSM state.

| Step | Action |
|---|---|
| A1 | `STOP_ADMIT` as in S1, plus HDMA `CANCEL[a]` (no new reads for a). Wait until HDMA's admitted-chunk count for a = 0 |
| A2 | Stop the packer for a; wait until its output stage and arbiter slot are empty (no `PGM(a)` flit pending at the hub); then discard staging for a |
| A3 | Issue `CTRL PGM_ABORT(a)`, only once A2 has confirmed no `PGM(a)` flit pending at the packer output stage or the broadcast arbiter (the arbiter would otherwise let `CTRL` overtake `PGM`). Every `PGM(a)` flit already sent is then ahead of it on the in-order tree past the arbiter; none follow |
| A4 | Abort SPI, poll safe/timeout, discard slots, then enqueue ABORTED last (rules below) |
| A5 | The hub ignores `PGM_CREDIT(a)` from A2 until `ABORTED(a)` arrives, then reseeds `credit[a]` = 2 and sets `ABORT_DONE[a]`. Only then may area a be re-armed. The FSM stays in S2 with `STOP_ADMIT`: it continues to `PGM_STOPPED` if `PGM_STOP` = 1, or returns to `ACTIVE` when firmware clears it |

- A4: rpgm a: stops credit generation; ends any SPI transfer by deasserting CS#; polls until the macro is not
  busy or the `POLL` timeout (timeout → `MACRO_UNSAFE`, below); discards both slots and `READ_VALID`; enqueues
  `PGM_EVENT(ABORTED)` **last** in its single ordered event FIFO, so every earlier `PGM_CREDIT` is ahead of
  it. The up tree keeps per-source order (per-child FIFOs, packet-held round-robin)


**`MACRO_UNSAFE[a]`** (sticky, rpgm, `por_n` reset only; drives `pgm_unsafe`):
- Set when a `POLL` times out while the macro's busy status is still set or unknown, or when `sw_rst core` hits an rpgm whose
  SPI engine is in `PROG` or `POLL` (the macro may still be programming); the rpgm sends `PGM_EVENT(UNSAFE)`.
- While `pgm_unsafe` = 1: `SCAN`, the read-port reservation and `RUN` entry are refused. Abort may still flush buffers and
  reconcile credits.
- Cleared only by `CTRL MACRO_RECHECK` (an `RDSR` that reads not-busy) or `CTRL MACRO_RESET` (pulse the area's macro reset pin,
  if the RRAM macro has one, §10 item 5, then a successful `RDSR`).
- Recovery exception: `MACRO_RECHECK` and `MACRO_RESET` are the only ops accepted through `PGM_FREEZE` and `STOP_ADMIT` (the
  APB→CTRL bridge passes them). They act only on an area with `MACRO_UNSAFE` = 1, raise `pgm_busy` while running, and do no
  program or data transfer (no `PROG`, `RAW` or `READ`). They cannot race a `SCAN`: `PGM_STOPPED` requires `pgm_unsafe` = 0, and
  no area can become unsafe while stopped.
- `TEST` keeps its explicit override.

### 6.9 Logical RRAM sequences for one area (R13)

Logical order and parameters only; pin timing and the macro command set stay register settings (D8). Values marked
*pending* come from the RRAM team (§10 item 5) and are not modelled.

**Read port (compute and `SCAN`, `core_clk`).**

| Step | Action | Parameter |
|---|---|---|
| R1 | Issue {word address[21]} on the 1024-bit port, at most one read per cycle (data_bus §4.5) | — |
| R2 | Data returns at t + `RRAM_LAT` into one of `RRAM_LAT` + 1 tagged slots (M19) | `RRAM_LAT` 1 cycle default, 1–4 modelled |
| R3 | Consumer (GU/D phase or SCAN CRC fold) retires the slot; a new read cannot be consumed in its issue cycle | — |

- Reads are legal only in `RUN`, or in `PGM` with `PGM_STOPPED`, `pgm_unsafe` = 0 and the SCAN read-port reservation (§6.5).
  Reason: nothing is read while an area may still be programming (D8).
- No read-side busy/retry exists: the port is SRAM-like. A macro that needs a read wait state is a pending item
  (§10 item 5); it would raise `RRAM_LAT`, which the models already sweep.

**SPI read (`READ` mode, rpgm, metadata restore and diagnostics).** `CS#` low → `READ` opcode + 3/4 address bytes + `PAGE`
dummy cycles → shift ≤ 2 KiB into slot 0 → `CS#` high → `READ_VALID` = 1 (§6.4 rules).

**Program (`STREAM` mode, rpgm page sequencer, one area).**

| Step | Action | Exit | Parameter |
|---|---|---|---|
| P0 | Firmware: optional erase of the selected region with `RAW` (`ERASE` opcode), then `RAW RDSR` polling until not busy | not busy; timeout → `MACRO_UNSAFE` | Erase unit and need for erase: *pending* (§10 item 7) |
| P1 | Wait until n = min(`bytes_left`, `PAGE` − `ADDR` mod `PAGE`) bytes are in the ping-pong | bytes present | `PAGE` 64 B–2 KiB |
| P2 | `WREN` (skipped if `OPC` flag "WREN needed" = 0) | `CS#` high | — |
| P3 | `PROG ADDR data[n]` | `CS#` high | lanes 1/2/4, clock divider |
| P4 | Poll `RDSR` every `POLL.interval` until busy = 0 | not busy → P5; `POLL.timeout` → `MACRO_UNSAFE`, `PGM_EVENT(UNSAFE)` | `t_busy_max`: *pending*; `POLL.timeout` ≥ `t_busy_max` + margin |
| P5 | Check fail bit | pass → `ADDR` += n, `bytes_left` −= n, back to P1, or `DONE` at `bytes_left` = 0; fail → `ERR`, `ERR_ADDR` = this page | — |

- Write-verify is inside the macro (fail bit). Chip-level verify is `SCAN` after the stop FSM reaches `PGM_STOPPED` (§6.5).
- A failed page stops that area's stream. Firmware recovers per §8.1. Retry count is a firmware setting, not hardware.
- Busy, timeout and erase are parameters. The sequences do not depend on their values, so the pending answers change
  register settings only.

## 7. Boot and bring-up

Hardware view. The firmware flow, image header, firmware update and warm attach are in `docs/firmware_arch.md` §3; reset steps
R0–R6 and the WDT reset W1–W3 are in §3.2.

1. `por_n` or `wdt_rst` released: the CPU runs the boot ROM with `root_clk` = `ref_clk` (`sys_clk` 12.5 MHz, §3.2 R2).
2. After `por_n` (`SYSCTRL_FW.RESET_CAUSE.POR` = 1): the ROM programs PLL0, switches the root mux, releases the PCIe
   controller, and sets default BARs and ATU. PCIe link training completes on its own after PERST#.
   - **WDT expiry** (`RESET_CAUSE.WDT` = 1; C1): the ROM programs PLL0 and switches the root mux, but skips the PCIe release
     and BAR/ATU setup (the link and the controller are live). The rest of the boot is a **cold** boot (steps 3–4). The chip state is
     gone (`TABLE_VALID` = 0, rings disarmed), so the host must RESTORE: firmware re-validates (full SCAN; RRAM contents
     persist) before `RUN`. The WDT never takes the warm path.
   - **Deliberate CPU-only reset** (`HOSTREG_FW.CPU_CTRL.RST`, `CRG.SW_RST.CPU`, firmware-update activate; C2, P2-8):
     warm boot; PLL0 and PCIe are live and step 2 is skipped. `RUN`, the rings and the link are kept and firmware warm-attaches (`docs/firmware_arch.md` §3).
3. **Boot source.** `SYSCTRL.STRAP.BOOT_SRC[1:0]`, latched at `por_n` release, overridden to host load by
   `HOSTREG_FW.CPU_CTRL.BOOT_HOST` = 1. *Strap encoding: P4-12 (user 2026-10-07).*

   | `BOOT_SRC` | Behaviour |
   |---:|---|
   | 0 (default, pull-downs) | QSPI; on failure fall back to host load |
   | 1 | Host load only (QSPI not touched) |
   | 2 | QSPI only; on failure halt with `BOOT_STATUS.ERR` set (no fallback) |
   | 3 | Debug halt: the ROM parks in a loop for JTAG (bring-up/DFT) |

   - (a) **QSPI (normal chip boot, user 2026-10-07; no XIP).** The ROM, through the QSPI controller (§5.8) in x1 mode at
     ≤ 25 MHz: issues soft reset (0x66, 0x99), reads the JEDEC ID (0x9F; 0x00/0xFF = no flash), reads the boot-loader header
     at `BL_OFF` with 0x03 (3-byte address), checks it, copies the payload into ITCM `BL_BASE` while the QSPI CRC engine
     accumulates, checks the CRC and jumps to `entry`. There is one boot-loader image (C4): on any failure the ROM goes to
     host load (`BOOT_SRC` = 0) or halts with `BOOT_STATUS.ERR` (`BOOT_SRC` = 2). Each command is bounded by `QSPI_TO`; the
     whole QSPI attempt by `BOOT_QSPI_TO` (default 500 ms). The boot loader then loads the single firmware image at `FW_OFF`
     and checks its CRC (`docs/firmware_arch.md` §3), using the same controller (it may switch to x4 and a faster `QDIV`);
     on failure it falls back to host load under the same `BOOT_SRC` rule.
   - (b) **Host load (recovery and alternative).** The ROM signals `MBOX.F2H_DB` cause BOOT and waits for
     `MBOX.H2F_STATUS.PENDING`. Meanwhile the host writes the firmware image (header + payload, P2-12 header) into ITCM/DTCM through
     BAR2 and writes `HOSTREG_FW.H2F_DB`. The ROM checks the header and payload CRC32C, writes `MBOX.H2F_ACK` and jumps.

   Boot stages and error codes are recorded in `SYSCTRL_FW.BOOT_STATUS` (`docs/firmware_arch.md` §3.4). A signature check is
   a reserved hook (`flags.SIGNED`, §10 item 1); the CRC is the baseline.
4. Firmware:
   - releases `core` reset and runs SRAM BIST on the hub and tile buffers;
   - checks the tree with a broadcast `CTRL` read of `NODE_ID` from all nodes;
   - clears `SYSCTRL.PGM_STOP` (the chip resets into `PGM`, stopped) and reads each RRAM macro's ID through rpgm `RAW`;
   - reads and validates persistent metadata from RRAM area 0 through the rpgm SPI READ path (§6.7), not the QSPI boot flash;
   - completes §6.7's stopped restore, DIR_VALID, SCAN and mirror validation (after a WDT expiry this is the host-driven
     RESTORE of C1);
   - sets chip mode = RUN (§5.5);
   - clears `HDMA.CTRL.ING_STOP` and reports `READY` in MBOX. The driver may arm its ring pair (§5.7) at any time; steps are
     admitted only after this point.

## 8. Interrupts and errors

**PLIC** (APB-SYS + 0x40_0000, §4.2): 64 sources (ID 0 = none), one context (hart 0, M-mode), 3-bit priorities (0 = masked),
standard RISC-V PLIC register offsets (`plic` block). Every source is a **level**: the block's sticky status AND its
interrupt enable; core-domain levels are synchronized at the gateway (§3.3 C20). Firmware writes the priorities at boot; the
defaults below are recommendations. *Source numbering and priorities: P4-13 (user 2026-10-07).*

| PLIC ID | Source (status register) | Prio | Host visibility |
|---:|---|---:|---|
| 1 | HDMA ING: reject record written, ring error (`HDMA.IRQ_STATUS`) | 2 | MSI-X 0/1 by hardware (§4.4) |
| 2 | HDMA EGR: output write error | 2 | Error completion `OUT_WRITE_ERR` |
| 3 | HDMA PGM: all-done, entry error (`PGM_DONE`, `PGM_ERR`) | 4 | Via firmware (MBOX job events) |
| 4 | HDMA `LINK_LOST` (host-reset event drained, `QUEUE_EPOCH` incremented, ring pair disarmed, §5.2) | 6 | MSI-X 2 after re-arm |
| 5 | `POF.FENCE` set, with cause PERST / DL_DOWN / HOT_RESET / FLR (§5.1); a WDT fence is seen by the rebooted firmware in `POF.CAUSE_WDT` | 6 | Via firmware after the link returns |
| 6 | PCIe shell: link up/down, BME change (`PCIE_SHELL.EVENT`) | 3 | Standard PCIe |
| 7 | PCIe AER events | 3 | Standard PCIe (AER) |
| 8 | MBOX `H2F_STATUS.PENDING` | 4 | — |
| 9 | MBOX `H2F_STATUS.OVERRUN` (driver bug; firmware logs and clears it) | 1 | Via firmware (event) |
| 10 | PGM hub events: all-done, `ABORT_DONE` | 4 | Via firmware |
| 11 | PGM hub errors: any-error, push timeout, `STREAM_OVF`, `PGM_DRAIN_TO`, `UNSAFE` (any `MACRO_UNSAFE` / `pgm_unsafe`), refused credit reseed | 5 | Via firmware |
| 12 | SCAN: ALL_VALID / SCAN_ERROR (returned region or n_words mismatch) | 4 | Firmware reads the bank and compares DTCM expected CRCs |
| 13 | Tile/node ALARM via the up tree: any unmasked tile `ERR_STATUS` bit (`tile.json` 0x008, `ALARM_MASK`), including `ERR_STATUS.NUMERIC` and `RPGM` (rpgm `PGM` flit dropped while frozen or not in `STREAM`, refused `READ`, `PGM_EVENT(ERR)`), and node alarms (data_bus §6.3, §9.6) | 3 | Via firmware |
| 14 | `hub_fatal_lockstep`: `HUB_ERR.LOCKSTEP` (hub 0x84; SYNC `err`). Not masked by `HUB_ERR_MASK` (data_bus §8.2, §8.5) | 7 | **MSI-X 4 by hardware** (`FATAL_CAUSE.LOCKSTEP`) |
| 15 | `hub_fatal_seq`: sequencer FAULT, any of `HUB_ERR.UP_PROTO` / `STATUS_UNEXPECTED` / `CTX_ACK` / `X_CREDIT` / `H_UP` / `Y_UP` / `SYNC1_UNEXPECTED` / `SEQ_WDOG`. Not masked | 7 | **MSI-X 4 by hardware** (`FATAL_CAUSE.SEQ_FAULT`) |
| 16 | `hub_fatal_proto`: `HUB_ERR.ING_PROTO` (doorbell tag mismatch, §5.2.5). Not masked | 7 | **MSI-X 4 by hardware** (`FATAL_CAUSE.HUB_PROTO`) |
| 17 | `hub_err_irq`: OR of `HUB.ERR_STATUS` (0x58: `MODE_ERR` / `REG_ERR` / `CONFIG_LOCK` / `EP_MAP` / `BOUNDS`) and `HUB_ERR.TREE_INIT` unless masked by `HUB_ERR_MASK` (tree-ready handshake failure, data_bus §5.2; not fatal) | 3 | Via firmware |
| 18 | `hub_validate_irq`: `HUB.VALIDATE_STATUS.DONE` (hub 0x18, `docs/firmware_arch.md` §6.2) | 4 | — |
| 19 | `hub_reject_irq`: level `HUB.REJECT_STATUS.PENDING` (hub 0x9C) after an admission reject (`LAYER_SLOT`, `STEP_HEADER`, `BATCH_LIMIT`, `RECORD_CONFIG`, `OUTPUT_LENGTH`, …; data_bus §8.1) | 1 | Error completion by hardware (§5.2.3); no buffer overrun |
| 20 | SYSCTRL: `MODE_ERR` (refused MODE write), mode commit done | 3 | Via firmware |
| 21 | CRG: `SWRST_REFUSED` (refused `sw_rst PGM`), `PLL_UNLOCK`, throttle entered | 6 | `PLL_UNLOCK`: MSI-X 4 by hardware |
| 22 | PVT alarm (above `ALARM_TH`) | 3 | Via firmware (event THERMAL) |
| 23 | PVT trip (above `TRIP_TH`; hardware throttle, §3.1) | 6 | **MSI-X 4 by hardware** (`FATAL_CAUSE.THERMAL`) |
| 24 | WDT warning (`WDT.STATUS.WARN`). Expiry is not a PLIC source: it asserts the whole-chip `wdt_rst` (§3.2, C1) | 5 | Expiry: **MSI-X 4 by hardware**, `HOSTREG.FATAL_CAUSE.WDT` (survives the reset) |
| 25 / 26 | TIMER 0 / 1 | 2 | — |
| 27 | UART | 1 | — |
| 28 | I2C | 1 | — |
| 29 | GPIO | 1 | — |
| 30 | QSPI: command done, timeout | 2 | — |
| 31 | OTP: load/program done, error | 1 | — |
| 32 | HDMA internal: AXI error on a chip-side slave (S3/S4), tag-table error | 7 | **MSI-X 4 by hardware** (`FATAL_CAUSE.HDMA`) |
| 33–63 | Reserved (tied 0) | — | — |

CLINT supplies the machine timer (`mtime`, 25 MHz) and software interrupts; they are not PLIC sources.

**Fatal routing (G15).** *P4-14 (user 2026-10-07): hardware-direct.* The fatal causes in `HOSTREG.FATAL_CAUSE`
(`LOCKSTEP`, `SEQ_FAULT`, `HUB_PROTO`, `WDT`, `THERMAL`, `PLL_UNLOCK`, `HDMA`) set `HOST_IRQ_STATUS.FATAL` and request MSI-X
vector 4 directly in hardware; the same events also reach the PLIC so firmware can stop ingress, log and post event FATAL
(`docs/firmware_arch.md` §10 R9). Alternative rejected: forwarding through firmware, because the WDT and a hung CPU are among
the causes, and the host must learn of them without firmware. For `WDT` the vector is sent before the whole-chip reset
(§3.2 W1–W3, C1); `FATAL_CAUSE` survives that reset, so the driver reads the cause afterwards.

**Configuration errors (G21).** The former single row "configuration write during RUN; bad metadata…" covers two cases:

| Case | Detection | Effect | Host visibility |
|---|---|---|---|
| A configuration-window write when it is not allowed: during `RUN` (`MODE_ERR`) or in `PGM` after a successful validation (`CONFIG_LOCK`) | Hub APB slave (§5.6.3) | Write ignored (`PSLVERR`); sticky `HUB.ERR_STATUS` + PLIC 17. `TABLE_VALID` and `RUN` are **unaffected**; inference continues | Via firmware (event ERROR) |
| Validation failure in a configuration session: bad metadata, EP map, region overlap/bounds, mirror or image CRC (§6.7a) | VALIDATE / firmware checks | Sticky status with first-error slot/region ID; `TABLE_VALID` stays clear and `RUN` entry is refused | MBOX response `VALIDATION` (`docs/firmware_arch.md` §6.3) |

Errors are sticky in each block's status register until firmware clears them (`FATAL_CAUSE` and `HOST_IRQ_STATUS` are
cleared by the host). Firmware logs them to MBOX and raises `F2H_DB`.

### 8.1 Recovery actions (R14)

One action per fault. Each action reuses an existing mechanism; none adds hardware.

| Fault | Detection | Action | Ref |
|---|---|---|---|
| PGM stop does not drain | `PGM_DRAIN_TO` IRQ (stop FSM stays in S2) | Firmware first resumes (clear `PGM_STOP`) once; if the stream still cannot complete, it aborts the area (A1–A5) and reprograms that region from its start | §6.8 |
| PGM abort requested (host cancel or firmware decision) | `ABORT_DONE[a]` | Mark the area's in-progress class regions invalid; TABLE_VALID stays clear; re-arm and reprogram those regions from their start before any `SCAN` | §6.8 |
| Macro busy timeout | `MACRO_UNSAFE[a]`, `PGM_EVENT(UNSAFE)` | Abort the area, then `MACRO_RECHECK`; if the macro has a reset pin, `MACRO_RESET`; if both fail, report the area failed to the host (power cycle needed). RUN stays refused while `pgm_unsafe` = 1 | §6.8, §10 item 5 |
| Page program fail bit | `PGM_EVENT(ERR)`, `ERR_ADDR` | Abort the area, reprogram the failing region; on repeat failure use the tile remap spare row, else report the region failed | §6.4, §6.5 |
| Failed `SCAN` (CRC mismatch or `SCAN_ERROR`) | Firmware CRC compare / SCAN_ERROR IRQ | Keep TABLE_VALID clear; reprogram only the failing (area, region); after a repeat failure remap a spare row, else report it failed | §6.5, §6.7 |
| Malformed descriptor or micro-batch header | Admission checks (`LAYER_SLOT`, `STEP_HEADER`, `BATCH_LIMIT`, `RECORD_CONFIG`, `OUTPUT_LENGTH`) | Reject that micro-batch before any pass with an error completion naming layer/step/epoch; the chip keeps serving later micro-batches | §5.2, §8 |
| Malformed PGM descriptor or image directory | Directory/bounds validation, `STREAM_OVF`, DIR_VALID clear | Refuse the PROGRAM request through MBOX before streaming; the installed image stays valid if no region was touched | §6.7, §6.7a |
| PCIe link loss or reset (PERST#, DL_Down, FLR) | `POF.FENCE`, HDMA `LINK_LOST` | Coordinated abort: RUN discards the in-flight step (`sw_rst core`); PGM runs A1–A5 for all areas. Driver re-enumerates, rewrites rings and resubmits the lost micro-batches (new `QUEUE_EPOCH`). RRAM contents are unaffected; firmware re-enters RUN through the §5.5 entry checks, repeating §6.7 validation if TABLE_VALID is clear | §5.1, §5.2 |
| Watchdog expiry (firmware hung) | WDT; MSI-X 4 with `FATAL_CAUSE.WDT` | Whole-chip reset except PCIe, `POF` and por-only status (§3.2 W1–W3, C1). The in-flight step and all queued micro-batches are lost; inference does not continue. The ROM cold-boots; the driver sees `RESET_CAUSE.WDT`, re-arms its rings (new `QUEUE_EPOCH`) and RESTOREs: firmware re-validates with a full SCAN (RRAM contents persist) before `RUN`, then the driver resubmits | §3.2, §7 |

## 9. SRAM total (updated)

| Block | Size |
|---|---:|
| Tiles: 74,624 B/tile × 64 = x FIFO 8,256 B + h buffer (FP8 + scales) 19,008 B + y accumulators 40,960 B + accumulator RF 1,280 B + rpgm ping-pong 4,096 B + operand staging 1,024 B (2 × R × 64 B X + 2 × R × 64 B scales, both double-buffered) (architecture.md §6) | 4,775,936 B (4.55 MiB) |
| Hub: ingress, h assembler, egress, work list (architecture.md §6) | 753,664 B (0.72 MiB) |
| Tiles: D-commit buffer flops, 80 × R FP32 = 1,280 B/tile × 64 (P3-11, user 2026-10-07; data_bus §9.5; `metadata_check.py --tile-registers` `d_commit_buffer_*`) | 81,920 B (80 KiB) |
| *Hub and tiles subtotal* | *5,611,520 B (5.35 MiB)* |
| PGM hub staging (rpgm buffers are in the tile row) | 16 KiB |
| RISC-V ITCM + DTCM + ROM | 272 KiB |
| MBOX, HDMA descriptor caches, PCIe controller buffers | ~48 KiB |
| **Total** (includes operand staging and the D-commit buffer) | **~5,955,584 B (~5.68 MiB)** |

The D-commit buffer (drains one y row per cycle) is flops, not SRAM, but is counted here since its acceptance (v0.9: total
5,873,664 B + 81,920 B).

The rpgm 4 KiB is counted once. CTX/descriptor/validity/phase control flops
are outside this SRAM subtotal. Added tile state follows data_bus §9 (SRAM shapes §9.5);
hub control RF follows §5.6.3. Reproduce with
`python3 model/metadata_check.py --tile-registers` and
`python3 model/metadata_check.py --hub-registers`. Earlier SRAM estimates are
preserved in [chip_arch_history.md](chip_arch_history.md).
Persistent metadata is RRAM. M8 keeps y/ingress/egress SRAM fixed; D sweeps
and BF16/FP32 output segments reuse it.

## 10. Open items

1. **Firmware security (pending; owner: product/board team).** Whether signed firmware and a signed weight image are
   required. Depends on the product security policy. Not modelled or decided here; the ROM CRC check (§7) is the baseline.
2. ~~External QSPI boot flash~~ **Decided (user 2026-10-07): required.** It is the default boot source (§7 step 3a); host load
   stays as the strap-selected alternative.
3. **Possible simplifications** (since programming has no performance requirement, D8):
   - HDMA's credit-aware PGM queue could become firmware-driven chunk copies, which would drop the `pgm_avail` sideband.
   - The PGM hub staging could shrink from 8 slots to 2.

   Both are small savings (under 20 KiB of SRAM and a little control logic). They are kept for now because they also make the
   debug host-push path safe.
4. **Supply droop from lockstep start.** All 64 MAC arrays start each pass in the same cycle, which causes a large di/dt step.
   NVIDIA addresses this kind of droop with per-domain adaptive clocking: the NAFLL, a frequency-locked loop that slows the
   clock during supply noise (US10659063B2; Xavier power guide). Options for us:
   - (a) TEST-only per-quadrant delay (`DN_EXTRA_DLY`, data_bus §7.3) permits
     droop experiments. RUN requires every delay to be zero. Adopting a RUN
     stagger would change the fixed strict-lockstep contract and needs a decision.
   - (b) A droop detector that stretches `core_clk` for the whole domain. This keeps lockstep, because all tiles see the same clock.
   - (c) Static voltage margin.

   Decide this once there is a power model.
5. **RRAM macro reset pin and worst-case busy time (pending; owner: RRAM team).** Does each area's macro have a reset pin that aborts an internal
   program operation and returns it to a known not-busy state? If yes, `CTRL MACRO_RESET` pulses it before an `RDSR` (§6.8).
   If no, an area left `MACRO_UNSAFE` clears only by `MACRO_RECHECK` (or power cycle). Also needed: the worst-case macro busy
   time `t_busy_max`, to set the `POLL` timeout (§6.9 P4). Depends on the macro datasheet.
6. **Programming time stays informational** (§6.6, D8): the v0.2 stop/abort and page rules add no performance target, and
   none should be derived from `model/pgm_check.py`.

7. **Erase granularity (pending; owner: RRAM team).** The partial-region patch flow assumes erase/program does not disturb bytes outside
   the selected class region. Confirm erase granularity and alignment with the
   RRAM macro. If erase units span regions, firmware must preserve and reprogram
   every affected region. No atomic power-fail patch guarantee is made. Sets the §6.9 P0 erase step.
8. **Physical area and timing:** measure phase bias, prefetch and slice flops,
   hub control RF, scale multiply/accumulate pipelines and context-loader service.
   M23 models charge full bitmap clear, routed-occurrence dedup and parallel
   recipe lookup without overlap. Their stated controller throughput still
   needs implementation timing measurement.
   They do not simulate worklist-pool reservation timestamps or pressure-dependent
   waits; the input worklist is normalized and ready (§5.6.2).

Closed on 2026-09-30 (user): the RRAM SPI command set follows the SPI NOR model and is register-configurable; nothing is read during
programming; there is no programming-speed target; background programming while serving is out of scope.

## 11. Decided choices (user 2026-10-07)

Phase 4 choices not covered by D1–D16. The user decided all of them on 2026-10-07; changed items are also D17–D19.
Phase 2 choices (P2-*) are in `docs/firmware_arch.md` §14; P2-7/P2-8 changes (WDT scope, warm boot) are reflected in §3.2 and §7.

| ID | Choice | Status | Reason |
|---|---|---|---|
| P4-1 | One core PLL (PLL0) plus a glitch-free `ref_clk`/PLL root mux before one divider chain (§3.1) | Accepted | Boot runs before lock with the same ratios; a second PLL buys nothing at these ratios |
| P4-2 | `sys_clk` = root/2 independent of `CORE_DIV`; hardware PVT trip forces `CORE_DIV` = 2, firmware-only release (§3.1) | Accepted (supersedes "sys_clk = core/2") | Throttle slows the whole lockstep domain together; every core boundary is already async, and UART/QSPI/PCIe timing stay fixed |
| P4-3 | `CRG.SW_RST` bit map with `CORE`, `PCIE_APP`, `PCIE_CORE` held at reset; `HDMA` reset disarms rings and bumps `QUEUE_EPOCH` (§3.2) | Accepted | Matches the boot order (ROM releases PCIe, firmware releases core) and P2-15 |
| P4-4 | `pgm_avail` computed on the sys side from staging allocation and per-area credit-return toggles; reseed by handshake (§3.3 C15) | Accepted | A core-domain `pgm_avail` sampled in sys could read high transiently and over-fetch |
| P4-5 | 8-bit slave-side AXI ID with master index in `[7:6]`; outstanding depths; DECERR/SLVERR mapping (§4.1) | Accepted | Gives the PGM hub a fixed `AWID` decode and bounds every FIFO depth |
| P4-6 | APB-SYS and APB-PCIE sub-maps; CLINT and PLIC as APB-SYS slaves; HOSTREG as a fifth APB tap (§4.2) | Accepted | All register windows get fixed, checker-verified offsets; PLIC/CLINT latency is irrelevant to firmware that is off the data path |
| P4-7 | MSI-X vectors 0 CPL, 1 ING_ERR, 2 QUEUE, 3 MBOX, 4 FATAL; table/PBA inside the IP in BAR0 at 0x700_0000 (§4.4) | Accepted | One vector per driver action; no PGM vector because programming is firmware-owned |
| P4-8 | PCIe shell sideband set; FLR completed by hardware; BME = 0 pauses HDMA (§5.1) | Accepted | Vendor-neutral shell (D13); FLR meets 100 ms without firmware |
| P4-9 | Ring pair: 64 B descriptors / 32 B completions, phase bit, tail doorbell (required), in-order completion, no completion-head doorbell, 39-bit host addresses, HDMA-assigned ingress bank (§5.2.1–5.2.3) | Changed: tail doorbell required, no ring polling (C3); the rest accepted | The RTX 5090 cannot write BAR0 (no P2P), so the host CPU rings the doorbell after the GPU result is in host memory; in-order records make the producer's flow control trivial |
| P4-10 | `HD_TAG` step table in HDMA; hub carries tags/offsets, never host addresses; one ordered `hub2hdma` FIFO (§5.2.5) | Accepted | Ordering of output data before the completion follows from one FIFO; the hub needs no 64-bit address state |
| P4-11 | HOSTREG + 0x1000 register set (§5.7) | Accepted (`POLL_EN`/`POLL_INTERVAL` removed by C3) | Driver needs exactly ring control, status and interrupt/fatal flags (D15) |
| P4-12 | Dedicated QSPI controller (APB command engine, FIFOs, CRC32C, no AXI window); `BOOT_SRC` strap encoding; flash layout with one boot-loader and one firmware image (§5.8, §7) | Changed: single boot-loader and firmware images, no A/B (C4); controller and strap encoding accepted | Covers the decided ROM-copies-loader flow with the fewest gates; host load is the recovery path for a bad image |
| P4-13 | PLIC source numbers and default priorities (§8) | Accepted | Fatal/link sources highest; one source per block status register |
| P4-14 | Fatal errors raise MSI-X vector 4 directly in hardware (also to the PLIC) (§8) | Accepted | WDT expiry and a hung CPU are fatal causes; firmware forwarding could not report them |
| P4-15 | rpgm `MACRO_OP` register (tile window 0x7FC) as the APB path for CTRL ops 7/8 (§6.4) | Accepted | Firmware needs a register name for macro recovery; the bridge already special-cases rpgm starts |
