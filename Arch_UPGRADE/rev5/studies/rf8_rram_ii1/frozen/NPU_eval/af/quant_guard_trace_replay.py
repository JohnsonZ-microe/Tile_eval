"""Compare quantizer write cancellation against observed inputs and releases.

Requires explicit quant_guard_config=4 per reset epoch. Does not predict H
routing, arithmetic payload, or full Tile command admission.
"""
from collections import Counter
from itertools import groupby
from quant_write_guard import QuantWriteGuard
from config_replay import uint


def replay(rows):
    channels = {'reset', 'quant_guard_config', 'quant_accept', 'quant_consume',
                'quant_discard', 'bank_release', 'bank_write'}
    selected = [r for r in rows if r['event'] in channels]
    counts = Counter(r['event'] for r in selected)
    if not all(counts[name] for name in ('reset', 'quant_guard_config', 'quant_accept', 'quant_consume')):
        raise ValueError('missing required quantizer guard trace evidence')
    model = QuantWriteGuard()
    epoch = None
    previous = None
    last_cycle = -1
    differences = []
    canceled = writes = 0

    def compare(key, expected, events):
        nonlocal canceled, writes
        consume = events.get('quant_consume')
        discard = events.get('quant_discard')
        write = events.get('bank_write')
        want_tag = None if expected is None else expected['identity']
        want_discard = want_tag if expected is not None and expected['canceled'] else None
        want_write = want_tag if expected is not None and not expected['canceled'] else None
        got_tag = None if consume is None else consume['transaction']
        got_discard = None if discard is None else discard['transaction']
        got_write = None
        if write is not None:
            uint(write['bank'], 1); uint(write['group'], 3); uint(write['kb'], 7)
            got_write = write['bank'] << 10 | write['group'] << 7 | write['kb']
        bad_error = discard is not None and (int(discard['payload'], 16) != 1 or
                                             discard['bank'] != discard['transaction'] >> 10)
        if (got_tag, got_discard, got_write) != (want_tag, want_discard, want_write) or bad_error:
            differences.append(dict(epoch=key[0], cycle=key[1],
                expected=[want_tag, want_discard, want_write], actual=[got_tag, got_discard, got_write],
                bad_discard_error_or_bank=bad_error))
        canceled += int(want_discard is not None)
        writes += int(want_write is not None)

    for key, grouped in groupby(selected, lambda r: (r['epoch'], r['cycle'])):
        if previous is not None and key <= previous:
            raise ValueError('non-monotonic quantizer trace')
        previous = key
        events = {}
        for r in grouped:
            if r['event'] in events or r['sample'] != 'pre':
                raise ValueError('duplicate event or wrong quantizer sampling stage')
            events[r['event']] = r
        if 'reset' in events:
            if set(events) != {'reset', 'quant_guard_config'} or int(events['quant_guard_config']['payload'], 16) != 4:
                raise ValueError('reset requires quant_guard_config=4 and no operations')
            model = QuantWriteGuard(); epoch = key[0]; last_cycle = key[1]
            continue
        if epoch != key[0] or 'quant_guard_config' in events:
            raise ValueError('quantizer epoch lacks valid reset/config')
        # At most four empty ticks can contain pending results. After these,
        # the pipeline is empty, so a large idle gap can be skipped exactly.
        for cycle in range(last_cycle+1, min(key[1], last_cycle+5)):
            compare((epoch, cycle), model.tick(), {})
        accept = events.get('quant_accept')
        tag = None if accept is None else accept['transaction']
        if tag is not None:
            uint(tag, 11)
        release = events.get('bank_release')
        expected = model.tick(None if tag is None else (tag >> 10, tag),
                              None if release is None else release['bank'])
        compare(key, expected, events)
        last_cycle = key[1]
    if any(entry is not None for entry in model.pipeline):
        raise ValueError('trace ends with pending quantizer inputs')
    return dict(status='failed' if differences else 'passed', counts=dict(counts),
                canceled=canceled, writes=writes, mismatches=differences,
                scope='observed quantizer inputs/releases; latency, identity, cancellation and write gating; '
                      'not H admission, numerical payload or independent full-Tile prediction')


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
