"""Schema-2 per-profile collector: real layer order independent of NPU visit types."""
import argparse,gc,hashlib,importlib.util,json,statistics,threading,time
from pathlib import Path
from collect_gpu import select_device,preflight,assert_exclusive,query
from composition import validate_gpu

FIELDS=('gpu_before','gpu_ffn','gpu_after','pack','d2h','h2d','unpack_combine')
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def dump(p,obj):p.write_text(json.dumps(obj,indent=2),encoding='utf-8')

def source_manifest(adapter):
    """Bind executable dependencies, not just the adapter entry point."""
    paths=[Path(__file__),Path(__file__).with_name('collect_gpu.py'),
           Path(__file__).with_name('composition.py'),adapter,
           adapter.with_name('qwen3_synthetic.py')]
    return {p.name:digest(p) for p in paths}

def check_resume(directory,e,adapter,gpu_uuid):
    monitor=json.loads((directory/'monitor.json').read_text())
    if monitor.get('error') or not monitor.get('samples'):
        raise ValueError('resume monitor failed or missing telemetry')
    if e.get('source_manifest')!=source_manifest(adapter):
        raise ValueError('resume executable dependencies mismatch')
    if e['implementation_sha256']!=digest(adapter) or e['hardware']['gpu_uuid']!=gpu_uuid:
        raise ValueError('resume implementation/device mismatch')
    if digest(directory/e['raw_file'])!=e['source_sha256']:
        raise ValueError('resume raw hash mismatch')

class Monitor:
    def __init__(self,uuid):self.uuid=uuid;self.stop=threading.Event();self.error=None;self.samples=[]
    def poll(self):
        try:
            assert_exclusive(self.uuid)
            rows=query('uuid,memory.used,utilization.gpu,temperature.gpu,power.draw,clocks.sm,pstate')
            self.samples.append(dict(time=time.time(),gpu=[r for r in rows if r.split(',')[0].strip()==self.uuid]))
        except Exception as e:self.error=str(e)
    def run(self):
        while not self.stop.wait(1):self.poll()
    def check(self):
        if self.error:raise RuntimeError('competition/monitor failure: '+self.error)

