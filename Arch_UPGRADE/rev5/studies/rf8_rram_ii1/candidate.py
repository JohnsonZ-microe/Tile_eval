"""Read-only traced, finite-resource candidate; full Tile calibration is separate."""
import inspect
import sys
import textwrap
from pathlib import Path
from prepare import config, replace_once

HERE=Path(__file__).resolve().parent
FROZEN=HERE/'frozen'
sys.path.insert(0,str(FROZEN/'NPU_eval/animation'))
from trace import TracedPass, Recorder, observe_trees
from generic_cycles import GenericPass, drain, tile
sys.path.insert(0,str(FROZEN/'NPU_eval/af'))
from scheduler import visit_transport
from memory_replay import MemoryReplay
from pe_timing_replay import PeTimingReplay

class CandidateMemory(MemoryReplay):
    def __init__(self, variant):
        self.policy=config(variant)
        super().__init__(3,3,4)
    def eligibility(self, consume_ready=False):
        returned=bool(self.inflight and self.inflight[0]['due']==self.cycle)
        pop=bool(self.queue and self.queue[0]['due']<self.cycle and consume_ready)
        same=self.policy['same_edge_credit']
        return ((len(self.inflight)<3 or same and returned) and
                (len(self.queue)<4 or same and pop))
    def tick(self, request=False, consume_ready=False):
        ready=self.eligibility(consume_ready)
        returned=self.inflight[0] if self.inflight and self.inflight[0]['due']==self.cycle else None
        consumed=self.queue[0] if self.queue and self.queue[0]['due']<self.cycle and consume_ready else None
        credit_reused=bool(request and ready and returned and len(self.inflight)==3)
        pop_push=bool(request and ready and consumed)
        if consumed:self.queue.popleft()
        if returned:self.inflight.popleft()
        accepted=None
        if request and ready:
            accepted=dict(transaction=self.next_id,due=self.cycle+3)
            self.next_id+=1;self.queue.append(accepted);self.inflight.append(accepted)
        assert 0<=len(self.queue)<=4 and 0<=len(self.inflight)<=3
        result=dict(cycle=self.cycle,ready=ready,accepted=None if accepted is None else accepted['transaction'],
                    returned=None if returned is None else returned['transaction'],consumed=None if consumed is None else consumed['transaction'],
                    rq_after=len(self.queue),inflight_after=len(self.inflight),credit_reused=credit_reused,pop_push=pop_push)
        self.cycle+=1
        return result

class CandidatePe(PeTimingReplay):
    def __init__(self, variant):
        self.variant=variant;self.interval=config(variant)['rf_reaccept_cycles']
        super().__init__();self.releases={}
    def tick(self, request=None, rst_n=True):
        if not rst_n:
            cancelled=len(self.pending);self.__init__(self.variant)
            return dict(ready=False,accepted=None,committed=None,cancelled=cancelled,released=[])
        addresses=self.addresses(request) if request is not None else set()
        ready=not self.occupied.intersection(addresses)
        released=self.releases.pop(self.cycle,set())
        self.occupied.difference_update(released)
        committed=None
        if self.pending and self.pending[0]['due']==self.cycle:
            committed=self.pending.popleft()['request'] # never clear a newer reservation
        accepted=None
        if request is not None and ready:
            accepted=dict(request,descriptor_error=not bool(addresses))
            self.occupied.update(addresses)
            self.releases[self.cycle+self.interval-1]=addresses
            self.pending.append(dict(due=self.cycle+35,addresses=addresses,request=accepted))
        out=dict(cycle=self.cycle,ready=ready,accepted=accepted,committed=committed,cancelled=0,released=sorted(released))
        self.cycle+=1;return out

# Derive only the two admission guards from frozen code. No baseline mutation.
src=textwrap.dedent(inspect.getsource(tile.TileCycleModel._issue))
src=replace_once(src,"entry['ret'] >= t", "entry['ret'] > t")
src=replace_once(src,"elif len(st.rq) >= lat['RQ_DEPTH']:",
                 "elif len(st.rq) >= lat['RQ_DEPTH'] and not self._will_consume(st,t):")
