"""Behavioral performance-model regression; no test asserts full RTL calibration."""
import copy
import sys
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from model.tile_cycles import TileCycleModel,PRESETS,rev4,rev4_compat
ENV=dict(row_delay=1,up_credit_period=1,main_ready_delay=0,
         coef_delay_mean=1,coef_delay_scale=1,release_delay=1)


class StepTimingTests(unittest.TestCase):
    def test_all_formats_tokens_and_bias_match_frozen_baseline(self):
        for fmt in range(6):
            for tokens in range(1,5):
                for bias in (False,True):
                    with self.subTest(fmt=fmt,tokens=tokens,bias=bias):
                        args=dict(fmt=fmt,n_tok=tokens,bias_en=bias)
                        old=rev4.TileCycleModel(**args).run_pass()
                        new=TileCycleModel(**args,environment='rev4_compat').run_pass()
                        self.assertEqual(new.finish_cycle,old.finish_cycle)
                        self.assertEqual(new.stalls,old.stalls)
                        self.assertEqual(new.counters,old.counters)
                        self.assertEqual([p.sync1 for p in new.phases],[p.sync1 for p in old.phases])
                        self.assertEqual(new.calibration,'not_calibrated')
                        self.assertEqual(new.summary()['phases'],old.summary()['phases'])

    def test_slow_inputs_credits_and_multiple_passes(self):
        for fmt in range(6):
            for tokens in range(1,5):
                for bias in (False,True):
                    env=rev4_compat(x_gap=3,h_gap=4,up_credit_period=8)
                    old=rev4.TileCycleModel(fmt=fmt,n_tok=tokens,bias_en=bias,x_gap=3,h_gap=4,up_credit_period=8).run_step(3)
                    new=TileCycleModel(fmt=fmt,n_tok=tokens,bias_en=bias,environment=env).run_step(3)
                    self.assertEqual(new.finish_cycle,old.finish_cycle)
                    self.assertEqual(new.counters,old.counters)

    def test_act_tuple_selects_latency_and_drives_phase_timeline(self):
        legacy=TileCycleModel(environment='rev4_compat').run_step(2)
        for preset in ('swiglu','oai','situ'):
            other=TileCycleModel(activation=preset,environment='rev4_compat').run_step(2)
            self.assertEqual(other.config['act_cycles'],64)
            self.assertEqual(other.phases[0].last_commit,legacy.phases[0].last_commit)
            self.assertEqual(other.phases[0].sync1-legacy.phases[0].sync1,40)
            self.assertGreater(other.phases[1].first_issue,legacy.phases[1].first_issue)
        negative_zero=list(PRESETS['clamp10']);negative_zero[6]=0x80000000
        self.assertEqual(TileCycleModel(activation=negative_zero).lat['ACT'],64)
        bad=list(PRESETS['clamp10']);bad[0]=0x7f800000
        with self.assertRaises(ValueError):TileCycleModel(activation=bad)

    def test_unknown_environment_has_no_absolute_finish(self):
        r=TileCycleModel().run_pass()
        self.assertIsNone(r.finish_cycle)
        self.assertIn('hub_turn',r.unresolved)
        self.assertTrue(r.segments)
        self.assertTrue(all(p.sync1 is None for p in r.phases))


