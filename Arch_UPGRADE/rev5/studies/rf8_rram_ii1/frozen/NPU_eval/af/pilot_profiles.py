"""Validate actual-shape representative configurations before formal timing."""
import argparse,gc,importlib.util,json,traceback
from pathlib import Path
from collect_gpu import select_device,preflight,assert_exclusive
p=argparse.ArgumentParser();p.add_argument('--model',required=True);p.add_argument('--gpu-uuid',required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--jobs',type=Path,default=Path('jobs.json'));p.add_argument('--adapter',type=Path,default=Path('NPU_eval/af/adapters/standard_profiles.py'));p.add_argument('--all-configs',action='store_true');a=p.parse_args()
select_device(a.gpu_uuid);report=preflight(Path('/nonexistent'),a.gpu_uuid)
if report['gpu_busy']:raise RuntimeError('GPU busy')
if a.output.exists():raise ValueError('immutable pilot output exists')
spec=importlib.util.spec_from_file_location('pilot_adapter',a.adapter);adapter=importlib.util.module_from_spec(spec);spec.loader.exec_module(adapter)
import torch
torch.set_grad_enabled(False);torch.set_num_threads(4)
jobs=json.loads(a.jobs.read_text());results=[];engine=None
for b,c in (sorted({(j['binding']['batch'],j['binding']['initial_context']) for j in jobs if j['binding']['model']==a.model}) if a.all_configs else [(1,512),(4,2048),(20,8192)]):
    job=next(j for j in jobs if j['binding']['model']==a.model and j['binding']['batch']==b and j['binding']['initial_context']==c)
    for profile in adapter.profiles(job)[0]:
        row=dict(batch=b,context=c,profile=profile)
        try:
            assert_exclusive(a.gpu_uuid);engine=adapter.create(job,profile)
            row.update(status='passed',manifest=engine.manifest(),peak_allocated=torch.cuda.max_memory_allocated())
        except Exception as e:row.update(status='blocked',reason=str(e),failure_kind='capacity' if isinstance(e,(MemoryError,torch.cuda.OutOfMemoryError)) else 'validation',traceback=traceback.format_exc())
        finally:engine=None;gc.collect();torch.cuda.empty_cache()
        results.append(row);print(json.dumps(row),flush=True)
a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(dict(preflight=report,results=results),indent=2))
