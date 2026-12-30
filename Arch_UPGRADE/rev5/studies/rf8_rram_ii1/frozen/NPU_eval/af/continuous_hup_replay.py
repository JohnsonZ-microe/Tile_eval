"""Persistent GU epilogue/shared uplink timing; Y/STATUS producers are inputs.

One tick is one clock edge. Returned bus outputs are post-edge values, sampled
by the calibration monitor on the following edge. Payload arithmetic and Y
producer generation are outside this model. No credit is restored between GU
captures. Only explicit reset restores the RTL's six credits.
"""
from bus_replay import BusReplay
from gu_epilogue_replay import GuEpilogue
from config_replay import uint


class ContinuousHupReplay:
    def __init__(self, tile_id=16):
        self.bus = BusReplay(tile_id)
        self.epilogue = None
        self.pass_id = None
        self.payloads = None

    def tick(self, *, capture=None, capture_payloads=None, up_credit=0, y=None, status=None, rst_n=True):
        """capture=(tokens, pass_id); sources follow BusReplay ready/valid rules.

        A busy capture is rejected, including the edge retiring the old GU.
        Callers must hold unaccepted Y/STATUS beats themselves, like RTL.
        Optional capture_payloads are precomputed 128-bit H beats. They do
        not predict ACT arithmetic. Omitting them retains timing-only zeros.
        """
        if not rst_n:
            pre, post = self.bus.tick(rst_n=False)
            self.epilogue = self.pass_id = None
            self.payloads = None
            return dict(bus_pre=pre, bus_post=post, epilogue=None, retired_pass=None)
        if capture_payloads is not None and capture is None:
            raise ValueError('H payloads require capture')
        if capture is not None:
            tokens, pass_id = capture
            if self.epilogue is not None:
                raise ValueError('capture while GU epilogue busy')
            if type(pass_id) is not int or not 0 <= pass_id < 256:
                raise ValueError('eight-bit pass required')
            candidate = GuEpilogue(tokens)
            payloads = None
            if capture_payloads is not None:
                if not isinstance(capture_payloads, (tuple, list)) or len(capture_payloads) != candidate.beats:
                    raise ValueError('one H payload per output beat required')
                payloads = tuple(uint(value,128) for value in capture_payloads)
            self.epilogue, self.pass_id = candidate, pass_id
            self.payloads = payloads
        source = None
        if self.epilogue is not None and self.epilogue.state == 'hup':
            payload = 0 if self.payloads is None else self.payloads[self.epilogue.beat]
            source = dict(payload=payload, src=self.bus.tile_id, tag=self.pass_id,
                          last=self.epilogue.beat == self.epilogue.beats-1)
        pre, post = self.bus.tick(up_credit=up_credit, h=source, y=y, status=status)
        event = None
        retired = None
        if self.epilogue is not None:
            event = self.epilogue.tick(start=capture is not None, hup_ready=pre['hup_ready'])
            if event['sync1']:
                retired = self.pass_id
                self.epilogue = self.pass_id = None
                self.payloads = None
        return dict(bus_pre=pre, bus_post=post, epilogue=event, retired_pass=retired)
