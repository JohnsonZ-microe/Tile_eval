#!/usr/bin/env python3
"""Logical RRAM word model for the stored-word golden path (numeric_check.py).

Implements the stored layout contracts only: 1024 b words, class formats
(data_bus.md section 9.1), scale-first groups and virtual-expert records with a
bias tail (chip_arch.md section 6.2a), D sweeps and egress segments (data_bus.md
section 4.4), token records and X/XS flits (data_bus.md sections 5, 8.1) and EP
recipes (chip_arch.md section 5.6.2). Read latency is a fixed parameter; there
is no pin or SPI timing. Weight values must already be representable: image
conversion quality is out of scope.

Model conventions the specs do not state (numerically invisible, but the image
compiler, tile and host must share them):
  * element i of width w occupies word bits [i*w, (i+1)*w); bytes are little-endian;
  * GU/D column j of tile t is logical column t*C + j (tile-major), as in the
    egress offset rule; h index = t*C_I + j, the H flit order;
  * a scalar shared-gate header entry follows the TOPK routed entries; its id
    field is ignored (fixtures write 0xFFFE).
"""
import math
import struct
from fractions import Fraction

PORT_BITS = 1024
WORD_BYTES = PORT_BITS // 8
K_BLOCK = 32
INVALID_ID = 0xFFFF

# WFMT enum order and legal (WFMT, SFMT, SBLK) tuples: chip_arch.md section 5.6.1.
WFMT_ENUM = ('fp4', 'fp8', 'fp8-f32', 'fp8-bf16', 'int4', 'bf16')
SFMT_ENUM = ('ue8m0', 'bf16', 'fp32', 'none')
FORMATS = {   # name: (weight code, weight bits, scale format, scale bits, scale block k)
    'fp4': ('e2m1', 4, 'ue8m0', 8, 32),
    'fp8': ('e4m3', 8, 'ue8m0', 8, 32),
    'fp8-f32': ('e4m3', 8, 'fp32', 32, 128),
    'fp8-bf16': ('e4m3', 8, 'bf16', 16, 128),
    'int4': ('int4', 4, 'bf16', 16, 32),
    'bf16': ('bf16', 16, 'none', 0, None),
}


