"""Bind a new yacc run to source, coverage and VCD before external-input replay."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from vcd_y_numeric_check import check

SOURCE_PATHS={
    'rtl/pe4_yacc.sv':'Tile_eval/rev4/rtl/pe4_yacc.sv',
    'rtl/pe4_sram.sv':'Tile_eval/rev4/rtl/pe4_sram.sv',
    'rtl/pe4_fmul.sv':'Tile_eval/rev4/rtl/pe4_fmul.sv',
    'rtl/pe4_pkg.sv':'Tile_eval/rev4/rtl/pe4_pkg.sv',
    'rtl/rev3_pe3_float.sv':'Tile_eval/rev3/rtl/pe3_float.sv',
    'rtl/rev3_pe3_round.sv':'Tile_eval/rev3/rtl/pe3_round.sv',
    'rtl/rev3_pe3_pkg.sv':'Tile_eval/rev3/rtl/pe3_pkg.sv',
    'tb/tb_yacc_v4.sv':'Tile_eval/rev4/tb/tb_yacc_v4.sv',
    'scripts/run.py':'Tile_eval/rev4/scripts/run.py',
}


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def bind(root,run):
    root=Path(root)
    if not re.fullmatch(r'vcs-[0-9]{8}T[0-9]{6}Z-[0-9]+',run):raise ValueError('invalid run identifier')
    logs=root/'Tile_eval/logs'/run
    manifest=json.loads((logs/'manifest.json').read_text(encoding='utf-8'))
    test=manifest.get('test')
    if test not in ('yacc','yacc_direct') or (manifest.get('status'),manifest.get('rtl_validation'))!=('completed','passed'):
        raise ValueError('run is not a completed passed yacc simulation')
    if (logs/'exit_code.txt').read_text().strip()!='0':raise ValueError('nonzero run exit')
    sim=manifest.get('simulations',{}).get(test,{})
    if sim.get('status')!='passed' or sim.get('returncode')!=0:raise ValueError('yacc simulation status missing/failed')
    log=(logs/('run_'+test+'.log')).read_text(encoding='utf-8')
    if re.search(r'\b(?:FAIL|FATAL)\b',log):raise ValueError('failure marker in log')
    passes=re.findall(r'^PASS '+re.escape(test)+r' packets=300 cycles=([0-9]+)\s*$',log,re.M)
    if len(passes)!=1 or int(passes[0])<=0:raise ValueError('missing unique complete PASS')
    for marker in ('CHECK yacc_read_identity rows=3000',
                   'CHECK yacc_illegal intervals=62296 no_read_write=1 pulse_clear=1'):
        if len(re.findall(r'^'+re.escape(marker)+r'\s*$',log,re.M))!=1 or log.index(marker)>log.index('PASS '+test):
            raise ValueError('missing/late/duplicate '+marker)
    overlap=re.findall(r'^CHECK yacc_overlap banks=2 offsets=86 packets=172 yields=([0-9]+)\s*$',log,re.M)
    if len(overlap)!=1 or int(overlap[0])<=0 or log.index('CHECK yacc_overlap')>log.index('PASS '+test):
        raise ValueError('overlap evidence absent')
    coverage=sim.get('coverage',{})
    expected=dict(packets=300,overlap_banks=2,overlap_offsets=86,overlap_packets=172,
                  overlap_yields=int(overlap[0]),read_identity_rows=3000,illegal_intervals=62296)
    if any(coverage.get(k)!=v for k,v in expected.items()):raise ValueError('manifest coverage differs from log')
    mode='direct' if test=='yacc_direct' else 'baseline'
    mode_markers=re.findall(r'^CHECK yacc_mode direct=([01])\s*$',log,re.M)
    if mode_markers != [str(int(mode=='direct'))] or log.index('CHECK yacc_mode')>log.index('PASS '+test):
        raise ValueError('missing, conflicting or late mode marker')
    if mode=='direct' and coverage.get('direct_drain')!=1:
        raise ValueError('manifest lacks direct mode coverage')
    paths=dict(SOURCE_PATHS)
    if mode=='direct':paths['tb/tb_yacc_direct_v4.sv']='Tile_eval/rev4/tb/tb_yacc_direct_v4.sv'
    sources={}
    for name,local in paths.items():
        data=(root/local).read_bytes();raw=hashlib.sha256(data).hexdigest()
        lf=hashlib.sha256(data.replace(b'\r\n',b'\n')).hexdigest()
        recorded=manifest.get('sources',{}).get(name)
        if recorded not in (raw,lf):raise ValueError('source mismatch: '+name)
        sources[name]=dict(recorded=recorded,local_sha256=raw,match='exact' if recorded==raw else 'LF-normalized')
    vcd=root/'Tile_eval/vcd'/('yacc_direct_v4.vcd' if mode=='direct' else 'yacc_v4.vcd')
    receipt=json.loads((vcd.parent/'.sync.json').read_text(encoding='utf-8')).get(vcd.name,{})
    if receipt.get('tag')!=run:raise ValueError('VCD sync receipt belongs to another run or is missing')
    sha=digest(vcd);size=vcd.stat().st_size
    if receipt.get('sha256')!=sha or receipt.get('bytes')!=size:raise ValueError('VCD differs from sync receipt')
    waves=[w for w in manifest.get('waveforms',[]) if w.get('file')==vcd.name]
    if len(waves)!=1 or waves[0].get('bytes')!=size:raise ValueError('remote waveform size differs')
    return dict(run=run,mode=mode,vcd_file=vcd.name,status='bound',coverage=expected,sources=sources,vcd_sha256=sha,vcd_bytes=size,
                manifest_sha256=digest(logs/'manifest.json'),log_sha256=digest(logs/('run_'+test+'.log')),
                binding_limit='VCD SHA256 is bound to local sync receipt; remote manifest provides size, not a remote VCD hash')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run');p.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[2])
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args();args.out.mkdir(parents=True,exist_ok=False)
    result={}
    try:
        result['binding']=bind(args.root,args.run)
        result['replay']=check(args.root/'Tile_eval/vcd'/result['binding']['vcd_file'],result['binding']['mode'])
        if result['replay']['sha256']!=result['binding']['vcd_sha256']:
            raise ValueError('waveform changed during replay')
        counts=result['replay']['counts']
        if counts['illegal_drains']!=62296 or counts['beats']!=3000:
            raise ValueError('replay coverage differs from required testbench totals')
        result['status']='passed'
    except (ValueError,OSError,KeyError) as error:
        result.update(status='failed',error=str(error))
    result['model_sources']={path.name:digest(path) for path in Path(__file__).parent.glob('*.py')}
    (args.out/'checks.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'status':result['status'],'output':str(args.out),'error':result.get('error')}))
    return 0 if result['status']=='passed' else 1

if __name__=='__main__':raise SystemExit(main())
