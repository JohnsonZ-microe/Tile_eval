"""Y control + registered read mux + LAT=2 memory; write arithmetic external."""
from y_control_replay import YControlReplay
from y_read_port_replay import YReadPortReplay
from sram_data_replay import Lat2SramData
from config_replay import uint
from y_drain_payload import drain_payload


class YMemoryReplay:
    def __init__(self, write_value):
        if not callable(write_value):raise ValueError('explicit write-value provider required')
        self.write_value=write_value
        self.control=YControlReplay();self.port=YReadPortReplay()
        self.memory=[Lat2SramData(),Lat2SramData()]
        self.commit_request=None;self.drain_request=None
        self.commit_address=0;self.drain_address=0
        self.write_pending=None
        self.drain_start=0;self.drain_count=0
        self.phit=0;self.payload=0

    def tick(self, *, commit=None,drain=None,ready=False,rst_n=True):
        c,d=self.control.commit,self.control.drain
        output_before=dict(valid=d.valid,payload=self.payload)
        old_state,old_valid=d.state,d.valid
        accepting_drain=rst_n and old_state=='idle' and drain is not None
        sampled=[dict(m.output) for m in self.memory]
        capture=None
        if rst_n and d.state=='wait' and d.wait==4 and not (c.state!='idle' and c.bank==d.bank):
            capture=dict(bank=d.bank,row=d.row,slot=d.slot,**sampled[d.bank])
        if capture is not None:
            self.phit=drain_payload(capture['data'],capture['known_mask'],d.row,
                                    self.drain_start,self.drain_count)
        if rst_n and old_state in ('send','zero') and not old_valid:
            self.payload=0 if old_state=='zero' else self.phit
        mux=self.port.tick(commit_enable=self.commit_request is not None,
                           commit_bank=c.bank,commit_address=self.commit_address,
                           drain_enable=self.drain_request is not None,
                           drain_bank=d.bank,drain_address=self.drain_address,rst_n=rst_n)
        event=self.control.tick(commit,drain,ready,rst_n)
        # SRAM samples the pre-edge write pulse even on controller reset.
        # Control reset clears future requests, not existing memory contents.
        write=self.write_pending
        write_word=None if write is None else uint(self.write_value(*write),256)
        outputs=[]
        for bank,memory in enumerate(self.memory):
            outputs.append(memory.tick(read=mux['pre']['address'][bank] if mux['pre']['enable'][bank] else None,
                                       write=(write[1],write_word,0xffffffff) if write is not None and write[0]==bank else None))
        self.commit_request=None if not rst_n else event['commit']['read']
        self.drain_request=None if not rst_n else event['drain']['read_request']
        self.write_pending=None if not rst_n else event['commit']['write']
        if not rst_n:
            self.commit_address=self.drain_address=0
            self.drain_start=self.drain_count=self.phit=self.payload=0
        else:
            if self.commit_request is not None:self.commit_address=self.commit_request[1]
            if self.drain_request is not None:self.drain_address=self.drain_request[1]
        if accepting_drain and not event['drain']['illegal']:
            self.drain_start,self.drain_count=drain['start'],drain['count']
        return dict(output_pre=output_before,output_post=dict(valid=self.control.drain.valid,payload=self.payload),control=event,mux=mux,memory=outputs,drain_capture=capture,write=write)
