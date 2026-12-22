"""Rev5 executable functional model; no cycle/PPA qualification.

Two physical y banks per Tile, streaming GPU residual, RAW_FP32 RRAM
parameters and 64-Tile statistics. All bank operations are serialized under
an exclusive vector lease. NumPy arithmetic is a prototype reference, not
a claim of bit identity to an unselected hardware rsqrt or GPU kernel.
"""
from dataclasses import dataclass
import math
import numpy as np

STEP, RMSNORM, LAYERNORM, ADD = 1, 2, 3, 4
TILES, BANK_ELEMENTS, ROW = 64, 5120, 8


def convert(x, dtype):
    a = np.asarray(x, dtype=np.float32).copy()
    if dtype == 'BF16':
        u = a.view(np.uint32)
        nan = ((u & 0x7f800000) == 0x7f800000) & ((u & 0x007fffff) != 0)
        sign = u & 0x80000000
        u[:] = (u + np.uint32(0x7fff) + ((u >> 16) & 1)) & np.uint32(0xffff0000)
        u[nan] = sign[nan] | np.uint32(0x7fc00000)
    elif dtype != 'FP32':
        raise ValueError('unsupported dtype')
    return a


def sum32(values):
    # Fixed adjacent-pair tree, independent of packet arrival order.
    a = [np.float32(x) for x in values]
    if not a:
        return np.float32(0)
    while len(a) > 1:
        a = [np.float32(a[i] + a[i+1]) if i+1 < len(a) else a[i]
             for i in range(0, len(a), 2)]
    return a[0]