namespace=dict(vars(tile));exec(compile(src,'<frozen issue with same-edge reuse>','exec'),namespace)
continuous_issue=namespace['_issue']

class CandidatePass(TracedPass):
    def __init__(self,*args,variant='rf8_rram_ii1',trace=True,**kwargs):
        self.policy=config(variant)
        super().__init__(*args,trace=trace,**kwargs)
        self.lat['REACCEPT']=self.policy['rf_reaccept_cycles']
        self._edge_reuse=False;self._edge_full_pop=False
    def _will_consume(self,st,t):
        if not st.rq or st.rq[0]['ret']>=t:return False
        p,w=st.rq[0]['phase'],st.rq[0]['word']
        if w['kind'] in ('B','S'):return True
        base=w['g']*p.ncols
        return max(st.release[base:base+p.ncols])<=t and t>st.pe_last_accept
    def _issue(self,phases,st,t):
        if not self.policy['same_edge_credit']:return super()._issue(phases,st,t)
        # Preserve GenericPass's D readiness and multi-sweep fences.
        before=st.issued
        outstanding=sum(e['ret']>=t for e in st.rq)
        full=len(st.rq)==4
        original=tile.TileCycleModel._issue
        # GenericPass calls super()._issue; use a scoped patch only within this synchronous call.
        tile.TileCycleModel._issue=continuous_issue
        try:super()._issue(phases,st,t)
        finally:tile.TileCycleModel._issue=original
        if st.issued>before:
            if outstanding==3:self.emit(t,'rram_credit_reuse')
            if full:self.emit(t,'rq_full_pop_push')
        # 5 is a transient append-before-pop representation, not a physical slot.
        assert len(st.rq)<=4+(1 if full and st.issued>before else 0)
    def _consume(self,phases,st,t):
        before=st.consumed
        head=st.rq[0] if st.rq else None
        super()._consume(phases,st,t)
        if st.consumed>before and head['word']['kind']=='W':
            w,p=head['word'],head['phase']
            self.emit(t+self.lat['REACCEPT']-1,'rf_release',p.phase,w['kb'],w['g'])
        assert len(st.rq)<=4
    def run(self):
        result=super().run()
        result['architecture']=self.policy
        result['timing_parameters']=dict(self.lat)
        result['qualification']='conditional_model_not_rtl_calibrated'
        return result
    def _launcher(self,phases,st,t):
        super()._launcher(phases,st,t)
        if self.recorder and self.states and self.states[-1][0]==t:
            self.states[-1][3]=sum(e['ret']>t for e in st.rq)
            assert self.states[-1][3]<=3

def full_tile_predictor(variant, image=None):
    """Reuse external-port numerical predictor; only admission/hazard policy changes."""
    import tile_schedule_replay as baseline
    src=inspect.getsource(baseline)
    src=replace_once(src,'self.memory = MemoryReplay()',"self.memory = CandidateMemory(VARIANT)")
    src=replace_once(src,'self.pe = PeTimingReplay()',"self.pe = CandidatePe(VARIANT)")
    src=replace_once(src,'memory_ready = len(self.memory.inflight) < 3',
        "consume_now = descriptor is not None and (descriptor[0].kind != 'weight' or pe['accepted'] is not None)\n        memory_ready = self.memory.eligibility(consume_now)")
    src=replace_once(src,'stream.tick(memory_ready, len(queue), ready)',
        "stream.tick(memory_ready, len(queue) - int(self.memory.policy['same_edge_pop_push'] and consume_now and len(queue)==4), ready)")
    ns=dict(vars(baseline),CandidateMemory=CandidateMemory,CandidatePe=CandidatePe,VARIANT=variant)
    exec(compile(src,'<frozen full Tile with candidate policy>','exec'),ns)
    return ns['TileScheduleReplay'](image)
