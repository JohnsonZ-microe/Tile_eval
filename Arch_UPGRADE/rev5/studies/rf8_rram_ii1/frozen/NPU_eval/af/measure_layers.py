"""Execute a reviewed model-specific adapter under independent wall timing.

Adapters are explicit local Python files, never downloaded or inferred from a
model family. Required interface: prepare(job, position, repeat) -> {prefix,
suffix, visits:[{gpu_before,gpu_ffn,gpu_after,pack,d2h,h2d,unpack_combine}]}.
Each value is a zero-argument callable or None for an explicitly absent op.
prepare must restore inputs/cache at initial_context+position, provide resident
weights, the job's exact synthetic route and real pinned host buffers. Each
callable must execute the complete sequential operation group for ONE layer.
Calls are executed in the dependency order, never independently rewarmed with
mutated KV state. The adapter is responsible for separate GPU and AF buffers.
"""
import argparse, hashlib, importlib.util, json, os, statistics, threading, time
from pathlib import Path
from collect_gpu import preflight, assert_exclusive, select_device
from composition import validate_gpu

class CompetitionMonitor:
    def __init__(self,uuid):
        self.uuid=uuid;self.error=None;self.stop=threading.Event();self.samples=0
    def poll(self):
        try:assert_exclusive(self.uuid);self.samples+=1
        except Exception as e:self.error=str(e)
    def run(self):
        while not self.stop.wait(1):self.poll()
    def check(self):
        if self.error:raise RuntimeError(self.error)


