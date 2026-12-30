"""Compare a bound VCS run with an independent, original-image external-port replay."""
import argparse
import inspect
import json
from pathlib import Path
from candidate import full_tile_predictor
from prepare import HERE,digest
import tile_schedule_calibration as frozen

def sha(p):return digest(p.read_bytes())
def load(p):return json.loads(p.read_text(encoding='utf-8-sig'))

def require_complete(comparison,state):
    required=set(frozen.CHANNELS)|{'bank_state','alarm_state_v1','alarm_end_v1'}
    return (required<=comparison.keys() and all(comparison[k]['passed'] and comparison[k]['observed']>0 for k in required)
            and state['drained'] and not state['unsupported'] and state['numerical'])

def validate_run(run,inputs):
    m=load(run/'manifest.json');im=load(inputs/'manifest.json')
    if m.get('rtl_validation')!='passed' or m.get('exit_code')!=0 or (run/'exit_code.txt').read_text().strip()!='0':
        raise ValueError('actual passed VCS run required')
    if m.get('suite')!='full' or im.get('suite')!='full' or not m.get('inputs_are_original'):
        raise ValueError('full original numerical input suite required')
    if m['sources_sha256']!=sha(HERE/'sources.json') or im['sources_sha256']!=m['sources_sha256']:
        raise ValueError('frozen source mismatch')
    if sha(inputs/'manifest.json')!=m['input_manifest_sha256'] or im['files']!=m['input_files']:
        raise ValueError('original input binding mismatch')
    for rel,h in im['files'].items():
        if sha(inputs/rel)!=h:raise ValueError('original input changed: '+rel)
    expected={(v,g,c) for v in ('baseline','rf8','rram_ii1','rf8_rram_ii1') for g,c in ((1,7),(3,13))}
    runs=m.get('tile_runs',[])
    if len(runs)!=8 or {(r['variant'],r['gap'],r['credit_period']) for r in runs}!=expected:
        raise ValueError('complete four-way Tile/backpressure coverage required')
    for v,source in m['sources'].items():
        vm=HERE/'variants'/v/'manifest.json'
        if source['manifest_sha256']!=sha(vm) or source['files']!=load(vm)['files']:raise ValueError('derived RTL mismatch')
        for rel,h in source['files'].items():
            if sha(HERE/'variants'/v/rel)!=h:raise ValueError('derived source changed: '+rel)
    required_tests={prefix+v+'-'+kind for v in m['variants'] for prefix in ('compile-','') for kind in ('array','memory')}
    required_tests|={r['name'] for r in runs}|{'compile-'+v+'-tile' for v in m['variants']}
    if {t['name'] for t in m['tests']}!=required_tests:raise ValueError('missing or duplicate qualification stages')
    for t in m['tests']:
        if t.get('exit_code')!=0 or not t.get('passed') or sha(run/t['log'])!=t['sha256']:raise ValueError('unverified VCS stage')
    for rel,h in m['study_files'].items():
        if sha(HERE/rel)!=h:raise ValueError('study bench changed')
    if sha(run/'vcs-version.log')!=m['vcs_version_sha256']:raise ValueError('VCS provenance changed')
    for r in runs:
        if sha(run/r['trace'])!=r['trace_sha256'] or r['rram_sha256']!=im['files']['tile/rram.hex']:
            raise ValueError('trace/image binding mismatch')
    return m

def calibrate(run,inputs,out):
    m=validate_run(run,inputs)
    if out.exists():raise ValueError('calibration output must be new')
    out.mkdir(parents=True)
    sources={p.name:sha(p) for p in HERE.glob('*.py')}
    from tile_datapath_replay import read_rram
    image=read_rram(inputs/'tile/rram.hex')
    results=[]
    for case in m['tile_runs']:
        dest=out/case['name'];dest.mkdir()
        rows,terminal=frozen.extract_inputs(run/case['trace'])
        if terminal is None:raise ValueError('missing end marker')
        external=dict(cycles=terminal+1,inputs=rows)
        (dest/'external-inputs.json').write_text(json.dumps(external),encoding='utf8')
        # Prediction consumes only exported input edges and the bound original
        # memory. No observed issue/accept/commit/queue values enter the model.
        ns=dict(vars(frozen),TileScheduleReplay=lambda im:full_tile_predictor(case['variant'],im))
        exec(compile(inspect.getsource(frozen.predict),'<frozen external replay with candidate policy>','exec'),ns)
        exported=load(dest/'external-inputs.json')
        events,state=ns['predict'](exported['inputs'],exported['cycles'],image,
                      progress=lambda x:print(json.dumps(dict(case=case['name'],progress=x)),flush=True))
        with (dest/'predicted-events.jsonl').open('w',encoding='utf8') as f:
            for channel in events:
                for event in events[channel]: f.write(json.dumps(event)+'\n')
        comparison=frozen.compare(events,run/case['trace'],numerical=True)
        result=dict(case=case,full_tile_calibrated=require_complete(comparison,state),channels=comparison,state=state,
                    input_sha256=sha(dest/'external-inputs.json'),predictions_sha256=sha(dest/'predicted-events.jsonl'))
        (dest/'checks.json').write_text(json.dumps(result,indent=2),encoding='utf8');results.append(result)
    stable=all(sha(HERE/n)==h for n,h in sources.items())
    passed=stable and all(r['full_tile_calibrated'] for r in results)
    result=dict(schema=1,full_tile_calibrated=passed,source_stability=stable,model_sources=sources,
                vcs_manifest_sha256=sha(run/'manifest.json'),input_manifest_sha256=sha(inputs/'manifest.json'),
                cases=[dict(name=r['case']['name'],variant=r['case']['variant'],passed=r['full_tile_calibrated'],
                            checks_sha256=sha(out/r['case']['name']/'checks.json')) for r in results],
                physical_timing='unverified',chip_model='conditional; not full 64-tile RTL qualification')
    (out/'checks.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(dict(full_tile_calibrated=passed,output=str(out))),flush=True)
    return 0 if passed else 1

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('run',type=Path)
    p.add_argument('--inputs',type=Path,default=HERE/'validation-inputs-v1');p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();raise SystemExit(calibrate(a.run,a.inputs,a.out))
