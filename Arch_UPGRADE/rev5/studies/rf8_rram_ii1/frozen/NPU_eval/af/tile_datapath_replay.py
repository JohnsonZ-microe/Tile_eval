"""Tile numerical state driven by predicted handshakes and external data only.

Uses the frozen PE arithmetic contract; independence is from RTL observations,
not an independently derived floating point implementation. Missing SRAM/RRAM
contents are errors. Physical operand banks retain data across reset.
"""
import importlib.util
from pathlib import Path
from pe_error_pipeline import PeErrorPipeline

_path = Path(__file__).resolve().parents[2]/'Tile_eval/rev4/model/tile_reference.py'
_spec = importlib.util.spec_from_file_location('tile_arithmetic_contract', _path)
math = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(math)


def read_rram(path):
    """Strict readmemh image, including sparse @ addresses; no implicit zeros."""
    image, address = {}, 0
    for line in Path(path).read_text().splitlines():
        tokens = line.split('//')[0].split()
        # Tile vectors use explicit address/value pairs, not readmemh order.
        if len(tokens) == 2 and not tokens[0].startswith('@'):
            address = int(tokens[0], 16)
            tokens = tokens[1:]
        for token in tokens:
            if token.startswith('@'):
                address = int(token[1:], 16)
                continue
            value = int(token, 16)
            if not 0 <= value < 1 << 1024 or not 0 <= address < 1 << 21 or address in image:
                raise ValueError('invalid or duplicate RRAM word')
            image[address] = value
            address += 1
    if not image:
        raise ValueError('empty RRAM image')
    return image


class TileDatapathReplay:
    def __init__(self, image):
        self.image = image
        self.x = {}
        self.h = {}
        self.reset()

    def reset(self):
        pending = getattr(self, 'write', None)
        if pending is not None:
            self.x[(pending['kind'],pending['idx']%2,pending['lane'])] = pending['data']
        # H data SRAM survives; its scale flops explicitly reset in pe4_hbuf.
        self.h = {key:(value[0],0) for key,value in self.h.items()}
        self.rf = math.ArrayReference()
        self.errors = PeErrorPipeline()
        self.scales = {}
        self.bias = [None]*152
        self.snapshot = [[0]*4 for _ in range(72)]
        self.held = [{}, {}]
        self.reads = {}
        self.returns = {}
        self.write = None
        self.quant = {}
        self.load = None

    def begin(self, cycle):
        # SRAM samples registered request at E1; same-edge write is read-first.
        for phase, kb, cmd in self.reads.pop(cycle, []):
            acts = scales = 0
            for lane in range(cmd['tokens']):
                if phase == 0:
                    key = (0, (kb//2)%2, lane)
                    skey = (1, (kb//64)%2, lane)
                    if key not in self.x or skey not in self.x:
                        raise ValueError('uninitialized physical staging operand')
                    a = (self.x[key] >> (256*(kb%2))) & ((1 << 256)-1)
                    s = (self.x[skey] >> (8*(kb%64))) & 255
                else:
                    key = (cmd['hbank'], kb, lane)
                    if key not in self.h:
                        raise ValueError('uninitialized physical H operand')
                    a, s = self.h[key]
                acts |= a << (256*lane)
                scales |= s << (8*lane)
            self.returns.setdefault(cycle+1, []).append((phase, kb, acts, scales))
        if self.write is not None:
            f = self.write
            self.x[(f['kind'], f['idx']%2, f['lane'])] = f['data']
            self.write = None

    def finish_operands(self, cycle):
        for phase, kb, a, s in self.returns.pop(cycle, []):
            self.held[phase][kb%2] = (kb, a, s)

    def request(self, cycle, kb, cmd):
        self.reads.setdefault(cycle+1, []).append((cmd['phase'], kb, dict(cmd)))

    def consume(self, word, cmd):
        value = self.image[word.address]  # A missing word must never become zero.
        if word.kind == 'bias':
            for j in range(64):
                index = word.bias_index*64+j
                if (cmd['phase'] == 0 and index < 72) or (cmd['phase'] == 1 and 72 <= index < 152):
                    self.bias[index] = (value >> (16*j)) & 65535
        elif word.kind == 'scale':
            width = (8, 8, 32, 16, 16, 0)[cmd['fmt']]
            for j in range(1024//width):
                col = word.scale_index*(1024//width)+j
                self.scales[(cmd['_sequence'], col)] = (value >> (width*j)) & ((1 << width)-1)

    def accept(self, word, cmd, stream):
        held = self.held[cmd['phase']].get(word.kb%2)
        if held is None or held[0] != word.kb:
            raise ValueError('PE accepted without matching numerical operand hold')
        scales = 0
        for i in range(stream.ncols):
            col = word.group*stream.ncols+i
            # FMT5 has no scale input by contract, not an unknown parameter.
            code = 0 if cmd['fmt'] == 5 else self.scales[(cmd['_sequence'], col)]
            scales |= code << (32*i)
        transaction = dict(fmt=cmd['fmt'], weights=self.image[word.address],
                           activations=held[1], ascales=held[2], wscales=scales,
                           mask=cmd['token_mask'], base=word.group*stream.ncols,
                           first=word.kb == 0, last=word.last)
        result = self.rf.execute(transaction)
        error_input = {k: transaction[k] for k in ('fmt','weights','activations','ascales','wscales')}
        error_input.update(col_base=transaction['base'], token_mask=transaction['mask'])
        return dict(data=result['results'], base=transaction['base'], ncols=stream.ncols), error_input

    def captured(self, record):
        data = record['numerical']
        if record['phase']:
            self.load = dict(base=data['base'], cen=(1 << data['ncols'])-1, data=data['data'])
        else:
            for c in range(data['ncols']):
                self.snapshot[data['base']+c] = [(data['data'] >> (32*(4*c+l))) & 0xffffffff for l in range(4)]

    def h_payloads(self, cmd):
        values = []
        if cmd['bias'] and any(x is None for x in self.bias[:72]):
            raise ValueError('GU bias used before load')
        for lane in range(4):
            for col in range(36):
                values.append(math.act_v41(self.snapshot[col][lane], self.snapshot[col+36][lane],
                    cmd['weights'][lane], self.bias[col] if cmd['bias'] else 0,
                    self.bias[col+36] if cmd['bias'] else 0) if lane < cmd['tokens'] else 0)
        return tuple(sum(values[b+i] << (16*i) for i in range(8) if b+i < len(values))
                     for b in range(0, cmd['tokens']*36, 8))

    def commit(self, cmd):
        if cmd['bias'] and any(x is None for x in self.bias[72:]):
            raise ValueError('D bias used before load')
        return dict(weights=tuple(cmd['weights']), bias=tuple(self.bias[72:]) if cmd['bias'] else (0,)*80,
                    bias_enabled=cmd['bias'])

    def h_tick(self, cycle, event, payload):
        if event['routed']:
            codes = [(payload >> (16*i)) & 65535 for i in range(32)]
            q, scale = math.quantize_block(codes)
            self.quant[cycle+5] = (sum(v << (8*i) for i,v in enumerate(q)), scale,
                                   any(c & 0x7f80 == 0x7f80 for c in codes))
        result = self.quant.pop(cycle, None)
        if (result is None) != (event['quant_output'] is None):
            raise ValueError('numerical quantizer/control timing disagreement')
        if event['write'] is not None and event['bank']['write_accepted']:
            self.h[event['write']] = result[:2]
        return bool(result and result[2])
