"""Validate the committed vector snapshot using only Python 3.6 stdlib.

This path replays existing golden stimuli; it does not run NumPy / pyslang
or grant fresh model/static qualification to modified RTL.
"""
from pathlib import Path
import hashlib
import json
import shutil

ROOT = Path(__file__).resolve().parents[1]
AREAS = ('rtl', 'model', 'tb', 'baseline', 'tools', 'scripts', 'tests')
EXTRAS = ('source_manifest.json', 'requirements.txt', 'docs/ACTIVATION.md', 'docs/tanh-rom.json', 'docs/CYCLE_MODEL.md', 'docs/GU_FP32_EXPORT.md', 'docs/SPEC.md')
LEDGER = 'validation/gu-fp32-v1/inputs.json'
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
    ledger = root / LEDGER
    imported = json.loads(ledger.read_text(encoding='utf-8'))
    if imported['contract'] != 'ACT-FIXED-ROM-1': raise ValueError('unknown snapshot contract')
    records = imported['files']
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
        'ledger': LEDGER,
        'ledger_sha256': sha(ledger),
        'numeric_cases': 1191, 'fault_scenarios': 7,
        'source_files_verified': len(expected_sources),
        'activation_cases': json.loads((root/'tests/activation_vectors/manifest.json').read_text())['counts'],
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
