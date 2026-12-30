"""Raw protocol errors and W1C/mask writes driving continuous output.

Other scheduler errors and current first-error pass selection are explicit
inputs. Reads outside error status/mask/first identity use a caller reader.
"""
from config_replay import uint
from alarm_replay import AlarmReplay
from control_driven_output_replay import ControlDrivenOutputReplay


class AlarmControlOutputReplay:
    def __init__(self, reader, tile_id=16):
        if not callable(reader):raise ValueError('explicit register reader required')
        self.reader=reader
        self.tile_id=uint(tile_id,7)
        self.alarm=AlarmReplay()
        self.pending_write=None
        self.pending_events=0
        self.output=ControlDrivenOutputReplay(self.read_register,tile_id)

    def read_register(self,address):
        # Read and alarm update use pre-edge state, matching scheduler mux.
        if address==8:return self.alarm.errors
        if address==12:return self.alarm.mask
        if address==16:return (self.alarm.first_bit<<8)|self.alarm.first_pass
        return self.reader(address)

    def tick(self, *, valid=False, payload=0, sideband=0, capture=None, capture_payloads=None,
             commit=None, drain_payloads=None, up_credit=0, events=0, first_pass=0, rst_n=True):
        uint(payload,512);uint(sideband,32);uint(events,22);uint(first_pass,8)
        write=self.pending_write
        clear=write[1] if write is not None and write[0]==8 else 0
        mask=write[1] if write is not None and write[0]==12 else None
        raw_error=int(bool(valid and sideband&7 in (6,7)))
        if valid and sideband&7==5:raw_error|=(1<<17)|(1<<19)
        result=self.output.tick(valid=valid,payload=payload,sideband=sideband,
                                capture=capture, capture_payloads=capture_payloads,commit=commit, drain_payloads=drain_payloads,up_credit=up_credit,
                                alarm=self.alarm.source(),rst_n=rst_n)
        result['alarm']=self.alarm.tick(events=events|raw_error|self.pending_events,first_pass=first_pass,
                                       w1c=clear,mask_write=mask,
                                       ready=result['bus_pre']['st_ready'],rst_n=rst_n)
        self.pending_write=None
        self.pending_events=0
        if rst_n:
            # Bus errors and CTRL decode pulses are registered; scheduler
            # observes them on the following edge.
            if result['bus_post']['up_credit_err']:self.pending_events|=1<<11
            if valid and sideband&7==4 and (payload>>4)&127 in (self.tile_id,127):
                op=payload&15
                if op==1:self.pending_write=((payload>>11)&4095,(payload>>23)&((1<<22)-1))
                elif op>=9:self.pending_events|=1<<1
                elif 4<=op<=8:self.pending_events|=1<<17
        return result
