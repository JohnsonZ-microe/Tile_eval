"""Runner/parser tests; subprocess fixtures are not VCS dynamic evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(HERE))
from foundry import build,regress

WRITE='FOUNDRY write out of range'
COLLISION='FOUNDRY cross-port read/write collision'
# Diagnostic excerpt supplied by the user on 2026-12-30, VCS V-2023.12.
# The original runner did not save the exit code; its predicate implies zero.
USER_LOG='''Fatal: "/dfs/usrhome/eezhyzhao/Desktop/rev4-contract-build-20261230/pe4_sram.sv", 93: tb_foundry_reject.dut.macro_memory: at time 55000 ps
FOUNDRY write out of range
$finish called from file "/dfs/usrhome/eezhyzhao/Desktop/rev4-contract-build-20261230/pe4_sram.sv", line 93.
$finish at simulation time                55000
           V C S   S i m u l a t i o n   R e p o r t
Time: 55000 ps
'''

class RejectionTests(unittest.TestCase):
 def test_user_vcs_fatal_with_zero_exit(self):
  result=regress.rejection_result(USER_LOG,WRITE,0)
  self.assertEqual(result['status'],'rejected as expected')
  self.assertEqual(result['returncode'],0)
  self.assertTrue(result['expected_fatal_observed'])

 def test_expected_fatal_nonzero_exit(self):
  self.assertEqual(regress.rejection_result(USER_LOG,WRITE,1)['status'],'rejected as expected')

 def test_collision_wrapper_and_contract_model(self):
  for suffix in ('',' (contract model)'):
   with self.subTest(suffix=suffix):
    text=USER_LOG.replace(WRITE,COLLISION+suffix)
    self.assertEqual(regress.rejection_result(text,COLLISION,0)['status'],'rejected as expected')

 def test_single_line_fatal(self):
  for prefix in ('Fatal: ','FATAL: '):
   self.assertEqual(regress.rejection_result(prefix+WRITE+'\n',WRITE,0)['status'],'rejected as expected')

 def test_missing_fatal(self):
  for text in ('',WRITE+'\n','PASS\n'):
   for code in (0,1):
    with self.subTest(text=text,code=code):
     self.assertEqual(regress.rejection_result(text,WRITE,code)['status'],'failed')

 def test_wrong_fatal(self):
  result=regress.rejection_result(USER_LOG.replace(WRITE,COLLISION),WRITE,1)
  self.assertEqual(result['status'],'failed')
  self.assertIn('unexpected fatal diagnostic',result['reasons'])

 def test_marker_separated_from_wrong_fatal(self):
  text=WRITE+'\nFatal: "test.sv", 1: tb: at time 0\nUnrelated failure\n'
  self.assertEqual(regress.rejection_result(text,WRITE,1)['status'],'failed')

 def test_expected_and_unrelated_fatal(self):
  text=USER_LOG+'Fatal: unrelated failure\n'
  self.assertEqual(regress.rejection_result(text,WRITE,1)['status'],'failed')

 def test_marker_suffix_must_match(self):
  self.assertEqual(regress.rejection_result(USER_LOG.replace(WRITE,WRITE+' disabled'),WRITE,0)['status'],'failed')

 def test_fallthrough_is_failure_even_after_expected_fatal(self):
  result=regress.rejection_result(USER_LOG+'FAIL rejection did not fire\n',WRITE,0)
  self.assertEqual(result['status'],'failed')

 def test_runtime_error_is_failure(self):
  for diagnostic in ('Error: runtime problem','Error-[TEST] runtime problem','Segmentation fault','Bus error'):
   with self.subTest(diagnostic=diagnostic):
    self.assertEqual(regress.rejection_result(USER_LOG+diagnostic+'\n',WRITE,1)['status'],'failed')

 def test_signal_is_failure_even_with_expected_fatal(self):
  result=regress.rejection_result(USER_LOG,WRITE,-11)
  self.assertEqual(result['status'],'failed')
  self.assertIn('simulation terminated by signal',result['reasons'])

 def test_timeout_is_failure_even_with_expected_fatal(self):
  self.assertEqual(regress.rejection_result(USER_LOG,WRITE,None)['status'],'failed')

 def test_subprocess_exit_codes_and_evidence(self):
  # Python prints a parser fixture; this does not execute an RTL simulator.
  with tempfile.TemporaryDirectory() as td:
   root=Path(td)
   for code in (0,1):
    log=root/('fixture%d.log'%code)
    argv=[sys.executable,'-B','-c','print('+repr(USER_LOG)+'); raise SystemExit(%d)'%code]
    result=regress.run_rejection(argv,root,log,WRITE)
    self.assertEqual(result['status'],'rejected as expected')
    self.assertEqual(result['returncode'],code)
    self.assertEqual(result['log_sha256'],build.sha(log))
    self.assertEqual(result['log'],str(log.resolve()))
    self.assertEqual(json.loads(Path(str(log)+'.command.json').read_text())['argv'],argv)

 def test_subprocess_timeout_keeps_log(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);log=root/'fixture.log'
   def timeout(argv,**kwargs):
    kwargs['stdout'].write(USER_LOG)
    raise subprocess.TimeoutExpired(argv,kwargs['timeout'])
   with mock.patch.object(regress.subprocess,'run',side_effect=timeout):
    result=regress.run_rejection(['fixture'],root,log,WRITE,timeout=1)
   self.assertEqual(result['status'],'failed')
   self.assertIsNone(result['returncode'])
   self.assertTrue(result['expected_fatal_observed'])
   self.assertEqual(result['log_sha256'],build.sha(log))

 def test_positive_command_still_rejects_fatal_at_exit_zero(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td)
   with self.assertRaisesRegex(RuntimeError,'Command failed'):
    regress.command([sys.executable,'-B','-c','print('+repr(USER_LOG)+')'],root,root/'fixture.log')

 def test_storage_failed_case_saved_before_raise(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);overlay=root/'build';overlay.mkdir()
   (overlay/'build.json').write_text('{}')
   info=dict(source_repo=str(build.REPO),contract_only=True,simulation_sources=[])
   failure=regress.rejection_result('FAIL rejection did not fire\n',WRITE,0)
   def fake_command(argv,cwd,log,**kwargs):
    Path(log).write_text('parser fixture; no RTL execution')
    return 'PASS foundry_storage rom_checks=262144 fifo_checks=100 memory_cases=5\n'
   with mock.patch.object(build,'verify_build',return_value=info), \
        mock.patch.object(regress.shutil,'which',return_value='vcs-fixture'), \
        mock.patch.object(regress,'references',return_value=[]), \
        mock.patch.object(regress,'command',side_effect=fake_command), \
        mock.patch.object(regress,'run_rejection',return_value=failure):
    with self.assertRaisesRegex(RuntimeError,'returncode=0.*reject_0.log'):
     regress.run_storage(overlay,root/'storage')
   result=json.loads((root/'storage/result.json').read_text())
   self.assertEqual(result['status'],'failed')
   self.assertEqual(result['negative_tests'][WRITE],failure)

 def test_full_regression_keeps_storage_failure_manifest(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);overlay=root/'build';overlay.mkdir()
   (overlay/'build.json').write_text('{}')
   info=dict(source_repo=str(build.REPO),contract_only=True,simulation_sources=[])
   failure=dict(status='failed',negative_tests={WRITE:regress.rejection_result('',WRITE,0)})
   def fail_storage(overlay,out):
    out.mkdir()
    build.dump(out/'result.json',failure)
    raise RuntimeError('fixture storage failure')
   with mock.patch.object(build,'verify_build',return_value=info), \
        mock.patch.object(regress.shutil,'which',return_value='vcs-fixture'), \
        mock.patch.object(regress,'run_storage',side_effect=fail_storage):
    with self.assertRaisesRegex(RuntimeError,'fixture storage failure'):
     regress.run_regression(overlay,root/'regression')
   result=json.loads((root/'regression/manifest.json').read_text())
   self.assertEqual(result['status'],'failed')
   self.assertEqual(result['storage'],failure)
   self.assertEqual(result['commands'],[])

if __name__=='__main__':unittest.main()
