"""Local-weight GPU collector. Preflight is read-only and never creates a CUDA context.

Run --preflight first. --measure requires an idle, exclusively available GPU;
it never kills jobs, downloads weights, or imports historical runner patches.
Full-model results have actual routing and are NOT joined to synthetic NPU routes.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time


def query(fields, kind='gpu'):
    result=subprocess.run(['nvidia-smi',f'--query-{kind}='+fields,'--format=csv,noheader,nounits'],capture_output=True,text=True,check=True)
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def select_device(gpu_uuid):
    if not gpu_uuid:
        raise ValueError('an explicit --gpu-uuid is required for measurement')
    records = query('uuid,name,memory.total,memory.used,utilization.gpu')
    selected = [r for r in records if r.split(',')[0].strip() == gpu_uuid]
    if len(selected) != 1:
        raise ValueError('GPU UUID must match exactly one physical GPU')
    os.environ['CUDA_VISIBLE_DEVICES'] = gpu_uuid
    return selected


def device_processes(gpu_uuid=None):
    rows = query('gpu_uuid,pid,process_name,used_memory', 'compute-apps')
    return [r for r in rows if (gpu_uuid is None or r.split(',')[0].strip() == gpu_uuid)
            and r.split(',')[1].strip() != str(os.getpid())]


def preflight(model_root, gpu_uuid=None):
    gpu = query('uuid,name,memory.total,memory.used,utilization.gpu')
    if gpu_uuid:
        gpu = [r for r in gpu if r.split(',')[0].strip() == gpu_uuid]
        if len(gpu) != 1:
            raise ValueError('unknown or ambiguous GPU UUID')
    foreign = device_processes(gpu_uuid)
    available = {}
    for path in sorted(model_root.glob('*/config.json')):
        raw=path.read_bytes()
        available[path.parent.name]=dict(path=str(path.parent),config_sha256=hashlib.sha256(raw).hexdigest(),config=json.loads(raw))
    busy=bool(foreign) or any(float(g.split(',')[-1])>5 for g in gpu)
    return dict(timestamp=datetime.now(timezone.utc).isoformat(),gpu=gpu,gpu_uuid=gpu_uuid,
                compute_processes=foreign,gpu_busy=busy,local_models=available,
                policy='selected-device exclusivity; other GPUs may be occupied; shared host contention remains possible',
                telemetry=query('uuid,name,driver_version,temperature.gpu,power.draw,clocks.sm,memory.total'))


def assert_exclusive(gpu_uuid=None):
    foreign=device_processes(gpu_uuid)
    if foreign:
        raise RuntimeError('GPU competition; samples invalid: '+repr(foreign))


def measure(args, report):
    if report['gpu_busy']:
        raise RuntimeError('GPU busy: no model loaded and no measurement started')
    if args.output is None or args.output.exists():
        raise ValueError('--output must name a new directory')
    path=args.model_root/args.model
    metadata=report['local_models'].get(args.model)
    if metadata is None:
        raise ValueError('local checkpoint missing')
    import inspect
    import torch
    import transformers
    cls=getattr(transformers,metadata['config']['architectures'][0])
    assert_exclusive(args.gpu_uuid)
    model=cls.from_pretrained(path,local_files_only=True,dtype=torch.bfloat16,device_map={'':0},low_cpu_mem_usage=True).eval()
    model.requires_grad_(False)
    args.output.mkdir(parents=True,exist_ok=False)
    implementation=Path(inspect.getfile(cls))
    protocol=dict(schema=1,model=args.model,checkpoint=metadata,route_policy='actual_model_greedy',
                  implementation_sha256=hashlib.sha256(implementation.read_bytes()).hexdigest(),
                  transformers_version=transformers.__version__,torch_version=torch.__version__,
                  collector_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  instrumentation='none',steps_per_repeat=128,gpu_exclusive=True,preflight=report,
                  input_policy='synthetic token IDs [100, min(10000,vocab_size)), seed=1; no quality claim')
    (args.output/'manifest.json').write_text(json.dumps(protocol,indent=2),encoding='utf-8')
    cfg=getattr(model.config,'text_config',model.config)
    completed=[]
    for batch in (1,4,20):
        for context in (512,2048,8192):
            record=dict(batch=batch,initial_context=context,raw_repeat_ms=[],status='running')
            destination=args.output/f'b{batch}-c{context}.json'
            try:
                for repeat in range(6):
                    assert_exclusive(args.gpu_uuid)
                    torch.manual_seed(1)
                    # Avoid image/video/control tokens in multimodal checkpoints.
                    prompt=torch.randint(100,min(10000,cfg.vocab_size),(batch,context),device='cuda')
                    with torch.inference_mode():
                        out=model(input_ids=prompt,use_cache=True,logits_to_keep=1)
                        token=out.logits[:,-1].argmax(-1,keepdim=True)
                        cache=out.past_key_values
                        del out
                        torch.cuda.synchronize()
                        start=time.perf_counter()
                        for step in range(128):
                            out=model(input_ids=token,past_key_values=cache,use_cache=True,logits_to_keep=1)
                            token=out.logits[:,-1].argmax(-1,keepdim=True)
                            cache=out.past_key_values
                            del out
                        torch.cuda.synchronize()
                        elapsed=(time.perf_counter()-start)*1000/128
                    assert_exclusive(args.gpu_uuid)
                    if repeat:
                        record['raw_repeat_ms'].append(elapsed)
                    del cache,token,prompt
                record.update(status='complete',mean_ms=sum(record['raw_repeat_ms'])/5)
            except Exception as exc:
                record.update(status='invalid',reason=str(exc))
                destination.write_text(json.dumps(record,indent=2),encoding='utf-8')
                raise
            destination.write_text(json.dumps(record,indent=2),encoding='utf-8')
            completed.append(record)
    return dict(status='complete',configurations=completed,
                join_status='requires actual-route capture and NPU replay; not synthetic-route evidence')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--model-root',type=Path,default=Path('/home/zyzhao/lfw_opt/models'))
    ap.add_argument('--gpu-uuid', required=True)
    ap.add_argument('--model',default='Qwen3.5-35B-A3B')
    modes=ap.add_mutually_exclusive_group(required=True)
    modes.add_argument('--preflight',action='store_true');modes.add_argument('--measure',action='store_true')
    ap.add_argument('--output',type=Path)
    args=ap.parse_args()
    select_device(args.gpu_uuid)
    report=preflight(args.model_root,args.gpu_uuid)
    print(json.dumps(report if args.preflight else measure(args,report),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
