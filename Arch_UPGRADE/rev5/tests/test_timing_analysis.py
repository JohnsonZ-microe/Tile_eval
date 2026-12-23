import copy
from pathlib import Path
import sys
import unittest
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tools'))
from analyze_timing import analyze,vector_windows


def record(cycle,event,sample='pre',transaction=-1,detail=0,epoch=0):
    return dict(epoch=epoch,cycle=cycle,sample=sample,event=event,transaction=transaction,
                operation=1,stage=0,row=0,detail=detail)


def trace():
    return [record(0,'reset'),record(1,'math_req',transaction=0),
            record(5,'math_rsp_visible','post',0),record(6,'math_rsp_fire',transaction=0),
            record(7,'trace_end','post')]


class TimingAnalysisTests(unittest.TestCase):
    def test_valid_and_backpressure(self):
        rows=trace();r=analyze(rows)
        self.assertEqual(r['ports']['mul']['consume']['min'],5)
        self.assertFalse(r['whole_tile_calibrated'])
        rows[3]['cycle']=10;rows[-1]['cycle']=11
        self.assertEqual(analyze(rows)['ports']['mul']['held']['max'],4)

    def test_wrong_latency_duplicate_missing_and_empty_fail(self):
        bad=trace();bad[2]['cycle']=4
        duplicate=trace();duplicate.insert(3,copy.deepcopy(duplicate[2]))
        for rows in ([],bad,duplicate,trace()[:2]+trace()[-1:],trace()[:2]+trace()[3:]):
            with self.assertRaises(ValueError):analyze(rows)
        with self.assertRaises(ValueError):analyze(trace(),require_ports=True)

    def test_microbench_requires_exact_intervals_and_coverage(self):
        from model.tile_cycles import PORT_VISIBLE
        rows=[record(0,'reset')];cycle=1;sequence={}
        for kind,delay in PORT_VISIBLE.items():
            channel='bank' if kind.startswith('bank') else ('param' if kind=='param' else 'math')
            detail=int(kind in ('bank_write','add'))
            for i in range(12 if kind=='add' else 6):
                ident=sequence.get(channel,0);sequence[channel]=ident+1
                held=3 if i==0 else 0
                rows.extend([record(cycle,channel+'_req',transaction=ident,detail=detail),
                    record(cycle+delay,channel+'_rsp_visible','post',ident,detail),
                    record(cycle+delay+1+held,channel+'_rsp_fire',transaction=ident,detail=detail)])
                cycle+=delay+2+held
        rows.append(record(cycle,'trace_end','post'))
        self.assertEqual(analyze(rows,True)['status'],'passed')
        # Removing a complete final transaction must not qualify the microbench.
        with self.assertRaises(ValueError):analyze(rows[:-4]+rows[-1:],True)
        # Extra bubbles preserve response latencies but change request intervals.
        stretched=copy.deepcopy(rows);offset=0
        for row in stretched:
            if row['event'].endswith('_req'):offset+=1
            row['cycle']+=offset
        with self.assertRaises(ValueError):analyze(stretched,True)

    def test_registered_packet_boundaries_and_external_wait(self):
        rows=[record(0,'down',detail=0),record(5,'event_fire',detail=8),
              record(7,'up_observed'),record(8,'up_observed'),
              record(20,'down',detail=2),record(30,'event_fire',detail=11),
              record(32,'up_observed')]
        rows[0]['stage']=6;rows[4]['stage']=6;rows[5]['stage']=6
        windows=vector_windows(rows)
        self.assertEqual(windows[0]['begin_to_done'],32)
        self.assertEqual(windows[0]['packets'][0]['phits'],2)
        self.assertEqual(windows[0]['statistics_to_coefficient'][0]['cycles'],12)

    def test_explicit_reset_cancels_only_old_epoch(self):
        rows=trace()[:2]+[record(0,'reset',epoch=1)]
        for row in trace()[1:]:
            row['epoch']=1;rows.append(row)
        self.assertEqual(analyze(rows)['cancelled_at_reset'],1)
        rows[2]['epoch']=2
        with self.assertRaises(ValueError):analyze(rows)

if __name__=='__main__':unittest.main()
