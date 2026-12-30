import unittest
from candidate import CandidateMemory,CandidatePe,CandidatePass,full_tile_predictor
from prepare import VARIANTS,derive,HERE

class CandidateTests(unittest.TestCase):
    def test_continuous_memory_512_and_backpressure(self):
        m=CandidateMemory('rf8_rram_ii1');issues={};returned=[];consumed=[]
        for cycle in range(900):
            r=m.tick(len(issues)<512,not 30<=cycle<55)
            if r['accepted'] is not None:issues[r['accepted']]=cycle
            if r['returned'] is not None:
                self.assertEqual(cycle-issues[r['returned']],3);returned.append(r['returned'])
            if r['consumed'] is not None:consumed.append(r['consumed'])
        self.assertEqual(returned,list(range(512)));self.assertEqual(consumed,returned)
        self.assertEqual([issues[i] for i in range(30)],list(range(30)))
        m=CandidateMemory('rf8_rram_ii1')
        for cycle in range(512):self.assertEqual(m.tick(True,True)['accepted'],cycle)
    def test_baseline_memory_matches_frozen(self):
        from memory_replay import MemoryReplay
        a,b=CandidateMemory('baseline'),MemoryReplay()
        for t in range(600):
            x=a.tick(t%5!=0,t%17<11);y=b.tick(t%5!=0,t%17<11)
            self.assertEqual({k:x[k] for k in y},y)
    def test_rf8_dependencies_commit_does_not_unlock_successor(self):
        for fmt in range(6):
            for lanes in range(1,5):
                p=CandidatePe('rf8');accepted=[];committed=[]
                for c in range(150):
                    req=dict(fmt=fmt,base=0,mask=(1<<lanes)-1,tag=len(accepted),first=not accepted,last=False) if len(accepted)<12 else None
                    r=p.tick(req)
                    if r['accepted'] is not None:accepted.append(c)
                    if r['committed'] is not None:committed.append(c)
                self.assertEqual(accepted,list(range(0,96,8)))
                self.assertEqual(committed,[c+35 for c in accepted])
                p.tick(dict(fmt=fmt,base=0,mask=5,tag=1));p.tick(rst_n=False)
                self.assertFalse(p.pending);self.assertFalse(p.occupied);self.assertFalse(p.releases)
    def test_partial_columns_and_masks(self):
        p=CandidatePe('rf8')
        def req(base,mask):return dict(fmt=0,base=base,mask=mask,tag=0)
        self.assertIsNotNone(p.tick(req(0,1))['accepted'])
        self.assertIsNone(p.tick(req(4,1))['accepted'])
        self.assertIsNotNone(p.tick(req(4,2))['accepted'])
        self.assertIsNotNone(p.tick(req(8,1))['accepted'])
    def test_full_predictor_reset_policy(self):
        for variant in VARIANTS:
            m=full_tile_predictor(variant)
            m.tick(rst_n=False)
            self.assertEqual(m.pe.interval,8 if variant in ('rf8','rf8_rram_ii1') else 36)
            self.assertEqual(m.memory.policy['variant'],variant)
    def test_trace_equivalence_and_boundaries(self):
        for variant in VARIANTS:
            args=(5120,2304,'fp4',1,False,24)
            m=CandidatePass(*args,variant=variant);a=m.run()
            self.assertEqual(a,CandidatePass(*args,variant=variant,trace=False).run())
            last={}
            for accept,commit,phase,k,g,cols in m.transactions:
                self.assertEqual(commit-accept,35)
                if (phase,g) in last:self.assertGreaterEqual(accept-last[phase,g],a['architecture']['rf_reaccept_cycles'])
                last[phase,g]=accept
                if phase=='D':self.assertGreaterEqual(accept,a['h_ready_cycle'])
            for s in m.states:
                self.assertLessEqual(s[3],3);self.assertLessEqual(s[4],4)
    def test_transform_is_limited(self):
        rel='Tile_eval/rev3/rtl/tile_pe_v3.sv'
        src=(HERE/'frozen'/rel).read_text(encoding='utf8')
        new=derive(rel,src,'rf8')
        self.assertEqual(new.replace('metadata[6]','metadata[COMMIT_DELAY-1]'),src)
        self.assertEqual(derive(rel,src,'rram_ii1'),src)
    def test_calibration_cannot_accept_missing_or_timing_only_evidence(self):
        from calibrate import require_complete,frozen
        names=set(frozen.CHANNELS)|{'bank_state','alarm_state_v1','alarm_end_v1'}
        channels={n:dict(passed=True,observed=1) for n in names}
        state=dict(drained=True,unsupported=[],numerical=True)
        self.assertTrue(require_complete(channels,state))
        for name in names:
            self.assertFalse(require_complete({n:v for n,v in channels.items() if n!=name},state))
            self.assertFalse(require_complete(dict(channels,**{name:dict(passed=True,observed=0)}),state))
        self.assertFalse(require_complete(channels,dict(state,numerical=False)))
        self.assertFalse(require_complete(channels,dict(state,drained=False)))
        self.assertFalse(require_complete(channels,dict(state,unsupported=['unmodeled_input'])))
    def test_numerical_ordered_accumulation_unchanged_by_rf_interval(self):
        from rf8_vectors import BASE,schedule
        samples,_=BASE.stimuli(817,'smoke')
        # Reset cancellation depends on physical timing; it is tested separately
        # in the generated VCS vectors. This check drains between epochs.
        valid=[dict(s) for s in samples if s['rst'] and s['valid']][:80]
        rows36,rf36,_=schedule(valid,36);rows8,rf8,_=schedule(valid,8)
        keys=('tag','mask','base','results','error','done','colmask')
        outputs=lambda rows:[tuple(expected[k] for k in keys) for _,expected in rows if expected['valid']]
        self.assertEqual(outputs(rows36),outputs(rows8));self.assertEqual(rf36,rf8)
    def test_backpressure_does_not_increase_claimed_speed(self):
        from candidate import visit_transport
        import json
        from prepare import ROOT
        registry=json.loads((ROOT/'static/animation-variants.json').read_text(encoding='utf8'))
        version=next(v for v in registry['versions'] if v['id']=='rf8_rram_ii1')
        idx=json.loads((ROOT/'static'/version['index_url'].lstrip('/')).read_text(encoding='utf8'))
        catalog=json.loads((ROOT/'static'/idx['base_url'].lstrip('/')/'catalog.json').read_text(encoding='utf8'))
        case=next(c for c in catalog['cases'] if c['batch']==4)
        # Established transport API exposes link bandwidth; retain all finite
        # buffers and check that lowering bandwidth cannot speed up completion.
        fast=visit_transport(case['visit'],4,1000,bandwidth=3.15e9)
        slow=visit_transport(case['visit'],4,1000,bandwidth=1.575e9)
        self.assertGreaterEqual(slow['duration_ms'],fast['duration_ms'])

if __name__=='__main__':unittest.main()