def geometry(d):
    if not isinstance(d, int) or d < 1:
        raise ValueError('D must be a positive integer')
    width = (d + TILES - 1) // TILES
    if ((width + ROW - 1) // ROW) * ROW > BANK_ELEMENTS:
        raise ValueError('y-bank capacity exceeded')
    return width, [max(0, min(width, d - t * width)) for t in range(TILES)]


@dataclass(frozen=True)
class Identity:
    operation: int
    token: int
    group: int
    epoch: int


class RramParameters:
    """Each physical area stores complete 128-B words of 32 FP32 values.

    The test image owns a separate, bounded parameter partition. Integrating
    this partition with FFN weights requires a combined placement manifest.
    """
    def __init__(self, words_per_area=4096):
        self.limit = words_per_area
        self.words = [[] for _ in range(TILES)]
        self.entries = {}
        self.read_log = []

    def program(self, name, gamma, beta=None):
        g = np.asarray(gamma, dtype=np.float32)
        if g.ndim != 1 or not np.isfinite(g).all() or name in self.entries:
            raise ValueError('invalid or duplicate parameter image')
        d = int(g.size)
        width, counts = geometry(d)
        b = None if beta is None else np.asarray(beta, dtype=np.float32)
        if b is not None and (b.shape != g.shape or not np.isfinite(b).all()):
            raise ValueError('invalid beta')
        nw = (width + 31) // 32
        # Preflight all areas before mutating any image.
        if any(len(w) + nw * (1 + (b is not None)) > self.limit for w in self.words):
            raise ValueError('RRAM parameter partition full')
        entry = {'D': d, 'counts': counts, 'gamma': [], 'beta': []}
        for kind, values in (('gamma', g), ('beta', b)):
            if values is None:
                continue
            for t, n in enumerate(counts):
                base = len(self.words[t])
                padded = np.zeros(nw * 32, dtype='<f4')
                padded[:n] = values[t * width:t * width + n]
                for j in range(nw):
                    self.words[t].append(padded[32*j:32*(j+1)].tobytes())
                entry[kind].append((base, nw))
        self.entries[name] = entry

    def read(self, name, kind, tile, d):
        if name not in self.entries or self.entries[name]['D'] != d:
            raise ValueError('parameter identity or shape mismatch')
        e = self.entries[name]
        if not e[kind]:
            if kind == 'beta':
                return np.zeros(e['counts'][tile], dtype=np.float32)
            raise ValueError('missing gamma')
        base, nw = e[kind][tile]
        data = []
        for i in range(nw):
            self.read_log.append((name, kind, tile, base+i, 128, 'RAW_FP32'))
            data.append(np.frombuffer(self.words[tile][base+i], dtype='<f4'))
        return np.concatenate(data)[:e['counts'][tile]].copy()


class Upgrade:
    """One vector transaction at a time. Host batch/group loops use new IDs.

    Both banks are leased before input loading. A=0 holds the main branch;
    incoming residual never occupies a full bank. Fused FP32 sum stays in
    B=1 through output generation into A. Release is explicit.
    """
    def __init__(self, params=None):
        self.params = params or RramParameters()
        self.banks = np.full((TILES, 2, BANK_ELEMENTS), np.nan, dtype=np.float32)
        self.owner = None
        self.epoch = 0
        self.ready = False
        self.trace = []
        self.main_fifo_elements = ROW
        self.residual_fifo_elements = ROW  # 32 B per Tile after widening

    def reset(self):
        # SRAM is deliberately retained; only ownership becomes invalid.
        self.owner = None
        self.ready = False
        self.epoch += 1

    def release(self, identity):
        self._identity(identity)
        self.owner = None
        self.ready = False

    def _identity(self, identity):
        if self.owner != identity or identity.epoch != self.epoch:
            raise ValueError('stale or mismatched operation/token/group/epoch')

    def _bank_event(self, event, t, bank, offset, n):
        if n < 1 or n > ROW or offset < 0 or offset + n > BANK_ELEMENTS:
            raise ValueError('invalid bank row access')
        self.trace.append((event, t, bank, offset, n))

    @np.errstate(over='raise', invalid='raise', divide='raise', under='ignore')
    def execute(self, opcode, main, *, identity, residual=None,
                main_dtype='BF16', residual_dtype='BF16', out_dtype='BF16',
                parameter=None, epsilon=1e-6, aggregated=True,
                residual_identity=None, compute_quiescent=True):
        if self.owner is not None or not compute_quiescent:
            raise RuntimeError('both y banks must be available; STEP fenced')
        if identity.epoch != self.epoch or not aggregated:
            raise ValueError('stale epoch or incomplete expert aggregation')
        if opcode not in (RMSNORM, LAYERNORM, ADD):
            raise ValueError('unsupported vector opcode; STEP stays legacy')
        a = convert(main, main_dtype)
        if a.ndim != 1 or not np.isfinite(a).all():
            raise ValueError('prototype supports finite vectors only')
        d = int(a.size)
        width, counts = geometry(d)
        convert([0], out_dtype)
        if opcode == ADD and residual is None:
            raise ValueError('ADD requires GPU residual')
        r = None if residual is None else convert(residual, residual_dtype)
        if r is not None and (r.shape != a.shape or not np.isfinite(r).all()):
            raise ValueError('residual shape/value mismatch')
        if residual_identity is not None and residual_identity != identity:
            raise ValueError('residual packet identity mismatch')
        if opcode != ADD:
            if not math.isfinite(epsilon) or epsilon <= 0:
                raise ValueError('invalid epsilon')
            e = self.params.entries.get(parameter)
            if e is None or e['D'] != d:
                raise ValueError('missing/mismatched RRAM parameter image')
        self.owner, self.ready = identity, False
        self.trace = [('lease', identity)]
        self.counts, self.width, self.d = counts, width, d
        try:
            # Main branch load completes before the first residual request.
            for t, n in enumerate(counts):
                for j in range(0, n, ROW):
                    k = min(ROW, n-j)
                    self.banks[t, 0, j:j+k] = a[t*width+j:t*width+j+k]
                    self._bank_event('main_write', t, 0, j, k)
            self.trace.append(('main_ready', identity))
            work = 0
            if r is not None:
                for j in range(0, width, ROW):
                    for t, n in enumerate(counts):
                        k = min(ROW, n-j)
                        if k <= 0:
                            continue
                        self.trace.append(('residual_fifo', t, j, k, identity))
                        self._bank_event('add_read', t, 0, j, k)
                        self.banks[t, 1, j:j+k] = np.add(
                            self.banks[t, 0, j:j+k], r[t*width+j:t*width+j+k], dtype=np.float32)
                        self._bank_event('sum_write', t, 1, j, k)
                work = 1
                self.trace.append(('sum_ready', identity))
            self.sum_bank = work if r is not None else None
            if opcode == ADD:
                self.output_bank = 1
                for t, n in enumerate(counts):
                    self.banks[t, 1, :n] = convert(self.banks[t, 1, :n], out_dtype)
            else:
                mu = np.float32(0)
                if opcode == LAYERNORM:
                    local = self._scan(work, 'mean', mu)
                    # FP32 division reference. A rounded reciprocal multiply
                    # is not interchangeable (constant-vector LN can drift).
                    mu = np.float32(sum32(local) / np.float32(d))
                    self.trace.append(('coefficient', 'mean', float(mu), identity))
                local = self._scan(work, 'centered_square' if opcode == LAYERNORM else 'square', mu)
                variance = np.float32(sum32(local) / np.float32(d))
                denom = np.float32(variance + np.float32(epsilon))
                root = np.sqrt(denom, dtype=np.float32)
                scale = np.float32(np.float32(1.0) / root)
                self.trace.append(('coefficient', 'rsqrt', float(scale), identity))
                self.output_bank = 1-work
                for t, n in enumerate(counts):
                    gamma = self.params.read(parameter, 'gamma', t, d)
                    beta = self.params.read(parameter, 'beta', t, d) if opcode == LAYERNORM else None
                    for j in range(0, n, ROW):
                        k = min(ROW, n-j)
                        self._bank_event('output_read', t, work, j, k)
                        v = self.banks[t, work, j:j+k].copy()
                        if opcode == LAYERNORM:
                            v = np.subtract(v, mu, dtype=np.float32)
                        v = np.multiply(np.multiply(v, scale, dtype=np.float32), gamma[j:j+k], dtype=np.float32)
                        if beta is not None:
                            v = np.add(v, beta[j:j+k], dtype=np.float32)
                        self.banks[t, self.output_bank, j:j+k] = convert(v, out_dtype)
                        self._bank_event('output_write', t, self.output_bank, j, k)
            if not np.isfinite(self._gather(self.output_bank)).all():
                raise FloatingPointError('nonfinite result; result handle invalidated')
            self.ready = True
            self.trace.append(('ready', identity))
            return self.output(identity)
        except Exception:
            self.ready = False
            self.trace.append(('error_wait_release', identity))
            raise

    def _scan(self, bank, kind, mu):
        local = []
        for t, n in enumerate(self.counts):
            s = np.float32(0)
            for j in range(0, n, ROW):
                k = min(ROW, n-j)
                self._bank_event('scan_'+kind, t, bank, j, k)
                v = self.banks[t, bank, j:j+k].copy()
                if kind == 'centered_square':
                    v = np.subtract(v, mu, dtype=np.float32)
                if kind != 'mean':
                    v = np.multiply(v, v, dtype=np.float32)
                # Eight-lane row tree, then sequential row accumulation.
                s = np.float32(s + sum32(v))
            local.append(s)
            # Zero-valid Tiles still contribute an explicit neutral statistic.
            self.trace.append(('stat', kind, t, n, float(s), self.owner))
        if not np.isfinite(local).all():
            raise FloatingPointError('statistics overflow')
        return local

    def _gather(self, bank):
        return np.concatenate([self.banks[t, bank, :n] for t, n in enumerate(self.counts)]).copy()

    def output(self, identity):
        self._identity(identity)
        if not self.ready:
            raise RuntimeError('output not committed')
        return self._gather(self.output_bank)

    def residual(self, identity, dtype='BF16'):
        self._identity(identity)
        if not self.ready or self.sum_bank is None:
            raise RuntimeError('no saved residual')
        # Export conversion never overwrites the FP32 sum needed by Norm.
        result = convert(self._gather(self.sum_bank), dtype)
        if not np.isfinite(result).all():
            self.ready = False
            raise FloatingPointError('residual export overflow; result invalidated')
        return result
