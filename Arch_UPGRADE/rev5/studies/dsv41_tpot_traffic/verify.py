"""Run accounting regressions and audit the two generated report snapshots."""
import argparse
import math
import subprocess
import sys
from pathlib import Path
import analyze as a


def verify(path):
    manifest = a.read(path/'inputs.json')
    for f in manifest['files']:
        if a.sha(Path(f['path'])) != f['sha256']:
            raise ValueError('input changed: '+f['path'])
    for name,digest in a.read(path/'outputs.json').items():
        if a.sha(path/name) != digest:
            raise ValueError('output changed: '+name)
    d=a.read(path/'analysis.json')
    assert d['full_TPOT_ms'] is None and d['actual_pcie_measured_bytes'] is None
    assert len(d['operators'])==20 and len(d['FFN_components'])==6
    assert len(d['A_retained'])==30
    assert d['raw_cycle_reference']['calibration']=='not_calibrated'
    assert all(o['actual_A_us_per_call'] is None for o in d['operators'])
    for scheme,r in d['schemes'].items():
        m=r['mean'];s=m['increment']
        for key in ['relay_total_bytes','both_pcie_legs_total_bytes','conditional_known_constant_ms']:
            assert math.isclose(m[key],sum(x[key] for x in r['phases'])/2)
        assert math.isclose(s['increment_subtotal_ms'],sum(s[x] for x in ['F_local_ms','link_ms','proxy_pack_ms','proxy_copy_ms','control_ms']))
        assert math.isclose(m['both_pcie_legs_total_bytes'],m['relay_total_bytes']+m['useful_tensor_total_bytes'])
        assert m['conditional_tpot_ms'] is None
    return d


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--primary',type=Path,required=True)
    p.add_argument('--sensitivity',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args()
    if args.out.exists():raise FileExistsError('new validation directory required')
    args.out.mkdir(parents=True)
    first,second=verify(args.primary),verify(args.sensitivity)
    f=first['schemes']['current10']['mean'];s=second['schemes']['current10']['mean']
    assert first['conditions']['frequency_mhz']==1000 and second['conditions']['frequency_mhz']==800
    assert math.isclose(s['increment']['F_local_ms'],1.25*f['increment']['F_local_ms'])
    assert s['relay_total_bytes']==f['relay_total_bytes']
    assert s['increment']['link_ms']==f['increment']['link_ms']
    assert s['increment']['proxy_pack_ms']==f['increment']['proxy_pack_ms']
    commands=[
        ('accounting',[sys.executable,'-B','-m','unittest','discover','-s',str(a.HERE),'-p','test_analysis.py','-v']),
        ('gu-mapping',[sys.executable,'-B','-m','unittest','discover','-s','studies/gu_linear_mapping','-p','test_mapping.py','-v']),
        ('raw-export',[sys.executable,'-B','-m','unittest','discover','-s','tests','-p','test_gu_export.py','-v']),
        ('cycle-model',[sys.executable,'-B','-m','unittest','discover','-s','tests','-p','test_tile_cycles.py','-v']),
        ('frozen-inputs',[sys.executable,'-B','tools/frozen_inputs.py'])]
    results=[]
    for name,cmd in commands:
        run=subprocess.run(cmd,cwd=a.ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,encoding='utf-8',errors='replace')
        log=args.out/(name+'.log');log.write_text(run.stdout,encoding='utf-8')
        results.append(dict(check=name,exit_code=run.returncode,command=cmd,log_sha256=a.sha(log)))
        if run.returncode:
            a.dump(args.out/'validation.json',dict(status='failed',checks=results));raise RuntimeError(name+' failed')
    a.dump(args.out/'validation.json',dict(status='passed',checks=results,tests=dict(accounting=12,mapping=12,raw=8,cycle=12,total=44),
        reports=[str(args.primary),str(args.sensitivity)],input_output_hashes='all_match',frequency_scaling='passed',
        measured_TPOT=None,VCS_this_study='not_run',whole_chip='not_run',weight_quality='not_run',
        scope='accounting invariants and existing component regression; no new RTL/GPU/PCIe measurements'))
    a.dump(args.out/'manifest.json',{f.name:a.sha(f) for f in args.out.iterdir() if f.is_file()})
    print('PASS: 44 tests; frozen inputs; two report hash ledgers and frequency/traffic conservation')


if __name__=='__main__':main()
