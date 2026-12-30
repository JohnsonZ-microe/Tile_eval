"""Export trace-only animation snapshot, verifying every reused result exactly."""
from datetime import datetime,timezone
from pathlib import Path
import argparse
import hashlib
import json
import sys
from trace import TracedPass,Recorder,observe_trees
from generic_cycles import GenericPass,drain
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'af'))
from scheduler import visit_transport

ROOT=Path(__file__).resolve().parents[2]
def read(path):return json.loads(path.read_text(encoding='utf-8'))
def digest(content):return hashlib.sha256(content).hexdigest()

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--snapshot',default='20261102-deepseek-animation-v1');args=ap.parse_args()
    if Path(args.snapshot).name!=args.snapshot:ap.error('invalid snapshot')
    out=ROOT/'static/evidence/animation'/args.snapshot
    if out.exists():ap.error('use a new immutable snapshot')
    npu=ROOT/'reports/npu-generic/20261102-all-presets-b1-b4-b20'
    af=ROOT/'reports/af-composition/20261102-shared-gen3x4-v2'
    rows=[r for r in read(npu/'results.json') if r['model']=='deepseek-v4.1-flash']
    profiles=read(npu/'pass_profiles.json');afrows=read(af/'results.json');transports=read(af/'transports.json')
    files={};used={w['profile'] for r in rows for w in r['scenarios'][0]['visits'][0]['worklist']}
    def add(name,obj):files[name]=json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode()
    for key in sorted(used):
        p=profiles[key];g=p['geometry'];params=(g['hidden'],g['inter'],p['fmt'],p['n_tok'],p['bias'],p['act_latency'])
        model=TracedPass(*params);result=model.run()
        assert result==p==GenericPass(*params).run()==TracedPass(*params,trace=False).run(),key
        trace=model.trace_result();trace['profile']=p
        add('profiles/'+key+'.json',trace);print('trace',key,len(trace['events']),flush=True)
    cases=[]
    expected={1:62195,4:222804,20:1011085}
    for row in rows:
        batch=row['batch'];visit=row['scenarios'][0]['visits'][0]
        assert visit['npu_cycles']==expected[batch]
        recorder=Recorder()
        with observe_trees(recorder):actual=drain.__wrapped__(5120,batch,2)
        assert actual==visit['drain_per_chip']
        add(f'drain-b{batch}.json',dict(result=actual,events=recorder.sorted()))
        transport_refs={}
        for mhz in (1000,800):
            match=next(r for r in afrows if r['model']==row['model'] and r['batch']==batch)
            key=match['variants'][0]['transport_refs'][str(mhz)][0];reference=transports[key]
            recorder=Recorder()
            with observe_trees(recorder):actual=visit_transport(visit,batch,mhz)
            assert actual==reference,(batch,mhz)
            # Exact timestamps from the completed scheduler graph, not a second simulation.
            for node in actual['nodes']:
                if node['id'].startswith('capture-'):
                    recorder.emit(node['start_ms']*mhz*1000,'buffer_reservation',node['id'])
                    recorder.emit(node['end_ms']*mhz*1000,'buffer_capture',node['id'])
                elif node['id'].startswith('out-'):
                    recorder.emit(node['end_ms']*mhz*1000,'dma_complete',node['id'])
            name=f'transport-b{batch}-{mhz}.json'
            add(name,dict(result=actual,events=recorder.sorted(),source_key=key));transport_refs[str(mhz)]=name
        cases.append(dict(batch=batch,seed=1,visit=visit,resident_cycles=visit['npu_cycles'],
                          drain_file=f'drain-b{batch}.json',transport_files=transport_refs))
    stages=[['输入 / 解码',0,1],['精确 dot32',2,14],['指数 scale',15,19],['Weight-scale 乘法',20,27],['RF 操作数读取',28,28],['FP32 累加 / commit',29,35]]
    add('catalog.json',dict(schema=1,model='deepseek-v4.1-flash',cases=cases,stages=stages,profiles={k:profiles[k] for k in used},
        profile_files={k:'profiles/'+k+'.json' for k in used},control_us=[0,1,2,5,10,20,50],
        stage_source='RTL-TILE-PE-001 revision 3; accept-derived stage offsets, no arithmetic values',
        observer='GenericPass subclass + scoped Tree/Link observer; no changes to scheduling sources',
        boundary='resident: Hub CMD -> final capture; transport: control + input PCIe + compute + finite egress DMA. GPU/host copies excluded.'))
    sources=[npu/'results.json',npu/'pass_profiles.json',af/'results.json',af/'transports.json',
             ROOT/'Tile_eval/rev3/docs/SPEC.md',ROOT/'Tile_eval/rev3/rtl/tile_pe_v3.sv',ROOT/'Tile_eval/rev3/rtl/pe3_pkg.sv',
             ROOT/'Tile_eval/rev4/model/tile_cycles.py',ROOT/'NPU_eval/generic/generic_cycles.py',ROOT/'NPU_eval/rev4/npu_cycles.py',ROOT/'NPU_eval/rev4/drain_leaf_timing.py',
             ROOT/'NPU_eval/rev4/vendor/rram_npu/model/up_tree_sim.py',ROOT/'NPU_eval/af/scheduler.py',*Path(__file__).parent.glob('*.py')]
    add('manifest.json',dict(spec='UI-NPU-ANIMATION-001 revision 1',timestamp=datetime.now(timezone.utc).isoformat(),
        sources=[dict(path=str(p.relative_to(ROOT)),sha256=digest(p.read_bytes())) for p in sources],
        checks=dict(resident_cycles=expected,trace_on_off_exact=True,transport_exact=True,profiles=len(used))))
    out.mkdir(parents=True,exist_ok=False)
    for name,content in files.items():p=out/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(content)
    index=dict(schema=1,snapshot=args.snapshot,base_url='/evidence/animation/'+args.snapshot+'/',files={k:dict(sha256=digest(v),bytes=len(v)) for k,v in files.items()})
    (ROOT/'static/animation-snapshot.json').write_text(json.dumps(index,indent=2),encoding='utf-8')
    print(json.dumps(dict(snapshot=args.snapshot,files=len(files),bytes=sum(map(len,files.values())))))

if __name__=='__main__':main()
