"""Persistent GU/Y control and shared uplink with optional precomputed beats.

Capture, commit and accepted DRAIN commands are upstream inputs. This layer
does not infer scheduler admission or produce STATUS responses.
"""
from continuous_hup_replay import ContinuousHupReplay
from y_control_replay import YControlReplay
from config_replay import uint


class ContinuousOutputReplay:
    def __init__(self, tile_id=16):
        self.uplink = ContinuousHupReplay(tile_id)
        self.y = YControlReplay()
        self.drain_payloads = None
        self.drain_first_row = 0

    def tick(self, *, capture=None, capture_payloads=None, commit=None, drain=None, drain_payloads=None, status=None,
             up_credit=0, rst_n=True):
        if not rst_n:
            out = self.uplink.tick(rst_n=False)
            out['y'] = self.y.tick(rst_n=False)
            self.drain_payloads = None
            self.drain_first_row = 0
            return out
        # Reject unsupported producer overflow before advancing either model.
        if commit is not None and self.y.commit.state != 'idle':
            raise ValueError('commit while Y commit engine busy')
        if drain is not None and self.y.drain.state != 'idle':
            raise ValueError('DRAIN command while busy')
        # Snapshot mode cannot model replacement of SRAM data by a same-bank
        # COMMIT. Reject both launch orderings, including simultaneous launch,
        # before credit/producer state advances. Timing-only mode is unaffected.
        numeric_bank = (drain['bank'] if drain_payloads is not None and drain is not None
                        else self.y.drain.bank if self.drain_payloads is not None else None)
        if numeric_bank is not None:
            active_commit_bank = self.y.commit.bank if self.y.commit.state != 'idle' else None
            if active_commit_bank == numeric_bank or (commit is not None and commit['bank'] == numeric_bank):
                raise ValueError('same-bank numeric COMMIT/DRAIN requires a numerical SRAM model')
        # Packet snapshots are explicit numerical inputs, not a model of Y
        # SRAM or accumulation. Do not silently accept invalid-slot data.
        packet = None
        if drain_payloads is not None:
            if drain is None:
                raise ValueError('Y payloads require accepted DRAIN command')
            start, count = drain['start'], drain['count']
            if type(start) is not int or type(count) is not int or start<0 or count<=0 or start+count>80:
                raise ValueError('legal DRAIN range required for payloads')
            n = (start+count-1)//8-start//8+1
            if not isinstance(drain_payloads,(tuple,list)) or len(drain_payloads)!=n:
                raise ValueError('one Y payload per DRAIN row required')
            packet = tuple(uint(value,128) for value in drain_payloads)
            if (drain['bank'],drain['slot']) not in self.y.valid_slots and any(packet):
                raise ValueError('invalid Y slot must drain zeros')
            for index,value in enumerate(packet):
                for lane in range(8):
                    col=(start//8+index)*8+lane
                    if not start<=col<start+count and (value>>(16*lane))&65535:
                        raise ValueError('nonzero payload outside DRAIN range')
        d = self.y.drain
        source = None
        if d.valid:
            payload = 0 if self.drain_payloads is None else self.drain_payloads[d.row-self.drain_first_row]
            source = dict(payload=payload, src=self.uplink.bus.tile_id,
                          tag=(d.bank << 7) | (d.slot << 1),
                          segment=d.segment, last=d.row == d.last_row)
        out = self.uplink.tick(capture=capture, capture_payloads=capture_payloads, up_credit=up_credit,
                               y=source, status=status)
        out['y'] = self.y.tick(commit, drain, out['bus_pre']['ysrc_ready'])
        if drain is not None:
            self.drain_payloads = packet
            self.drain_first_row = drain['start']//8
        if self.y.drain.state == 'idle':
            self.drain_payloads = None
        return out