def run(args):
    select_device(args.gpu_uuid);report=preflight(Path('/nonexistent'),args.gpu_uuid)
    if report['gpu_busy']:raise RuntimeError('selected GPU not idle')
    if args.output.exists():raise ValueError('immutable output exists')
    spec=importlib.util.spec_from_file_location('reviewed_profiles',args.adapter)
    adapter=importlib.util.module_from_spec(spec);spec.loader.exec_module(adapter)
    import torch,transformers
    torch.set_num_threads(4);torch.set_grad_enabled(False)
    report['software']=dict(torch=torch.__version__,cuda=torch.version.cuda,transformers=transformers.__version__)
    jobs=json.loads(args.jobs.read_text(encoding='utf-8'))
    jobs=[j for j in jobs if j['binding']['model']==args.model and (not args.binding or j['binding_sha256'] in args.binding)]
    finished=set()
    for directory in args.resume_from:
        for p in directory.glob('*-evidence.json'):
            if p.name=='gpu-evidence.json':continue
            e=json.loads(p.read_text());key=e['binding_sha256']
            matched=next((j for j in jobs if j['binding_sha256']==key),None)
            if not matched:continue
            validate_gpu(e,matched['binding'],matched['visit_requirements'])
            check_resume(directory,e,args.adapter,args.gpu_uuid)
            finished.add(key)
    args.output.mkdir(parents=True);dump(args.output/'preflight.json',report)
    monitor=Monitor(args.gpu_uuid);monitor.poll();thread=threading.Thread(target=monitor.run,daemon=True);thread.start()
    records=[];statuses=[]
    try:
        for job in jobs:
            key=job['binding_sha256']
            if key in finished:continue
            raw=[];engine=None;operations=None;entries=None;operation=None;status=dict(binding=job['binding'],binding_sha256=key,status='running')
            print('START',args.model,job['binding']['batch'],job['binding']['initial_context'],flush=True)
            try:
                for attempt in range(2):
                    profiles,sequence=adapter.profiles(job);raw=[];totals=[0.]*5;manifests=[]
                    e=dict(schema=2,binding=job['binding'],binding_sha256=key,measurement_kind='isolated_layer_wall',instrumentation='none',gpu_exclusive=True,context_policy='128_actual_decode_positions',implementation_sha256=digest(args.adapter),hardware=report,profiles=[],layer_sequence=sequence,prefix_ms=0.,suffix_ms=0.,not_required=[])
                    e['source_manifest']=source_manifest(args.adapter)
                    for pi,profile in enumerate(profiles):
                        monitor.check();assert_exclusive(args.gpu_uuid)
                        engine=adapter.create(job,profile);manifests.append(engine.manifest())
                        record=dict(profile,not_required=[],**{f+'_ms':0. for f in FIELDS});e['profiles'].append(record)
                        for repeat in range(6):
                            monitor.check();assert_exclusive(args.gpu_uuid)
                            for position in range(128):
                                monitor.check();engine.prepare(position,repeat)
                                operations=engine.operations()
                                entries=([('prefix',operations['prefix'],e)] if pi==0 else [])+[(f,operations[f],record) for f in FIELDS]+([('suffix',operations['suffix'],e)] if pi==len(profiles)-1 else [])
                                sample=dict(profile=pi,repeat=repeat,position=position,actual_context=job['binding']['initial_context']+position,samples=[])
                                raw.append(sample)
                                for name,operation,target in entries:
                                    field=name+'_ms'
                                    if operation is None:
                                        value=0.
                                        if field not in target['not_required']:target['not_required'].append(field)
                                    else:
                                        torch.cuda.synchronize();start=time.perf_counter();operation();torch.cuda.synchronize();value=(time.perf_counter()-start)*1000
                                    sample['samples'].append(dict(operation=name,ms=value,not_required=operation is None))
                                    if repeat:
                                        target[field]+=value/640
                                        weight=1 if name in ('prefix','suffix') else sum(layer.count(pi) for layer in sequence)
                                        totals[repeat-1]+=value*weight/128
                            monitor.check();assert_exclusive(args.gpu_uuid)
                        # Bound methods otherwise retain the preceding layer's
                        # weights through creation of the next profile/config.
                        operation=None;entries=None;operations=None;engine=None
                        gc.collect();torch.cuda.empty_cache()
                    cv=statistics.stdev(totals)/statistics.mean(totals)
                    rawname=key+f'-attempt{attempt}-raw.json';dump(args.output/rawname,dict(samples=raw,repeat_ms=totals,cv=cv))
                    e.update(raw_file=rawname,source_sha256=digest(args.output/rawname),stability=dict(repeat_ms=totals,cv=cv,attempt=attempt,limit=.05),adapter_manifest=dict(manifests[0],profiles=manifests))
                    if cv>.05:
                        if attempt==0:continue
                        raise RuntimeError('unstable after retry: CV='+str(cv))
                    validate_gpu(e,job['binding'],job['visit_requirements']);monitor.poll();monitor.check()
                    dump(args.output/(key+'-evidence.json'),e);records.append(e);status.update(status='passed',cv=cv);break
            except Exception as error:
                status.update(status='blocked',reason=str(error));dump(args.output/(key+'-failure.json'),status)
                dump(args.output/(key+'-partial-raw.json'),dict(samples=raw,error=str(error)))
            finally:
                operation=None;entries=None;operations=None;engine=None
                gc.collect();torch.cuda.empty_cache()
            statuses.append(status);dump(args.output/'status.json',statuses);dump(args.output/'gpu-evidence.json',records)
            print(json.dumps(status),flush=True)
    finally:
        monitor.poll();monitor.stop.set();thread.join(5);dump(args.output/'monitor.json',dict(samples=monitor.samples,error=monitor.error))
        if monitor.error:
            dump(args.output/'run-rejection.json',dict(status='invalid',reason=monitor.error,scope='entire run; individual evidence files retained for diagnosis'))
            dump(args.output/'gpu-evidence.json',[])
    monitor.check()

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--jobs',type=Path,required=True);p.add_argument('--adapter',type=Path,required=True);p.add_argument('--model',required=True);p.add_argument('--gpu-uuid',required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--binding',action='append',default=[]);p.add_argument('--resume-from',type=Path,action='append',default=[]);run(p.parse_args())
