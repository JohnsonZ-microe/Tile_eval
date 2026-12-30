"""External-input Tile replay with strict source and original-image binding.

Prediction receives a separately serialized external input stream. Observed
events are opened for comparison only after prediction has completed.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from tile_schedule_replay import TileScheduleReplay

ROOT = Path(__file__).resolve().parents[2]
CHANNELS = ('memory_issue', 'memory_return', 'memory_consume', 'pe_accept',
            'pe_commit_visible', 'staging_request', 'staging_consume',
            'hbank_request', 'hbank_consume', 'sync1', 'act_accept', 'act_consume',
            'quant_accept', 'quant_consume', 'bank_take', 'bank_release',
            'bank_write', 'y_commit', 'y_ready_visible', 'drain_accept', 'up_beat')


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def source_binding(manifest):
    checks = []
    for name, expected in manifest['sources'].items():
        if not name.startswith(('rtl/', 'tb/')):
            continue
        path = ROOT/'Tile_eval/rev4'/name
        if not path.exists() and name.startswith('rtl/rev3_'):
            path = ROOT/'Tile_eval/rev3/rtl'/Path(name).name.removeprefix('rev3_')
        data = path.read_bytes() if path.exists() else None
        checks.append(dict(file=name, matches=data is not None and expected in
                           (hashlib.sha256(data).hexdigest(), hashlib.sha256(data.replace(b'\r\n', b'\n')).hexdigest())))
    if not checks:
        raise ValueError('manifest lacks source fingerprints')
    return checks


def extract_inputs(path):
    rows = []
    terminal = None
    with Path(path).open(encoding='utf-8-sig') as stream:
        for r in csv.DictReader(stream):
            event = r['event']
            if event == 'alarm_end_v1':
                if terminal is not None:
                    raise ValueError('duplicate trace terminal')
                if (int(r['payload'], 16) >> 187) & 0xffffffff:
                    raise ValueError('testbench terminal reports errors')
                terminal = int(r['cycle'])
            if event not in ('reset', 'down', 'credit'):
                continue
            if int(r['epoch']) != 0:
                raise ValueError('multi-epoch trace requires reset-retention numerical validation')
            rows.append(dict(event=event, cycle=int(r['cycle']), sideband=int(r['transaction']) if event == 'down' else 0,
                             payload=int(r['payload'], 16)))
    if not rows or rows[0]['event'] != 'reset' or rows[0]['cycle'] != 0:
        raise ValueError('missing initial reset')
    return rows, terminal


def predict(rows, cycles, image=None, progress=None):
    inputs = {}
    for row in rows:
        if set(row) != {'event', 'cycle', 'sideband', 'payload'} or row['event'] not in ('reset', 'down', 'credit'):
            raise ValueError('predictor accepts external inputs only')
        if type(row['cycle']) is not int or not 0 <= row['cycle'] < cycles:
            raise ValueError('input outside explicit observation window')
        by_kind = inputs.setdefault(row['cycle'], {})
        if row['event'] in by_kind:
            raise ValueError('duplicate input at one edge')
        by_kind[row['event']] = row
    if not rows or rows[0]['event'] != 'reset' or rows[0]['cycle'] != 0:
        raise ValueError('missing initial reset')
    if sum(r['event'] == 'reset' for r in rows) != 1:
        raise ValueError('multiple resets need explicit epoch boundaries')
    model = TileScheduleReplay(image)
    events = {name: [] for name in CHANNELS + ('bank_state', 'alarm_state_v1', 'alarm_end_v1')}
    for cycle in range(cycles):
        ports = inputs.get(cycle, {})
        down = ports.get('down')
        for event in model.tick(valid=down is not None, payload=down['payload'] if down else 0,
                                sideband=down['sideband'] if down else 0,
                                credit=ports.get('credit', {}).get('payload', 0)):
            if event['event'] in events:
                events[event['event']].append(event)
        if cycle == 0 and not events['alarm_state_v1']:
            events['alarm_state_v1'].append(dict(cycle=0,event='alarm_state_v1',payload=model.registers.packed_alarm()))
        if progress is not None and cycle % 25000 == 0:
            progress(dict(cycle=cycle,total=cycles,pe_accept=len(events['pe_accept']),up_beats=len(events['up_beat'])))
    drained = (not any(model.slots.slots) and not model.memory.queue and not model.pe.pending
               and not model.capture.queue and not model.fifo.fifo and not model.h.pending
               and model.output.output.uplink.epilogue is None
               and model.output.y_control.commit.state == 'idle'
               and model.output.y_control.drain.state == 'idle'
               and model.pending_commit is None and model.output.decoder.pending is None
               and not model.registers.status.queue and not model.registers.alarm.pending
               and not model.registers.pending and model.registers.write is None
               and not model.registers.clear and model.registers.status.pending is None
               and model.take is None and model.release is None
               and (model.data is None or (model.data.load is None and not model.data.errors.pending
                                          and not model.data.reads and not model.data.returns and not model.data.quant)))
    events['alarm_end_v1'].append(dict(cycle=cycles-1, event='alarm_end_v1', payload=model.registers.packed_alarm()))
    return events, dict(drained=drained, unsupported=sorted(model.unsupported), numerical=image is not None,
                        counters=model.registers.counters, errors=model.registers.alarm.errors)


def signature(name, row, observed=False, numerical=False):
    c = int(row['cycle'])
    if observed:
        t, p = int(row['transaction']), int(row['payload'], 16)
        b = int(row['bank'])
        if name == 'memory_issue':
            return c, t, p, int(row['pass']), int(row['phase']), int(row['kb']), int(row['group'])
        if name in ('memory_return','memory_consume','pe_accept','pe_commit_visible','act_accept','act_consume','quant_accept','quant_consume'):
            return c, t
        if name in ('staging_request','hbank_request'): return c, int(row['kb'])
        if name == 'bank_take': return c, b, int(row['pass']), p
        if name == 'bank_release': return c, b
        if name == 'bank_write': return c, b, int(row['kb']), int(row['group'])
        if name == 'y_commit': return c, b, p
        if name == 'y_ready_visible': return c, b, t
        if name == 'drain_accept': return c, b, t, p >> 8, p & 255
        if name == 'up_beat': return (c, t, p) if numerical else (c, t)
        if name in ('bank_state','alarm_state_v1','alarm_end_v1'): return c, p
    else:
        if name == 'memory_issue': return c, row['transaction'], row['address'], row['pass_id'], row['phase'], row['kb'], row['group']
        if name in ('memory_return','memory_consume','act_accept','act_consume','quant_accept','quant_consume'): return c, row['transaction']
        if name in ('pe_accept','pe_commit_visible'): return c, row['tag']
        if name in ('staging_request','hbank_request'): return c, row['kb']
        if name == 'bank_take': return c, row['bank'], row['pass_id'], row['tokens']
        if name == 'bank_release': return c, row['bank']
        if name == 'bank_write': return c, row['bank'], row['row'], row['lane']
        if name == 'y_commit': return c, row['bank'], row['mask']
        if name == 'y_ready_visible': return c, row['bank'], row['slot']
        if name == 'drain_accept': return c, row['bank'], row['slot'], row['start'], row['count']
        if name == 'up_beat': return (c, row['sideband'], row['payload']) if numerical else (c, row['sideband'])
        if name in ('bank_state','alarm_state_v1','alarm_end_v1'): return c, row['payload']
    return (c,)


def compare(predicted, trace, numerical=False):
    actual = {name: [] for name in predicted}
    with Path(trace).open(encoding='utf-8-sig') as stream:
        for row in csv.DictReader(stream):
            name = row['event']
            if name in actual:
                actual[name].append(signature(name, row, True, numerical))
    result = {}
    for name in actual:
        # Old traces predate these fields; absence is missing coverage, not pass.
        if name in ('bank_state','alarm_state_v1','alarm_end_v1') and not actual[name]:
            continue
        expected = [signature(name, row, numerical=numerical) for row in predicted[name]]
        observed = actual[name]
        first = next((i for i in range(max(len(expected), len(observed)))
                      if expected[i:i+1] != observed[i:i+1]), None)
        result[name] = dict(passed=first is None, predicted=len(expected), observed=len(observed),
                            first_difference=None if first is None else dict(index=first,
                            predicted=expected[first:first+1], observed=observed[first:first+1]))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('run', type=Path)
    p.add_argument('--out', required=True, type=Path)
    p.add_argument('--cycles', type=int, help='explicit bound for historical traces without a terminal')
    p.add_argument('--historical-diagnostic', action='store_true')
    p.add_argument('--rram', type=Path, help='explicit raw RRAM image; enables numerical prediction')
    p.add_argument('--rram-provenance', choices=['original', 'reconstructed'], help='required with --rram')
    p.add_argument('--rram-sha256', help='independently recorded original run image hash for acceptance')
    a = p.parse_args()
    if bool(a.rram) != bool(a.rram_provenance): raise ValueError('RRAM image and provenance must be supplied together')
    if a.rram_sha256 and (not a.rram or sha(a.rram) != a.rram_sha256): raise ValueError('RRAM fingerprint mismatch')
    if a.out.exists(): raise ValueError('output directory must be new; historical evidence is immutable')
    manifest = json.loads((a.run/'manifest.json').read_text(encoding='utf-8-sig'))
    if manifest.get('rtl_validation') != 'passed' or manifest.get('test') != 'tile':
        raise ValueError('a passed Tile run is required')
    binding = source_binding(manifest)
    if not all(c['matches'] for c in binding) and not a.historical_diagnostic:
        raise ValueError('source mismatch; use historical diagnostic explicitly, never current-source acceptance')
    trace = a.run/'calibration-events.csv'
    rows, terminal = extract_inputs(trace)
    if terminal is None and (not a.historical_diagnostic or a.cycles is None):
        raise ValueError('trace has no completion marker; historical diagnostic requires --cycles')
    cycles = terminal+1 if terminal is not None else a.cycles
    a.out.mkdir(parents=True)
    source_files = sorted(Path(__file__).parent.glob('*.py')) + [
        ROOT/'Tile_eval/rev4/model/tile_reference.py', ROOT/'Tile_eval/model/reference.py']
    model_sources = {str(f.relative_to(ROOT)):sha(f) for f in source_files}
    (a.out/'model-sources.json').write_text(json.dumps(model_sources,indent=2),encoding='utf-8')
    (a.out/'external-inputs.json').write_text(json.dumps(dict(cycles=cycles, inputs=rows)), encoding='utf-8')
    # Read the exported file, so no observed outputs can enter prediction.
    exported = json.loads((a.out/'external-inputs.json').read_text(encoding='utf-8'))
    image = None
    if a.rram:
        from tile_datapath_replay import read_rram
        image = read_rram(a.rram)
    predicted, state = predict(exported['inputs'], exported['cycles'], image,
                               progress=lambda state: print(json.dumps(dict(progress=state)),flush=True))
    with (a.out/'predicted-events.jsonl').open('w', encoding='utf-8') as f:
        for name in predicted:
            for event in predicted[name]: f.write(json.dumps(event)+'\n')
    comparison = compare(predicted, trace, numerical=image is not None)
    stable_sources = all(sha(ROOT/name) == digest for name,digest in model_sources.items())
    missing = [name for name in ('bank_state','alarm_state_v1','alarm_end_v1') if name not in comparison]
    accepted = (image is not None and a.rram_provenance == 'original' and bool(a.rram_sha256)
                and not a.historical_diagnostic and all(c['matches'] for c in binding)
                and terminal is not None and not missing and state['drained'] and not state['unsupported']
                and stable_sources
                and manifest.get('suite') == 'full'
                and all(c['passed'] and c['observed'] > 0 for c in comparison.values()))
    result = dict(schema=2, run=a.run.name, full_tile_calibrated=accepted,
                  scope='continuous external-input numerical replay' if image is not None else 'timing-only diagnostic',
                  rram=None if a.rram is None else dict(path=str(a.rram.resolve()), sha256=sha(a.rram),
                       provenance=a.rram_provenance, bound_to_original_run=bool(a.rram_sha256)),
                  trace_sha256=sha(trace), inputs_sha256=sha(a.out/'external-inputs.json'),
                  predictions_sha256=sha(a.out/'predicted-events.jsonl'), cycles=cycles,
                  terminal_present=terminal is not None, source_binding=binding, state=state,
                  channels=comparison, missing_trace_channels=missing,
                  remaining=[] if accepted else ['current-source complete trace and bound original RRAM for acceptance'],
                  model_sources=model_sources, sources_unchanged_during_replay=stable_sources)
    (a.out/'checks.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(json.dumps(dict(run=a.run.name, matched=sum(c['passed'] for c in comparison.values()),
                         channels=len(comparison), full_tile_calibrated=accepted, state=state)), flush=True)
    passed = all(c['passed'] for c in comparison.values()) and state['drained'] and stable_sources
    return 0 if passed and (accepted or a.historical_diagnostic) else 1


if __name__ == '__main__':
    raise SystemExit(main())
