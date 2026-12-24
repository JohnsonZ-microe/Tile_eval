"""Parallel replay of unchanged vector benches, with durable automatic export.

Run on a Linux-local persistent Products checkout. This is Verilator evidence,
not VCS. The source/bench/stimulus hashes bind every run to the current revision.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading


def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True)
    p.add_argument('--outdir',type=Path,required=True);p.add_argument('--evidence',type=Path,required=True)
    a=p.parse_args();root=a.repo.resolve();out=a.outdir.resolve();out.mkdir(parents=True,exist_ok=False)
    sys.path.insert(0,str(root/'tools'))
    from check_rtl import source_files
    paths=source_files()+[root/'tb/pe5_timing_monitor.sv']
    bench=root/'tb/tb_vec_v5.sv'
    sig=root/'baseline/Tile_eval/rev4/rtl/pe4_sigmoid_rom.hex';tanh=root/'rtl/pe5_tanh_rom.hex'
    helper='validation/gu-fp32-v1/run_vector_supplement.py'
    result=dict(tool='Verilator',scope='supplementary single-Tile vector replay',status='running',
                VCS='not_run',checks={},commands=[],exit_codes={},
                version=subprocess.check_output(['verilator','--version'],text=True).strip(),
                source_hashes={str(f.relative_to(root)):sha(f) for f in paths+[bench,sig,tanh]},
                stimulus_hashes={str(root/('results/vectors/tile%d.txt'%t)):sha(root/('results/vectors/tile%d.txt'%t)) for t in (0,1,63)},
                recovery_reason='Previous vector runner returned zero, but its /tmp tmpfs logs were lost after WSL exit; all three cases rerun for complete evidence')
    result['source_hashes'][helper]=sha(root/helper)
    lock=threading.Lock()
    def save(): (out/'manifest.json').write_text(json.dumps(result,indent=2)+'\n')
    def run(cmd,name):
        with lock: result['commands'].append(list(map(str,cmd)));save()
        print(name,flush=True)
        with (out/(name+'.log')).open('w') as f:
            proc=subprocess.run(list(map(str,cmd)),cwd=root,stdout=f,stderr=subprocess.STDOUT,timeout=7200)
        with lock: result['exit_codes'][name]=proc.returncode;save()
        if proc.returncode: raise RuntimeError(name+' failed')
    def one(tile):
        name='vec%d'%tile;build=out/('build-'+name)
        run(['verilator','--binary','--timing','--assert','--timescale','1ns/1ps','-Wno-fatal',
             '--unroll-count','1024','--output-split','15000','-j','2','--top-module','tb_vec_v5',
             '--Mdir',build,'-o','sim','-GTILE='+str(tile),*paths,bench],'compile-'+name)
        run([build/'sim','+SIGMOID_HEX='+str(sig),'+TANH_HEX='+str(tanh),
             '+SCRIPT='+str(root/('results/vectors/tile%d.txt'%tile))],'run-'+name)
        if 'REV5_VECTOR_PASS' not in (out/('run-'+name+'.log')).read_text(): raise RuntimeError('missing '+name+' PASS')
        with lock: result['checks'][name]='passed';save()
        print(name+' passed',flush=True)
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(one,(0,1,63)))
        result['status']='passed';save()
    except Exception as exc:
        result['status']='failed';result['reason']=str(exc);save();raise
    finally:
        # Export before the Linux process can exit; retain local Products too.
        a.evidence.mkdir(parents=True,exist_ok=False)
        for f in out.iterdir():
            if f.is_file(): shutil.copy2(f,a.evidence/f.name)
    print(a.evidence,flush=True)


if __name__=='__main__':main()
