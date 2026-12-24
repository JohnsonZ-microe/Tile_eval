"""Isolated single-Tile mapping regression; VCS or supplementary Verilator.
Run from a Linux-local snapshot, never compile in Dropbox. Export evidence
before exit so the run remains reviewable across WSL lifecycle changes.
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import mapping as m

def main():
 p=argparse.ArgumentParser();p.add_argument('--tool',choices=['verilator','vcs'],default='verilator')
 p.add_argument('--out',type=Path,required=True);p.add_argument('--export',type=Path)
 p.add_argument('--reuse-build',type=Path,help='reuse an existing build only after exact RTL/bench/ROM hash matching')
 a=p.parse_args();out=a.out.resolve();out.mkdir(parents=True,exist_ok=False)
 if str(out).startswith('/mnt/') or str(m.ROOT).startswith('/mnt/'):raise ValueError('use Linux-local snapshot and results')
 sys.path.insert(0,str(m.ROOT/'tools'));from check_rtl import source_files
 paths=source_files();bench=m.HERE/'tb_gu_mapping.sv'
 sig=m.ROOT/'baseline/Tile_eval/rev4/rtl/pe4_sigmoid_rom.hex';tanh=m.ROOT/'rtl/pe5_tanh_rom.hex'
 exe=shutil.which(os.environ.get('VCS','vcs') if a.tool=='vcs' else 'verilator')
 if not exe:raise RuntimeError('simulator unavailable')
 r=dict(status='running',tool=a.tool,scope='one full Tile; eight mappings and representative boundary passes',
  VCS='pending' if a.tool=='vcs' else 'not_run',whole_chip='not_run',model_calibration='not_calibrated',
  started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(),commands=[],exit_codes={},
  source_hashes={str(f.relative_to(m.ROOT)):m.sha(f) for f in paths+[bench,sig,tanh]+sorted(m.HERE.glob('*.py'))})
 def save():(out/'manifest.json').write_text(json.dumps(r,indent=2)+'\n')
 def run(cmd,name,timeout=7200):
  r['commands'].append(list(map(str,cmd)));save();print(name,flush=True)
  with (out/(name+'.log')).open('w') as log:
   rc=subprocess.run(list(map(str,cmd)),cwd=m.ROOT,stdout=log,stderr=subprocess.STDOUT,timeout=timeout).returncode
  r['exit_codes'][name]=rc;save()
  if rc:raise RuntimeError(name+' failed: '+(out/(name+'.log')).read_text()[-2500:])
 try:
  run([sys.executable,'-B',m.HERE/'generate.py','--out',out/'vectors'],'generate')
  r['stimulus_hashes']={f.name:m.sha(f) for f in (out/'vectors').iterdir() if f.is_file()};save()
  if a.reuse_build:
   previous=json.loads((a.reuse_build/'manifest.json').read_text())
   if previous['tool']!=a.tool or previous['exit_codes'].get('compile')!=0:raise ValueError('incompatible build')
   for f in paths+[bench,sig,tanh]:
    if previous['source_hashes'].get(str(f.relative_to(m.ROOT)))!=m.sha(f):raise ValueError('compiled source changed: '+str(f))
   binary=a.reuse_build/('build/sim' if a.tool=='verilator' else 'simv')
   r['reused_compile']=dict(manifest=str(a.reuse_build/'manifest.json'),manifest_sha256=m.sha(a.reuse_build/'manifest.json'),
      exact_source_files_checked=len(paths)+3,binary_sha256=m.sha(binary))
   r['version']=previous.get('version');r['exit_codes']['compile']=0;save()
  elif a.tool=='verilator':
   r['version']=subprocess.check_output([exe,'--version'],universal_newlines=True).strip()
   build=out/'build';binary=build/'sim'
   run([exe,'--binary','--timing','--assert','--timescale','1ns/1ps','-Wno-fatal','--unroll-count','1024',
        '--output-split','15000','-j','2','--top-module','tb_gu_mapping','--Mdir',build,'-o','sim',*paths,bench],'compile')
  else:
   binary=out/'simv'
   run([exe,'-full64','-sverilog','-timescale=1ns/1ps',*paths,bench,'-top','tb_gu_mapping',
        '-Mdir='+str(out/'csrc'),'-o',binary],'compile')
  run([binary,'+VECTORS='+str(out/'vectors'),'+SIGMOID_HEX='+str(sig),'+TANH_HEX='+str(tanh)],'run')
  assert 'GU_MAPPING_PASS' in (out/'run.log').read_text()
  r['status']='passed'
  if a.tool=='vcs':r['VCS']='passed_single_tile_mapping_only'
 except Exception as e:
  r['status']='failed';r['reason']=str(e);raise
 finally:
  r['finished_utc']=datetime.datetime.now(datetime.timezone.utc).isoformat();save()
  if a.export:
   a.export.mkdir(parents=True,exist_ok=False)
   for f in out.iterdir():
    if f.is_file() and f.name!='simv':shutil.copy2(f,a.export/f.name)
   if (out/'vectors').exists():shutil.copytree(out/'vectors',a.export/'vectors')
 print(json.dumps(dict(status=r['status'],out=str(out)),indent=2))
if __name__=='__main__':main()
