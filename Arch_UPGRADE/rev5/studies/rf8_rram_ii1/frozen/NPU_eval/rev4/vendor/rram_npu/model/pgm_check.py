#!/usr/bin/env python3
"""RRAM programming-time check for one chip (see docs/chip_arch.md §6).

Path: host memory -> PCIe Gen3 x4 (HDMA pull) -> PGM hub -> data-bus PGM flits -> 64 rpgm -> SPI -> RRAM area.
Every area is programmed in parallel, so chip time = max(per-area time, PCIe time).

Per page the rpgm sends  opcode + address + dummy + page data  over SPI, then polls STATUS until the RRAM macro
finishes its internal write-verify (t_prog). With --overlap the macro accepts the next page while programming
(cache-program style), so the SPI transfer hides under t_prog.

The RRAM numbers (page size, t_prog, SPI clock and width) are placeholders until the RRAM team provides them.

Usage: python3 model/pgm_check.py [--gb IMAGE_GB] [--spi-mhz 50] [--lanes 1] [--page 256] [--t-prog-us 10]
"""
import argparse
import ffn_perf as ffn

AREAS = ffn.TILES
METADATA_BYTES = 65536  # one reserved area-0 image region, not one per area


def area_rate(spi_mhz, lanes, page, t_prog_us, overlap, cmd_bytes=5, dummy_clk=0, poll_clk=16):
    """Bytes/s one rpgm can push into its RRAM area."""
    clk_s = 1 / (spi_mhz * 1e6)
    # command + address go out on 1 lane; data on `lanes`; each poll = opcode + status byte on 1 lane
    t_xfer = (cmd_bytes * 8 + dummy_clk + page * 8 / lanes) * clk_s
    t_poll = poll_clk * clk_s
    t_page = max(t_xfer, t_prog_us * 1e-6) + t_poll if overlap else t_xfer + t_prog_us * 1e-6 + t_poll
    return page / t_page


def main():
    ap = argparse.ArgumentParser()
    default_weights = ffn.layer_bytes()
    ap.add_argument("--gb", type=float, default=None,
                    help="total image GB including area-0 metadata; default from ffn.layer_bytes()")
    ap.add_argument("--metadata-bytes", type=int, default=METADATA_BYTES,
                    help="metadata bytes included in --gb, programmed only in area0")
    ap.add_argument("--pcie-gbs", type=float, default=3.15, help="useful PCIe Gen3 x4 bandwidth")
    ap.add_argument("--spi-mhz", type=float, default=50)
    ap.add_argument("--lanes", type=int, default=1, choices=[1, 2, 4])
    ap.add_argument("--page", type=int, default=256, help="RRAM program page (bytes)")
    ap.add_argument("--t-prog-us", type=float, default=10, help="RRAM page program + verify time (placeholder)")
    ap.add_argument("--overlap", action="store_true", help="macro accepts next page while programming")
    a = ap.parse_args()

    if a.gb is None:
        a.gb = (default_weights + a.metadata_bytes) / 1e9

    if a.metadata_bytes < 0 or a.gb * 1e9 < a.metadata_bytes:
        ap.error("image size must contain the nonnegative metadata region")
    payload = a.gb * 1e9 - a.metadata_bytes
    per_area = payload / AREAS + a.metadata_bytes  # slowest area0, not the average
    r = area_rate(a.spi_mhz, a.lanes, a.page, a.t_prog_us, a.overlap)
    t_area = per_area / r
    t_pcie = a.gb * 1e9 / (a.pcie_gbs * 1e9)
    print(f"Image {a.gb:.9f} GB: weights {payload/1e9:.9f} GB + area0 metadata {a.metadata_bytes} B")
    print(f"Weight payload {payload/AREAS:.0f} B/area; largest area0 image {per_area:.0f} B")
    print(f"Selected: SPI x{a.lanes} @ {a.spi_mhz:.0f} MHz, page {a.page} B, t_prog {a.t_prog_us} us, "
          f"overlap={a.overlap}")
    print(f"  per area {r/1e6:6.2f} MB/s, chip {r*AREAS/1e9:5.2f} GB/s -> {t_area:6.1f} s "
          f"(PCIe alone {t_pcie:.1f} s, PCIe load {min(1, r*AREAS/1e9/a.pcie_gbs)*100:.0f}%)\n")

    print("Sweep: chip programming time for one layer image (s); PCIe floor = %.1f s" % t_pcie)
    hdr = "  SPI           " + "".join(f"t_prog={t:>4}us " for t in (0, 1, 10, 100))
    print(hdr)
    for mhz, lanes in ((25, 1), (50, 1), (100, 1), (50, 4), (100, 4)):
        row = f"  x{lanes} @{mhz:4d} MHz "
        for t in (0, 1, 10, 100):
            rr = area_rate(mhz, lanes, a.page, t, a.overlap)
            row += f"{max(per_area / rr, t_pcie):13.1f}  "
        print(row)
    print("\nBuffer check: rpgm ping-pong 2 x 2 KB drains a chunk in "
          f"{2048 / r * 1e6:.0f} us; the hub refills 64 areas x 2 KB in "
          f"{AREAS * 2048 / (a.pcie_gbs * 1e9) * 1e6:.0f} us at the PCIe rate.")


if __name__ == "__main__":
    main()
