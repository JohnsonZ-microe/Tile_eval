"""Independent raw-input control replay of the pre-error-injection VCD prefix."""
import argparse
import hashlib
import json
from pathlib import Path
from control_replay import ControlReplay
from vcd_bus_check import edges


def check(path):
    model = ControlReplay()
    counts = dict(edges=0, replies=0, writes=0, dropped=0, reset_edges=0)
    stop = None
    for timestamp, before, after in edges(path, 'tb_control_v4'):
        def read(name):
            value = before.get(name)
            if value is None:
                raise ValueError('missing/unknown input %s at %s' % (name, timestamp))
            return value
        reset = not read('rst_n')
        valid, payload, sideband = read('dn_valid'), read('dn_payload'), read('dn_sideband')
        if not reset and valid:
            if sideband & 7 != 4:
                raise ValueError('unexpected non-CTRL input in idle prefix')
            if payload & 15 == 1 and ((payload >> 11) & 4095) == 0xc:
                if model.status.queue or model.status.pending or model.context.pending:
                    raise ValueError('prefix boundary has unfinished control work')
                stop = timestamp
                break
        if not reset and not counts['reset_edges']:
            raise ValueError('prefix lacks initial sampled reset')
        result = model.tick(valid, payload, sideband, read('up_credit'), rst_n=not reset)
        counts['edges'] += 1
        counts['reset_edges'] += int(reset)
        counts['replies'] += int(result['up_valid'])
        counts['writes'] += int(result['context_write'] is not None)
        counts['dropped'] += int(result['reply']['dropped'])
        for name in ('up_valid', 'up_payload', 'up_sideband'):
            if after.get(name) != result[name]:
                raise ValueError('control replay %s mismatch at %s got=%s expected=%s' %
                                 (name, timestamp, after.get(name), result[name]))
        if after.get('dut.stf_cnt') != result['reply']['count']:
            raise ValueError('control replay queue occupancy mismatch at %s' % timestamp)
    if stop is None or not counts['replies'] or not counts['writes']:
        raise ValueError('missing explicit prefix boundary or workload')
    return dict(status='passed', counts=counts, stop_timestamp=stop,
                sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                boundary='before first ALARM_MASK write; remaining error-injection suffix not checked',
                scope='idle CTX/TILE_ID prefix from raw Down/credit/reset only; no DUT register-data or ready oracle; not full Tile calibration')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vcd', type=Path)
    args = parser.parse_args()
    try:
        result = check(args.vcd)
    except (ValueError, OSError) as error:
        result = dict(status='failed', error=str(error))
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
