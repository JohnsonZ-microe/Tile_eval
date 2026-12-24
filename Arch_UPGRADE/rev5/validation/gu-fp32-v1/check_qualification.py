"""Recheck current source hashes and actual PASS logs; no VCS inheritance."""
from pathlib import Path
import argparse
import hashlib
import json
import re
import sys
ROOT=Path(__file__).resolve().parents[2]
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'tools'))
from frozen_inputs import verify


def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser();p.add_argument('--model-results',type=Path,required=True)
    p.add_argument('--out',type=Path,default=HERE/'qualification.json');a=p.parse_args()
    frozen=verify()
    model=json.loads((a.model_results/'verification.json').read_text())
    assert all(c['status']=='passed' for c in model['checks'].values())
    for name,digest in model['source_hashes'].items(): assert sha(ROOT/name)==digest,name
    log=(a.model_results/'python_models.log').read_text()
    assert 'Ran 66 tests' in log and 'OK (skipped=9)' in log
    evidence=HERE/'evidence'
    suites={'gu-export':['gu-export'],'step':['step'],
            'activation-tile':['activation-tile'],'vector':['vec0','vec1','vec63']}
    verified={}
    markers={'gu-export':'REV5_GU_EXPORT_PASS beats=180 probes=7',
             'step':'PASS tile','activation-tile':'REV5_ACTIVATION_TILE_PASS',
             'vec0':'REV5_VECTOR_PASS','vec1':'REV5_VECTOR_PASS','vec63':'REV5_VECTOR_PASS'}
    for suite,checks in suites.items():
        folder=evidence/('verilator-'+suite)
        manifest=json.loads((folder/'manifest.json').read_text())
        assert manifest['tool']=='Verilator' and manifest['status']=='passed'
        assert all(code==0 for code in manifest.get('exit_codes',{}).values())
        if suite=='vector':
            assert set(manifest['exit_codes'])=={stage+'-vec'+str(tile) for stage in ('compile','run') for tile in (0,1,63)}
        for name,digest in manifest['source_hashes'].items(): assert sha(ROOT/name)==digest,name
        for check in checks:
            assert manifest['checks'][check]=='passed'
            assert markers[check] in (folder/('run-'+check+'.log')).read_text()
        # Verify every copied stimulus, including the paths originally under /tmp.
        for old,digest in manifest['stimulus_hashes'].items():
            oldpath=Path(old)
            if 'gu-vectors' in oldpath.parts: local=folder/'gu-vectors'/oldpath.name
            elif 'step-vectors' in oldpath.parts: local=folder/'step-vectors'/oldpath.name
            elif 'activation_tile_vectors' in oldpath.parts: local=ROOT/'tests/activation_tile_vectors'/oldpath.name
            elif 'vectors' in oldpath.parts: local=ROOT/'results/vectors'/oldpath.name
            else: raise AssertionError(old)
            assert sha(local)==digest,str(local)
        verified[suite]=dict(status='passed',source_hashes_checked=len(manifest['source_hashes']),
                            stimulus_hashes_checked=len(manifest['stimulus_hashes']),
                            manifest_sha256=sha(folder/'manifest.json'))
        if manifest.get('recovery_reason'): verified[suite]['recovery_reason']=manifest['recovery_reason']
    launch=(evidence/'tcsh-launcher.log').read_text()
    assert 'Ran 9 tests' in launch and re.search(r'^OK$',launch,re.M) and 'skipped' not in launch
    result=dict(contract='GU-RAW-FP32-1',scope='single Tile extension and legacy regressions',
                checker_sha256=sha(Path(__file__)),
                VCS='not_run_for_this_revision',whole_chip='not_run',synthesis_timing_PPA='not_run',
                model_calibration='not_calibrated',source_ledger_sha256=frozen['ledger_sha256'],
                source_files_verified=frozen['source_files_verified'],
                model_static=dict(checks=len(model['checks']),status='passed',
                                  windows_tests_passed=57,windows_platform_skips=9,linux_tcsh_passed=9,
                                  result=str(a.model_results),manifest_sha256=sha(a.model_results/'verification.json')),
                supplementary_Verilator=verified,
                raw_coverage=dict(matrix_cases=8,checked_phits=180,control_reset_probes=7),
                historical_VCS='not inherited',
                implementation='native FP32 operators and default K merge on A; raw FP32 transport on F; no new MAC')
    a.out.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
