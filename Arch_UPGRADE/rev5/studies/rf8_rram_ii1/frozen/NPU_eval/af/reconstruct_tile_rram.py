"""Diagnostic-only seed reconstruction; NEVER proof of an original run image.

Replay the vector generator RNG consumption while omitting arithmetic, which
does not consume random numbers. Save only RRAM, never fabricated expectations.
"""
import argparse
import hashlib
import json
import random
import sys
from pathlib import Path


def reconstruct(seed, suite):
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root/'Tile_eval/rev4/model'))
    import vectors
    rng = random.Random(seed)
    image = {}
    scenario = 0
    formats, tokens = vectors.scenario_matrix(suite)
    for fmt in formats:
        for ntok in tokens:
            base = 64+scenario*8192
            bias = scenario%2 == 0
            ref = vectors.TileRef(image, fmt, bias)
            vectors.make_stream(rng, ref, base, 160, ref.ng_gu, 72)
            vectors.make_stream(rng, ref, base+ref.gu_words, 72, ref.ng_d, 80)
            if bias: vectors.make_bias_tail(rng, image, base+ref.gu_words+ref.d_words)
            for _ in range(4): rng.randrange(0,1 << 20)
            for group in range(3):
                for _ in range(ntok*64): rng.randrange(120,135)
                for _ in range((16 if group == 2 else 32)*ntok*64): rng.randrange(1,247)
            for _ in range(ntok*(72*32-36)):
                rng.choice([0x0000,0x3f80,0x4000,0x4048,0xbf80,0x4120,0x38d1,0x42f6])
            scenario += 1
    return image


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--seed', type=int, default=817)
    p.add_argument('--suite', choices=['smoke','legacy','full'], default='full')
    a = p.parse_args()
    if a.out.exists(): raise ValueError('output must be new')
    image = reconstruct(a.seed,a.suite)
    a.out.mkdir(parents=True)
    data = ''.join('%08x %0256x\n' % (k,image[k]) for k in sorted(image)).encode()
    (a.out/'rram.hex').write_bytes(data)
    root = Path(__file__).resolve().parents[2]
    sources = [Path(__file__),root/'Tile_eval/rev4/model/vectors.py']
    (a.out/'provenance.json').write_text(json.dumps(dict(provenance='reconstructed',seed=a.seed,suite=a.suite,
        bound_to_original_run=False,rram_sha256=hashlib.sha256(data).hexdigest(),
        sources={str(f.relative_to(root)):hashlib.sha256(f.read_bytes()).hexdigest() for f in sources}),indent=2))
    print(json.dumps(dict(words=len(image),out=str(a.out))))


if __name__ == '__main__': main()
