"""Replay observed H-buffer ports; not independent full-Tile prediction.

Requires the bank_take/write/state extension and corrected release selector.
Sparse state records must cover every operation and every error-clearing edge.
"""
from collections import Counter
from itertools import groupby
from hbank_ownership import HBankOwnership


def state_word(model):
    return (int(model.owner[0]) | int(model.owner[1]) << 1 |
            int(model.ready[0]) << 2 | int(model.ready[1]) << 3 |
            model.passes[0] << 4 | model.passes[1] << 12 |
            int(model.error) << 20)


def replay(rows):
    """Rows use calibration_compare.read_events schema; malformed evidence raises.

    Observed inputs determine model state; bank_state is comparison-only.
    Internal lane validity and SRAM payload are not directly compared here.
    """
    channels = {'reset', 'bank_take', 'bank_release', 'bank_write', 'bank_state'}
    selected = [row for row in rows if row['event'] in channels]
    counts = Counter(row['event'] for row in selected)
    if any(not counts[name] for name in channels):
        raise ValueError('missing required H-bank trace events; legacy trace is insufficient')
    model = HBankOwnership()
    epoch = None
    previous = None
    pending_clear = None
    mismatches = []
    checked = 0
    for key, grouped in groupby(selected, lambda row: (row['epoch'], row['cycle'])):
        if previous is not None and key <= previous:
            raise ValueError('non-monotonic H-bank edge')
        previous = key
        events = {}
        for row in grouped:
            name = row['event']
            if name in events:
                raise ValueError('duplicate H-bank event on edge')
            if row['sample'] != ('post' if name == 'bank_state' else 'pre'):
                raise ValueError('wrong H-bank sampling stage')
            events[name] = row
        if 'reset' in events:
            if len(events) != 1:
                raise ValueError('reset mixed with H-bank operations')
            model = HBankOwnership()
            epoch = key[0]
            pending_clear = None
            continue
        if epoch != key[0]:
            raise ValueError('H-bank epoch lacks reset')
        if pending_clear is not None and key[1] != pending_clear:
            raise ValueError('missing H-bank error-clearing edge')
        if 'bank_state' not in events:
            raise ValueError('missing post-edge H-bank state')
        if len(events) == 1 and pending_clear is None:
            raise ValueError('unexplained H-bank state')
        take = events.get('bank_take')
        release = events.get('bank_release')
        write = events.get('bank_write')
        model.tick(take=None if take is None else
                   (take['bank'], take['pass'], int(take['payload'], 16)),
                   release=None if release is None else release['bank'],
                   write=None if write is None else
                   (write['bank'], write['kb'], write['group']))
        expected = state_word(model)
        actual = int(events['bank_state']['payload'], 16)
        if expected != actual:
            mismatches.append(dict(epoch=key[0], cycle=key[1], expected=expected, actual=actual))
        checked += 1
        pending_clear = key[1] + 1 if model.error else None
    if pending_clear is not None:
        raise ValueError('trace ends before H-bank error clears')
    return dict(status='failed' if mismatches else 'passed', checked_edges=checked,
                counts=dict(counts), mismatches=mismatches,
                scope='observed H-buffer input replay; owner/pass/ready/error only; '
                      'not numerical payload or independent full-Tile calibration')


def main():
    import argparse
    import hashlib
    import json
    from pathlib import Path
    import sys
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / 'Tile_eval/rev4/model'))
    from calibration_compare import read_events
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('trace', type=Path)
    args = parser.parse_args()
    try:
        result = replay(read_events(args.trace))
        result['trace_sha256'] = hashlib.sha256(args.trace.read_bytes()).hexdigest()
    except (ValueError, OSError) as error:
        result = dict(status='failed', reason=str(error))
    print(json.dumps(result, indent=2))
    return int(result['status'] != 'passed')


if __name__ == '__main__':
    raise SystemExit(main())
