"""Capture timing on Linux local storage. VCS and Verilator remain separate.

Use --frozen on the server; development capture still hashes every source.
No pip dependency: Python >=3.6 standard library only.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from check_rtl import source_files
from analyze_timing import analyze_file
from frozen_inputs import source_paths, verify


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--simulator',choices=['vcs','verilator'],default='vcs')
    ap.add_argument('--suite',choices=['all','ports','vector','step','activation-tile'],default='all')
    ap.add_argument('--step-suite',choices=['smoke','full'],default='full')
    ap.add_argument('--outdir',type=Path)
    ap.add_argument('--frozen',action='store_true')
    a=ap.parse_args()
    out=(a.outdir or ROOT/'results'/('vcs-timing-'+datetime.datetime.utcnow().strftime('%Y%m%d-%H%M%S-%f'))).resolve()
    if str(out).startswith(('/mnt/','/run/desktop/mnt/')):
        ap.error('simulation outputs must use Linux local Products storage')
    out.mkdir(parents=True,exist_ok=False)
    r=dict(tool=a.simulator,status='running',VCS='not_run',scope='component timing + single Tile traces; no full-chip calibration',
           commands=[],checks={},source_hashes={},stimulus_hashes={})
    def save():(out/'manifest.json').write_text(json.dumps(r,indent=2)+'\n')
    def run(cmd,name,timeout=1800):
        r['commands'].append(list(map(str,cmd)));save();print(name,flush=True)
        with (out/(name+'.log')).open('w') as f:
            p=subprocess.run(list(map(str,cmd)),cwd=str(ROOT),stdout=f,stderr=subprocess.STDOUT,timeout=timeout)
        if p.returncode:
            print((out/(name+'.log')).read_text()[-5000:],flush=True)
            raise RuntimeError('%s exit %d; see %s'%(name,p.returncode,out/(name+'.log')))
    try:
        if a.frozen:r['frozen_inputs']=verify()
        r['source_hashes']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in sorted(source_paths(ROOT))}
        exe=shutil.which(os.environ.get('VCS','vcs') if a.simulator=='vcs' else 'verilator')
        if not exe:raise RuntimeError(a.simulator+' executable unavailable')
        if a.simulator=='verilator':r['version']=subprocess.check_output([exe,'--version'],universal_newlines=True).strip()
        suites=[]
        if a.suite in ('all','ports'):suites.append(('ports','tb_timing_ports_v5',[],[], 'REV5_TIMING_PORTS_PASS'))
        if a.suite in ('all','vector'):
            for t in (0,1,63):suites.append(('vec%d'%t,'tb_vec_v5',['+SCRIPT='+str(ROOT/'results/vectors'/('tile%d.txt'%t))],['TILE=%d'%t],'REV5_VECTOR_PASS'))
        if a.suite in ('all','activation-tile'):
            suites.append(('activation-tile','tb_activation_tile_v5',['+VECTORS='+str(ROOT/'tests/activation_tile_vectors'),'+CRED_PERIOD=13'],[],'REV5_ACTIVATION_TILE_PASS'))
        if a.suite in ('all','step'):
            suites.append(('step','tb_step_v5',['+VECTORS='+str(out/'step-vectors'),'+MAX_CYCLES=4000000'],[],'PASS tile '))
        paths=source_files()+[ROOT/'tb/pe5_timing_monitor.sv']
        for name,top,args,params,marker in suites:
            if name=='step':
                run([sys.executable,'-B',ROOT/'baseline/Tile_eval/rev4/model/vectors.py','--outdir',out/'step-vectors','--seed','817','--suite',a.step_suite],'generate-step',7200)
            for arg in args:
                if arg.startswith(('+SCRIPT=','+VECTORS=')):
                    p=Path(arg.split('=',1)[1])
                    for f in sorted(p.rglob('*')) if p.is_dir() else [p]:
                        if f.is_file():r['stimulus_hashes'][str(f)]=hashlib.sha256(f.read_bytes()).hexdigest()
            bench=ROOT/'tb'/(top+'.sv')
            if a.simulator=='vcs':
                binary=out/('simv-'+name)
                run([exe,'-full64','-sverilog','-timescale=1ns/1ps',*paths,bench,'-top',top,
                    *['-pvalue+'+top+'.'+p for p in params],'-Mdir='+str(out/('build-'+name)),'-o',binary],'compile-'+name)
            else:
                build=out/('build-'+name);binary=build/'sim'
                run([exe,'--binary','--timing','--assert','--timescale','1ns/1ps','-Wno-fatal',
                    '--unroll-count','1024','--output-split','15000','-j','2','--top-module',top,
                    '--Mdir',build,'-o','sim',*['-G'+p for p in params],*paths,bench],'compile-'+name)
            trace=out/(name+'-timing.csv')
            if name in ('step','activation-tile'):
                args=list(args)+['+CALIBRATION_TRACE='+str(out/(name+'-calibration.csv'))]
            run([binary,*args,'+TIMING_TRACE='+str(trace),
                '+SIGMOID_HEX='+str(ROOT/'baseline/Tile_eval/rev4/rtl/pe4_sigmoid_rom.hex'),
                '+TANH_HEX='+str(ROOT/'rtl/pe5_tanh_rom.hex')],'run-'+name,7200)
            if marker not in (out/('run-'+name+'.log')).read_text():raise RuntimeError('missing '+marker)
            analysis=analyze_file(trace,require_ports=name=='ports')
            (out/(name+'-latency.json')).write_text(json.dumps(analysis,indent=2)+'\n')
            r['checks'][name]=analysis;save()
        r['status']='passed'
        if a.simulator=='vcs':r['VCS']='timing_capture_passed; see per-suite scope'
        return_code=0
    except Exception as e:
        r['status']='failed';r['reason']=str(e);return_code=1
        print(str(e),file=sys.stderr)
    save();(out/'exit_code.txt').write_text(str(return_code)+'\n');print(str(out))
    return return_code

if __name__=='__main__':raise SystemExit(main())
