"""Bind RF8 run results to immutable package inputs and complete logs."""
import hashlib
import json
from pathlib import Path
import re
import sys

LOGS=('compile.log','run.log','compile_array.log','run_array.log')


def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def inputs(root):
    manifest=json.loads((root/'manifest.json').read_text())
    if not manifest.get('files'):raise ValueError('empty source manifest')
    for name,expected in manifest['files'].items():
        path=(root/name).resolve()
        if root not in path.parents or digest(path)!=expected:
            raise ValueError('package source mismatch: '+name)
    return manifest,digest(root/'manifest.json')


def clean_logs(root,manifest):
    logs={name:(root/name).read_text(errors='replace') for name in LOGS}
    if any(not text.strip() for text in logs.values()):raise ValueError('empty compile/run log')
    if any(re.search(r'Fatal:|\bFAIL\b|Error[-:]',text) for text in logs.values()):
        raise ValueError('error marker in compile/run logs')
    if re.findall(r'^PASS rf8 formats=6 requests=48 commits=48$',logs['run.log'],re.M)!=['PASS rf8 formats=6 requests=48 commits=48']:
        raise ValueError('missing/duplicate directed PASS')
    matches=re.findall(r'^PASS array cycles=(\d+) commits=(\d+) RF=(\d+) max_contiguous_commits=(\d+) stages=(\d+) edge_distance=(\d+)$',logs['run_array.log'],re.M)
    if len(matches)!=1:raise ValueError('missing/duplicate array PASS')
    cycles,commits,rf,contiguous,stages,delay=map(int,matches[0])
    stats=manifest['vector_stats']
    if (cycles,commits,rf,stages,delay)!=(stats['cycles'],stats['commits'],320,36,35) or contiguous<40:
        raise ValueError('array PASS counts differ from bound vectors')
    return {name:digest(root/name) for name in LOGS}


def action(root,command,code=1):
    root=Path(root).resolve()
    result_path=root/'run-result.json'
    if command=='fail':
        record=json.loads(result_path.read_text())
        record.update(status='failed',exit_code=code)
        result_path.write_text(json.dumps(record,indent=2))
        return record
    manifest,binding=inputs(root)
    if command=='start':
        if result_path.exists() or any((root/name).exists() for name in LOGS):
            raise ValueError('existing run evidence; generate a fresh package')
        record=dict(status='running',manifest_sha256=binding)
    else:
        record=json.loads(result_path.read_text())
        if record['manifest_sha256']!=binding:raise ValueError('run belongs to another package')
        hashes=clean_logs(root,manifest)
        if command=='finish':
            if record['status']!='running':raise ValueError('run was not started')
            record.update(status='passed',exit_code=0,logs=hashes)
        elif command=='require-pass':
            if record['status']!='passed' or record.get('exit_code')!=0 or record.get('logs')!=hashes:
                raise ValueError('no source/log-bound successful run')
            return record
        else:raise ValueError('unknown evidence command')
    result_path.write_text(json.dumps(record,indent=2))
    return record


if __name__=='__main__':
    try:action(Path(__file__).parent,sys.argv[1],int(sys.argv[2]) if len(sys.argv)>2 else 1)
    except (OSError,ValueError,KeyError,IndexError) as error:
        print('RF8 evidence rejected: '+str(error),file=sys.stderr)
        raise SystemExit(1)
