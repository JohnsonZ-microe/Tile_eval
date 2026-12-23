"""Analyze Rev5 timing CSV. Exact port contracts; no whole-Tile qualification.

Python 3.6 standard library. Never fits an offset or averages away mismatches.
"""
import argparse
import bisect
import csv
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from model.tile_cycles import PORT_VISIBLE
FIELDS = 'epoch cycle sample event transaction operation stage row detail'.split()


def read_trace(path):
    rows = []
    previous = None
    with Path(path).open(newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != FIELDS:
            raise ValueError('unexpected timing CSV schema')
        for line, row in enumerate(reader, 2):
            if None in row or any(v is None or v == '' for v in row.values()):
                raise ValueError('incomplete CSV row %d' % line)
            for k in FIELDS:
                if k not in ('sample', 'event'):
                    row[k] = int(row[k])
            if row['sample'] not in ('pre', 'post') or row['cycle'] < 0 or row['epoch'] < 0:
                raise ValueError('invalid cycle/sample')
            order = (row['epoch'], row['cycle'], row['sample']=='post')
            if previous is not None and order < previous:
                raise ValueError('non-monotonic timing CSV at line %d' % line)
            previous = order
            rows.append(row)
    if not rows or rows[-1]['event'] != 'trace_end':
        raise ValueError('empty or unfinished timing trace')
    return rows


def _kind(channel, detail):
    if channel == 'bank' and detail in (0, 1):
        return 'bank_write' if detail else 'bank_read'
    if channel == 'math' and detail in (0, 1, 2):
        return 'mul' if detail == 0 else 'add'
    if channel == 'param' and detail == 0:
        return 'param'
    if channel == 'act' and detail in (24, 64):
        return 'act%d' % detail
    raise ValueError('invalid port operation')


def analyze(rows, require_ports=False):
    pending, seq, last_request = {}, {}, {}
    records, gaps, observed, cancelled = {}, {}, {}, 0
    epoch = -1
    for row in rows:
        name = row['event']
        observed[name] = observed.get(name, 0)+1
        if name == 'reset':
            if row['sample'] != 'pre' or row['cycle'] != 0 or row['epoch'] != epoch+1:
                raise ValueError('missing/nonsequential reset epoch')
            cancelled += len(pending)
            pending.clear();seq.clear();last_request.clear()
            epoch = row['epoch']
            continue
        if row['epoch'] != epoch:
            raise ValueError('event without explicit reset')
        if name == 'trace_end':
            if pending or row['detail']:
                raise ValueError('unfinished requests at trace end')
            continue
        parts = name.split('_', 1)
        if len(parts) != 2 or parts[0] not in ('bank', 'math', 'param', 'act'):
            continue
        channel, event = parts
        if event not in ('req', 'rsp_visible', 'rsp_fire'):
            raise ValueError('unknown port event')
        ident = row['transaction']
        key = (channel, ident)
        kind = _kind(channel, row['detail'])
        if event == 'req':
            if row['sample'] != 'pre' or ident != seq.get(channel, 0):
                raise ValueError('request sequence/sample mismatch')
            if channel != 'act' and any(k[0] == channel for k in pending):
                raise ValueError('more than one request in flight')
            seq[channel] = ident+1
            pending[key] = dict(req=row, visible=None, kind=kind)
            prev = last_request.get((channel, kind))
            if prev is not None:
                gaps.setdefault(kind, []).append(row['cycle']-prev)
            last_request[(channel, kind)] = row['cycle']
        else:
            if key not in pending:
                raise ValueError('orphan/duplicate response')
            item = pending[key]
            if item['kind'] != kind:
                raise ValueError('request/response kind mismatch')
            req = item['req']
            if channel != 'act' and any(req[k] != row[k] for k in ('operation', 'stage', 'row', 'detail')):
                raise ValueError('request/response identity mismatch')
            if event == 'rsp_visible':
                if row['sample'] != 'post' or item['visible'] is not None:
                    raise ValueError('response visibility sample/duplicate')
                expected = row['detail']-1 if channel=='act' else PORT_VISIBLE[kind]
                elapsed = row['cycle']-req['cycle']
                if elapsed != expected:
                    raise ValueError('%s visibility latency: expected %d got %d, epoch %d transaction %d' %
                                     (kind, expected, elapsed, epoch, ident))
                item['visible'] = row
                if channel == 'act':
                    records.setdefault(kind, []).append(dict(visible=elapsed))
                    del pending[key]
            else:
                if row['sample'] != 'pre' or item['visible'] is None:
                    raise ValueError('consume before visible')
                visible = item['visible']['cycle']
                if row['cycle'] <= visible:
                    raise ValueError('response consumed before next edge')
                records.setdefault(kind, []).append(dict(visible=visible-req['cycle'],
                    consume=row['cycle']-req['cycle'], held=row['cycle']-visible-1))
                del pending[key]
    if not records:
        raise ValueError('no completed timing transactions')
    if require_ports and set(PORT_VISIBLE)-set(records):
        raise ValueError('required port coverage missing')
    stats = {}
    for kind, values in records.items():
        stats[kind] = dict(transactions=len(values))
        for metric in values[0]:
            nums = [v[metric] for v in values]
            stats[kind][metric] = dict(min=min(nums), max=max(nums), histogram={str(n): nums.count(n) for n in sorted(set(nums))})
        if gaps.get(kind):
            stats[kind]['observed_request_interval_min'] = min(gaps[kind])
    if require_ports:
        # This mode qualifies tb_timing_ports_v5: two individual transactions
        # plus four continuous requests per operation, including both add ops.
        for kind, visible in PORT_VISIBLE.items():
            item = stats[kind]
            if item['transactions'] != (12 if kind == 'add' else 6):
                raise ValueError('microbench transaction coverage: ' + kind)
            if item.get('observed_request_interval_min') != visible+2:
                raise ValueError('microbench minimum request interval: ' + kind)
            if item['consume']['min'] != visible+1 or item['held']['max'] < 3:
                raise ValueError('microbench response/backpressure coverage: ' + kind)
    return dict(status='passed', scope='observed component latency contracts only',
                whole_tile_calibrated=False, ports=stats, cancelled_at_reset=cancelled,
                events=observed, vector_windows=vector_windows(rows), interval_note='observed minimum; driver bubbles/interleaved operations may enlarge it')



def vector_windows(rows):
    """Observed controller/link windows. Packet association follows the single
    holding slot and the registered physical bus (first sample >= capture+2).
    No model-total or numerical equivalence is inferred from these windows.
    """
    groups = {}
    for row in rows:
        if row['event'] in ('event_fire', 'down', 'up_observed', 'lock_grant', 'lock_release'):
            groups.setdefault(row['epoch'], []).append(row)
    result = []
    for epoch, events in sorted(groups.items()):
        captures = [e for e in events if e['event']=='event_fire']
        if not captures:
            continue
        starts = [e['cycle']+2 for e in captures]
        packets = [dict(operation=e['operation'],kind=e['detail'],stage=e['stage'],
                        capture=e['cycle'],observed=[]) for e in captures]
        for e in events:
            if e['event']=='up_observed':
                index=bisect.bisect_right(starts,e['cycle'])-1
                if index>=0:
                    packets[index]['observed'].append(e['cycle'])
        valid=[]
        for p in packets:
            if p['observed']:
                p['first_phit']=p['observed'][0];p['last_phit']=p['observed'][-1]
                p['phits']=len(p.pop('observed'))
                p['capture_to_first']=p['first_phit']-p['capture']
                p['capture_to_last']=p['last_phit']-p['capture']
                valid.append(p)
        begins=[e for e in events if e['event']=='down' and e['stage']==6 and e['detail']==0]
        for begin in begins:
            op=begin['operation']
            observed=[p for p in valid if p['operation']==op]
            item=dict(epoch=epoch,operation=op,begin=begin['cycle'],packets=observed)
            for label,kind,stage in (('main_ready',11,3),('done',11,6),('release_ack',11,7)):
                matches=[p for p in observed if p['kind']==kind and p['stage']==stage]
                if matches:
                    item[label]=matches[-1]['last_phit']
                    item['begin_to_'+label]=item[label]-begin['cycle']
            stats=[p for p in observed if p['kind']==8]
            coefs=[e for e in events if e['event']=='down' and e['stage']==6 and e['detail']==2 and e['operation']==op]
            item['statistics_to_coefficient']=[dict(stage=p['stage'],cycles=e['cycle']-p['last_phit']) for p,e in zip(stats,coefs)]
            result.append(item)
    return result


def analyze_file(path, require_ports=False):
    result = analyze(read_trace(path), require_ports)
    result['trace_sha256'] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('trace', type=Path)
    ap.add_argument('--require-ports', action='store_true')
    ap.add_argument('--out', type=Path)
    a = ap.parse_args()
    try:
        result = analyze_file(a.trace, a.require_ports)
    except (ValueError, OSError) as e:
        result = dict(status='failed', reason=str(e))
    text = json.dumps(result, indent=2)+'\n'
    if a.out:
        a.out.write_text(text, encoding='utf-8')
    else:
        print(text)
    return 0 if result['status']=='passed' else 1

if __name__=='__main__':
    raise SystemExit(main())
