"""Record reproducible local evidence without changing frozen sources."""
from pathlib import Path
import sys,subprocess,json,hashlib,datetime,shutil,os
ROOT=Path(__file__).resolve().parents[1]
def main():
    results=ROOT/'results'/('activation-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'));results.mkdir(parents=True,exist_ok=False)
    os.environ['REV5_RESULTS_DIR']=str(results)
    evidence={'revision':'Rev5','architecture':'Arch_UPGRADE','timestamp':datetime.datetime.now().isoformat(),
              'checks':{},'dynamic_rtl':'not_run','VCS':shutil.which(os.getenv('VCS','vcs')) or 'unavailable locally',
              'chip_rtl':'not_in_scope','synthesis_timing_area':'not_run','throughput':'not_reported'}
    commands={
        'generated_rtl':['tools/derive_sv.py','--check'],
        'activation_rom':['tools/gen_tanh_rom.py','--check'],
        'activation_bench':['tools/gen_activation_bench.py','--check'],
        'step_bench':['tools/gen_legacy_bench.py','--check'],
        'frozen_inputs':['tools/frozen_inputs.py'],
        'activation_precision':['tools/evaluate_activation_precision.py','--out',str(results/'precision.json')],
        'generated_reference':['tools/derive_reference.py','--check'],
        'python_models':['-m','unittest','discover','-s','tests','-v'],
        'static_rtl_and_benches':['tools/check_rtl.py'],
        'arithmetic_structure':['tools/check_structure.py'],
        'vector_generation':['tools/gen_vectors.py','--outdir',str(results/'vectors')],
    }
    success=True
    for name,args in commands.items():
        p=subprocess.run([sys.executable,*args],cwd=ROOT,capture_output=True,text=True)
        (results/(name+'.log')).write_text(p.stdout+p.stderr,encoding='utf-8')
        evidence['checks'][name]={'status':'passed' if p.returncode==0 else 'failed','command':[sys.executable,*args]}
        print(name,evidence['checks'][name]['status']);success &= p.returncode==0
    manifest=json.loads((ROOT/'source_manifest.json').read_text())
    evidence['preserved_dependencies']=len(manifest['files'])
    evidence['preserved_prototype_files']=len(manifest['previous_rev4_prototype'])
    evidence['source_hashes']={p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
        for area in ('rtl','model','tools','tests','tb','scripts') for p in sorted((ROOT/area).glob('*')) if p.is_file()}
    evidence['qualification']='model_and_static_only; dynamic RTL acceptance pending'
    (results/'verification.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
    print(results);return 0 if success else 1
if __name__=='__main__': raise SystemExit(main())
