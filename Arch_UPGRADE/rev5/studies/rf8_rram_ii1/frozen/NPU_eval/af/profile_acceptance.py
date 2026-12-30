"""Offline acceptance of schema-2 raw samples; never trusts exit code alone."""
import argparse
import hashlib
import json
import math
import statistics
from collections import Counter
from pathlib import Path
from composition import validate_gpu

FIELDS=('gpu_before','gpu_ffn','gpu_after','pack','d2h','h2d','unpack_combine')

def validate_samples(e,raw):
    profiles=e['profiles'];counts=Counter(i for layer in e['layer_sequence'] for i in layer)
    expected={(p,r,s) for p in range(len(profiles)) for r in range(6) for s in range(128)}
    seen=set();means={};totals=[0.]*5
    for sample in raw['samples']:
        p,r,s=sample['profile'],sample['repeat'],sample['position'];key=(p,r,s)
        if key not in expected or key in seen:raise ValueError('duplicate or unexpected raw position')
        seen.add(key)
        if sample['actual_context']!=e['binding']['initial_context']+s:raise ValueError('raw context mismatch')
        names=(['prefix'] if p==0 else [])+list(FIELDS)+(['suffix'] if p==len(profiles)-1 else [])
        if [x['operation'] for x in sample['samples']]!=names:raise ValueError('raw operation order mismatch')
        for item in sample['samples']:
            name=item['operation'];value=item['ms'];field=name+'_ms'
            owner=e if name in ('prefix','suffix') else profiles[p]
            absent=field in owner.get('not_required',[])
            if not math.isfinite(value) or value<0 or (value==0)!=absent or item['not_required']!=absent:
                raise ValueError('invalid raw time or absence marker')
            if r:
                means[p,name]=means.get((p,name),0.)+value/640
                totals[r-1]+=value*(1 if name in ('prefix','suffix') else counts[p])/128
    if seen!=expected:raise ValueError('missing raw positions')
    for (p,name),value in means.items():
        owner=e if name in ('prefix','suffix') else profiles[p]
        if not math.isclose(value,owner[name+'_ms'],rel_tol=1e-10,abs_tol=1e-10):raise ValueError('raw mean mismatch')
    cv=statistics.stdev(totals)/statistics.mean(totals)
    for declared in (raw,e['stability']):
        if len(declared['repeat_ms'])!=5 or any(not math.isclose(x,y,rel_tol=1e-10,abs_tol=1e-10) for x,y in zip(totals,declared['repeat_ms'])):
            raise ValueError('raw repeat totals mismatch')
        if not math.isclose(cv,declared['cv'],rel_tol=1e-10,abs_tol=1e-10):raise ValueError('raw CV mismatch')
    if cv>.05:raise ValueError('unstable raw samples')
    return dict(positions=len(seen),cv=cv)

def accept(directory,jobs,source_root,adapter_name='standard_profiles.py'):
    monitor=json.loads((directory/'monitor.json').read_text())
    if monitor.get('error') or not monitor.get('samples') or (directory/'run-rejection.json').exists():
        raise ValueError('run monitor rejected or absent')
    adapter=source_root/'NPU_eval/af/adapters'/adapter_name
    accepted=[]
    for path in sorted(directory.glob('*-evidence.json')):
        if path.name=='gpu-evidence.json':continue
        e=json.loads(path.read_text());job=jobs[e['binding_sha256']]
        validate_gpu(e,job['binding'],job['visit_requirements'])
        if hashlib.sha256(adapter.read_bytes()).hexdigest()!=e['implementation_sha256']:raise ValueError('frozen adapter mismatch')
        # Older artifacts remain readable. Their frozen archive must be retained;
        # missing dependency fields are reported, never manufactured retroactively.
        for name,digest in e.get('source_manifest',{}).items():
            candidates=list((source_root/'NPU_eval/af').rglob(name))
            if len(candidates)!=1 or hashlib.sha256(candidates[0].read_bytes()).hexdigest()!=digest:raise ValueError('frozen dependency mismatch: '+name)
        rawpath=directory/e['raw_file']
        if hashlib.sha256(rawpath.read_bytes()).hexdigest()!=e['source_sha256']:raise ValueError('raw file hash mismatch')
        result=validate_samples(e,json.loads(rawpath.read_text()))
        accepted.append(dict(binding_sha256=e['binding_sha256'],binding=e['binding'],evidence=str(path),dependency_manifest_present='source_manifest' in e,**result))
    return accepted

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--run',type=Path,required=True);p.add_argument('--jobs',type=Path,required=True);p.add_argument('--source-root',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    jobs={j['binding_sha256']:j for j in json.loads(a.jobs.read_text())}
    result=accept(a.run,jobs,a.source_root)
    with a.output.open('x',encoding='utf-8') as f:json.dump(dict(status='passed',accepted=result),f,indent=2)
