import unittest
import numpy as np
from model.upgrade import Upgrade, RramParameters, Identity, convert, geometry, RMSNORM, LAYERNORM, ADD


class UpgradeTests(unittest.TestCase):
    def test_bf16_round_to_nearest_even(self):
        # Exact IEEE bit patterns on either side of two BF16 ties.
        bits=np.array([0x3f808000,0x3f818000,0x3f808001,0xbf808000,0x80000000],dtype=np.uint32)
        expected=np.array([0x3f800000,0x3f820000,0x3f810000,0xbf800000,0x80000000],dtype=np.uint32)
        np.testing.assert_array_equal(convert(bits.view(np.float32),'BF16').view(np.uint32),expected)

    def test_branch_rounding_before_shortcut(self):
        key=Identity(1,0,0,0)
        # The aggregated branch is halfway between BF16 1.0 and its successor.
        # BF16 branch rounding must happen before adding residual -1.0.
        branch=np.array([1+1/256],dtype=np.float32)
        bf=Upgrade().execute(ADD,branch,identity=key,residual=[-1],main_dtype='BF16',out_dtype='FP32')
        fp=Upgrade().execute(ADD,branch,identity=key,residual=[-1],main_dtype='FP32',out_dtype='FP32')
        np.testing.assert_array_equal(bf,[0.0])
        np.testing.assert_array_equal(fp,[1/256])

    def run_norm(self, op, d, fused, dtype='FP32'):
        rng = np.random.default_rng(1222+d)
        x = rng.normal(size=d).astype(np.float32)
        r = rng.normal(size=d).astype(np.float32) if fused else None
        g = rng.uniform(.5, 1.5, d).astype(np.float32)
        b = rng.uniform(-.1, .1, d).astype(np.float32)
        p = RramParameters()
        p.program('norm', g, b)
        m = Upgrade(p)
        key = Identity(7, 3, 2, 0)
        got = m.execute(op, x, identity=key, residual=r, parameter='norm',
                        main_dtype=dtype, residual_dtype=dtype, out_dtype='FP32')
        z = convert(x, dtype)
        if r is not None:
            z = np.add(z, convert(r, dtype), dtype=np.float32)
        # Independent high precision mathematical reference. It does not copy
        # the implementation's Tile-wise accumulation order.
        ref = z.astype(np.float64)
        if op == LAYERNORM:
            ref = ref - ref.mean()
        ref = ref / np.sqrt(np.mean(ref*ref)+1e-6) * g.astype(np.float64)
        if op == LAYERNORM:
            ref += b
        np.testing.assert_allclose(got, ref, atol=3e-5, rtol=3e-5)
        self.assertTrue(p.read_log)
        self.assertTrue(all(z[4:] == (128, 'RAW_FP32') for z in p.read_log))
        if fused:
            np.testing.assert_array_equal(m.residual(key, 'FP32'), z)
            before = m.banks[:, 1].copy()
            np.testing.assert_array_equal(m.residual(key), convert(z, 'BF16'))
            np.testing.assert_array_equal(m.banks[:, 1], before)
            self.assertEqual(m.output_bank, 0)
        stats = [q for q in m.trace if q[0] == 'stat']
        self.assertEqual(len(stats), 128 if op == LAYERNORM else 64)
        self.assertEqual(sum(q[3] for q in stats), d*(2 if op == LAYERNORM else 1))
        return m, key

    def test_all_shapes_and_modes(self):
        for d in (1, 63, 65, 128, 512, 1536, 7168, 8192):
            for op in (RMSNORM, LAYERNORM):
                for fused in (False, True):
                    with self.subTest(d=d, opcode=op, fused=fused):
                        self.run_norm(op, d, fused)

    def test_bf16_input_norm(self):
        for op in (RMSNORM, LAYERNORM):
            self.run_norm(op, 7168, True, 'BF16')

    def test_add_streaming_and_dtypes(self):
        x = np.linspace(-3, 3, 7168, dtype=np.float32)
        r = np.linspace(.001, .2, 7168, dtype=np.float32)
        for a in ('BF16', 'FP32'):
            for b in ('BF16', 'FP32'):
                for out in ('BF16', 'FP32'):
                    m, key = Upgrade(), Identity(1, 0, 0, 0)
                    result = m.execute(ADD, x, identity=key, residual=r, main_dtype=a,
                                       residual_dtype=b, out_dtype=out)
                    expected = convert(np.add(convert(x,a),convert(r,b),dtype=np.float32),out)
                    np.testing.assert_array_equal(result, expected)
                    np.testing.assert_array_equal(m._gather(0), convert(x,a))
                    first_fifo = next(i for i,q in enumerate(m.trace) if q[0]=='residual_fifo')
                    self.assertTrue(any(q[0]=='main_ready' for q in m.trace[:first_fifo]))
                    self.assertLessEqual(max(q[3] for q in m.trace if q[0]=='residual_fifo'),8)
                    self.assertTrue(all(q[2]==1 for q in m.trace if q[0]=='sum_write'))

    def test_preserve_unrounded_fused_sum(self):
        p=RramParameters(); p.program('p',np.ones(2,dtype=np.float32))
        m=Upgrade(p); key=Identity(1,0,0,0)
        m.execute(RMSNORM,[1.,1.],identity=key,residual=[1/256,0],parameter='p',out_dtype='FP32')
        s=m.residual(key,'FP32')
        self.assertNotEqual(s[0],m.residual(key,'BF16')[0])
        self.assertNotEqual(m.output(key)[0],m.output(key)[1])

    def test_constant_and_near_constant_layernorm(self):
        for amplitude in (0., .001):
            x=np.full(7168,100.,np.float32)
            x[::2]+=amplitude
            p=RramParameters(); p.program('p',np.ones(7168),np.zeros(7168))
            m=Upgrade(p)
            y=m.execute(LAYERNORM,x,identity=Identity(1,0,0,0),parameter='p',main_dtype='FP32',out_dtype='FP32')
            z=x.astype(np.float64)-x.astype(np.float64).mean()
            ref=z/np.sqrt(np.mean(z*z)+1e-6)
            # Adverse small-variance case; this is not GPU bit parity.
            if amplitude == 0:
                np.testing.assert_array_equal(y,np.zeros_like(y))
            else:
                self.assertLess(np.max(np.abs(y-ref)), .008)

    def test_parameter_words_and_fp32_bits(self):
        p=RramParameters(); g=np.arange(7168,dtype=np.float32)+np.float32(.001)
        p.program('g',g,g+1)
        self.assertEqual(len(p.words[0]),8)
        self.assertTrue(all(len(w)==128 for area in p.words for w in area))
        np.testing.assert_array_equal(p.read('g','gamma',0,7168),g[:112])
        self.assertNotEqual(p.read('g','gamma',0,7168)[1],convert(g,'BF16')[1])
        np.testing.assert_array_equal(np.frombuffer(p.words[0][3],dtype='<f4')[16:],np.zeros(16))

    def test_parameter_capacity_atomic(self):
        p=RramParameters(words_per_area=1)
        with self.assertRaises(ValueError): p.program('p',np.ones(7168))
        self.assertTrue(all(not area for area in p.words))

    def test_lease_epoch_identity_and_aggregation(self):
        m,key=self.run_norm(RMSNORM,65,True)
        with self.assertRaises(RuntimeError): m.execute(ADD,[1],identity=key,residual=[2])
        with self.assertRaises(ValueError): m.output(Identity(7,3,99,0))
        m.release(key)
        with self.assertRaises(ValueError): m.execute(ADD,[1],identity=key,residual=[2],aggregated=False)
        with self.assertRaises(ValueError): m.execute(ADD,[1],identity=key,residual=[2],residual_identity=Identity(8,3,2,0))
        m.reset()
        with self.assertRaises(ValueError): m.execute(ADD,[1],identity=key,residual=[2])
        with self.assertRaises(RuntimeError): m.execute(ADD,[1],identity=Identity(8,3,2,1),residual=[2],compute_quiescent=False)

    def test_padding_and_group_isolation(self):
        m,key=self.run_norm(LAYERNORM,65,True)
        self.assertTrue(np.isnan(m.banks[63,1,:]).all())
        m.release(key)
        m.params.program('next',np.ones(128))
        k2=Identity(8,4,3,0)
        got=m.execute(RMSNORM,np.ones(128),identity=k2,parameter='next',out_dtype='FP32')
        np.testing.assert_allclose(got,np.ones(128),atol=1e-6)

    def test_capacity_and_invalid_arguments(self):
        with self.assertRaises(ValueError): geometry(0)
        with self.assertRaises(ValueError): geometry(64*5120+1)
        for op in (0,1,5,255):
            with self.assertRaises(ValueError): Upgrade().execute(op,[1],identity=Identity(1,0,0,0))
        with self.assertRaises(ValueError): Upgrade().execute(ADD,[1],identity=Identity(1,0,0,0),residual=[1,2])
        with self.assertRaises(ValueError): Upgrade().execute(ADD,[float('nan')],identity=Identity(1,0,0,0),residual=[1])


if __name__=='__main__': unittest.main()
