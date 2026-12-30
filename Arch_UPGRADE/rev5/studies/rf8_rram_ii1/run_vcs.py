"""Sequential isolated VCS regression. Python 3.6+, stdlib only, licensed Linux.

Run after source /usr/eelocal/synopsys/vcs-vv2023.12/.cshrc in ECE EDA7.
Never modifies inputs, frozen sources, running jobs or earlier evidence.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

HERE=Path(__file__).resolve().parent
VARIANTS=('baseline','rf8','rram_ii1','rf8_rram_ii1')
BENCHES=HERE/'benches-v2'

def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''): h.update(block)
    return h.hexdigest()

def load(path): return json.loads(path.read_text(encoding='utf-8'))
def save(path,value): path.write_text(json.dumps(value,indent=2),encoding='utf-8')

def checked_copy(source,target,expected):
    if sha(source)!=expected: raise ValueError('input changed: '+str(source))
    target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(str(source),str(target))
    if sha(target)!=expected: raise ValueError('copy mismatch: '+str(target))

def verify_inputs(inputs):
    im=load(inputs/'manifest.json')
    if im['suite']!='full' or im['tile']['scenarios']!=24: raise ValueError('full 24-scenario input suite required')
    if im['sources_sha256']!=sha(HERE/'sources.json'): raise ValueError('stimulus source binding mismatch')
    for rel,h in im['files'].items():
        if sha(inputs/rel)!=h:raise ValueError('numerical input changed: '+rel)
    for variant in VARIANTS:
        vm=load(HERE/'variants'/variant/'manifest.json')
        if vm['sources_sha256']!=sha(HERE/'sources.json'):raise ValueError('variant source binding mismatch')
        for rel,h in vm['files'].items():
            if sha(HERE/'variants'/variant/rel)!=h:raise ValueError('variant file changed: '+rel)
    bm=load(BENCHES/'manifest.json')
    if bm['revision']!='candidate-rq-checker-v2':raise ValueError('candidate checker revision mismatch')
    if bm['sources_sha256']!=sha(HERE/'sources.json') or bm['profiles_sha256']!=sha(HERE/'profiles.json'):
        raise ValueError('candidate checker policy/source mismatch')
    if bm['frozen_bench_sha256']!=sha(HERE/'frozen/Tile_eval/rev4/tb/tb_tile_v4.sv'):
        raise ValueError('candidate checker frozen source changed')
    if bm['generator_sha256']!=sha(HERE/'prepare_benches.py'):
        raise ValueError('candidate checker generator changed')
    if set(bm['files'])!={v+'/tb_tile_v4.sv' for v in VARIANTS}:
        raise ValueError('incomplete candidate checkers')
    for rel,h in bm['files'].items():
        if sha(BENCHES/rel)!=h:raise ValueError('candidate checker changed: '+rel)
    return im

def run(args):
    im=verify_inputs(args.inputs.resolve())
    if args.verify_only:
        print(json.dumps(dict(inputs_verified=True,scenarios=24,variants=4,dynamic_rtl='not_run')))
        return 0
    if sys.platform!='linux': raise RuntimeError('licensed Linux VCS required')
    import fcntl
    products=args.products.resolve()
    if any(x.lower() in ('tsclient','dropbox') for x in products.parts):
        raise ValueError('Products must be on server-local storage')
    products.mkdir(parents=True,exist_ok=True)
    lock=(products/'rf8-rram-ii1.lock').open('a')
    fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
    processes=subprocess.check_output(['ps','-u',str(os.getuid()),'-o','comm='],universal_newlines=True).splitlines()
    if any(re.match(r'^(vcs[0-9]*|simv(?:_.*)?)$',p.strip()) for p in processes):
        raise RuntimeError('an existing VCS/simv job is active; retry after it finishes; no job was stopped')
    exe=shutil.which('vcs')
    if not exe: raise RuntimeError('VCS not on PATH; source the user-confirmed cshrc first')
    tag=args.tag or 'vcs-rf8-ii1-'+datetime.datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')
    if not re.fullmatch(r'vcs-[A-Za-z0-9_-]+',tag): raise ValueError('tag must start vcs- and contain safe characters')
    dest=products/tag;logs=products/'logs'/tag
    if dest.exists() or logs.exists(): raise ValueError('run/log directories must be new')
    inputs=args.inputs.resolve()
    dest.mkdir();logs.mkdir(parents=True)
    manifest=dict(schema=1,tag=tag,rtl_validation='running',suite='full',variants=list(VARIANTS),
                  sources_sha256=sha(HERE/'sources.json'),input_manifest_sha256=sha(inputs/'manifest.json'),
                  input_files=im['files'],inputs_are_original=True,tests=[],sources={},
                  qualification='single Tile and units only; no chip/physical timing qualification')
    manifest['checker_revision']='candidate-rq-checker-v2'
    manifest['study_files']={rel:sha(HERE/rel) for rel in ('prepare_benches.py','benches-v2/manifest.json')}
    save(logs/'manifest.json',manifest)
    shutil.copyfile(str(inputs/'manifest.json'),str(logs/'input-manifest.json'))
    exit_code=1
    def command(cmd,name,cwd,marker=None,timeout=1800):
        logfile=logs/(name+'.log')
        print('START '+name+' LOG '+str(logfile),flush=True)
        with logfile.open('w',encoding='utf-8') as out:
            out.write('COMMAND '+json.dumps([str(x) for x in cmd])+'\n');out.flush()
            result=subprocess.run([str(x) for x in cmd],cwd=str(cwd),stdout=out,stderr=subprocess.STDOUT,timeout=timeout)
        text=logfile.read_text(encoding='utf-8',errors='replace')
        record=dict(name=name,exit_code=result.returncode,log=logfile.name,sha256=sha(logfile))
        manifest['tests'].append(record);save(logs/'manifest.json',manifest)
        if result.returncode or re.search(r'^\s*(?:Error[-:]|Fatal|FATAL)',text,re.M) or (marker and marker not in text):
            print('FAILED '+name+' exit_code='+str(result.returncode)+' LOG '+str(logfile),flush=True)
            print('\n'.join(text.splitlines()[-40:]),flush=True)
            raise RuntimeError('VCS stage failed: '+name+'; see '+str(logfile))
        record['passed']=True
        print('PASS '+name,flush=True)
    try:
        with (logs/'vcs-version.log').open('w') as out:
            subprocess.run([exe,'-ID'],stdout=out,stderr=subprocess.STDOUT,timeout=60)
        manifest['vcs_version_sha256']=sha(logs/'vcs-version.log')
        for rel,expected in im['files'].items():checked_copy(inputs/rel,dest/'inputs'/rel,expected)
        for variant in VARIANTS:
            vm=load(HERE/'variants'/variant/'manifest.json')
            if vm['sources_sha256']!=manifest['sources_sha256']: raise ValueError('variant binding mismatch')
            manifest['sources'][variant]=dict(manifest_sha256=sha(HERE/'variants'/variant/'manifest.json'),files=vm['files'])
            src=dest/'source'/variant
            # Only compile assets are copied; expected numeric inputs are shared unchanged.
            for rel,expected in vm['files'].items():
                if Path(rel).suffix in ('.sv','.svh','.f','.hex'):checked_copy(HERE/'variants'/variant/rel,src/rel,expected)
            rev4=src/'Tile_eval/rev4';rev3=src/'Tile_eval/rev3'
            bench=src/'tb_rram_continuous.sv'
            checked_copy(HERE/'tb_rram_continuous.sv',bench,sha(HERE/'tb_rram_continuous.sv'))
            manifest.setdefault('study_files',{})['tb_rram_continuous.sv']=sha(bench)
            tile_bench=src/'candidate-bench-v2/tb_tile_v4.sv'
            bench_rel='benches-v2/'+variant+'/tb_tile_v4.sv'
            bench_hash=load(BENCHES/'manifest.json')['files'][variant+'/tb_tile_v4.sv']
            checked_copy(HERE/bench_rel,tile_bench,bench_hash)
            manifest['study_files'][bench_rel]=bench_hash
            tests=[('memory','tb_rram_continuous',bench),('array','tb_tile_pe_v3',rev3/'tb/tb_tile_pe_v3.sv'),
                   ('tile','tb_tile_v4',tile_bench)]
            for kind,top,tb in tests:
                prefix=variant+'-'+kind;binary=dest/('simv_'+prefix)
                command([exe,'-full64','-sverilog','-timescale=1ns/1ps','-debug_access+all',
                         '-f',rev4/'scripts/rtl.f',tb,'-top',top,'-Mdir='+str(dest/('csrc_'+prefix)),
                         '-o',binary],'compile-'+prefix,rev4)
                if kind=='memory':
                    command([binary,'+II1='+str(int(vm['config']['same_edge_credit']))],prefix,rev4,'PASS continuous_rram')
                elif kind=='array':
                    command([binary,'+VECTORS='+str(dest/'inputs'/('array'+str(vm['config']['rf_reaccept_cycles'])))],prefix,rev4,'PASS array')
                else:
                    for gap,credit in ((1,7),(3,13)):
                        case=prefix+'-gap'+str(gap)+'-credit'+str(credit)
                        trace=logs/(case+'-calibration.csv')
                        command([binary,'+VECTORS='+str(dest/'inputs/tile'),
                                 '+SIGMOID_HEX='+str(rev4/'rtl/pe4_sigmoid_rom.hex'),
                                 '+CALIBRATION_TRACE='+str(trace),'+TRACE='+str(logs/(case+'-events.csv')),
                                 '+GAP='+str(gap),'+CRED_PERIOD='+str(credit)],case,rev4,'PASS tile',timeout=7200)
                        if not trace.exists() or not trace.stat().st_size:raise ValueError('missing complete trace')
                        manifest.setdefault('tile_runs',[]).append(dict(variant=variant,name=case,trace=trace.name,
                                  trace_sha256=sha(trace),rram_sha256=im['files']['tile/rram.hex'],gap=gap,credit_period=credit))
            save(logs/'manifest.json',manifest)
        manifest['rtl_validation']='passed';exit_code=0
    except BaseException as error:
        manifest['rtl_validation']='failed';manifest['error']=type(error).__name__+': '+str(error)
        raise
    finally:
        manifest['exit_code']=exit_code
        manifest['full_tile_calibrated']=False # local independent replay is still required
        save(logs/'manifest.json',manifest)
        (logs/'exit_code.txt').write_text(str(exit_code)+'\n')
        print('REPORT '+str(logs),flush=True)
    return exit_code

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--inputs',type=Path,default=HERE/'validation-inputs-v1')
    p.add_argument('--products',type=Path,default=Path.home()/'Desktop/Products')
    p.add_argument('--tag')
    p.add_argument('--verify-only',action='store_true',help='verify prepared inputs only; never invokes VCS')
    raise SystemExit(run(p.parse_args()))
