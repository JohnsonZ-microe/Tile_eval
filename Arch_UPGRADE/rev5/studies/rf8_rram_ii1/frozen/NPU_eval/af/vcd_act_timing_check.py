"""Historical ACT valid timing check, not arithmetic or current-source certification."""
import argparse
from collections import deque
import hashlib
import json
from pathlib import Path
from vcd_bus_check import edges


def check_edges(rows):
    pending = deque()
    accepted = returned = cancelled = count = 0
    initialized = False
    for cycle, (timestamp, before, after) in enumerate(rows):
        count += 1
        if before.get('rst_n') not in (0, 1) or after.get('ac_ov') not in (0, 1):
            raise ValueError('missing/unknown reset or ACT output at %s' % timestamp)
        if not before['rst_n']:
            initialized = True
            cancelled += len(pending)
            pending.clear()
            if after['ac_ov']:
                raise ValueError('ACT valid not cleared by reset')
            continue
        if not initialized or before.get('ac_v') not in (0, 1):
            raise ValueError('ACT input unknown or no sampled reset')
        if before['ac_v']:
            pending.append(cycle+23)
            accepted += 1
        expected = bool(pending and pending[0] == cycle)
        if bool(after['ac_ov']) != expected:
            raise ValueError('ACT valid mismatch at timestamp %s cycle %s' % (timestamp, cycle))
        if expected:
            pending.popleft()
            returned += 1
    if pending or not returned:
        raise ValueError('truncated or empty ACT workload')
    return dict(edges=count, accepted=accepted, returned=returned, cancelled=cancelled,
                visible_edge_offset=23, downstream_sample_offset=24,
                scope='ACT valid/reset only; historical VCD, no numerical or current RTL certification')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vcd', type=Path)
    args = parser.parse_args()
    try:
        result = check_edges(edges(args.vcd, 'tb_math_v4'))
        result['sha256'] = hashlib.sha256(args.vcd.read_bytes()).hexdigest()
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError) as error:
        print(json.dumps(dict(status='failed', error=str(error))))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
