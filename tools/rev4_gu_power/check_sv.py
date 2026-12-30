"""Optional static elaboration of original bench plus read-only GU probe."""
import os
from pathlib import Path
import sys

from pyslang.driver import Driver

root = Path(__file__).resolve().parents[2]
os.chdir(str(root/'rev4'))
driver = Driver()
driver.addStandardArgs()
command = ('slang -f scripts/rtl.f tb/tb_tile_v4.sv ../tools/rev4_gu_power/gu_probe.sv '
           '--top tb_tile_v4 --top rev4_gu_power_probe --timescale 1ns/1ps')
if not driver.parseCommandLine(command) or not driver.processOptions() or not driver.parseAllSources():
    driver.reportDiagnostics(False)
    sys.exit(1)
compilation = driver.createCompilation()
driver.reportCompilation(compilation, False)
sys.exit(0 if driver.reportDiagnostics(False) else 1)
