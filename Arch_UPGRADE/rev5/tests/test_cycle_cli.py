import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[1]

class CycleCliTests(unittest.TestCase):
    def run_profile(self,*args):
        return subprocess.run([sys.executable,'-B',str(ROOT/'scripts/profile_cycles.py'),*args],
                              cwd=str(ROOT),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              universal_newlines=True,timeout=30)

    def test_no_environment_and_explicit_sweep(self):
        p=self.run_profile('--kind','vector','--d','512')
        self.assertEqual(p.returncode,0,p.stderr)
        report=json.loads(p.stdout)['reports'][0]
        self.assertIsNone(report['finish_cycle'])
        self.assertTrue(report['unresolved'])
        p=self.run_profile('--kind','vector','--d','512','--environment',
                           str(ROOT/'tests/cycle_environment.json'),'--sweep','coef_delay_scale=1,20,100')
        self.assertEqual(p.returncode,0,p.stderr)
        rows=json.loads(p.stdout)['reports']
        self.assertEqual([r['finish_cycle']-rows[0]['finish_cycle'] for r in rows],[0,19,99])

    def test_incomplete_evidence_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'evidence.json'
            path.write_text(json.dumps(dict(status='passed',checks={'fake':{}},source_hashes={'model/tile_cycles.py':'0'})))
            p=self.run_profile('--evidence',str(path))
            self.assertNotEqual(p.returncode,0)
            self.assertIn('inventory',p.stderr)

if __name__=='__main__':unittest.main()
