"""ACT contract oracle. Exact rational FP32 primitives; no DUT ROM reads.

The nonlinear inputs are BF16. Their functions are evaluated independently
using libm, then rounded once to FP32. ROM generation additionally checks
100-digit mpmath evaluations. Compatible with Python 3.6 frozen replay.
"""
from pathlib import Path
from fractions import Fraction
from functools import lru_cache
import importlib.util
import math
import struct
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('act_frozen_scalar',str(ROOT/'baseline/Tile_eval/model/reference.py'))
scalar=importlib.util.module_from_spec(spec); spec.loader.exec_module(scalar)
fp_add,fp_mul,fp_value,round_fp32=scalar.fp_add,scalar.fp_mul,scalar.fp_value,scalar.round_fp32
NAN=0x7fc00000; INF=0x7f800000

def bits(x):
    try: return struct.unpack('>I',struct.pack('>f',x))[0]
    except OverflowError: return INF|(0x80000000 if x<0 else 0)
def value(x): return struct.unpack('>f',struct.pack('>I',x))[0]
def bf16(x):
    if x&0x7fffffff>INF: return (x>>16&0x8000)|0x7fc0
    return ((x+0x7fff+((x>>16)&1))&0xffffffff)>>16

def fp_div(a,b):
    av,bv=fp_value(a),fp_value(b); sign=(a^b)&0x80000000
    if av=='nan' or bv=='nan' or (av==0 and bv==0) or (isinstance(av,str) and isinstance(bv,str)): return NAN
    if bv==0 or isinstance(av,str): return sign|INF
    if av==0 or isinstance(bv,str): return sign
    return round_fp32(av/bv,negative_zero=bool(sign))

@lru_cache(maxsize=65536)
def sigmoid(code):
    x=value(code<<16)
    if math.isnan(x): return NAN
    if x>=0: y=1.0/(1.0+math.exp(-x))
    else:
        e=math.exp(x); y=e/(1.0+e)
    return bits(y)

@lru_cache(maxsize=65536)
def tanh(code):
    x=value(code<<16)
    return NAN if math.isnan(x) else bits(math.tanh(x))

def clamp(x,lo,hi):
    xv=value(x)
    if math.isnan(xv): return x
    if xv<value(lo): return lo
    if xv>value(hi): return hi
    return x

def legal(c):
    return len(c)==8 and all(math.isfinite(value(c[k])) for k in (0,5,6,7)) and \
        all(not math.isnan(value(c[k])) for k in (1,2,3,4)) and \
        value(c[6])>=0 and value(c[7])>=0 and value(c[1])<=value(c[2]) and value(c[3])<=value(c[4])

def soft(x,beta):
    return x if beta&0x7fffffff==0 else fp_mul(beta,tanh(bf16(fp_div(x,beta))))

def activation(g,u,w,c,gb=0,ub=0):
    if not legal(c): raise ValueError('illegal ACT parameters')
    qg=clamp(bf16(fp_add(g,gb<<16))<<16,c[1],c[2])
    qu=clamp(bf16(fp_add(u,ub<<16))<<16,c[3],c[4])
    a=fp_mul(soft(qg,c[6]),sigmoid(bf16(fp_mul(c[0],qg))))
    b=soft(qu,c[7])
    if c[5]&0x7fffffff: b=fp_add(b,c[5])
    return bf16(fp_mul(fp_mul(a,b),w))

PRESETS={
 'clamp10':(bits(1),0xff800000,bits(10),bits(-10),bits(10),0,0,0),
 'swiglu':(bits(1),0xff800000,INF,0xff800000,INF,0,0,0),
 'oai':(bits(1.702),0xff800000,bits(7),bits(-7),bits(7),bits(1),0,0),
 'situ':(bits(1),0xff800000,INF,0xff800000,INF,0,bits(4),bits(25)),
}

def configurations(seed=817):
    import random
    rng=random.Random(seed)
    rows=list(PRESETS.items())
    for k in range(16):
        c=(bits((-1.5,0,0.5,1.702)[k%4]),bits(-2.123),bits(3.14159),
           bits(-4.321),bits(5.4321),bits(rng.uniform(-2,2)),
           (0,bits(0.00001),bits(3),1)[k%4],(bits(25),0,bits(0.25),bits(11))[k%4])
        if k==15: c=(0x80000000,)+c[1:5]+(0x80000000,0x80000000,0x80000000)
        rows.append(('custom%d'%k,c))
    return rows
