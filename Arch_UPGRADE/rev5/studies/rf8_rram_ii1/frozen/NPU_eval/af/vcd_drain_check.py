"""DRAIN timing; commit-set/busy events are observed boundary inputs."""
import argparse
import hashlib
import json
from pathlib import Path
from drain_replay import DrainReplay
from vcd_bus_check import edges


def check_rows(rows, arbitration='whole-commit'):
    if arbitration not in ('whole-commit', 'legacy-read'):
        raise ValueError('unknown arbitration policy')
    model = DrainReplay(restart_on_yield=arbitration != 'legacy-read')
    valid_slots = set()
    counts = dict(edges=0, commands=0, beats=0, packets=0, reads=0, clears=0, yields=0, stalls=0)
    initialized = False
    addresses, outputs = [None, None], [None, None]
    counts['identity_checks'] = 0
    for timestamp, before, after in rows:
        counts['edges'] += 1

        def value(name, post=False):
            result = (after if post else before).get(name)
            if result is None:
                raise ValueError('missing/unknown %s at %s' % (name, timestamp))
            return result

        def equal(name, expected, post=False):
            if value(name, post) != expected:
                raise ValueError('DRAIN mismatch %s at %s expected=%s actual=%s' %
                                 (name, timestamp, expected, value(name, post)))

        if not value('rst_n'):
            model.tick(rst_n=False)
            valid_slots.clear()
            addresses, outputs = [None, None], [None, None]
            initialized = True
            equal('yb_valid', 0, True)
            continue
        if not initialized:
            raise ValueError('DRAIN trace lacks sampled reset')
        if value('dut.dstate') == 1 and value('dut.dwait_cnt') == 4 and not value('drain_yield'):
            bank = value('dut.dbank')
            expected = 10*value('dut.dslot')+value('dut.drow')
            if outputs[bank] != expected:
                raise ValueError('DRAIN read identity mismatch at %s expected=%s actual=%s' %
                                 (timestamp, expected, outputs[bank]))
            counts['identity_checks'] += 1
        outputs = list(addresses)
        for bank in range(2):
            if value('dut.re%d' % bank):
                addresses[bank] = value('dut.raddr%d' % bank)
        command = None
        if value('drain_valid'):
            command = {field: value(signal) for field, signal in (
                ('bank', 'drain_bank'), ('slot', 'drain_slot'), ('start', 'drain_col_start'),
                ('count', 'drain_count'), ('segment', 'drain_segment'))}
            command['last_segment'] = bool(value('drain_last_seg'))
            counts['commands'] += int(model.state == 'idle')
        slot_valid = command is not None and (command['bank'], command['slot']) in valid_slots
        blocking = value('commit_busy' if arbitration == 'whole-commit' else 'commit_rd_active')
        event = model.tick(command, slot_valid, bool(value('yb_ready')),
                           value('commit_bank_id') if blocking else None)
        equal('yb_valid', int(event['valid']))
        equal('drain_yield', int(event['yield_stall']))
        equal('drain_illegal', int(event['illegal']), True)
        equal('dut.dre', int(event['read_request'] is not None), True)
        equal('dut.v_clr_req', int(model.clear_pending is not None), True)
        if event['read_request'] is not None:
            equal('dut.draddr', event['read_request'][1], True)
            counts['reads'] += 1
        if event['valid']:
            for name, field in (('yb_tag', 'tag'), ('yb_segment', 'segment'), ('yb_last', 'last')):
                equal(name, int(event[field]))
        counts['beats'] += int(event['fire'])
        counts['packets'] += int(event['fire'] and event['last'])
        counts['yields'] += int(event['yield_stall'])
        counts['stalls'] += int(event['valid'] and not event['fire'])
        if value('dut.v_set_req'):
            valid_slots.add((value('dut.v_set_bank'), value('dut.v_set_slot')))
        if event['clear_applied'] is not None:
            valid_slots.discard(event['clear_applied'])
            counts['clears'] += 1
    if model.state != 'idle' or model.valid or model.clear_pending or not counts['packets']:
        raise ValueError('unfinished or empty DRAIN workload')
    return dict(counts, arbitration=arbitration,
                scope='DRAIN control and read identity only; observed commit-set/busy inputs; no payload or full Tile calibration')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('vcd', type=Path)
    parser.add_argument('--arbitration', choices=['whole-commit', 'legacy-read'], default='whole-commit')
    args = parser.parse_args()
    try:
        result = check_rows(edges(args.vcd, 'tb_yacc_v4'), args.arbitration)
        result['sha256'] = hashlib.sha256(args.vcd.read_bytes()).hexdigest()
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, OSError) as error:
        print(json.dumps(dict(status='failed', error=str(error))))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
