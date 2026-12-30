"""Raw CTRL read/DRAIN producers sharing the continuous H/Y/STATUS uplink.

Register values and alarms must be supplied explicitly. This class does not
generate register state, sticky errors, captures or commits.
"""
from drain_driven_output_replay import DrainDrivenOutputReplay
from status_replay import StatusReplay


class ControlDrivenOutputReplay:
    def __init__(self, reader, tile_id=16):
        if not callable(reader):
            raise ValueError('explicit register reader required')
        self.reader = reader
        self.output = DrainDrivenOutputReplay(tile_id)
        self.status = StatusReplay(tile_id)

    def tick(self, *, valid=False, payload=0, sideband=0, capture=None, capture_payloads=None,
             commit=None, drain_payloads=None, alarm=None, up_credit=0, rst_n=True):
        source = self.status.source(alarm) if rst_n else None
        result = self.output.tick(valid=valid, payload=payload, sideband=sideband,
                                  capture=capture, capture_payloads=capture_payloads, commit=commit, drain_payloads=drain_payloads, status=source,
                                  up_credit=up_credit, rst_n=rst_n)
        result['status'] = self.status.tick(self.reader, valid, payload, sideband,
                                            ready=result['bus_pre']['st_ready'],
                                            alarm=alarm, rst_n=rst_n)
        return result
