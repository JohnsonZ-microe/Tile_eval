"""Regression checks for the candidate's independently versioned RQ monitor."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import prepare_benches as benches
import run_vcs


class CandidateBenchTests(unittest.TestCase):
    def test_generated_files_are_reproducible(self):
        with contextlib.redirect_stdout(io.StringIO()):
            benches.prepare(check=True)

    def test_original_numerical_and_identity_checks_remain(self):
        original=(benches.HERE/'frozen/Tile_eval/rev4/tb/tb_tile_v4.sv').read_text(encoding='utf-8')
        profiles=json.loads((benches.HERE/'profiles.json').read_text(encoding='utf-8'))
        for name,policy in profiles.items():
            candidate=benches.derive(original,policy)
            # Every original check remains, except the obsolete admission predicate.
            original_checks=[line.strip() for line in original.splitlines()
                             if '$fatal' in line or '$display("FAIL' in line or '$display("PASS' in line]
            for line in original_checks:
                self.assertIn(line,candidate,name)
            for start,end in (('            if (dut.sched_u.cons_fire) begin',
                               '            rq_probe_cycle++;'),):
                offset=original.index('begin : rq_identity_monitor')
                block=original[original.index(start,offset):original.index(end,offset)]
                self.assertTrue(block in candidate,name+': identity/latency checker changed')
            self.assertIn("RQ_SAME_EDGE_REUSE = 1'b%d" % int(policy['same_edge_pop_push']),candidate)
            self.assertIn("RRAM_SAME_EDGE_REUSE = 1'b%d" % int(policy['same_edge_credit']),candidate)

    def test_preflight_rejects_tampered_or_incomplete_checker(self):
        inputs=benches.HERE/'validation-inputs-v1'
        with tempfile.TemporaryDirectory() as temporary:
            directory=Path(temporary)
            manifest=json.loads((run_vcs.BENCHES/'manifest.json').read_text())
            for rel in manifest['files']:
                target=directory/rel;target.parent.mkdir(parents=True)
                target.write_bytes((run_vcs.BENCHES/rel).read_bytes())
            (directory/'manifest.json').write_text(json.dumps(manifest))
            with mock.patch.object(run_vcs,'BENCHES',directory):
                run_vcs.verify_inputs(inputs)
                path=directory/'rram_ii1/tb_tile_v4.sv'
                saved=path.read_bytes();path.write_bytes(saved+b'\n// altered\n')
                with self.assertRaisesRegex(ValueError,'candidate checker changed'):
                    run_vcs.verify_inputs(inputs)
                path.write_bytes(saved)
                del manifest['files']['rf8/tb_tile_v4.sv']
                (directory/'manifest.json').write_text(json.dumps(manifest))
                with self.assertRaisesRegex(ValueError,'incomplete candidate checkers'):
                    run_vcs.verify_inputs(inputs)


if __name__=='__main__':unittest.main()
