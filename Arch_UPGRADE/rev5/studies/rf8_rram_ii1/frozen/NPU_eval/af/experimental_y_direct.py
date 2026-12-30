"""Opt-in RTL candidate model: present Y on SRAM capture edge.

This changes producer timing deliberately; never use for current RTL replay.
It preserves the baseline read request/capture and same-bank yield machinery.
"""
from y_numeric_replay import YNumericReplay
from numeric_output_replay import NumericOutputReplay


class DirectYExperiment(YNumericReplay):
    def tick(self,**inputs):
        event=super().tick(**inputs)
        if event['drain_capture'] is not None:
            self.control.drain.valid=True
            self.payload=self.phit
            event['output_post']=dict(valid=True,payload=self.payload)
        return event


class DirectOutputExperiment(NumericOutputReplay):
    def __init__(self,tile_id=16):
        super().__init__(tile_id)
        self.y=DirectYExperiment()
