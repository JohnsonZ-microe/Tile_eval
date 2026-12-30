"""Decode external CMD/CTX edges for conditional issue-sequence checking.

This adapter does not predict active slot occupancy. Callers must explicitly
accept the idle-CTX-write assumption; no DUT output is used to derive configs.
"""
from context_replay import ContextReplay


def decode_inputs(inputs, *, assume_idle_context_writes=False):
    if assume_idle_context_writes is not True:
        raise ValueError('explicit idle CTX write assumption required')
    model = ContextReplay()
    epoch = None
    previous = -1
    configurations, rejected = [], []
    for row in inputs:
        kind = row['event']
        if kind not in ('reset', 'down', 'credit'):
            raise ValueError('only external inputs accepted')
        if kind == 'reset':
            if row['cycle'] != 0 or (epoch is not None and row['epoch'] <= epoch):
                raise ValueError('invalid epoch reset')
            model.tick(rst_n=False)
            epoch, previous = row['epoch'], -1
            continue
        if row['epoch'] != epoch:
            raise ValueError('epoch lacks reset')
        if kind == 'credit':
            continue
        cycle = row['cycle']
        if cycle <= previous:
            raise ValueError('down inputs must have increasing cycle numbers')
        if cycle > previous+1:
            model.tick()  # apply any registered CTRL write on the intervening edge
        event = model.tick(True, int(row['payload'], 16), row['sideband'])
        if event['command'] is not None:
            command = event['command']
            configurations.append(dict(epoch=epoch, **{k:command[k] for k in
                ('pass', 'phase', 'fmt', 'base', 'bias')}))
        if event['errors']:
            rejected.append(dict(epoch=epoch, cycle=cycle, errors=event['errors']))
        previous = cycle
    if not configurations:
        raise ValueError('no decoded native phase commands')
    return dict(configurations=configurations, rejected=rejected,
                assumption='CTX writes occur while no slots are active; occupancy not predicted',
                scope='external-input config and issue address order only; no issue cycle prediction')
