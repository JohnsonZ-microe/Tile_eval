"""Independent nonlinear/special-value and configuration contract checks."""
from pathlib import Path
import sys,math,random,unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from model import activation as a

class ActivationTests(unittest.TestCase):
    def test_compressed_tanh_all_codes(self):
        words=[int(x,16) for x in (ROOT/'rtl/pe5_tanh_rom.hex').read_text().split()]
        self.assertEqual(len(words),2048)
        for code in range(65536):
            mag=code&0x7fff;sign=(code&0x8000)<<16
            got=a.NAN if mag>0x7f80 else code<<16 if mag<0x3980 else sign|0x3f800000 if mag>=0x4180 else sign|words[mag-0x3980]
            self.assertEqual(got,a.tanh(code),hex(code))

    def test_division_independent_numpy(self):
        import numpy as np
        rng=random.Random(817)
        with np.errstate(all='ignore'):
            for _ in range(20000):
                x,y=rng.getrandbits(32),rng.getrandbits(32)
                z=np.float32(a.value(x))/np.float32(a.value(y))
                expected=a.NAN if np.isnan(z) else a.bits(float(z))
                self.assertEqual(a.fp_div(x,y),expected,(hex(x),hex(y)))

    def test_exact_division_midpoints(self):
        # Halfway to the two adjacent subnormal values: ties choose even.
        for x,expected in ((1,0),(3,2),(5,2),(7,4),
                           (0x00ffffff,0x00800000)):
            for sign in (0,0x80000000):
                self.assertEqual(a.fp_div(x|sign,a.bits(2)),expected|sign)

    def test_configuration_boundaries(self):
        for _,cfg in a.configurations():self.assertTrue(a.legal(cfg))
        c=list(a.PRESETS['situ'])
        for index,bad in ((0,a.INF),(5,a.NAN),(6,a.bits(-1)),(7,a.INF),(1,a.NAN),(2,a.bits(-1))):
            d=c.copy();d[index]=bad
            if index==2:d[1]=a.bits(0)
            self.assertFalse(a.legal(d),(index,bad))
        c[6]=0x80000000;self.assertTrue(a.legal(c))

    def test_oai_offset_and_situ_sigmoid_order(self):
        c=a.PRESETS['oai'];g=a.bits(2);u=a.bits(20)
        expected=a.bf16(a.fp_mul(a.fp_mul(g,a.sigmoid(a.bf16(a.fp_mul(c[0],g)))),a.bits(8)))
        self.assertEqual(a.activation(g,u,a.bits(1),c),expected)
        c=a.PRESETS['situ'];g=a.bits(8);u=a.bits(25)
        original=a.activation(g,u,a.bits(1),c)
        wrong=a.bf16(a.fp_mul(a.fp_mul(a.soft(g,c[6]),a.sigmoid(a.bf16(a.soft(g,c[6])))),a.soft(u,c[7])))
        self.assertNotEqual(original,wrong)

    def test_zero_bypass_and_special_values(self):
        for x in (0,0x80000000,1,a.INF,a.NAN):
            self.assertEqual(a.soft(x,0),x);self.assertEqual(a.soft(x,0x80000000),x)
        self.assertEqual(a.fp_div(0,0),a.NAN)
        self.assertEqual(a.fp_div(a.INF,a.INF),a.NAN)
        self.assertEqual(a.fp_div(a.bits(-1),0),0xff800000)
        self.assertEqual(a.fp_div(0x80000000,a.bits(25)),0x80000000)
if __name__=='__main__':unittest.main()
