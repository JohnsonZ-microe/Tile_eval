"""Validate the committed vector snapshot using only Python 3.6 stdlib.

This path replays existing golden stimuli; it does not run NumPy / pyslang
or grant fresh model/static qualification to modified RTL.
"""
from pathlib import Path
import hashlib
import json
import shutil

ROOT = Path(__file__).resolve().parents[1]
AREAS = ('rtl', 'model', 'tb', 'baseline')
EXTRAS = (
    'tools/gen_vectors.py', 'tools/gen_legacy_bench.py',
    'tools/derive_reference.py', 'tools/derive_sv.py',
    'tools/top_vector.sv.inc', 'source_manifest.json',
)
VECTOR_FILES = ('manifest.json', 'tile0.txt', 'tile1.txt', 'tile63.txt')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_paths(root):
    paths = set(EXTRAS)
    for area in AREAS:
        for path in (root / area).rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc':
                paths.add(path.relative_to(root).as_posix())
    return paths


def verify(root=ROOT):
    ledger = root.parents[1] / 'docs/migration/rev5-import-20261222.json'
    imported = json.loads(ledger.read_text(encoding='utf-8-sig'))
    records = {}
    for item in imported['files']:
        if item['path'].startswith('rev5/'):
            name = item['path'][5:]
            if name in records:
                raise ValueError('duplicate snapshot record: ' + name)
            records[name] = item['sha256']
    expected_sources = set(name for name in records if
                           name in EXTRAS or any(name.startswith(area + '/') for area in AREAS))
    actual_sources = source_paths(root)
    if expected_sources != actual_sources:
        raise ValueError('frozen source inventory changed; regenerate and qualify a new snapshot')
    names = sorted(expected_sources) + ['results/vectors/' + name for name in VECTOR_FILES]
    verified = {}
    for name in names:
        if name not in records or sha(root / name) != records[name]:
            raise ValueError('frozen snapshot mismatch: ' + name)
        verified[name] = records[name]
    info = json.loads((root / 'results/vectors/manifest.json').read_text())
    if info['numeric_cases'] != 1191 or info['fault_scenarios'] != 7:
        raise ValueError('unexpected frozen vector coverage')
    if len(info['cases']) != 1191 or set(case['tile'] for case in info['cases']) != {0, 1, 63}:
        raise ValueError('incomplete frozen vector manifest')
    return {
        'mode': 'frozen_vectors',
        'ledger': 'docs/migration/rev5-import-20261222.json',
        'ledger_sha256': sha(ledger),
        'numeric_cases': 1191, 'fault_scenarios': 7,
        'source_files_verified': len(expected_sources),
        'sha256': verified,
        'model_and_static_checks': 'existing local evidence; not rerun by this path',
        'dynamic_rtl': 'not_implied',
    }


def stage(destination, root=ROOT):
    evidence = verify(root)
    destination.mkdir(parents=True, exist_ok=False)
    for name in VECTOR_FILES:
        target = destination / name
        shutil.copyfile(str(root / 'results/vectors' / name), str(target))
        if sha(target) != evidence['sha256']['results/vectors/' + name]:
            raise ValueError('copied vector mismatch: ' + name)
    return evidence


if __name__ == '__main__':
    result = verify()
    print(json.dumps({key: value for key, value in result.items() if key != 'sha256'}, indent=2))
