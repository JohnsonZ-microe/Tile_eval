"""Isolated no-bias GU through H_UP; explicit synthetic credit-return policy."""
from collections import deque
from phase_replay import run_phase
from gu_epilogue_replay import GuEpilogue
from bus_replay import BusReplay


def run_gu(fmt, tokens, ingress_interval=1, credit_delay=1, max_cycles=100000,
           y_arrivals=None):
    if type(tokens) is not int or not 1 <= tokens <= 4:
        raise ValueError('tokens must be 1..4')
    if credit_delay is not None and (type(credit_delay) is not int or credit_delay < 1):
        raise ValueError('credit delay must be positive or None for no returns')
    if y_arrivals is not None and (not isinstance(y_arrivals, (list, tuple)) or not y_arrivals or
            any(type(edge) is not int or edge < 0 for edge in y_arrivals) or
            any(right <= left for left, right in zip(y_arrivals, y_arrivals[1:]))):
        raise ValueError('Y packet requires strictly increasing nonnegative relative beat availability')
    y_arrivals = tuple(y_arrivals or ())
    phase = run_phase(fmt, 0, mask=(1 << tokens)-1, ingress_interval=ingress_interval,
                      max_cycles=max_cycles)
    capture_cycle = phase['cycles']-1
    epilogue, bus = GuEpilogue(tokens), BusReplay()
    returns = deque()
    beats, stalls = [], 0
    y_beats, arbitration_stalls = [], 0
    for cycle in range(capture_cycle, max_cycles):
        credit = int(bool(returns and returns[0] == cycle))
        if credit:
            returns.popleft()
        source = None
        if epilogue.state == 'hup':
            source = dict(payload=epilogue.beat, src=16, tag=0,
                          last=epilogue.beat == epilogue.beats-1)
        y_source = None
        y_index = len(y_beats)
        if y_index < len(y_arrivals) and cycle-capture_cycle >= y_arrivals[y_index]:
            y_source = dict(payload=y_index, src=16, tag=1, segment=0,
                            last=y_index == len(y_arrivals)-1)
        pre, post = bus.tick(up_credit=credit, h=source, y=y_source)
        event = epilogue.tick(start=cycle == capture_cycle, hup_ready=pre['hup_ready'])
        stalls += int(pre['credit_stall'])
        arbitration_stalls += int(source is not None and not pre['hup_ready'] and
                                  not pre['credit_stall'])
        if post['up_credit_err']:
            raise ValueError('synthetic receiver overreturned credit')
        if post['up_valid']:
            if pre['hup_ready']:
                beats.append(cycle)
            elif pre['ysrc_ready']:
                y_beats.append(cycle)
            else:
                raise ValueError('unaccounted upstream transmission')
            if credit_delay is not None:
                returns.append(cycle+credit_delay)
        if event['sync1']:
            if len(beats) != epilogue.beats or epilogue.inputs != 36 or epilogue.outputs != 36:
                raise ValueError('GU epilogue conservation failure')
            return dict(cycles=cycle+1, core_cycles=phase['core_cycles'],
                        capture_cycle=capture_cycle, first_up=beats[0], last_up=beats[-1],
                        sync1_visible=cycle, up_cycles=beats, credit_stalls=stalls,
                        y_cycles=y_beats, y_pending=len(y_arrivals)-len(y_beats),
                        arbitration_stalls=arbitration_stalls,
                        credit_delay=credit_delay, phase=phase,
                        scope='isolated no-bias GU, synthetic credit return per transmitted beat; '
                              'optional one synthetic competing Y packet; no payload arithmetic, '
                              'slot overlap or network calibration; completion is GU only')
    raise TimeoutError('GU H_UP failed to complete within global cycle bound')
