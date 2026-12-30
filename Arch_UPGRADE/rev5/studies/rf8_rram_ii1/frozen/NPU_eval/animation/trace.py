"""Read-only observer of the existing generic pass and physical tree models.

No numerical operands are simulated. PE stage positions derive from real accepts.
"""
from contextlib import contextmanager
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'generic'))
from generic_cycles import GenericPass, up


class Recorder:
    def __init__(self):
        self.events=[]
    def emit(self,cycle,kind,*args):
        self.events.append([cycle,kind,*args])
    def sorted(self):
        return sorted(self.events,key=lambda e:e[0])


def observed_tree(base, sink, recorder):
    tree=base(sink)
    class Link(up.Link):
        def __init__(self, stages, depth, name):
            super().__init__(stages,depth);self.name=name
        def can_send(self,c):
            before=self.credits
            result=super().can_send(c)
            if self.credits!=before:recorder.emit(c,'credit_return',self.name,self.credits,len(self.fifo))
            return result
        def send(self,c,beat):
            super().send(c,beat)
            recorder.emit(c,'link_send',self.name,list(beat[0]),beat[1],bool(beat[2]),self.credits,len(self.fifo))
        def pop(self,c):
            beat=super().pop(c)
            recorder.emit(c,'link_pop',self.name,list(beat[0]),beat[1],bool(beat[2]),self.credits,len(self.fifo))
            return beat
    tree.t_links=[Link(*up.TILE_L1,f't{i}') for i in range(64)]
    tree.m_links=[Link(*up.L1_L2,f'm{i}') for i in range(16)]
    tree.h_links=[Link(*up.L2_HUB,f'h{i}') for i in range(4)]
    tree.l1=[up.Node(tree.t_links[4*i:4*i+4],tree.m_links[i]) for i in range(16)]
    tree.l2=[up.Node(tree.m_links[4*i:4*i+4],tree.h_links[i]) for i in range(4)]
    original=tree.enqueue
    def enqueue(leaf,ready,pkt,phits,front=False):
        recorder.emit(ready,'packet_ready',leaf,list(pkt),phits)
        return original(leaf,ready,pkt,phits,front)
    tree.enqueue=enqueue
    return tree


@contextmanager
def observe_trees(recorder):
    """Scoped observer factory, restored even on failure; single-process exporter."""
    original=up.Tree
    up.Tree=lambda sink,*args,**kwargs:observed_tree(original,sink,recorder)
    try:yield
    finally:up.Tree=original


class TracedPass(GenericPass):
    def __init__(self,*args,trace=True,**kwargs):
        self.recorder=Recorder() if trace else None
        self.transactions=[];self.states=[];self._last_state=None;self._last_stalls={}
        super().__init__(*args,**kwargs)
        if self.recorder:self.tree=observed_tree(up.Tree,self._sink,self.recorder)
    def emit(self,t,kind,*args):
        if self.recorder:self.recorder.emit(t,kind,*args)
    def _latch(self,phases,t):
        super()._latch(phases,t)
        for p in phases:
            if p.timing.latch==t:self.emit(t,'cmd_latch',p.phase)
        if t<2:self.emit(t,'cmd_launch','GU' if t==0 else 'D')
    def _fill(self,phases,t,st):
        before_x=self.x_sent;before_h=len(self.h_emitted);before_pop=st.counters['CNT_X_POP']
        arriving=[(a,list(item)) for a,item in self.x_arrivals if a<=t]
        popped=list(self.x_fifo[0]) if self.x_fifo else (arriving[0][1] if arriving else None)
        before_h_done=phases[1].h_done
        super()._fill(phases,t,st)
        if self.x_sent>before_x:self.emit(t,'x_send',list(phases[0].x_seq[before_x]))
        for _,item in arriving:self.emit(t,'x_arrive',item)
        if st.counters['CNT_X_POP']>before_pop:self.emit(t,'x_pop',popped)
        if len(self.h_emitted)>before_h:self.emit(t,'h_broadcast',before_h)
        if phases[1].h_done>before_h_done:self.emit(t,'h_arrive',phases[1].h_done)
        if getattr(phases[1],'h_ready_cycle',None)==t:self.emit(t,'h_ready')
    def _issue(self,phases,st,t):
        before=st.issued
        super()._issue(phases,st,t)
        if st.issued>before:
            entry=st.rq[-1];w=entry['word']
            payload=[entry['phase'].phase,w['kind'],w['kb'],w.get('g',0)]
            self.emit(t,'rram_issue',*payload)
            self.emit(entry['ret'],'rram_return',*payload)
    def _consume(self,phases,st,t):
        head=st.rq[0] if st.rq else None;before=st.consumed
        super()._consume(phases,st,t)
        if st.consumed>before:
            p,w=head['phase'],head['word']
            self.emit(t,'consume',p.phase,w['kind'],w['kb'],w.get('g',0))
            if w['kind']=='W' and self.recorder:
                self.transactions.append([t,t+self.lat['PE_COMMIT'],p.phase,w['kb'],w['g'],p.ncols])
                self.emit(t,'accept',len(self.transactions)-1)
    def _commit(self,phases,st,t):
        commits=[(p.phase,w['kb'],w['g']) for time,p,w in st.commits if time<=t]
        super()._commit(phases,st,t)
        for p,k,g in commits:self.emit(t,'commit',p,k,g)
        if phases[0].act_start==t+1:self.emit(t+1,'act_start')
    def _sink(self,t,packet):
        super()._sink(t,packet);self.emit(t,'h_capture',packet[1])
    def _launcher(self,phases,st,t):
        super()._launcher(phases,st,t)
        if not self.recorder:return
        stalls={k:v-self._last_stalls.get(k,0) for k,v in st.stalls.items() if v!=self._last_stalls.get(k,0)}
        self._last_stalls=dict(st.stalls)
        value=[len(self.x_fifo),self.x_credits,st.issued-st.consumed,len(st.rq),
               sum(e['ret']<=t for e in st.rq),len(st.commits),phases[1].h_done,stalls]
        if value!=self._last_state:self.states.append([t,*value]);self._last_state=value
    def trace_result(self):
        return dict(schema=1,transactions=self.transactions,states=self.states,
                    state_fields=['cycle','x_fifo','x_credits','rram_outstanding','rq_entries','rq_ready','pe_pending','h_received','stall_increments'],
                    transaction_fields=['accept','commit','phase','k_block','group','columns'],events=self.recorder.sorted())
