"""Rev5 VCS entry: physical vector link tests and original full STEP replay.
Writes all products to a NEW timestamped Rev5 results directory.
"""
from pathlib import Path
import sys,os,subprocess,shutil,json,datetime,argparse,hashlib
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tools'))
from check_rtl import source_files

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--suite',choices=['all','vector','step','activation','activation-tile','gu-export'],default='all')
    ap.add_argument('--step-suite',choices=['full','legacy','smoke'],default='full')
    ap.add_argument('--frozen-vectors',action='store_true',
                    help='use hash-bound committed stimuli; Python 3.6 stdlib only, no pip')
    a=ap.parse_args();os.chdir(ROOT)
    out=ROOT/'results'/('vcs-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f'));out.mkdir(parents=True)
    result={'dynamic_rtl':'not_run','tool':'VCS','scope':'single Tile; STEP V4/V5 shadow; HUB is model','commands':[],'suite':a.suite,'step_suite':a.step_suite,'checks':{}}
    def save(): (out/'manifest.json').write_text(json.dumps(result,indent=2))
    def run(cmd,name,cwd=ROOT,timeout=1800):
        result['commands'].append(list(map(str,cmd)));save()
        print(name,flush=True)
        with (out/(name+'.log')).open('w') as f:
            p=subprocess.run(list(map(str,cmd)),cwd=cwd,stdout=f,stderr=subprocess.STDOUT,timeout=timeout)
        if p.returncode: raise RuntimeError(name+' failed, see '+str(out/(name+'.log')))
    result['python']=sys.version
    result['input_mode']='frozen_vectors' if a.frozen_vectors else 'generated'
    result['runner_sha256']=hashlib.sha256((ROOT/'scripts/run_vcs.py').read_bytes()).hexdigest()
    result['source_list_sha256']=hashlib.sha256((ROOT/'tools/check_rtl.py').read_bytes()).hexdigest()
    if a.frozen_vectors:
        from frozen_inputs import verify
        try:
            result['frozen_input_evidence']=verify()
            result['frozen_helper_sha256']=hashlib.sha256((ROOT/'tools/frozen_inputs.py').read_bytes()).hexdigest()
        except Exception as error:
            result['reason']='frozen input validation failed: '+str(error);save()
            print(result['reason']);return 2
    exe=shutil.which(os.environ.get('VCS','vcs'))
    if not exe:
        result['reason']='VCS executable unavailable';save();print(json.dumps(result));return 2
    result['dynamic_rtl']='running';save()
    try:
        files=[p.relative_to(ROOT).as_posix() for p in source_files()]+['tb/pe5_timing_monitor.sv']
        rom=ROOT/'baseline/Tile_eval/rev4/rtl/pe4_sigmoid_rom.hex'
        tanh=ROOT/'rtl/pe5_tanh_rom.hex'
        if a.suite in ('all','gu-export'):
            run([sys.executable,'-B','tools/gen_gu_export.py','--outdir',out/'gu-vectors'],'generate-gu-export')
            binary=out/'simv_gu_export'
            run([exe,'-full64','-sverilog','-timescale=1ns/1ps',*files,'tb/tb_gu_export_v5.sv',
                 '-top','tb_gu_export_v5','-Mdir='+str(out/'csrc_gu_export'),'-o',binary],'compile-gu-export')
            run([binary,'+VECTORS='+str(out/'gu-vectors'),'+SIGMOID_HEX='+str(rom),'+TANH_HEX='+str(tanh)],'run-gu-export',timeout=7200)
            if 'REV5_GU_EXPORT_PASS' not in (out/'run-gu-export.log').read_text(): raise RuntimeError('missing raw GU PASS')
            result['checks']['gu-export']='passed';save()
        for suite,top,vecdir,marker in (
            ('activation','tb_activation_v5',ROOT/'tests/activation_vectors','REV5_ACTIVATION_PASS'),
            ('activation-tile','tb_activation_tile_v5',ROOT/'tests/activation_tile_vectors','REV5_ACTIVATION_TILE_PASS')):
            if a.suite not in ('all',suite): continue
            if not a.frozen_vectors:
                run([sys.executable,'tools/gen_activation_vectors.py' if suite=='activation' else 'tools/gen_activation_tile.py'],'generate-'+suite)
            binary=out/('simv_'+suite)
            run([exe,'-full64','-sverilog','-timescale=1ns/1ps',*files,'tb/'+top+'.sv',
                 '-top',top,'-Mdir='+str(out/('csrc_'+suite)),'-o',binary],'compile-'+suite)
            vector_arg=('+ACT_VECTORS=' if suite=='activation' else '+VECTORS=')+str(vecdir)
            run([binary,vector_arg,'+SIGMOID_HEX='+str(rom),'+TANH_HEX='+str(tanh),'+CRED_PERIOD=13'],'run-'+suite,timeout=7200)
            if marker not in (out/('run-'+suite+'.log')).read_text(): raise RuntimeError('missing '+marker)
            result['checks'][suite]='passed';save()
        if a.suite in ('all','vector'):
            if a.frozen_vectors:
                from frozen_inputs import stage
                result['frozen_input_evidence']=stage(out/'vectors');save()
                (out/'generate-vector.log').write_text(
                    'No generation: copied hash-verified committed frozen vectors.\n')
            else:
                run([sys.executable,'tools/gen_vectors.py','--outdir',out/'vectors'],'generate-vector')
            for tile in (0,1,63):
                binary=out/f'simv_vec{tile}'
                run([exe,'-full64','-sverilog','-timescale=1ns/1ps',*files,'tb/tb_vec_v5.sv',
                     '-top','tb_vec_v5',f'-pvalue+tb_vec_v5.TILE={tile}',
                     '-Mdir='+str(out/f'csrc_vec{tile}'),'-o',binary],f'compile-vec{tile}')
                run([binary,'+SCRIPT='+str(out/f'vectors/tile{tile}.txt'),'+SIGMOID_HEX='+str(rom),'+TANH_HEX='+str(tanh)],f'run-vec{tile}')
                if 'REV5_VECTOR_PASS' not in (out/f'run-vec{tile}.log').read_text(): raise RuntimeError('missing vector PASS')
                result['checks']['vec%d'%tile]='passed';save()
        if a.suite in ('all','step'):
            if a.frozen_vectors:
                (out/'generate-step-bench.log').write_text(
                    'Reused hash-verified frozen STEP shadow bench; no regeneration.\n')
            else:
                run([sys.executable,'tools/gen_legacy_bench.py'],'generate-step-bench')
            run([sys.executable,'-B',ROOT/'baseline/Tile_eval/rev4/model/vectors.py',
                 '--outdir',out/'step-vectors','--seed','817','--suite',a.step_suite],'generate-step-vectors',timeout=7200)
            binary=out/'simv_step'
            run([exe,'-full64','-sverilog','-timescale=1ns/1ps',*files,'tb/tb_step_v5.sv',
                 '-top','tb_step_v5','-Mdir='+str(out/'csrc_step'),'-o',binary],'compile-step')
            run([binary,'+VECTORS='+str(out/'step-vectors'),'+SIGMOID_HEX='+str(rom),
                 '+MAX_CYCLES=4000000','+TANH_HEX='+str(tanh)],'run-step',timeout=7200)
            if 'PASS tile ' not in (out/'run-step.log').read_text(): raise RuntimeError('missing STEP PASS')
            result['checks']['step']='passed';save()
        result['dynamic_rtl']='passed';save();print(str(out));return 0
    except Exception as e:
        result['dynamic_rtl']='failed';result['reason']=str(e);save();raise
if __name__=='__main__': raise SystemExit(main())
