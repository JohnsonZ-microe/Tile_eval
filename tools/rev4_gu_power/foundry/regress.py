#!/usr/bin/env python3
"""VCS qualification runner for generated Rev4 overlays; Python 3.6+."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
try:
 from . import build
except ImportError:
 import build
HERE=Path(__file__).resolve().parent

def references(repo,out):
 build.check_sources(repo)
 a=(repo/'rev4/rtl/pe4_sram.sv').read_text(encoding='utf-8')
 a=re.sub(r'\bpe4_sram\b','pe4_sram_reference',a)
 a=re.sub(r'\bpe4_rram\b','pe4_rram_reference',a)
 p=out/'reference_sram.sv';p.write_text(a,encoding='utf-8')
 b=(repo/'rev4/rtl/pe4_bus.sv').read_text(encoding='utf-8')
 b=re.sub(r'\bpe4_bus\b','pe4_bus_reference',b)
 q=out/'reference_bus.sv';q.write_text(b,encoding='utf-8')
 return [str(p),str(q)]

def command(argv,cwd,log,timeout=3600):
 build.dump(Path(str(log)+'.command.json'),dict(argv=[str(x) for x in argv],cwd=str(cwd)))
 with Path(log).open('w',encoding='utf-8') as f:
  p=subprocess.run([str(x) for x in argv],cwd=str(cwd),stdout=f,stderr=subprocess.STDOUT,timeout=timeout)
 text=Path(log).read_text(encoding='utf-8',errors='replace')
 if p.returncode or re.search(r'^\s*(?:Error[-:]|FAIL\b|FATAL\b|Fatal:)',text,re.M):
  raise RuntimeError('Command failed; see '+str(log))
 return text

def run_storage(overlay,out):
 overlay=Path(overlay).resolve();out=Path(out).resolve()
 b=build.verify_build(overlay);repo=Path(b['source_repo'])
 exe=shutil.which(os.getenv('VCS','vcs'))
 if not exe:raise RuntimeError('VCS unavailable; vendor dynamic qualification NOT RUN')
 out.mkdir(parents=True,exist_ok=False)
 refs=references(repo,out)
 bench=repo/'tools/rev4_gu_power/foundry/tb_storage.sv'
 binary=out/'simv'
 sources=b['simulation_sources']+refs+[str(bench)]
 record=dict(status='running',contract_only=b['contract_only'],source_sha256={p:build.sha(p) for p in sources},
             overlay_manifest_sha256=build.sha(overlay/'build.json'))
 build.dump(out/'result.json',record)
 try:
  command([exe,'-full64','-sverilog','-timescale=1ns/1ps']+sources+
          ['-top','tb_foundry_storage','-Mdir='+str(out/'csrc'),'-o',binary],out,out/'compile.log')
  log=command([binary,'+SIGMOID_HEX='+str(repo/'rev4/rtl/pe4_sigmoid_rom.hex')],out,out/'run.log')
  if not re.search(r'^PASS foundry_storage rom_checks=262144 fifo_checks=\d+ memory_cases=5$',log,re.M):
   raise RuntimeError('Incomplete storage test')
  negative=repo/'tools/rev4_gu_power/foundry/tb_reject.sv'
  reject_binary=out/'simv_reject'
  command([exe,'-full64','-sverilog','-timescale=1ns/1ps']+b['simulation_sources']+[str(negative),
           '-top','tb_foundry_reject','-Mdir='+str(out/'csrc_reject'),'-o',reject_binary],out,out/'compile_reject.log')
  record['source_sha256'][str(negative)]=build.sha(negative)
  record['negative_tests']={}
  for case,marker in [(0,'FOUNDRY write out of range'),(1,'FOUNDRY cross-port read/write collision')]:
   logfile=out/('reject_%d.log'%case)
   argv=[str(reject_binary),'+CASE='+str(case)]
   build.dump(Path(str(logfile)+'.command.json'),dict(argv=argv,cwd=str(out)))
   with logfile.open('w',encoding='utf-8') as f:
    proc=subprocess.run(argv,cwd=str(out),stdout=f,stderr=subprocess.STDOUT,timeout=120)
   text=logfile.read_text(encoding='utf-8',errors='replace')
   if proc.returncode==0 or marker not in text or 'FAIL rejection' in text:
    raise RuntimeError('Expected memory rejection was not observed: '+marker)
   record['negative_tests'][marker]=dict(status='rejected as expected',returncode=proc.returncode,log_sha256=build.sha(logfile))
  build.verify_build(overlay)
  record.update(status='passed',qualification='contract RTL only' if b['contract_only'] else 'vendor-model storage RTL',
                run_sha256=build.sha(out/'run.log'))
 except Exception as exc:
  record.update(status='failed',error=str(exc));raise
 finally:build.dump(out/'result.json',record)
 return record

TESTS={'cells':'tb_cells_v4','math':'tb_math_v4','modules':'tb_math_v4','compute':'tb_compute_v4',
 'protocol':'tb_protocol_v4','memory':'tb_memory_v4','yacc':'tb_yacc_v4','control':'tb_control_v4',
 'tile':'tb_tile_v4','promotion':'tb_promotion_v4','yacc_direct':'tb_yacc_direct_v4'}

def run_regression(overlay,out,selection='all'):
 overlay=Path(overlay).resolve();out=Path(out).resolve();b=build.verify_build(overlay);repo=Path(b['source_repo'])
 exe=shutil.which(os.getenv('VCS','vcs'))
 if not exe:raise RuntimeError('VCS unavailable; regression NOT RUN')
 out.mkdir(parents=True,exist_ok=False)
 spec=importlib.util.spec_from_file_location('frozen_rev4_runner',repo/'rev4/scripts/run.py')
 runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)
 manifest=dict(status='running',commands=[],contract_only=b['contract_only'],suite='full',seed=817,
               overlay_manifest_sha256=build.sha(overlay/'build.json'),storage=run_storage(overlay,out/'storage'))
 files=set(b['simulation_sources'])
 for folder in ('rev4/tb','rev4/model','model','rev3/rtl'):
  files.update(str(p) for p in (repo/folder).glob('*') if p.is_file())
 manifest['source_sha256']={p:build.sha(p) for p in files}
 mfile=out/'manifest.json';env=dict(os.environ,PYTHONDONTWRITEBYTECODE='1')
 def run(argv,label,test=None):
  return runner.execute_logged([str(x) for x in argv],out/(label+'.log'),repo/'rev4',env,86400,manifest,mfile,test)
 try:
  run([sys.executable,'-B','-m','unittest','discover','-s','model'],'python_reference')
  run([sys.executable,'-B',repo/'rev4/model/vectors.py','--outdir',out/'vectors','--seed','817','--suite','full'],'vectors')
  run([sys.executable,'-B',repo/'rev4/model/compute_trace.py','--out',out/'vectors/compute_trace.txt','--seed','817'],'compute_trace')
  run([sys.executable,'-B',repo/'rev4/model/vector_check.py',out/'vectors'],'vector_check')
  manifest['vectors_sha256']={p.name:build.sha(p) for p in (out/'vectors').iterdir() if p.is_file()}
  for test in (list(TESTS) if selection=='all' else [selection]):
   top=TESTS[test];binary=out/('simv_'+test)
   sources=b['simulation_sources']+[str(repo/'rev4/tb'/(top+'.sv'))]
   if test=='yacc_direct':sources.append(str(repo/'rev4/tb/tb_yacc_v4.sv'))
   run([exe,'-full64','-sverilog','-timescale=1ns/1ps','-debug_access+all']+sources+
       ['-top',top,'-Mdir='+str(out/('csrc_'+test)),'-o',binary],'compile_'+test)
   args=[binary,'+VECTORS='+str(out/'vectors'),'+SIGMOID_HEX='+str(repo/'rev4/rtl/pe4_sigmoid_rom.hex')]
   if test=='modules':args+=['+RESULT_NAME=modules','+MATH_FILE=modules.txt','+BUBBLE_MASK=3','+RESET_AFTER=13']
   run(args,'run_'+test,test)
  build.verify_build(overlay)
  for name,h in manifest['source_sha256'].items():
   if build.sha(name)!=h:raise ValueError('Regression source changed during execution: '+name)
  manifest.update(status='passed',qualification='contract RTL only' if b['contract_only'] else 'vendor-model single-Tile RTL')
 except Exception as exc:
  manifest.update(status='failed',error=str(exc));raise
 finally:build.dump(mfile,manifest)
 return manifest

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--build',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
 p.add_argument('--test',choices=['storage','all']+list(TESTS),default='all');a=p.parse_args()
 result=run_storage(a.build,a.out) if a.test=='storage' else run_regression(a.build,a.out,a.test)
 print(json.dumps(dict(status=result['status'],contract_only=result['contract_only'])))
if __name__=='__main__':
 try:main()
 except Exception as exc:print('ERROR: '+str(exc),file=sys.stderr);sys.exit(1)
