import csv
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gu_power', HERE/'run.py')
flow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(flow)


class FlowTests(unittest.TestCase):
    def test_fixed_geometry_and_formats(self):
        self.assertEqual(len(flow.FORMATS), 6)
        c = flow.read_json(HERE/'config.example.json')
        flow.validate_config(c)
        for key, value in [('tokens', 5), ('clock_period_ns', 0), ('clock_period_ns', .1234),
                           ('clock_max_fanouts', [1]), ('credit_period_cycles', 0)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                flow.validate_config(dict(c, **{key: value}))

    def test_exact_window_retime_and_dumpoff_exclusion(self):
        source = ('$timescale\n1ps\n$end\n$scope module tb_tile_v4 $end\n'
                  '$var wire 1 ! clk $end\n$upscope $end\n$enddefinitions $end\n'
                  '#0\n#100001\n$dumpvars\n0!\n$end\n#105000\n1!\n'
                  '#110000\n0!\n#115000\n1!\n#120001\n$dumpoff\nx!\n$end\n#999999\n')
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp)/'in.vcd', Path(tmp)/'out.vcd'
            src.write_text(source)
            duration = flow.normalize_vcd(src, dst, dict(start_ps=100001, end_ps=120001, cycles=2, complete=True), 1.0)
            text = dst.read_text()
            self.assertEqual(duration, 2000000)
            self.assertIn('$timescale 1fs $end', text)
            self.assertIn('#499900\n1!', text)
            self.assertTrue(text.endswith('#2000000\n'))
            self.assertNotIn('dumpoff', text)
            self.assertNotIn('x!', text)

    def test_incomplete_window_rejected(self):
        with self.assertRaises(ValueError):
            flow.normalize_vcd('unused', 'unused', dict(start_ps=0, end_ps=19999, cycles=2, complete=True), 1)

    def test_truncated_vcd_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/'in.vcd'
            src.write_text('$timescale 1ps $end\n$enddefinitions $end\n#0\n0!\n#1000\n1!\n')
            with self.assertRaises(ValueError):
                flow.normalize_vcd(src, Path(tmp)/'out.vcd', dict(start_ps=0, end_ps=10000, cycles=1, complete=True), 1)

    def test_no_overlapping_hierarchy_sums(self):
        for name, expected in [('pe_u/columns[0]/lanes[0]/dot/U1', 'pe_dot32'),
                               ('pe_u/columns[0].lanes[0].dot/U1', 'pe_dot32'),
                               ('pe_u/columns_0__lanes_0__dot/U1', 'pe_dot32'),
                               ('sched_u/quant_unit/U1', 'quantizer'), ('sched_u/U1', 'scheduler'),
                               ('pe_u/rf_reg[0]', 'pe_rf_control')]:
            self.assertEqual(flow.category(name), expected)
        rows = [dict(path='pe_u/U1', ref_name='DFF', library_cell='lib/DFF',
                     internal_w='0.002', switching_w='0.003', leakage_w='0.001', total_w='0.006'),
                dict(path='rram_u/bb_i', ref_name='pe4_bb_rram_1', library_cell='',
                     internal_w='0', switching_w='0', leakage_w='0', total_w='0')]
        groups, missing = flow.aggregate(rows)
        self.assertAlmostEqual(sum(g['total_w'] for g in groups), .006)
        self.assertEqual(len(missing), 1)
        self.assertEqual(sum(g['missing_cells'] for g in groups), 1)
        with self.assertRaises(ValueError):
            flow.aggregate([rows[0], rows[0]])

    def test_nonconserving_cell_rejected(self):
        row = dict(path='U1', ref_name='DFF', library_cell='L/DFF', internal_w='1',
                   switching_w='1', leakage_w='1', total_w='1')
        with self.assertRaises(ValueError): flow.aggregate([row])

    def test_memory_unknown_and_units(self):
        counts = [dict(id=i, reads=2, writes=1, clock_cycles=10) for i in range(18)]
        rows = flow.memory_budget(counts, {}, 10)
        self.assertTrue(all(row['estimated_mw'] is None for row in rows))
        model = {'0': dict(read_pj=3, write_pj=4, clock_cycle_pj=.5, leakage_mw=2, source='test fixture only')}
        rows = flow.memory_budget(counts, model, 10)
        self.assertAlmostEqual(rows[0]['estimated_mw'], 3.5)
        self.assertAlmostEqual(rows[0]['energy_nj'], .035)
        with self.assertRaises(ValueError): flow.memory_budget(counts[:-1], model, 10)
        model['0']['source'] = ''
        with self.assertRaises(ValueError): flow.memory_budget(counts, model, 10)

    def test_library_units_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp)/'units.rpt'
            f.write_text('Time Units : 1ns\nCapacitive Load Units : 1pf\n')
            flow.ensure_units(f)
            f.write_text('Time Units : 1ps\nCapacitive Load Units : 1pf\n')
            with self.assertRaises(ValueError): flow.ensure_units(f)

    def test_tcl_syntax_and_literal_safety(self):
        tcl = shutil.which('tclsh')
        if not tcl: self.skipTest('tclsh unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            literal = 'C:/a b/[exec BAD]/$HOME/{x}/"q"'
            config = Path(tmp)/'config.tcl'
            flow.write_tcl(config, dict(value=literal, values=[literal, 'B']))
            script = 'source %s\nputs $value\nputs [lindex $values 0]\n' % flow.tcl_string(config.as_posix())
            for path in (HERE/'synth.tcl', HERE/'primetime.tcl', HERE/'foundry/check_cells.tcl'):
                script += 'set f [open %s r]; set txt [read $f]; close $f; puts [info complete $txt]\n' % flow.tcl_string(path.as_posix())
            result = subprocess.run([tcl], input=script, universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(result.stderr, '')
            self.assertEqual(result.stdout.splitlines(), [literal, literal, '1', '1', '1'])
            # Execute only CSV helper, not proprietary EDA commands.
            prefix = (HERE/'primetime.tcl').read_text().split('proc main')[0]
            result = subprocess.run([tcl], input=prefix+'\nputs [csv [list {a"b} {c,d} {}]]\n', universal_newlines=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(list(csv.reader(io.StringIO(result.stdout)))[0], ['a"b', 'c,d', ''])

    def test_no_power_report_without_real_eda_completion(self):
        with self.assertRaises(ValueError):
            flow.report(Path('unused'), {}, {'primetime': 'not run'})

    def test_no_existing_result_overwrite(self):
        import argparse
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileExistsError):
                flow.prepare(argparse.Namespace(out=Path(tmp), config=None,
                    format=None, tokens=None, clock_period_ns=None))


if __name__ == '__main__':
    unittest.main()