def cdiv(a, b):
    return -(-a // b)


def cols_per_word(fmt):
    return PORT_BITS // K_BLOCK // FORMATS[fmt][1]


def scale_entries_per_word(fmt):
    bits = FORMATS[fmt][3]
    return PORT_BITS // bits if bits else 0


def mode_fields(fmt):
    """WFMT[2:0], SFMT[4:3], SBLK_128[5] values of the class format/mode word."""
    _, _, sfmt, _, block = FORMATS[fmt]
    return WFMT_ENUM.index(fmt), SFMT_ENUM.index(sfmt), int(block == 128)


# ---- element codecs -------------------------------------------------------

def _f32_bits(x):
    return struct.unpack('<I', struct.pack('<f', x))[0]


def _bits_f32(b):
    return struct.unpack('<f', struct.pack('<I', b))[0]


def decode_e2m1(code):
    sign, exponent, mantissa = code >> 3, (code >> 1) & 3, code & 1
    value = mantissa * 0.5 if exponent == 0 else (1 + mantissa / 2) * 2.0 ** (exponent - 1)
    return -value if sign else value


def decode_e4m3(code):
    sign, exponent, mantissa = code >> 7, (code >> 3) & 15, code & 7
    if exponent == 15 and mantissa == 7:
        raise ValueError('E4M3 NaN code 0x%02x' % code)
    value = mantissa * 2.0 ** -9 if exponent == 0 else (1 + mantissa / 8) * 2.0 ** (exponent - 7)
    return -value if sign else value


def decode_int4(code):
    return float(code - 16 if code & 8 else code)


def decode_bf16(code):
    return _bits_f32(code << 16)


def decode_ue8m0(code):
    if code == 255:
        raise ValueError('UE8M0 NaN code')
    return 2.0 ** (code - 127)


DECODE = {'e2m1': decode_e2m1, 'e4m3': decode_e4m3, 'int4': decode_int4, 'bf16': decode_bf16,
          'ue8m0': decode_ue8m0, 'fp32': _bits_f32}
CODE_BITS = {'e2m1': 4, 'e4m3': 8, 'int4': 4, 'bf16': 16, 'ue8m0': 8, 'fp32': 32}


def encode(kind, value):
    """Exact encoder; a value that the format cannot represent is an error."""
    if kind == 'fp32':
        code = _f32_bits(value)
    elif kind == 'bf16':
        code = _f32_bits(value) >> 16
    elif kind == 'ue8m0':
        mantissa, exponent = math.frexp(value)
        code = exponent - 1 + 127 if mantissa == 0.5 else -1
    elif kind == 'int4':
        code = int(value) & 15 if value == int(value) and -8 <= value <= 7 else -1
    else:
        code = _code_table(kind).get((value, math.copysign(1, value)), -1)
    if code < 0 or (kind in ('bf16', 'fp32') and DECODE[kind](code) != value):
        raise ValueError('%r is not exactly representable as %s' % (value, kind))
    return code


_TABLES = {}


def _code_table(kind):
    if kind not in _TABLES:
        table = {}
        for code in range(1 << CODE_BITS[kind]):
            try:
                value = DECODE[kind](code)
            except ValueError:
                continue
            table.setdefault((value, math.copysign(1, value)), code)
        _TABLES[kind] = table
    return _TABLES[kind]


def get_field(word, index, bits):
    return (word >> (index * bits)) & ((1 << bits) - 1)


def put_fields(codes, bits):
    word = 0
    for index, code in enumerate(codes):
        assert 0 <= code < (1 << bits) and index * bits < PORT_BITS
        word |= code << (index * bits)
    return word


# ---- matrix stream: scale-first layout (chip_arch.md section 6.2a) --------

def sweep_widths(fmt, cols, phase):
    """D column sweeps (data_bus.md section 4.4); GU is one k-major sweep."""
    if phase == 'GU' or cols <= 80:
        return [cols]
    assert cols <= 128, 'H_COLS above 128 is outside the D sweep contract'
    first = 64 if FORMATS[fmt][4] == 128 else 80
    return [first, cols - first]


def matrix_stream(fmt, k, cols, phase):
    """Address-ordered items for one matrix of one tile.

    ('W', col0, kb, ncols): weight word for logical columns col0..col0+ncols-1
        (stored padding columns beyond `cols` are zero), k rows kb*32..kb*32+31.
    ('S', entries): scale word; entries[i] = (scale k block, column) or None (zero pad).
    """
    _, _, sfmt, _, block = FORMATS[fmt]
    cpw, epw = cols_per_word(fmt), scale_entries_per_word(fmt)
    kbs = cdiv(k, K_BLOCK)
    items = []
    sweeps, first_col = [], 0
    for width in sweep_widths(fmt, cols, phase):
        sweeps.append((first_col, cdiv(width, cpw) * cpw))
        first_col += width
    if block == 32:   # flatten {sweep, k block, column}, pack, emit each word lazily
        flat = [(kb, c0 + c) for c0, stored in sweeps for kb in range(kbs) for c in range(stored)]
        emitted = -1
        base = 0
        for c0, stored in sweeps:
            for kb in range(kbs):
                for word in range(stored // cpw):
                    first = base + kb * stored + word * cpw
                    needed = first // epw
                    assert (first + cpw - 1) // epw == needed, 'weight word straddles scale words'
                    while emitted < needed:
                        emitted += 1
                        entries = flat[emitted * epw:(emitted + 1) * epw]
                        items.append(('S', entries + [None] * (epw - len(entries))))
                    items.append(('W', c0 + word * cpw, kb, cpw))
            base += kbs * stored
    else:
        for c0, stored in sweeps:
            for kb in range(kbs):
                for word in range(stored // cpw):
                    if block == 128 and kb % 4 == 0 and (word * cpw) % epw == 0:
                        cols_in_set = range(word * cpw, min(word * cpw + epw, stored))
                        entries = [(kb // 4, c0 + c) for c in cols_in_set]
                        items.append(('S', entries + [None] * (epw - len(entries))))
                    items.append(('W', c0 + word * cpw, kb, cpw))
    return items


def pack_matrix(fmt, k, cols, phase, weights, scales):
    """weights[k][col] decoded values; scales[block][col] (None for bf16). Returns words."""
    wkind, wbits, skind, sbits, _ = FORMATS[fmt]
    words = []
    for item in matrix_stream(fmt, k, cols, phase):
        if item[0] == 'S':
            codes = [0 if e is None or e[1] >= cols else encode(skind, scales[e[0]][e[1]])
                     for e in item[1]]
            words.append(put_fields(codes, sbits))
        else:
            _, col0, kb, ncols = item
            codes = []
            for c in range(col0, col0 + ncols):          # columns increase next
                for r in range(kb * K_BLOCK, (kb + 1) * K_BLOCK):   # k increases inside a column
                    value = weights[r][c] if r < k and c < cols else 0.0
                    codes.append(encode(wkind, value))
            words.append(put_fields(codes, wbits))
    return words


# ---- bias tail ------------------------------------------------------------

def bias_words(c_i, h_cols):
    return cdiv(2 * (2 * c_i + h_cols), WORD_BYTES)


def pack_bias(gate, up, down):
    codes = [encode('bf16', v) for v in list(gate) + list(up) + list(down)]
    per_word = PORT_BITS // 16
    return [put_fields(codes[i:i + per_word], 16) for i in range(0, len(codes), per_word)]


def unpack_bias(words, c_i, h_cols):
    values = [decode_bf16(get_field(w, i, 16)) for w in words for i in range(PORT_BITS // 16)]
    return values[:c_i], values[c_i:2 * c_i], values[2 * c_i:2 * c_i + h_cols]


# ---- RRAM area and class region --------------------------------------------

class RramArea:
    """One area's logical read port: one word issue/cycle, data after `lat` cycles."""

    def __init__(self, lat=1):
        self.words, self.lat, self.reads, self.cycles = {}, lat, {}, 0

    def write(self, address, words):
        for offset, word in enumerate(words):
            assert 0 <= address + offset < (1 << 21) and address + offset not in self.words
            self.words[address + offset] = word

    def burst(self, address, count):
        """Issue `count` sequential reads; returns words in issue order."""
        pipe, out = [], []
        for cycle in range(count + self.lat):
            if cycle < count:
                pipe.append((cycle + self.lat, address + cycle))
            while pipe and pipe[0][0] == cycle:
                _, a = pipe.pop(0)
                self.reads[a] = self.reads.get(a, 0) + 1
                out.append(self.words.get(a, 0))
        self.cycles += count + self.lat
        return out


class ClassRegion:
    """Per-class geometry and addresses: record = GU, D, bias tail per virtual expert."""

    def __init__(self, fmt, hidden, inter_v, vsplit, n_local, tiles, rram_base=0, bias_en=False):
        self.fmt, self.hidden, self.inter_v, self.vsplit, self.n_local = fmt, hidden, inter_v, vsplit, n_local
        self.tiles, self.rram_base, self.bias_en = tiles, rram_base, bias_en
        self.h_cols, self.c_i = cdiv(hidden, tiles), cdiv(inter_v, tiles)
        self.gu_words = len(matrix_stream(fmt, hidden, 2 * self.c_i, 'GU'))
        self.d_words = len(matrix_stream(fmt, inter_v, self.h_cols, 'D'))
        self.bias_offset = self.gu_words + self.d_words
        self.bias_words = bias_words(self.c_i, self.h_cols) if bias_en else 0
        self.expert_stride = self.bias_offset + self.bias_words
        self.class_words = n_local * vsplit * self.expert_stride

    def base(self, local_expert, chunk):
        assert 0 <= local_expert < self.n_local and 0 <= chunk < self.vsplit
        return self.rram_base + (local_expert * self.vsplit + chunk) * self.expert_stride


def program_expert(areas, region, local_expert, chunk, gate, up, down, scales=None,
                   gate_bias=None, up_bias=None, down_bias=None):
    """Write one virtual expert. gate/up: [H][I_v]; down: [I_v][H] (k rows, columns).

    scales = (gate, up, down) scale tables, each [k block][logical column]; None for bf16.
    """
    r = region
    for t, area in enumerate(areas):
        cols = range(t * r.c_i, (t + 1) * r.c_i)
        gu = [[(gate[k][c] if c < r.inter_v else 0.0) for c in cols] +
              [(up[k][c] if c < r.inter_v else 0.0) for c in cols] for k in range(r.hidden)]
        gus = None if scales is None else [
            [g[c] if c < r.inter_v else 0.0 for c in cols] + [u[c] if c < r.inter_v else 0.0 for c in cols]
            for g, u in zip(scales[0], scales[1])]
        hc = range(t * r.h_cols, (t + 1) * r.h_cols)
        d = [[down[k][c] if c < r.hidden else 0.0 for c in hc] for k in range(r.inter_v)]
        ds = None if scales is None else [[row[c] if c < r.hidden else 0.0 for c in hc]
                                          for row in scales[2]]
        words = pack_matrix(r.fmt, r.hidden, 2 * r.c_i, 'GU', gu, gus)
        words += pack_matrix(r.fmt, r.inter_v, r.h_cols, 'D', d, ds)
        assert len(words) == r.bias_offset
        if r.bias_en:
            pick = lambda v, rng, n: [v[c] if v is not None and c < n else 0.0 for c in rng]
            tail = pack_bias(pick(gate_bias, cols, r.inter_v), pick(up_bias, cols, r.inter_v),
                             pick(down_bias, hc, r.hidden))
            words += tail + [0] * (r.bias_words - len(tail))
        area.write(r.base(local_expert, chunk), words)


def stream_project(area, address, fmt, k, cols, phase, act):
    """Tile MAC over the stored stream. act[k] = (E4M3 value, UE8M0 scale) per k.

    Per 32-k partial: exact sum of exact products, one RNE to FP32 (P5-2(b)), then activation scale and weight scale
    (UE8M0 pair = exponent add; BF16/FP32 scale multiplies after it, M18), then
    FP32 add into the column's final RF entry in stream order.
    """
    wkind, wbits, skind, sbits, block = FORMATS[fmt]
    items = matrix_stream(fmt, k, cols, phase)
    words = area.burst(address, len(items))
    retained, total = {}, [0.0] * cols
    padded = list(act) + [(0.0, 1.0)] * (cdiv(k, K_BLOCK) * K_BLOCK - len(act))
    for item, word in zip(items, words):
        if item[0] == 'S':
            for index, entry in enumerate(item[1]):
                if entry is not None:
                    retained[entry] = DECODE[skind](get_field(word, index, sbits))
            continue
        _, col0, kb, ncols = item
        for j in range(ncols):
            col = col0 + j
            weights = [DECODE[wkind](get_field(word, j * K_BLOCK + r, wbits)) for r in range(K_BLOCK)]
            partial = dot_exact(weights, [padded[kb * K_BLOCK + r][0] for r in range(K_BLOCK)])
            act_scale = padded[kb * K_BLOCK][1]
            if skind == 'ue8m0':
                partial = _fp32(partial * (act_scale * retained[(kb, col)]))
            else:
                partial = _fp32(partial * act_scale)
                if skind != 'none':
                    partial = _fp32(partial * retained[(kb // (block // K_BLOCK), col)])
            if col < cols:
                total[col] = _fp32(total[col] + partial)
    return total


def _fp32(x):
    return struct.unpack('<f', struct.pack('<f', x))[0]


def fp32_rne(value):
    """Round an exact rational (Fraction/int/float) once to binary32, RNE, subnormals kept, overflow -> inf."""
    value = Fraction(value)
    if value == 0:
        return 0.0
    sign = -1.0 if value < 0 else 1.0
    n, d = abs(value.numerator), value.denominator
    e = n.bit_length() - d.bit_length()          # floor(log2(|value|)) is e or e - 1
    if (n << max(0, -e)) < (d << max(0, e)):
        e -= 1
    e = max(e, -126)                              # subnormal range shares the 2^-149 quantum
    num, den = n << max(0, 23 - e), d << max(0, e - 23)
    q, r = divmod(num, den)
    if 2 * r > den or (2 * r == den and q & 1):
        q += 1
    result = math.ldexp(q, e - 23)
    if result > FP32_MAX:
        return sign * math.inf
    return sign * result


FP32_MAX = math.ldexp(2 ** 24 - 1, 104)


def dot_exact(weights, acts):
    """P5-2(b): exact sum of the exact products w*a, then one RNE to FP32 (order-independent)."""
    return fp32_rne(sum((Fraction(w) * Fraction(a) for w, a in zip(weights, acts)), Fraction(0)))


# ---- token record and X/XS flits (data_bus.md sections 5, 8.1) -------------

def header_bytes(entry_count):
    return 32 * max(1, cdiv(4 * entry_count, 32))


def pack_record(x_codes, scale_codes, entries, entry_count):
    """x FP8 codes, UE8M0 codes, ranked [(id, BF16 weight)]; unused entries id 0xFFFF, weight 0."""
    hb = header_bytes(entry_count)
    header = b''.join(struct.pack('<HH', i, encode('bf16', w)) for i, w in entries)
    header += struct.pack('<HH', INVALID_ID, 0) * (hb // 4 - len(entries))
    return bytes(x_codes) + bytes(scale_codes) + header


def unpack_record(buf, hidden, entry_count):
    kb = cdiv(hidden, K_BLOCK)
    assert len(buf) == hidden + kb + header_bytes(entry_count)
    entries = [struct.unpack_from('<HH', buf, hidden + kb + 4 * n) for n in range(header_bytes(entry_count) // 4)]
    valid = [(i, decode_bf16(w)) for i, w in entries if i != INVALID_ID]
    assert all(i == INVALID_ID and w == 0 for i, w in entries[len(valid):]), 'non-zero unused entry'
    return list(buf[:hidden]), list(buf[hidden:hidden + kb]), valid


def bus_flits(records, hidden):
    """Per-pass X/XS order: for each group g, XS(g) for every lane, then X idx-major, lane-minor."""
    kb, x_flits = cdiv(hidden, K_BLOCK), cdiv(hidden, 64)
    flits = []
    for g in range(cdiv(kb, 64)):
        for lane, rec in enumerate(records):
            payload = rec[hidden + 64 * g:hidden + min(64 * (g + 1), kb)]
            flits.append(('XS', g, lane, payload + bytes(64 - len(payload))))
        for idx in range(32 * g, min(32 * g + 32, x_flits)):
            for lane, rec in enumerate(records):
                payload = rec[64 * idx:min(64 * (idx + 1), hidden)]
                flits.append(('X', idx, lane, payload + bytes(64 - len(payload))))
    return flits


def tile_unpack(flits, hidden, lanes):
    """Tile side: keep logical H bytes only; returns per-lane [(E4M3 value, UE8M0 scale)]."""
    x = [bytearray() for _ in range(lanes)]
    s = [bytearray() for _ in range(lanes)]
    for kind, _, lane, payload in flits:
        (x if kind == 'X' else s)[lane].extend(payload)
    assert all(len(x[l]) >= hidden and len(s[l]) >= cdiv(hidden, K_BLOCK) for l in range(lanes))
    return [[(decode_e4m3(x[l][i]), decode_ue8m0(s[l][i // K_BLOCK])) for i in range(hidden)]
            for l in range(lanes)]


# ---- EP recipes (chip_arch.md section 5.6.2) --------------------------------

class EpMap:
    def __init__(self, recipes, n_global):
        assert len(recipes) <= 64, 'MAX_RECIPES'
        seen = set()
        for _, first, count, gstride, _, _, lstride, flags in recipes:
            assert flags == 0 and count >= 1
            for stride in (gstride, lstride):
                assert stride > 0 and stride & (stride - 1) == 0, 'strides are powers of two (M23)'
            ids = {first + j * gstride for j in range(count)}
            assert not ids & seen, 'recipes overlap'
            seen |= ids
        assert seen == set(range(n_global)) and 1 <= n_global <= 1024, 'recipes must cover [0,N_GLOBAL)'
        self.recipes, self.n_global = recipes, n_global

    def lookup(self, gid):
        assert 0 <= gid < self.n_global
        hits = []
        for _, first, count, gstride, owner, lfirst, lstride, _ in self.recipes:
            delta, shift = gid - first, gstride.bit_length() - 1
            if delta >= 0 and delta & (gstride - 1) == 0 and (delta >> shift) < count:
                hits.append((owner, lfirst + ((delta >> shift) << (lstride.bit_length() - 1))))
        if len(hits) != 1:
            raise ValueError('EP lookup fault: %d matches for id %d' % (len(hits), gid))
        return hits[0]


def ep_dispatch(entries, epmap, chip, topk, shared_gate_en):
    """Hub filtering of one ranked record. Returns (local routed [(local id, w)], shared weight or None).

    M14: shared work runs on the owner of the rank-0 routed id. The scalar gate
    entry (index TOPK when SHARED_GATE_EN) supplies the shared lane weight; else 1.
    """
    routed = entries[:topk]
    gate = entries[topk][1] if shared_gate_en else 1.0
    local = [(epmap.lookup(gid)[1], w) for gid, w in routed if epmap.lookup(gid)[0] == chip]
    owns_shared = bool(routed) and epmap.lookup(routed[0][0])[0] == chip
    if not local and not owns_shared:
        raise ValueError('record has neither local routed work nor owned shared work')
    return local, (gate if owns_shared else None)


# ---- egress segments (data_bus.md section 4.4) -----------------------------

def egress_segments(h_cols, elem_bytes):
    width = min(10240 // (64 * elem_bytes), 288 // elem_bytes)
    return [(j * width, min((j + 1) * width, h_cols)) for j in range(cdiv(h_cols, width))]


def egress_offset(tile, h_cols, col_start, elem_bytes):
    return elem_bytes * (tile * h_cols + col_start)
