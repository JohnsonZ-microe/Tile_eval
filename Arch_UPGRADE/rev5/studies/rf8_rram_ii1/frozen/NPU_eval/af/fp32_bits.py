"""Exact integer dyadic FP32 arithmetic with one ties-to-even rounding.

No host floating point, Fraction or imported Tile oracle is used here.
These are value functions; callers must model pipeline timing separately.
"""
from config_replay import uint
from y_drain_payload import fp32_to_bf16

NAN=0x7fc00000
INF=0x7f800000
SIGN=0x80000000


def _decode(bits):
    uint(bits,32)
    exponent=(bits>>23)&255;fraction=bits&0x7fffff
    kind='nan' if exponent==255 and fraction else 'inf' if exponent==255 else 'finite'
    significand=fraction if exponent==0 else (1<<23)|fraction
    return kind,bits>>31,significand,-149 if exponent==0 else exponent-150


def _round_shift(integer,shift):
    if shift<=0:return integer<<(-shift)
    quotient,remainder=divmod(integer,1<<shift)
    half=1<<(shift-1)
    return quotient+int(remainder>half or (remainder==half and quotient&1))


def _pack(magnitude,power,negative):
    sign=SIGN if negative else 0
    if magnitude==0:return sign
    top=magnitude.bit_length()-1+power
    quantum=max(-149,top-23)
    rounded=_round_shift(magnitude,quantum-power)
    if rounded==0:return sign
    if rounded>=1<<24:
        rounded>>=1;quantum+=1
    if quantum==-149 and rounded<1<<23:return sign|rounded
    exponent=quantum+150
    if exponent>=255:return sign|INF
    return sign|(exponent<<23)|(rounded-(1<<23))


def add(a,b):
    ka,sa,ma,ea=_decode(a);kb,sb,mb,eb=_decode(b)
    if ka=='nan' or kb=='nan':return NAN
    if ka=='inf' or kb=='inf':
        if ka==kb=='inf' and sa!=sb:return NAN
        return a if ka=='inf' else b
    power=min(ea,eb)
    total=((-ma if sa else ma)<<(ea-power))+((-mb if sb else mb)<<(eb-power))
    return _pack(abs(total),power,total<0 or (total==0 and sa and sb))


def multiply(a,b):
    ka,sa,ma,ea=_decode(a);kb,sb,mb,eb=_decode(b)
    if ka=='nan' or kb=='nan':return NAN
    if ka=='inf' or kb=='inf':
        if (ka=='finite' and ma==0) or (kb=='finite' and mb==0):return NAN
        return ((sa^sb)<<31)|INF
    return _pack(ma*mb,ea+eb,sa^sb)


def commit_word(d,weight,bias_bf16,old,valid_snapshot,bias_enabled):
    """Actual Y chain: d + weight*bias, BF16 cast, then FP32 Y add.

    d is already weighted upstream. Bias-disabled hardware still multiplies
    weight by +0; this matters for infinity/NaN inputs.
    """
    uint(bias_bf16,16);uint(old,32)
    weighted_bias=multiply(weight,bias_bf16<<16 if bias_enabled else 0)
    term=fp32_to_bf16(add(d,weighted_bias))<<16
    return add(old if valid_snapshot else 0,term)
