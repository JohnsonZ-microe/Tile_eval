"""Replay imported Protocol VCD inputs against an independent bus edge model."""
import argparse
import hashlib
import json
from pathlib import Path
from bus_replay import BusReplay


def edges(path, top='tb_protocol_v4', extra_scopes=()):
    root = top.split('.')
    scope, codes, values, changes = [], {}, {}, {}
    timestamp = 0
    header = True
    with Path(path).open(encoding='ascii') as stream:
        for line in stream:
            fields = line.split()
            if not fields:
                continue
            if header:
                if fields[0] == '$scope':
                    scope.append(fields[2])
                elif fields[0] == '$upscope':
                    scope.pop()
                elif fields[0] == '$var' and scope[:len(root)] == root and (scope in (root, root + ['dut']) or tuple(scope[len(root):]) in extra_scopes):
                    name = '.'.join(scope[len(root):] + [fields[4]])
                    codes.setdefault(fields[3], []).append(name)
                elif fields[0] == '$enddefinitions':
                    header = False
                continue
            if fields[0].startswith('#'):
                after = dict(values, **changes)
                if values.get('clk') == 0 and after.get('clk') == 1:
                    yield timestamp, values, after
                values = after
                changes = {}
                next_time = int(fields[0][1:])
                if next_time < timestamp:
                    raise ValueError('nonmonotonic VCD')
                timestamp = next_time
            else:
                token = fields[0]
                if token[0] in 'bB' and len(fields) == 2:
                    code, bits = fields[1], token[1:]
                elif token[0] in '01xXzZ':
                    code, bits = token[1:], token[0]
                else:
                    continue
                value = None if any(bit.lower() in 'xz' for bit in bits) else int(bits, 2)
                for name in codes.get(code, []):
                    changes[name] = value
        after = dict(values, **changes)
        if values.get('clk') == 0 and after.get('clk') == 1:
            yield timestamp, values, after
    if header:
        raise ValueError('missing VCD definitions')


def check(path):
    model = BusReplay()
    counts = dict(edges=0, reset_edges=0, fifo_pops=0, up_beats=0,
                  overflow_edges=0, stall_edges=0, ctrl_hits=0)
    arbitration = dict(h_y_contend=0, all_contend=0, h_blocked_by_y_lock=0,
                       y_lock_bubble_with_h=0, h_credit_stall=0,
                       y_credit_stall=0, h_fire=0, y_fire=0, status_fire=0)
    initialized = False
    for timestamp, before, after in edges(path):
        def read(name):
            value = before.get(name)
            if value is None:
                raise ValueError('missing/unknown input %s at %s' % (name, timestamp))
            return value
        counts['edges'] += 1
        reset = not read('rst_n')
        if reset:
            initialized = True
            counts['reset_edges'] += 1
            pre, post = model.tick(rst_n=False)
        else:
            if not initialized:
                raise ValueError('no sampled reset before stimulus')
            sources = {}
            for argument, prefix in (('h', 'hup'), ('y', 'ysrc'), ('status', 'st')):
                source = None
                if read(prefix + '_valid'):
                    source = {field: read(prefix + '_' + field) for field in ('payload', 'src', 'tag')}
                    if prefix != 'st':
                        source['last'] = read(prefix + '_last')
                    if prefix == 'ysrc':
                        source['segment'] = read('ysrc_segment')
                sources[argument] = source
            # Model state is driven only by sampled source inputs. These
            # counters describe exercised arbitration, not inferred coverage.
            h, y, status = (sources[k] is not None for k in ('h', 'y', 'status'))
            arbitration['h_y_contend'] += int(h and y)
            arbitration['all_contend'] += int(h and y and status)
            arbitration['h_blocked_by_y_lock'] += int(h and model.active == 2)
            arbitration['y_lock_bubble_with_h'] += int(h and model.active == 2 and not y)
            arbitration['h_credit_stall'] += int(h and model.credit == 0 and model.active in (0, 1))
            arbitration['y_credit_stall'] += int(y and model.credit == 0 and
                                                 (model.active == 2 or (model.active == 0 and not h)))
            pre, post = model.tick(dn_valid=read('dn_valid'), dn_payload=read('dn_payload'),
                                   dn_sideband=read('dn_sideband'), pop=read('xfifo_pop'),
                                   up_credit=read('up_credit'), **sources)
            for name, expected in pre.items():
                if before.get(name) != expected:
                    raise ValueError('pre %s at %s: got %s expected %s' %
                                     (name, timestamp, before.get(name), expected))
            counts['stall_edges'] += int(pre['credit_stall'])
            counts['ctrl_hits'] += int(pre['ctrl_valid'])
            for counter, ready in (('h_fire', 'hup_ready'), ('y_fire', 'ysrc_ready'),
                                   ('status_fire', 'st_ready')):
                arbitration[counter] += int(pre[ready])
        for name, expected in post.items():
            if after.get(name) != expected:
                raise ValueError('post %s at %s: got %s expected %s' %
                                 (name, timestamp, after.get(name), expected))
        counts['fifo_pops'] += int(post['sync0'])
        counts['up_beats'] += int(post['up_valid'])
        counts['overflow_edges'] += int(post['xfifo_ovf'])
    if not initialized or not counts['fifo_pops'] or not counts['up_beats']:
        raise ValueError('reset/FIFO/upstream coverage absent')
    return dict(status='passed', counts=counts, arbitration=arbitration,
                sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                model_sha256=hashlib.sha256(Path(__file__).with_name('bus_replay.py').read_bytes()).hexdigest(),
                checker_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                scope='imported bus waveform replay only; not full Tile scheduler calibration or source equivalence')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vcd', type=Path)
    args = parser.parse_args()
    try:
        result = check(args.vcd)
    except (OSError, ValueError) as error:
        result = dict(status='failed', error=str(error))
    print(json.dumps(result, indent=2))
    return 0 if result['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
