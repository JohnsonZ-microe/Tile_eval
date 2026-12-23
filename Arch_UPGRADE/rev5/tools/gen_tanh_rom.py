"""Generate/check the fixed 8 KiB positive-domain tanh ROM."""
from pathlib import Path
from fractions import Fraction
import sys,math,json,hashlib,argparse
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from model.activation import tanh,value,round_fp32

def table():
    import mpmath as mp
    mp.mp.dps=100
    words=[]
    for code in range(0x3980,0x4180):
        y=mp.tanh(mp.mpf(value(code<<16)))
        _,m,e,_=y._mpf_
        exact=Fraction(int(m))*(Fraction(2)**int(e))
        word=round_fp32(exact)
        assert word==tanh(code),hex(code)
        words.append(word)
    return words

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--check',action='store_true');a=ap.parse_args()
    text=''.join('%08x\n'%x for x in table())
    path=ROOT/'rtl/pe5_tanh_rom.hex'
    info={'contract':'ACT-FIXED-ROM-1','entries':2048,'width_bits':32,'first_bf16':'3980','last_bf16':'417f',
          'reference_decimal_digits':100,'logical_bytes_per_copy':8192,'tile_copies':8,
          'sha256':hashlib.sha256(text.encode('ascii')).hexdigest()}
    meta=ROOT/'docs/tanh-rom.json';mt=json.dumps(info,indent=2)+'\n'
    if a.check:
        assert path.read_text()==text,'stale tanh ROM'
        assert meta.read_text()==mt,'stale tanh ROM metadata'
    else:
        path.write_bytes(text.encode('ascii'));meta.write_bytes(mt.encode('ascii'))
    print(json.dumps(info))
if __name__=='__main__':main()
