"""Continuous output control with raw CTRL DRAIN input decoding.

Other downstream flits are ignored by this DRAIN-only adapter; capture,
commit and STATUS production remain explicit inputs to the output model.
"""
from drain_input_replay import DrainInputReplay
from continuous_output_replay import ContinuousOutputReplay


class DrainDrivenOutputReplay:
    def __init__(self, tile_id=16, numeric=False):
        self.decoder = DrainInputReplay(tile_id)
        self.numeric = numeric
        if numeric:
            from numeric_output_replay import NumericOutputReplay
            self.output = NumericOutputReplay(tile_id)
        else:
            self.output = ContinuousOutputReplay(tile_id)

    @property
    def y_control(self):
        return self.output.y.control if self.numeric else self.output.y

    def tick(self, *, valid=False, payload=0, sideband=0, capture=None, capture_payloads=None,
             commit=None, drain_payloads=None, status=None, up_credit=0, rst_n=True, load=None):
        drain = self.decoder.tick(valid=valid, payload=payload,
                                  sideband=sideband, rst_n=rst_n)
        extra = dict(load=load) if self.numeric else dict(drain_payloads=drain_payloads)
        result = self.output.tick(capture=capture, capture_payloads=capture_payloads, commit=commit, drain=drain,
                                  status=status, up_credit=up_credit, rst_n=rst_n, **extra)
        result['drain_command'] = drain
        return result
