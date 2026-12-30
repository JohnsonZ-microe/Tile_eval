"""Numerical Y SRAM producer composed with GU epilogue/shared credit bus.

H payloads and STATUS remain explicit inputs; this is not a full Tile model.
"""
from continuous_hup_replay import ContinuousHupReplay
from y_numeric_replay import YNumericReplay


class NumericOutputReplay:
    def __init__(self,tile_id=16):
        self.uplink=ContinuousHupReplay(tile_id)
        self.y=YNumericReplay()

    def tick(self, *, load=None,commit=None,drain=None,capture=None,capture_payloads=None,
             status=None,up_credit=0,rst_n=True):
        if not rst_n:
            event=self.uplink.tick(rst_n=False)
            event['y']=self.y.tick(rst_n=False)
            return event
        if commit is not None and self.y.control.commit.state!='idle':
            raise ValueError('commit while Y commit engine busy')
        if drain is not None and self.y.control.drain.state!='idle':
            raise ValueError('DRAIN command while busy')
        d=self.y.control.drain
        source=None
        if d.valid:
            source=dict(payload=self.y.payload,src=self.uplink.bus.tile_id,
                        tag=(d.bank<<7)|(d.slot<<1),segment=d.segment,last=d.row==d.last_row)
        event=self.uplink.tick(capture=capture,capture_payloads=capture_payloads,
                               y=source,status=status,up_credit=up_credit)
        event['y']=self.y.tick(load=load,commit=commit,drain=drain,ready=event['bus_pre']['ysrc_ready'])
        return event
