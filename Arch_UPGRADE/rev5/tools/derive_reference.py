from pathlib import Path
import argparse
ROOT=Path(__file__).resolve().parents[1]
def reference():
    s=(ROOT/'baseline/extension/model/upgrade.py').read_text(encoding='utf-8')
    s=s.replace('Arch_UPGRADE executable functional model','Rev5 executable functional model')
    s=s.replace('scale = np.float32(1.0 / math.sqrt(float(denom)))',
                'root = np.sqrt(denom, dtype=np.float32)\n                scale = np.float32(np.float32(1.0) / root)')
    s=s.replace('    def execute(self, opcode, main, *, identity, residual=None,',
                "    @np.errstate(over='raise', invalid='raise', divide='raise', under='ignore')\n    def execute(self, opcode, main, *, identity, residual=None,")
    s=s.replace('return convert(self._gather(self.sum_bank), dtype)',
                "result = convert(self._gather(self.sum_bank), dtype)\n        if not np.isfinite(result).all():\n            self.ready = False\n            raise FloatingPointError('residual export overflow; result invalidated')\n        return result")
    s=s.replace('self.owner, self.ready = None, False\n            raise',
                "self.ready = False\n            self.trace.append(('error_wait_release', identity))\n            raise")
    return s
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--check',action='store_true');a=p.parse_args()
    dst=ROOT/'model/reference.py';s=reference()
    if a.check: assert dst.read_text(encoding='utf-8')==s
    else: dst.write_text(s,encoding='utf-8')