def run(args):
    select_device(args.gpu_uuid)
    report=preflight(args.model_root,args.gpu_uuid)
    if report['gpu_busy']:raise RuntimeError('selected GPU busy; no measurements started')
    if args.output.exists():raise ValueError('immutable output already exists')
    jobs=json.loads(args.jobs.read_text(encoding='utf-8'))
    selected=[j for j in jobs if j['binding']['model']==args.model and (not args.binding or j['binding_sha256'] in args.binding)]
    completed=set();job_by_key={j['binding_sha256']:j for j in jobs}
    for directory in args.resume_from:
        for p in directory.glob('*-evidence.json'):
            if p.name=='gpu-evidence.json':continue
            old=json.loads(p.read_text())
            if old.get('hardware',{}).get('gpu_uuid')!=args.gpu_uuid:raise ValueError('resume GPU mismatch')
            key=old['binding_sha256']
            if key not in job_by_key:raise ValueError('resume binding missing from current jobs')
            job=job_by_key[key];validate_gpu(old,job['binding'],job['visit_requirements'])
            if old['implementation_sha256']!=hashlib.sha256(args.adapter.read_bytes()).hexdigest():raise ValueError('resume adapter changed')
            raw=directory/(key+'-attempt'+str(old['stability']['attempt'])+'-raw.json')
            if hashlib.sha256(raw.read_bytes()).hexdigest()!=old['source_sha256']:raise ValueError('resume raw evidence corrupted')
            completed.add(key)
    selected=[j for j in selected if j['binding_sha256'] not in completed]
    if not selected:raise ValueError('no unmeasured matching jobs')
    spec=importlib.util.spec_from_file_location('af_reviewed_adapter',args.adapter)
    adapter=importlib.util.module_from_spec(spec);spec.loader.exec_module(adapter)
    import torch
    torch.set_num_threads(4);torch.set_grad_enabled(False)
    args.output.mkdir(parents=True,exist_ok=False)
    records=[];statuses=[]
    fields=('gpu_before','gpu_ffn','gpu_after','pack','d2h','h2d','unpack_combine')
    monitor=CompetitionMonitor(args.gpu_uuid);monitor.poll();thread=threading.Thread(target=monitor.run,daemon=True);thread.start()
    try:
        for job in selected:
            key=job['binding_sha256'];status=dict(binding_sha256=key,binding=job['binding'])
            raw=[];attempt=0
            print('START',key,job['binding']['batch'],job['binding']['initial_context'],flush=True)
            try:
                for attempt in range(2):
                    monitor.check();raw=[];totals=[0.0]*5
                    evidence=dict(schema=1,binding=job['binding'],binding_sha256=key,measurement_kind='isolated_layer_wall',
                        instrumentation='none',gpu_exclusive=True,context_policy='128_actual_decode_positions',
                        implementation_sha256=hashlib.sha256(args.adapter.read_bytes()).hexdigest(),
                        adapter_manifest=adapter.manifest(job),execution_order=adapter.execution_order(job),hardware=report,
                        prefix_ms=0,suffix_ms=0,not_required=[],visits=[dict(kind=v['kind'],layer_count=v['layer_count'],not_required=[],**{f+'_ms':0 for f in fields}) for v in job['visit_requirements']])
                    for repeat in range(6):
                        assert_exclusive(args.gpu_uuid);monitor.check()
                        for position in range(128):
                            monitor.check();groups=adapter.prepare(job,position,repeat)
                            if len(groups['visits'])!=len(evidence['visits']):raise ValueError('adapter visit mismatch')
                            entries=[('prefix',groups['prefix'],evidence)]
                            entries += [(name,g[name],evidence['visits'][i]) for i,g in enumerate(groups['visits']) for name in fields]
                            entries += [('suffix',groups['suffix'],evidence)]
                            samples=[]
                            for name,operation,target in entries:
                                field=name+'_ms'
                                if operation is None:
                                    if field not in target['not_required']:target['not_required'].append(field)
                                    value=0
                                else:
                                    torch.cuda.synchronize();started=time.perf_counter();operation();torch.cuda.synchronize();value=(time.perf_counter()-started)*1000
                                if repeat:
                                    target[field]+=value/(5*128);totals[repeat-1]+=value/128
                                samples.append(dict(operation=name,ms=value,not_required=operation is None))
                            raw.append(dict(repeat=repeat,position=position,actual_context=job['binding']['initial_context']+position,samples=samples))
                        assert_exclusive(args.gpu_uuid);monitor.check()
                    cv=statistics.stdev(totals)/statistics.mean(totals)
                    raw_path=args.output/(key+'-attempt'+str(attempt)+'-raw.json')
                    raw_path.write_text(json.dumps(dict(preflight=report,samples=raw,repeat_ms=totals,cv=cv),indent=2),encoding='utf-8')
                    evidence['source_sha256']=hashlib.sha256(raw_path.read_bytes()).hexdigest()
                    evidence['stability']=dict(repeat_ms=totals,cv=cv,limit=0.05,attempt=attempt)
                    if cv>0.05:
                        if attempt==0:continue
                        raise ValueError('unstable repeat CV %.6f exceeds 0.05'%cv)
                    validate_gpu(evidence,job['binding'],job['visit_requirements'])
                    records.append(evidence)
                    (args.output/(key+'-evidence.json')).write_text(json.dumps(evidence,indent=2),encoding='utf-8')
                    status.update(status='passed',cv=cv);break
            except Exception as error:
                status.update(status='blocked',reason=str(error))
                (args.output/(key+'-failed-partial-raw.json')).write_text(json.dumps(dict(attempt=attempt,samples=raw,error=str(error)),indent=2),encoding='utf-8')
                (args.output/(key+'-failure.json')).write_text(json.dumps(status,indent=2),encoding='utf-8')
            statuses.append(status);print(json.dumps(status),flush=True)
            (args.output/'status.json').write_text(json.dumps(statuses,indent=2),encoding='utf-8')
    finally:
        monitor.stop.set();thread.join(5)
    (args.output/'gpu-evidence.json').write_text(json.dumps(records,indent=2),encoding='utf-8')
    (args.output/'monitor.json').write_text(json.dumps(dict(samples=monitor.samples,error=monitor.error)),encoding='utf-8')

if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--jobs',type=Path,required=True);ap.add_argument('--adapter',type=Path,required=True)
    ap.add_argument('--model',required=True);ap.add_argument('--gpu-uuid',required=True)
    ap.add_argument('--binding',action='append',default=[])
    ap.add_argument('--resume-from',type=Path,action='append',default=[])
    ap.add_argument('--model-root',type=Path,default=Path('/nonexistent'))
    ap.add_argument('--output',type=Path,required=True)
    run(ap.parse_args())
