"""GU capture edges from external CMD/CTX/X/XS, without output observations.

Core phases are evaluated independently. Admission, shared core contention and
CTX occupancy remain explicit caller assumptions; uplink credit is not used.
"""
from trace_config_replay import decode_inputs
from staging_fill_replay import StagingFill
from phase_replay import run_phase


def predict_gu_captures(inputs, *, assume_idle_context=False, assume_uncontended_core=False):
    if assume_idle_context is not True or assume_uncontended_core is not True:
        raise ValueError('explicit idle context and uncontended core assumptions required')
    if any(r['event'] not in ('reset', 'down', 'credit') for r in inputs):
        raise ValueError('external inputs only')
    if len({r['epoch'] for r in inputs}) != 1:
        raise ValueError('one initialized epoch required')
    configs = decode_inputs(inputs, assume_idle_context_writes=True)['configurations']
    downs = [r for r in inputs if r['event'] == 'down']
    captures = []; seen = set()
    for cfg in configs:
        if cfg['phase'] != 0:
            continue
        pass_id = cfg['pass']
        commands = [r for r in downs if r['sideband'] & 7 == 0
                    and (r['sideband'] >> 3) & 255 == pass_id
                    and int(r['payload'], 16) & 3 == 0]
        if pass_id in seen or len(commands) != 1:
            raise ValueError('ambiguous GU pass identity')
        seen.add(pass_id)
        command = commands[0]; origin = command['cycle'] + 1
        tokens = (int(command['payload'], 16) >> 43) & 7
        incoming = [r for r in downs if r['sideband'] & 7 in (1, 2)
                    and (r['sideband'] >> 3) & 255 == pass_id]
        identities = [(int(r['sideband'] & 7 == 2), (r['sideband'] >> 11) & 7,
                       (r['sideband'] >> 14) & 1023, pass_id) for r in incoming]
        if identities != StagingFill(tokens, pass_id).sequence:
            raise ValueError('GU ingress sequence unsupported')
        core = run_phase(cfg['fmt'], 0, mask=(1 << tokens)-1, bias=cfg['bias'],
                         ingress_arrivals=[r['cycle']-origin for r in incoming],
                         capture_events=False)
        captures.append(dict(epoch=cfg['epoch'], cycle=origin+core['cycles']-1,
                             tokens=tokens, pass_id=pass_id, origin=origin))
    if not captures:
        raise ValueError('no GU captures')
    if any(b['origin'] <= a['cycle'] for a, b in zip(captures, captures[1:])):
        raise ValueError('overlapping GU cores require shared scheduler')
    return captures
