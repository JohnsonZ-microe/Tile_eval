"""Stdlib-only tests for the CentOS 7 replay entry; no VCS simulation."""
from pathlib import Path
import json
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import frozen_inputs


class FrozenInputsTests(unittest.TestCase):
    def make_copy(self, directory):
        repo = Path(directory) / 'repo'
        root = repo / 'Arch_UPGRADE/rev5'
        for name in frozen_inputs.source_paths(ROOT):
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(ROOT / name), str(target))
        for name in frozen_inputs.VECTOR_FILES:
            target = root / 'results/vectors' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(ROOT / 'results/vectors' / name), str(target))
        ledger = root / frozen_inputs.LEDGER
        ledger.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(ROOT / frozen_inputs.LEDGER), str(ledger))
        return root

    def test_real_snapshot_and_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'vectors'
            result = frozen_inputs.stage(dest)
            self.assertEqual(result['numeric_cases'], 1191)
            self.assertEqual(result['fault_scenarios'], 7)
            self.assertEqual(set(path.name for path in dest.iterdir()), set(frozen_inputs.VECTOR_FILES))

    def test_changed_stimulus_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_copy(tmp)
            with (root / 'results/vectors/tile0.txt').open('a') as handle:
                handle.write('corrupted stimulus\n')
            with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
                frozen_inputs.stage(Path(tmp) / 'output', root)
            self.assertFalse((Path(tmp) / 'output').exists())

    def test_changed_activation_stimulus_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_copy(tmp)
            with (root / 'tests/activation_vectors/act.txt').open('a') as handle:
                handle.write('corrupted activation stimulus\n')
            with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
                frozen_inputs.verify(root)

    def test_changed_rtl_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_copy(tmp)
            with (root / 'rtl/pe5_norm.sv').open('a') as handle:
                handle.write('// changed RTL\n')
            with self.assertRaisesRegex(ValueError, 'snapshot mismatch'):
                frozen_inputs.verify(root)

    def test_new_rtl_module_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.make_copy(tmp)
            (root / 'rtl/new_module.sv').write_text('module new_module; endmodule\n')
            with self.assertRaisesRegex(ValueError, 'inventory changed'):
                frozen_inputs.verify(root)


if __name__ == '__main__':
    unittest.main()
