"""Select one full-size scenario using the frozen generator, without editing it."""
import argparse
import importlib.util
import json
from pathlib import Path
import random
from unittest.mock import patch


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--repo', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--format-id', type=int, required=True, choices=range(6))
    p.add_argument('--tokens', type=int, required=True, choices=range(1, 5))
    p.add_argument('--seed', type=int, default=817)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=False)
    spec = importlib.util.spec_from_file_location('gu_frozen_vectors', a.repo/'rev4/model/vectors.py')
    vectors = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vectors)
    # Only select the scenario matrix. Full K, N, math and checker stay frozen.
    with patch.object(vectors, 'scenario_matrix', return_value=((a.format_id,), (a.tokens,))):
        stats = vectors.build_scenarios(random.Random(a.seed), a.out, 'full')
    ref = vectors.TileRef({}, a.format_id, True)
    stats.update(format_id=a.format_id, tokens=a.tokens, seed=a.seed, bias_enabled=True,
                 k=5120, k_blocks=160, gate_columns=36, up_columns=36,
                 pe_transactions=160*ref.ng_gu, rram_reads=ref.gu_words+len(ref.gu_tail),
                 expected_hup_beats=(36*a.tokens+7)//8,
                 stimulus='synthetic regression; not workload-representative model tensors')
    (a.out/'scenario.json').write_text(json.dumps(stats, indent=2)+'\n')
    print(json.dumps(stats))


if __name__ == '__main__':
    main()
