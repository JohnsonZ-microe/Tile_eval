"""Sparse nonzero full-Tile GU cases with an independent scalar oracle."""
import argparse
import importlib.util
import json
from pathlib import Path
import struct
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from model.gu_export import encode
spec = importlib.util.spec_from_file_location('old_gu_vectors', str(ROOT/'baseline/Tile_eval/rev4/model/vectors.py'))
v = importlib.util.module_from_spec(spec); spec.loader.exec_module(v)


def bits(x): return struct.unpack('<I', struct.pack('<f', x))[0]
def value(x): return struct.unpack('<f', struct.pack('<I', x))[0]


def generate(out):
    out.mkdir(parents=True, exist_ok=True)
    image = {}; lines = []; expect = []; cases = []
    for fmt in (2, 5):
        base = 64 if fmt == 2 else 4096
        ref = v.TileRef(image, fmt)
        offset = 0
        for kb in range(160):
            if ref.sw and kb % ref.period == 0:
                for swi in range(ref.sw):
                    word = 0
                    for j in range(32):
                        col = 32*swi+j
                        if col < 72: word |= (0x3f800001 + col*0x101) << (32*j)
                    image[base+offset] = word; offset += 1
            for group in range(ref.ng_gu):
                word = 0
                for local in range(ref.ncols):
                    col = group*ref.ncols+local
                    if kb == 0 and col >= 36:
                        width = 8 if fmt == 2 else 16
                        codes = (0x38, 0x38) if fmt == 2 else (0x3f80, 0x3f80+col-36)
                        for j, code in enumerate(codes): word |= code << (width*(local*32+j))
                image[base+offset] = word; offset += 1
        for nt in range(1, 5):
            tag = 10*fmt+nt; ctx = nt % 2
            for i, word in enumerate(v.make_ctx_words(fmt, base, False)):
                lines.append(v.ctrl_line(0, 1, 0x100+ctx*0x80+4*i, word))
            lines.append(v.ctrl_line(0, 1, 0x140+ctx*0x80, 4))
            cmd = v.cmd_payload(0, nt, base, 0, 0, [0]*4, [bits(1)]*4, tag) | (ctx << 11)
            lines.append(v.dn_line('CMD', tag, 0, 0, cmd))
            first_codes = [0x38, 0x40, 0x30, 0xb8]
            first_values = [1., 2., .5, -1.]
            for grp in range(3):
                for lane in range(nt): lines.append(v.dn_line('XS', tag, lane, grp, int.from_bytes(bytes([127]*64), 'little')))
                for j in range(16 if grp == 2 else 32):
                    for lane in range(nt):
                        x = (first_codes[lane] | (1 << 8)) if grp == 0 and j == 0 else 0
                        lines.append(v.dn_line('X', tag, lane, 32*grp+j, x))
            snapshot = []
            for lane in range(nt):
                row = []
                for col in range(36):
                    if fmt == 2:
                        # Exact dot32, activation scale 1; one FP32 weight-scale multiply.
                        y = (first_values[lane]+1/512)*value(0x3f800001+(col+36)*0x101)
                    else:
                        y = first_values[lane]+(1+col/128)/512
                    row.append(bits(y))
                snapshot.append(row)
            expect.extend(encode(snapshot, tag))
            lines.append('W %d' % (len(cases)+1))
            cases.append(dict(fmt=fmt, n_tok=nt, tag=tag, ctx=ctx, phits=9*nt))
    lines = [('F %08x %s' % (int(s.split()[1]), s.split()[3])) if s.startswith('D ') else s for s in lines]
    (out/'flits.txt').write_text('\n'.join(lines)+'\n', encoding='ascii')
    (out/'expect.txt').write_text('\n'.join('%06x %032x' % b for b in expect)+'\n', encoding='ascii')
    (out/'rram.hex').write_text('\n'.join('%08x %0256x' % (a, image[a]) for a in sorted(image))+'\n', encoding='ascii')
    (out/'manifest.json').write_text(json.dumps(dict(cases=cases, phits=len(expect),
        non_bf16_values=True, oracle='independent sparse scalar arithmetic; no DUT ACT or PE reference'), indent=2)+'\n')
    print('GU raw vectors: %d cases, %d phits' % (len(cases), len(expect)))


if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('--outdir', type=Path, required=True)
    generate(p.parse_args().outdir)
