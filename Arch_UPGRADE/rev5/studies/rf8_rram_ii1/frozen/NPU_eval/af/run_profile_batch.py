"""Sequential isolated-GPU batch; pilot acceptance gates every formal model run."""
import argparse,json,subprocess,sys,time
from pathlib import Path
from collect_gpu import preflight
p=argparse.ArgumentParser();p.add_argument('--gpu-uuid',required=True);p.add_argument('--models',nargs='+',required=True);p.add_argument('--tag',required=True);a=p.parse_args()
for model in a.models:
    root=Path('batches')/a.tag/model;root.mkdir(parents=True,exist_ok=False)
    qualifications=[];stable=0
    for check in range(30):
        status=preflight(Path('/nonexistent'),a.gpu_uuid);qualifications.append(status)
        stable=stable+1 if not status['gpu_busy'] else 0
        if stable>=3:break
        time.sleep(2)
    (root/'qualification.json').write_text(json.dumps(qualifications,indent=2))
    if stable<3:
        print(model,'device qualification blocked',flush=True);continue
    pilot=root/'pilot.json'
    with (root/'pilot.log').open('w') as log:
        code=subprocess.run([sys.executable,'NPU_eval/af/pilot_profiles.py','--model',model,'--gpu-uuid',a.gpu_uuid,'--output',str(pilot)],stdout=log,stderr=subprocess.STDOUT).returncode
    # A large-shape capacity failure does not invalidate smaller configurations.
    # The collector independently checks capacity and numerics for every job.
    if code or not pilot.exists() or any(x['status']!='passed' and x.get('failure_kind')!='capacity' for x in json.loads(pilot.read_text())['results']):
        print(model,'pilot blocked',flush=True);continue
    with (root/'measure.log').open('w') as log:
        code=subprocess.run([sys.executable,'-u','NPU_eval/af/measure_profiles.py','--model',model,'--gpu-uuid',a.gpu_uuid,'--jobs','jobs.json','--adapter','NPU_eval/af/adapters/standard_profiles.py','--output',str(root/'run')],stdout=log,stderr=subprocess.STDOUT).returncode
    print(model,'measurement exited',code,flush=True)
