"""Native tcsh launcher integration tests; fake runner, never RTL evidence.

Linux only: set REV5_TEST_CSH to a real csh/tcsh executable. No VCS required.
"""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
CSH = os.environ.get('REV5_TEST_CSH')


@unittest.skipUnless(sys.platform.startswith('linux') and CSH,
                     'requires Linux and REV5_TEST_CSH')
class CshLauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='rev5 csh test ')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / 'repo with spaces'
        self.root = self.repo / 'Arch_UPGRADE/rev5'
        (self.root / 'scripts').mkdir(parents=True)
        (self.root / 'tools').mkdir()
        for name in ('launch_vcs.csh', 'vcs_worker.csh'):
            shutil.copyfile(str(ROOT / 'scripts' / name),
                            str(self.root / 'scripts' / name))
        (self.root / 'tools/frozen_inputs.py').write_text(
            'import os, sys\nprint("TEST_STUB frozen check")\n'
            'sys.exit(int(os.environ.get("TEST_FREEZE_RC", "0")))\n')
        (self.root / 'scripts/run_vcs.py').write_text('''
from pathlib import Path
import json, os, sys, time
out = Path('results/vcs-test-stub')
out.mkdir(parents=True)
(out / 'generate-vector.log').write_text('TEST_STUB: no RTL simulation\\n')
(out / 'manifest.json').write_text(json.dumps({
    'dynamic_rtl': 'not_run', 'scope': 'launcher test stub only',
    'argv': sys.argv[1:]}))
print('TEST_STUB runner started', flush=True)
time.sleep(float(os.environ.get('TEST_RUN_SLEEP', '0')))
rc = int(os.environ.get('TEST_RUN_RC', '0'))
(out / 'test-run.log').write_text('TEST_STUB exit={}\\n'.format(rc))
print('TEST_STUB runner exit={}'.format(rc), flush=True)
sys.exit(rc)
''')
        shutil.copyfile(str(self.root / 'scripts/run_vcs.py'), str(self.root / 'scripts/run_timing.py'))
        self.git('init', '-q')
        self.git('add', '.')
        self.git('-c', 'user.name=Rev5 launcher test', '-c',
                 'user.email=rev5-test@example.invalid', 'commit', '-qm', 'fixture')
        self.commit = self.git('rev-parse', 'HEAD').strip()
        dummy = self.base / 'fake vcs'
        dummy.write_text('#!/bin/sh\nexit 0\n')
        dummy.chmod(0o755)
        self.products = self.base / 'Products with spaces'
        self.env = os.environ.copy()
        self.env.update(PRODUCTS_DIR=str(self.products),
                        LOGS_DIR=str(self.base / 'logs with spaces'),
                        REV5_CSH=str(Path(CSH).resolve()),
                        REV5_PYTHON=sys.executable, VCS=str(dummy))

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo)] + list(args),
                                       universal_newlines=True)

    def launch(self, action='start'):
        return subprocess.run([self.env['REV5_CSH'], '-f',
                               'scripts/launch_vcs.csh', action],
                              cwd=str(self.root), env=self.env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=20)

    def logdir(self):
        return Path((self.products / 'rev5-latest-log.txt').read_text().strip())

    def await_completion(self):
        path = self.logdir() / 'exit_code.txt'
        until = time.monotonic() + 12
        while not path.exists() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertTrue(path.exists(), self.launch('status').stdout)
        return int(path.read_text().strip())

    def test_success_snapshot_and_collected_logs_with_spaces(self):
        # An uncommitted change must not leak into the archived source.
        (self.root / 'scripts/run_vcs.py').write_text('raise RuntimeError("dirty")\n')
        result = self.launch()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('SOURCE_COMMIT: ' + self.commit, result.stdout)
        self.assertEqual(self.await_completion(), 0)
        log = self.logdir()
        self.assertEqual((log / 'state.txt').read_text().strip(), 'FINISHED')
        manifest = json.loads((log / 'vcs-test-stub/manifest.json').read_text())
        self.assertEqual(manifest['dynamic_rtl'], 'not_run')
        self.assertEqual(manifest['argv'],
                         ['--suite', 'all', '--step-suite', 'full', '--frozen-vectors'])
        self.assertTrue((log / 'vcs-test-stub/test-run.log').exists())
        run = Path((self.products / 'rev5-latest-run.txt').read_text().strip())
        self.assertTrue((run / 'source.tar').exists())
        self.assertEqual((log / 'source-commit.txt').read_text().strip(), self.commit)
        status = self.launch('status')
        self.assertEqual(status.returncode, 0, status.stdout)
        self.assertIn('EXIT_CODE: 0', status.stdout)
        self.assertIn('FINISHED', status.stdout)

    def test_timing_mode_passes_frozen_flag_and_records_mode(self):
        result = self.launch('timing')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.await_completion(), 0)
        log = self.logdir()
        self.assertEqual((log / 'run-mode.txt').read_text().strip(), 'timing')
        manifest = json.loads((log / 'vcs-test-stub/manifest.json').read_text())
        self.assertEqual(manifest['argv'], ['--frozen'])

    def test_missing_vcs_is_explicit_and_does_not_start(self):
        self.env['VCS'] = '/nonexistent/rev5-vcs-test'
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('executable not found', result.stdout)
        self.assertIn('No simulation was started', result.stdout)
        self.assertFalse((self.products / 'rev5-latest-run.txt').exists())

    def test_failed_frozen_check_has_completion_and_no_worker(self):
        self.env['TEST_FREEZE_RC'] = '9'
        result = self.launch()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn('preparation failed', result.stdout)
        self.assertEqual(self.await_completion(), 2)
        self.assertFalse((self.logdir() / 'launcher.pid').exists())
        self.assertEqual((self.logdir() / 'state.txt').read_text().strip(),
                         'PREPARATION_FAILED')

    def test_runner_failure_preserves_exit_code_and_logs(self):
        self.env['TEST_RUN_RC'] = '7'
        result = self.launch()
        self.assertEqual(self.await_completion(), 7, result.stdout)
        self.assertIn(result.returncode, (0, 7), result.stdout)
        status = self.launch('status')
        self.assertEqual(status.returncode, 1, status.stdout)
        self.assertIn('EXIT_CODE: 7', status.stdout)
        self.assertIn('TEST_STUB runner exit=7', status.stdout)
        self.assertTrue((self.logdir() / 'vcs-test-stub/manifest.json').exists())

    def test_lock_rejects_duplicate_before_snapshot(self):
        import fcntl
        self.products.mkdir()
        with (self.products / '.rev5-vcs.lock').open('w') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.launch()
        self.assertEqual(result.returncode, 75, result.stdout)
        self.assertIn('Rev5 lock', result.stdout)
        self.assertFalse((self.products / 'rev5-latest-run.txt').exists())

    def test_running_status_and_live_lock(self):
        self.env['TEST_RUN_SLEEP'] = '4'
        result = self.launch()
        try:
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn('STARTED', result.stdout)
            status = self.launch('status')
            self.assertEqual(status.returncode, 0, status.stdout)
            self.assertIn('RUNNING', status.stdout)
            duplicate = self.launch()
            self.assertEqual(duplicate.returncode, 75, duplicate.stdout)
        finally:
            self.assertEqual(self.await_completion(), 0)

    def test_incomplete_run_is_not_reported_as_success(self):
        self.products.mkdir()
        log = Path(self.env['LOGS_DIR']) / 'interrupted run'
        log.mkdir(parents=True)
        (self.products / 'rev5-latest-log.txt').write_text(str(log) + '\n')
        (log / 'state.txt').write_text('RUNNING\n')
        status = self.launch('status')
        self.assertEqual(status.returncode, 1, status.stdout)
        self.assertIn('INCOMPLETE', status.stdout)
        self.assertNotIn('FINISHED', status.stdout)

    def test_status_without_history_or_vcs(self):
        self.env['VCS'] = '/nonexistent/rev5-vcs-test'
        status = self.launch('status')
        self.assertEqual(status.returncode, 0, status.stdout)
        self.assertIn('NO_RUN', status.stdout)


if __name__ == '__main__':
    unittest.main()
