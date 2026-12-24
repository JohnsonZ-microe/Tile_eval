"""Independent bit-transport, exact-sum and boundary checks for raw GU."""
from fractions import Fraction
from pathlib import Path
import random
import struct
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from model import gu_export as gu
from model.tile_cycles import TileCycleModel


def bits(x):
    return struct.unpack('<I', struct.pack('<f', x))[0]


class GuExportTests(unittest.TestCase):
    def test_transport_all_tokens_and_bits(self):
        rng = random.Random(817)
        for nt in range(1, 5):
            values = [[rng.getrandbits(32) for _ in range(36)] for _ in range(nt)]
            values[0][:6] = [0, 0x80000000, 1, 0x7f800000, 0x7fc12345, 0x3f800001]
            packets = gu.encode(values, 255, 79)
            self.assertEqual(len(packets), 9*nt)
            self.assertEqual(gu.decode(packets, nt, 255, 79), values)

    def test_reject_bad_packet(self):
        p = gu.encode([[bits(1)]*36], 7)
        for bit in (0, 9, 17, 18, 20, 21, 23):
            bad = list(p); bad[0] = (bad[0][0] ^ (1 << bit), bad[0][1])
            with self.assertRaises(ValueError): gu.decode(bad, 1, 7)
        with self.assertRaises(ValueError): gu.decode(p[:-1], 1, 7)

    def test_reject_unimplemented_commands(self):
        for kwargs in ({'phase': 1}, {'bias': True}, {'mode': 5}, {'mode': 8},
                       {'weights': [bits(.5)]}):
            with self.assertRaises(ValueError): gu.validate_raw_command(1, **kwargs)
        for nt in (0, 5, 1.5):
            with self.assertRaises(ValueError): gu.validate_raw_command(nt)

    def test_preserved_cancellation_and_single_final_round(self):
        # Exact sum 1/256; early BF16 rounding would incorrectly produce zero.
        p = [[bits(1 + 1/256)], [bits(-1)]]
        self.assertEqual(gu.assemble(p), [0x3b80])
        self.assertEqual(gu.assemble(p, 'FP32'), [bits(1/256)])
        self.assertEqual(gu.assemble([[bits(1 + 1/256)]]), [0x3f80])
        self.assertEqual(gu.assemble([[bits(1 + 3/256)]]), [0x3f82])

    def test_add_against_exact_integer_reference(self):
        # Exact rationals, multiples of 2^-16 within FP32's exact integer range.
        rng = random.Random(318)
        for _ in range(1000):
            vals = [rng.randrange(-100000, 100000) for _ in range(4)]
            want = bits(float(sum(Fraction(x, 65536) for x in vals)))
            got = gu.assemble([[bits(x/65536)] for x in vals], 'FP32')
            self.assertEqual(got, [want])

    def test_bad_numeric_and_shape(self):
        for p in ([], [[]], [[0], [0, 1]], [[0x7f800000]], [[0x7f7fffff], [0x7f7fffff]]):
            with self.assertRaises(ValueError): gu.assemble(p)

    def test_mapping_boundaries_and_bytes(self):
        for k in (1, 5119, 5120, 5121, 6144, 8192, 10240):
            for n in (1, 2303, 2304, 2305, 25600):
                m = gu.mapping(k, n)
                self.assertEqual(sum(v for _, v in m['k_chunks']), k)
                self.assertEqual(sum(v for _, v in m['n_segments']), n)
                self.assertEqual(m['raw_payload_bytes'], m['raw_phits']*16)
                self.assertGreaterEqual(m['raw_payload_bytes'], m['useful_partial_bytes'])
        self.assertEqual(gu.mapping(8192, 5120)['chip_commands'], 6)
        self.assertEqual(gu.mapping(6144, 25600)['chip_commands'], 24)

    def test_cycles_require_environment_and_count_export(self):
        r = TileCycleModel().run_gu_export()
        self.assertIsNone(r.total_cycles)
        for nt in (1, 4):
            r = TileCycleModel(n_tok=nt, environment='rev4_compat').run_gu_export()
            self.assertEqual(len(r.phases), 1)
            self.assertEqual(r.counters['CNT_GU'], 1)
            self.assertEqual(r.counters['CNT_D'], 0)
            self.assertEqual(r.config['raw_phits'], 9*nt)
            self.assertEqual(r.calibration, 'not_calibrated')
        with self.assertRaises(ValueError): TileCycleModel(bias_en=True).run_gu_export()


if __name__ == '__main__': unittest.main()
