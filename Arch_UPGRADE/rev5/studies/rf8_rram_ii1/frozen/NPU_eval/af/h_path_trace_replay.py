"""Predict H writes/readiness from raw H sideband and ownership pulses."""
from collections import Counter
from itertools import groupby
from h_path_replay import HPathReplay
from hbank_trace_replay import state_word


def replay(rows):
    channels = {'reset','bank_take','bank_release','bank_write','bank_state',
                'quant_accept','quant_consume','quant_discard'}
    selected = [r for r in rows if r['event'] in channels or
                (r['event'] == 'down' and r['transaction'] & 7 == 3)]
    counts = Counter(r['event'] for r in selected)
    if any(not counts[k] for k in ('reset','bank_take','bank_state','down','quant_accept','quant_consume','bank_write')):
        raise ValueError('missing required composed H trace evidence')
    model = HPathReplay()
    previous = None
    epoch = None
    last_cycle = -1
    mismatch = []
    ready_edges = []
    accepted = canceled = rejected = 0

    def edge(key, events):
        nonlocal accepted, canceled, rejected
        down = events.get('down')
        h = None
        if down is not None:
            sb = down['transaction']
            if not 0 <= sb < 1 << 32 or down['pass'] != (sb >> 3) & 255:
                raise ValueError('invalid H sideband/pass')
            h = ((sb >> 3) & 255, (sb >> 14) & 1023, (sb >> 11) & 7)
        take = events.get('bank_take'); release = events.get('bank_release')
        result = model.tick(h=h, take=None if take is None else
                            (take['bank'], take['pass'], int(take['payload'],16)),
                            release=None if release is None else release['bank'])
        output = result['quant_output']
        expected = dict(quant_accept=None if result['quant_input'] is None else result['quant_input'][1],
                        quant_consume=None if output is None else output['identity'],
                        quant_discard=output['identity'] if output and output['canceled'] else None,
                        bank_write=result['write'],
                        bank_state=state_word(model.bank) if result['observe_state'] else None)
        actual = {}
        for name in ('quant_accept','quant_consume','quant_discard'):
            actual[name] = events[name]['transaction'] if name in events else None
        write = events.get('bank_write')
        actual['bank_write'] = None if write is None else (write['bank'],write['kb'],write['group'])
        state = events.get('bank_state')
        actual['bank_state'] = None if state is None else int(state['payload'],16)
        if actual != expected:
            mismatch.append(dict(epoch=key[0],cycle=key[1],expected=expected,actual=actual))
        accepted += int(result['bank']['write_accepted'])
        canceled += int(output is not None and output['canceled'])
        rejected += int(result['route_error'])
        for bank in (0,1):
            if not result['bank']['ready_before'][bank] and result['bank']['ready'][bank]:
                ready_edges.append(dict(epoch=key[0],bank=bank,pass_id=model.bank.passes[bank],
                                        visible_cycle=key[1],sampled_cycle=key[1]+1))

    for key, grouped in groupby(selected,lambda r:(r['epoch'],r['cycle'])):
        if previous is not None and key <= previous:
            raise ValueError('non-monotonic H trace')
        previous = key
        events = {}
        for r in grouped:
            if r['event'] in events or r['sample'] != ('post' if r['event']=='bank_state' else 'pre'):
                raise ValueError('duplicate H event or wrong sampling stage')
            events[r['event']] = r
        if 'reset' in events:
            if len(events) != 1:
                raise ValueError('reset mixed with H operations')
            model = HPathReplay(); epoch=key[0]; last_cycle=key[1]
            continue
        if epoch != key[0]:
            raise ValueError('H epoch lacks reset')
        # Five stages plus an error-clearing edge; no transitions after that
        # in an otherwise idle ownership epoch. Sparse idle time is exact.
        for cycle in range(last_cycle+1,min(key[1],last_cycle+7)):
            edge((epoch,cycle),{})
        edge(key,events)
        last_cycle=key[1]
    if model.pending:
        raise ValueError('trace ends with pending H results/errors')
    return dict(status='failed' if mismatch else 'passed', counts=dict(counts),
                accepted_writes=accepted,canceled=canceled,route_rejections=rejected,
                ready_edges=ready_edges,mismatches=mismatch,
                scope='raw external H sideband plus observed ownership pulses; no output timing seeds; '
                      'not numeric payload or independent command lifecycle')
