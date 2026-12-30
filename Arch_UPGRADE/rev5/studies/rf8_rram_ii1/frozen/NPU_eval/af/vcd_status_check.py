"""Read-only STATUS queue check; register data and downstream ready are observed inputs."""
import argparse
import hashlib
import json
from pathlib import Path
from status_replay import StatusReplay
from vcd_bus_check import edges


def check(path):
    model = StatusReplay()
    counts = dict(edges=0, enqueued=0, popped=0, dropped=0, resets=0)
    initialized = False
    for timestamp, before, after in edges(path, 'tb_control_v4'):
        def read(name):
            value = before.get(name)
            if value is None:
                raise ValueError('missing/unknown %s at %s' % (name, timestamp))
            return value
        counts['edges'] += 1
        if not read('rst_n'):
            initialized = True
            counts['resets'] += 1
            result = model.tick(lambda address: None, rst_n=False)
        else:
            if not initialized:
                raise ValueError('waveform lacks sampled reset')
            alarm = read('dut.alarm_payload') if read('dut.alarm_valid') else None
            source = model.source(alarm)
            if read('dut.st_valid') != int(source is not None):
                raise ValueError('STATUS valid mismatch at %s' % timestamp)
            if source and (read('dut.st_payload') != source['payload'] or read('dut.st_tag') != source['tag']):
                raise ValueError('STATUS payload/tag mismatch at %s' % timestamp)
            result = model.tick(lambda address: read('dut.reg_rd_data'),
                                valid=read('dn_valid'), payload=read('dn_payload'),
                                sideband=read('dn_sideband'), ready=read('dut.st_ready'), alarm=alarm)
        if after.get('dut.stf_cnt') != result['count']:
            raise ValueError('STATUS queue count mismatch at %s' % timestamp)
        for name in ('enqueued', 'popped', 'dropped'):
            counts[name] += int(result[name])
    if not counts['enqueued'] or model.queue or model.pending:
        raise ValueError('empty or unfinished STATUS workload')
    return dict(status='passed', counts=counts,
                sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                scope='imported STATUS queue timing/transport only; register contents, alarm cause and downstream readiness are observed, not independently predicted')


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
