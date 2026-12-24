"""Supplementary RTL simulation; never grants VCS qualification.
Build/run products must be on the Linux local filesystem, not Dropbox.
"""
from pathlib import Path
import argparse,datetime,hashlib,json,subprocess,sys,shutil
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tools'))
from check_rtl import source_files

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--suite',choices=['activation','activation-tile','vector','step','gu-export','all'],default='activation')
    ap.add_argument('--step-suite',choices=['smoke','legacy','full'],default='full')
    ap.add_argument('--outdir',type=Path,required=True);a=ap.parse_args();out=a.outdir.resolve();out.mkdir(parents=True,exist_ok=False)
    result={'tool':'Verilator','scope':'supplementary single-Tile RTL','status':'running','VCS':'not_run','commands':[],'checks':{},'started_utc':datetime.datetime.now(datetime.timezone.utc).isoformat()}
    def save():(out/'manifest.json').write_text(json.dumps(result,indent=2))
    def run(cmd,name,timeout=1800):
        result['commands'].append(list(map(str,cmd)));save();print(name,flush=True)
        with (out/(name+'.log')).open('w') as f:
            p=subprocess.run(list(map(str,cmd)),cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,timeout=timeout)
        if p.returncode:print((out/(name+'.log')).read_text()[-4000:],flush=True);raise RuntimeError('%s exit=%d; %s'%(name,p.returncode,out/(name+'.log')))
    exe=shutil.which('verilator')
    if not exe:raise RuntimeError('Verilator unavailable')
    result['version']=subprocess.check_output([exe,'--version'],text=True).strip()
    paths=source_files()+[ROOT/'tb/pe5_timing_monitor.sv'];sig=ROOT/'baseline/Tile_eval/rev4/rtl/pe4_sigmoid_rom.hex';tanh=ROOT/'rtl/pe5_tanh_rom.hex'
    suites=[]
    if a.suite in ('gu-export','all'):
        run([sys.executable,'-B',ROOT/'tools/gen_gu_export.py','--outdir',out/'gu-vectors'],'generate-gu-export')
        suites.append(('gu-export','tb_gu_export_v5',['+VECTORS='+str(out/'gu-vectors')],[],'REV5_GU_EXPORT_PASS'))
    if a.suite in ('activation','all'):suites.append(('activation','tb_activation_v5',['+ACT_VECTORS='+str(ROOT/'tests/activation_vectors')],[],'REV5_ACTIVATION_PASS'))
    if a.suite in ('activation-tile','all'):suites.append(('activation-tile','tb_activation_tile_v5',['+VECTORS='+str(ROOT/'tests/activation_tile_vectors'),'+CRED_PERIOD=13'],[],'REV5_ACTIVATION_TILE_PASS'))
    if a.suite in ('vector','all'):
        for t in (0,1,63):suites.append(('vec%d'%t,'tb_vec_v5',['+SCRIPT='+str(ROOT/('results/vectors/tile%d.txt'%t))],['-GTILE='+str(t)],'REV5_VECTOR_PASS'))
    if a.suite in ('step','all'):
        run([sys.executable,'-B',ROOT/'baseline/Tile_eval/rev4/model/vectors.py','--outdir',out/'step-vectors','--seed','817','--suite',a.step_suite],'generate-step',7200)
        suites.append(('step','tb_step_v5',['+VECTORS='+str(out/'step-vectors'),'+MAX_CYCLES=4000000'],[],'PASS tile'))
    result['source_hashes']={str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in paths+[sig,tanh]}
    result['source_hashes']['scripts/run_verilator.py']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    result['stimulus_hashes']={}
    for name,top,args,params,marker in suites:
        for arg in args:
            if arg.startswith(('+ACT_VECTORS=','+VECTORS=','+SCRIPT=')):
                p=Path(arg.split('=',1)[1])
                for f in sorted(p.rglob('*')) if p.is_dir() else [p]:
                    if f.is_file():result['stimulus_hashes'][str(f)]=hashlib.sha256(f.read_bytes()).hexdigest()
    try:
        for name,top,args,params,marker in suites:
            bench=ROOT/'tb'/(top+'.sv');result['source_hashes'][str(bench.relative_to(ROOT))]=hashlib.sha256(bench.read_bytes()).hexdigest()
            build=out/('build-'+name)
            run([exe,'--binary','--timing','--assert','--timescale','1ns/1ps','-Wno-fatal','--unroll-count','1024','--output-split','15000','-j','2',
                 '--top-module',top,'--Mdir',build,'-o','sim',*params,*paths,bench],'compile-'+name)
            run([build/'sim','+SIGMOID_HEX='+str(sig),'+TANH_HEX='+str(tanh),*args],'run-'+name,7200)
            if marker not in (out/('run-'+name+'.log')).read_text():raise RuntimeError('missing '+marker)
            result['checks'][name]='passed';save()
        result['status']='passed';result['finished_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat();save();print(out)
    except Exception as e:
        result['status']='failed';result['finished_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat();result['reason']=str(e);save();raise
if __name__=='__main__':main()