class VectorTimingTests(unittest.TestCase):
    def run_vec(self,op='RMS',n=8,**kw):
        return TileCycleModel().run_vector(op,n*64,environment=ENV,**kw)

    def test_rms_counts_and_parameter_boundary(self):
        for n in (1,7,8,9,31,32,33,112,128,5120):
            r=self.run_vec(n=n);rows=(n+7)//8
            self.assertEqual(r.counters['bank_read'],3*rows)
            self.assertEqual(r.counters['bank_write'],2*rows)
            self.assertEqual(r.counters['add'],4*rows)
            self.assertEqual(r.counters['mul'],3*rows)
            self.assertEqual(r.counters['param'],(n+31)//32)
            self.assertLess(r.compute_done_cycle,r.last_output_cycle)
            self.assertLess(r.last_output_cycle,r.done_cycle)
            self.assertLess(r.done_cycle,r.lease_release_cycle)
            self.assertLess(r.lease_release_cycle,r.release_cycle)

    def test_ln_and_fusion_use_shared_ports(self):
        for beta in (False,True):
            r=self.run_vec('LN',33,beta=beta,fused=True,export_residual=True)
            rows=5
            self.assertEqual(r.counters['add'],rows*(11+int(beta)))
            self.assertEqual(r.counters['mul'],3*rows)
            self.assertEqual(r.counters['param'],2*(1+int(beta)))
            self.assertEqual(r.counters['bank_read'],6*rows)
            self.assertEqual(r.counters['bank_write'],3*rows)
            req=[e for e in r.events if e['event']=='req_fire']
            for a,b in zip(req,req[1:]):
                self.assertGreater(b['cycle'],a['cycle'])

    def test_add_has_no_parameter_or_statistic_work(self):
        r=self.run_vec('ADD',9,fused=True)
        self.assertEqual(r.counters['param'],0)
        self.assertEqual(r.counters['mul'],0)
        self.assertEqual(r.counters['add'],2)
        self.assertFalse(any(e.get('kind','').startswith('stat') for e in r.events))

    def test_all_dtypes_change_only_export_packet_length_without_stalls(self):
        for bits in range(16):
            dt=['BF16' if bits&(1<<k) else 'FP32' for k in range(4)]
            r=self.run_vec('LN',9,beta=True,fused=True,export_residual=True,
                           main_dtype=dt[0],residual_dtype=dt[1],out_dtype=dt[2],residual_out_dtype=dt[3])
            # begin + 2 main ACK + 1 residual ACK + 2 stats (2 phits each), DONE, RELEASE
            self.assertEqual(r.counters['up_phits'],10+2*(2 if dt[2]=='BF16' else 3)+2*(2 if dt[3]=='BF16' else 3))

    def test_empty_tile_participates_but_never_accesses_ports(self):
        for op in ('ADD','RMS','LN'):
            r=TileCycleModel().run_vector(op,1,tile_index=63,fused=op=='ADD',environment=ENV)
            self.assertEqual(r.config['count'],0)
            self.assertTrue(all(r.counters[p]==0 for p in ('bank_read','bank_write','add','mul','param')))
            self.assertIsNotNone(r.done_cycle)
            self.assertIsNone(r.last_output_cycle)
            stats=[e for e in r.events if e['event']=='event_fire' and e['kind'].startswith('stat')]
            self.assertEqual(len(stats),{'ADD':0,'RMS':1,'LN':2}[op])

    def test_waits_and_credit_pause_resume(self):
        fast=self.run_vec('LN',33,fused=True)
        e=dict(ENV,coef_delay_mean=60,coef_delay_scale=100)
        slow=TileCycleModel().run_vector('LN',33*64,fused=True,environment=e)
        self.assertEqual(slow.compute_done_cycle-fast.compute_done_cycle,158)
        paused=TileCycleModel().run_vector('ADD',1024,fused=True,
                 environment=dict(ENV,credit_pauses=[[0,2000]]),out_dtype='FP32')
        self.assertGreater(paused.stalls['up_credit'],0)
        self.assertGreater(paused.finish_cycle,2000)
        self.assertEqual(paused.counters['up_phits'],self.run_vec('ADD',16,fused=True,out_dtype='FP32').counters['up_phits'])

    def test_unknowns_and_release_have_separate_boundaries(self):
        r=TileCycleModel().run_vector('RMS',512)
        self.assertIsNone(r.finish_cycle);self.assertTrue(r.segments)
        self.assertIn('coef_delay_scale',r.unresolved)
        e=dict(ENV);del e['release_delay']
        r=TileCycleModel().run_vector('RMS',512,environment=e)
        self.assertIsNotNone(r.finish_cycle);self.assertIsNone(r.release_cycle)
        self.assertEqual(r.unresolved,['release_delay'])

    def test_validation_and_no_mutation_of_caller_environment(self):
        before=copy.deepcopy(ENV)
        self.run_vec();self.assertEqual(ENV,before)
        for args in (dict(d=327681),dict(d=0),dict(d=1,tile_index=64),dict(d=512,beta=True)):
            with self.assertRaises(ValueError):TileCycleModel().run_vector('RMS',**args)
        with self.assertRaises(ValueError):TileCycleModel().run_vector('ADD',512)
        with self.assertRaises(ValueError):TileCycleModel(environment={'up_credit_period':0})
        with self.assertRaises(ValueError):TileCycleModel(environment={'coef_delai':5})

if __name__=='__main__':unittest.main()
