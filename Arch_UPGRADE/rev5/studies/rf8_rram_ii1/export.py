"""Publish immutable conditional previews. Never promote an uncalibrated candidate."""
import argparse,copy,json,hashlib,zipfile
from pathlib import Path
from prepare import HERE,ROOT,VARIANTS,config,digest
from candidate import CandidatePass,Recorder,observe_trees,drain,visit_transport

def read(p):return json.loads(p.read_text(encoding='utf8'))
def metrics(trace,p):
    tx=trace['transactions'];intervals=sorted((x[0],x[1]+1) for x in tx)
    busy=0;end=0
    for a,b in intervals:
        busy+=max(0,b-max(a,end));end=max(end,b)
    return dict(pe_accept_cycles=len(tx),pe_active_cycles=busy,
                pe_accept_fraction=len(tx)/p['cycles'],pe_active_fraction=busy/p['cycles'],
                rram_reads=p['counters_per_tile']['CNT_RRAM_RD'],
                rram_issue_fraction=p['counters_per_tile']['CNT_RRAM_RD']/p['cycles'],
                rf_wait_cycles=p['stalls_per_tile'].get('occupancy',0),
                rq_full_cycles=p['stalls_per_tile'].get('rq_full',0))
def export(snapshot):
    base=ROOT/'static/evidence/animation'/snapshot
    if base.exists():raise ValueError('snapshot must be new')
    oldindex=read(ROOT/'static/animation-snapshot.json')
    oldbase=ROOT/'static'/oldindex['base_url'].lstrip('/')
    old=read(oldbase/'catalog.json')
    versions=[];summary={}
    for variant in VARIANTS:
        target=base/variant;target.mkdir(parents=True)
        files={}
        def add(name,obj):files[name]=json.dumps(obj,ensure_ascii=False,separators=(',',':')).encode('utf8')
        profiles={};traces={}
        for key,p in old['profiles'].items():
            g=p['geometry'];args=(g['hidden'],g['inter'],p['fmt'],p['n_tok'],p['bias'],p['act_latency'])
            model=CandidatePass(*args,variant=variant);result=model.run()
            assert result==CandidatePass(*args,variant=variant,trace=False).run()
            tr=model.trace_result();tr['profile']=result
            tr['metrics']=metrics(tr,result)
            profiles[key]=result;traces[key]=tr
            add('profiles/'+key+'.json',tr)
        cases=[]
        for original in old['cases']:
            c=copy.deepcopy(original);v=c['visit'];clock=0
            for w in v['worklist']:
                w['start_cycle']=clock;clock+=profiles[w['profile']]['cycles'];w['end_cycle_exclusive']=clock
            recorder=Recorder()
            with observe_trees(recorder):dr=drain.__wrapped__(5120,c['batch'],2)
            v['chip_compute_cycles']=[clock];v['drain_per_chip']=dr
            v['chip_service_cycles']=[clock+dr['cycles']];v['npu_cycles']=clock+dr['cycles']
            c['resident_cycles']=v['npu_cycles']
            add(c['drain_file'],dict(result=dr,events=recorder.sorted()))
            for mhz in (1000,800):
                recorder=Recorder()
                with observe_trees(recorder):transport=visit_transport(v,c['batch'],mhz)
                for node in transport['nodes']:
                    if node['id'].startswith('capture-'):
                        recorder.emit(node['start_ms']*mhz*1000,'buffer_reservation',node['id'])
                        recorder.emit(node['end_ms']*mhz*1000,'buffer_capture',node['id'])
                    elif node['id'].startswith('out-'):
                        recorder.emit(node['end_ms']*mhz*1000,'dma_complete',node['id'])
                add(c['transport_files'][str(mhz)],dict(result=transport,events=recorder.sorted(),source_key=variant))
            cases.append(c)
        qualification=dict(dynamic_rtl='pending',full_tile_calibrated=False,
            reason='Skydive/node_repl desktop runtime unavailable in this session; VCS not executed; 64-tile timing retains uncalibrated Rev4 approximations',
            physical_timing='unverified',frequency_is_assumption=True)
        catalog=dict(old,cases=cases,profiles=profiles,architecture=config(variant),qualification=qualification,
                     metrics={k:t['metrics'] for k,t in traces.items()},
                     observer='Frozen current Rev4 model + explicit RF/credit/RQ policy; no numerical payloads',
                     stage_source='Frozen rev3 PE with optional E7 reservation release; E28 read/E35 commit unchanged')
        add('catalog.json',catalog)
        validation=HERE/'validation/local-checks.json'
        if validation.exists():add('validation.json',read(validation))
        inputs={p.name:digest(p.read_bytes()) for p in HERE.glob('*.py')}
        add('manifest.json',dict(schema=2,spec='RF8-RRAM-II1-001',architecture=config(variant),qualification=qualification,
            source_manifest_sha256=digest((HERE/'sources.json').read_bytes()),study_sources=inputs,
            rtl_manifest=read(HERE/'variants'/variant/'manifest.json'),
            historical_index_sha256=digest((ROOT/'static/animation-snapshot.json').read_bytes()),
            comparison='same-source four-way comparison; historical snapshot is separate',
            checks=dict(trace_on_off_exact=True)))
        for name,data in files.items():
            p=target/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
        # Exact immutable source/config archive; includes baseline bytes and derived RTL.
        with zipfile.ZipFile(target/'sources.zip','w',zipfile.ZIP_DEFLATED) as z:
            for p in HERE.glob('*.py'):z.write(p,'study/'+p.name)
            for pattern in ('*.sv','*.md'):
                for p in HERE.glob(pattern):z.write(p,'study/'+p.name)
            for name in ('sources.json','profiles.json'):z.write(HERE/name,'study/'+name)
            for p in (HERE/'validation').rglob('*'):
                if p.is_file() and p.suffix in ('.json','.log'):z.write(p,'validation/'+p.relative_to(HERE/'validation').as_posix())
            for p in (HERE/'frozen').rglob('*'):
                if p.is_file() and '__pycache__' not in p.parts:z.write(p,'frozen/'+p.relative_to(HERE/'frozen').as_posix())
            for p in (HERE/'variants'/variant).rglob('*'):
                if p.is_file() and '__pycache__' not in p.parts:z.write(p,'rtl/'+p.relative_to(HERE/'variants'/variant).as_posix())
        files['sources.zip']=(target/'sources.zip').read_bytes()
        idx=dict(schema=2,snapshot=snapshot+'/'+variant,base_url='/evidence/animation/'+snapshot+'/'+variant+'/',
            files={n:dict(sha256=digest(b),bytes=len(b)) for n,b in files.items()})
        (target/'index.json').write_text(json.dumps(idx,indent=2),encoding='utf8')
        summary[variant]={str(c['batch']):c['resident_cycles'] for c in cases}
        versions.append(dict(id=variant,label={'baseline':'同源 Rev4 对照','rf8':'仅 RF8','rram_ii1':'仅 RRAM 连续读','rf8_rram_ii1':'RF8 + RRAM 连续读'}[variant],
            index_url=idx['base_url']+'index.json',index_sha256=digest((target/'index.json').read_bytes()),qualification=qualification))
        print(variant,summary[variant],flush=True)
    registry=dict(schema=1,default='historical',versions=[dict(id='historical',label='历史动画 · Rev4',index_url='/animation-snapshot.json',
        index_sha256=digest((ROOT/'static/animation-snapshot.json').read_bytes()))]+versions,summary=summary,
        publication_gate='candidate requires bound VCS PASS and full numerical/cycle calibration; current default remains historical')
    (base/'comparison.json').write_text(json.dumps(registry,ensure_ascii=False,indent=2),encoding='utf8')
    (ROOT/'static/animation-variants.json').write_text(json.dumps(registry,ensure_ascii=False,indent=2),encoding='utf8')
    print('Published conditional preview; historical default unchanged')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--snapshot',required=True);a=p.parse_args()
    if Path(a.snapshot).name!=a.snapshot:raise ValueError('invalid snapshot')
    export(a.snapshot)
