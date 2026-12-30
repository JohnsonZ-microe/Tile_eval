import unittest
import json
from pathlib import Path
from trace import TracedPass

ROOT=Path(__file__).resolve().parents[2]

class TraceTests(unittest.TestCase):
    def test_profiles_observer_equivalence_and_stalls(self):
        index=json.loads((ROOT/'static/animation-snapshot.json').read_text(encoding='utf-8'))
        base=ROOT/'static'/index['base_url'].lstrip('/')
        catalog=json.loads((base/'catalog.json').read_text(encoding='utf-8'))
        for name,p in catalog['profiles'].items():
            with self.subTest(profile=name):
                args=(p['geometry']['hidden'],p['geometry']['inter'],p['fmt'],p['n_tok'],p['bias'],p['act_latency'])
                model=TracedPass(*args)
                self.assertEqual(model.run(),p)
                self.assertEqual(TracedPass(*args,trace=False).run(),p)
                t=model.trace_result()
                self.assertEqual(t['events'],json.loads((base/catalog['profile_files'][name]).read_text(encoding='utf-8'))['events'])
                totals={k:0 for k in p['stalls_per_tile']}
                for i,s in enumerate(t['states']):
                    end=t['states'][i+1][0] if i+1<len(t['states']) else p['cycles']
                    for k,v in s[8].items():totals[k]+=v*(end-s[0])
                self.assertEqual(totals,p['stalls_per_tile'])
                for tx in t['transactions']:
                    self.assertEqual(tx[1]-tx[0],35)
                    if tx[2]=='D':self.assertGreaterEqual(tx[0],p['h_ready_cycle'])

if __name__=='__main__':unittest.main()
