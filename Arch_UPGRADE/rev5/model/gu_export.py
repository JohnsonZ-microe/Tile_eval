"""GU-RAW-FP32-1 bit transport and K-split assembly; no new FP32 MAC.

The matrix engine keeps its existing input/weight formats and dot32 rounding.
This module starts at the FP32 PE snapshot, not at official model weights.
"""
import math
import struct

MODE_RAW_FP32 = 4
H_FP32_BIT = 20
K_GU = 5120
LOCAL_N = 36
CHIP_N = LOCAL_N * 64


def validate_raw_command(n_tok, phase=0, bias=False, weights=None, mode=4):
    if type(n_tok) is not int or not 1 <= n_tok <= 4:
        raise ValueError('n_tok must be 1..4')
    if mode != MODE_RAW_FP32 or phase != 0 or bias:
        raise ValueError('raw GU requires mode=4, GU phase and BIAS_EN=0')
    if weights is not None and (len(weights) < n_tok or
            any(w != 0x3f800000 for w in weights[:n_tok])):
        raise ValueError('raw GU requires unity route weights')


def encode(snapshot, tag, source=16):
    """snapshot[token][up column], token-major, 4 FP32 values per phit."""
    validate_raw_command(len(snapshot))
    if type(tag) is not int or not 0 <= tag < 256 or not 0 <= source < 128:
        raise ValueError('bad packet identity')
    if any(len(row) != LOCAL_N for row in snapshot):
        raise ValueError('each token must have 36 UP columns')
    flat = [x for row in snapshot for x in row]
    if any(type(x) is not int or not 0 <= x <= 0xffffffff for x in flat):
        raise ValueError('snapshot values must be uint32 bit patterns')
    beats = []
    for offset in range(0, len(flat), 4):
        last = offset + 4 == len(flat)
        sideband = (1 << H_FP32_BIT) | (int(last) << 17) | (tag << 9) | (source << 2)
        beats.append((sideband, sum(x << (32*j) for j, x in enumerate(flat[offset:offset+4]))))
    return beats


def decode(beats, n_tok, tag, source=16):
    validate_raw_command(n_tok)
    expected = encode([[0]*LOCAL_N for _ in range(n_tok)], tag, source)
    if len(beats) != len(expected):
        raise ValueError('wrong raw packet length')
    flat = []
    for (sb, payload), (want, _) in zip(beats, expected):
        if sb != want or type(payload) is not int or not 0 <= payload < (1 << 128):
            raise ValueError('wrong raw format, identity, last or payload')
        flat.extend((payload >> (32*j)) & 0xffffffff for j in range(4))
    return [flat[i*LOCAL_N:(i+1)*LOCAL_N] for i in range(n_tok)]


def _value(bits):
    return struct.unpack('<f', struct.pack('<I', bits))[0]


def _add(a, b):
    try:
        bits = struct.unpack('<I', struct.pack('<f', _value(a) + _value(b)))[0]
    except OverflowError:
        raise ValueError('FP32 intermediate overflow')
    if not math.isfinite(_value(bits)):
        raise ValueError('FP32 intermediate must be finite')
    return bits


def assemble(partials, out_dtype='BF16'):
    """Ordered FP32 adds, then one final BF16 RNE if requested.

    The selected partition merges on A after GU export. This function is a
    numerical oracle, not a GPU timing model or a new on-Tile accumulator.
    Existing F vector ADD can express the arithmetic but is not assumed here.
    """
    if out_dtype not in ('FP32', 'BF16') or not partials or not partials[0]:
        raise ValueError('empty partials or bad output type')
    n = len(partials[0])
    if any(len(row) != n for row in partials):
        raise ValueError('partial lengths differ')
    if any(type(x) is not int or not 0 <= x <= 0xffffffff or not math.isfinite(_value(x))
           for row in partials for x in row):
        raise ValueError('partials must be finite FP32 bit patterns')
    total = list(partials[0])
    for row in partials[1:]:
        total = [_add(a, b) for a, b in zip(total, row)]
    if out_dtype == 'FP32':
        return total
    result = [((x + 0x7fff + ((x >> 16) & 1)) >> 16) & 0xffff for x in total]
    if any((x & 0x7f80) == 0x7f80 for x in result):
        raise ValueError('BF16 output overflow')
    return result


def mapping(k, n):
    """Physical GU padding is explicit; model dimensions are not changed."""
    if type(k) is not int or type(n) is not int or k <= 0 or n <= 0:
        raise ValueError('positive integer K/N required')
    ks = [(i, min(K_GU, k-i)) for i in range(0, k, K_GU)]
    ns = [(i, min(CHIP_N, n-i)) for i in range(0, n, CHIP_N)]
    commands = len(ks)*len(ns)
    return dict(k_chunks=ks, n_segments=ns, chip_commands=commands,
                physical_k=K_GU, physical_n=CHIP_N,
                raw_payload_bytes=commands*CHIP_N*4,
                raw_phits=commands*64*9,
                raw_wire_bits=commands*64*9*(128+24),
                useful_partial_bytes=len(ks)*n*4,
                output_bytes=n*2,
                accumulator='A-side ordered FP32 ADD after host/protocol transfer',
                numerical_equivalence='ordered FP32 block sums; not monolithic dot-order equivalence')
