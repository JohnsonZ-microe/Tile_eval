import json
import unittest
import analyze as a


class AccountingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = a.read(a.SOURCE/'official_config.json')['text_config']
        cls.ops = []
        for name, k, n, g, _, line in a.gu.OPERATORS:
            row = dict(operator=name,K=k,N=n,groups=g,matrix_placement='F',source=[{'line':line}])
            cls.ops.append(a.make_operator(row,cls.c,10748,5851,1000))
        for name,k,n,line in [('attention.wo_b',8192,5120,650),('engram.wkv',6144,25600,345)]:
            cls.ops.append(a.make_operator(dict(operator=name,K=k,N=n,groups=1,matrix_placement='F',
                                                source=[{'line':line}]),cls.c,10748,5851,1000))
        cls.proxy = dict(pack={'ms':0.18},d2h={'ms':0.014},h2d={'ms':0.011},legacy_ffn_boundary_ms=0.2)
        cls.baseline = dict(ffn_service_ms=0.9403975,input_bytes_per_token=40*(5120+160+32),output_bytes_per_token=40*5120*2)

    def record(self,pos=8192,scheme='current10',control=0):
        return a.aggregate(self.ops,self.c,pos,scheme,self.proxy,self.baseline,1000,3.15,control)

    def test_two_decode_phases_and_compressor_frequency(self):
        self.assertEqual(a.active_layers('indexer.wk',self.c,8192),[20])
        self.assertEqual(a.active_layers('indexer.wk',self.c,8193),[2,8,14,20])
        self.assertEqual(a.active_layers('compressor.l2.wkv',self.c,8192),[2])
        for pos in range(8192,8200):
            self.assertEqual(len(a.active_layers('indexer.wq_b',self.c,pos)),8)

    def test_grouped_wo_a_not_dense(self):
        op = next(x for x in self.ops if x['operator']=='attention.wo_a')
        self.assertEqual(op['GU_passes_per_call'],8)
        self.assertEqual(op['gpu_host_useful_input_bytes_per_call'],8*(4096+128))
        self.assertEqual(op['native_weight_read_bytes_per_call'],8*4096*1024*2)

    def test_raw_partial_bytes_never_narrow_to_bf16(self):
        for name,k,n,passes in [('attention.wo_b',8192,5120,6),('engram.wkv',6144,25600,24)]:
            op = next(x for x in self.ops if x['operator']==name)
            self.assertEqual(op['GU_passes_per_call'],passes)
            self.assertEqual(op['gpu_host_useful_output_bytes_per_call'],2*n*4)
            self.assertEqual(op['mapping']['raw_payload_bytes'],passes*64*9*16)
            self.assertEqual(op['D_cleanup_passes_per_call'],0)

    def test_relay_packet_accounting_against_existing_mapping(self):
        p=a.gu.plan('attention.wq_a')['communication']; packets=a.relay_packets()
        self.assertEqual(sum(x['internal_messages'] for x in packets if x['direction']=='H2F'),p['down_broadcast_flits'])
        self.assertEqual(sum(x['payload_bytes'] for x in packets if x['direction']=='H2F'),p['down_broadcast_payload_bytes']+p['down_broadcast_sideband_bytes'])
        self.assertEqual(sum(x['payload_bytes'] for x in packets if x['direction']=='F2H'),p['all_tile_up_payload_bytes']+p['all_tile_up_sideband_bytes'])
        self.assertEqual([x['protocol_bytes'] for x in packets],[6912,5024,128,6112,1248])
        for p in packets:
            self.assertEqual(p['protocol_bytes'],p['payload_bytes']+p['header_bytes']+p['alignment_bytes'])
            self.assertEqual(p['protocol_bytes']%32,0)

    def test_no_double_64_broadcast_or_implicit_input_reuse(self):
        op=next(x for x in self.ops if x['operator']=='attention.wq_b')
        self.assertEqual(op['relay_H2F_bytes_per_call'],15*12064)
        self.assertEqual(op['gpu_host_useful_input_bytes_per_call'],1280+40)
        self.assertGreater(op['relay_H2F_bytes_per_call'],op['gpu_host_useful_input_bytes_per_call'])

    def test_phase_delta_matches_three_extra_key_calls(self):
        first,second=self.record(),self.record(8193)
        self.assertEqual(second['relay_total_bytes']-first['relay_total_bytes'],3*(12064+7360))
        self.assertEqual(second['increment']['F_local_cycles']-first['increment']['F_local_cycles'],3*10748)

    def test_original_eight_and_raw_matrices_are_separate(self):
        eight,current=self.record(scheme='gu8'),self.record()
        self.assertEqual(len(eight['rows']),8)
        self.assertEqual(len(current['rows']),10)
        self.assertEqual(current['relay_total_bytes']-eight['relay_total_bytes'],(40*6+2*24)*(6912+10976))

    def test_critical_path_component_conservation(self):
        r=self.record(control=5)
        s=r['increment']
        self.assertAlmostEqual(s['increment_subtotal_ms'],sum(s[k] for k in ['F_local_ms','link_ms','proxy_pack_ms','proxy_copy_ms','control_ms']))
        self.assertAlmostEqual(r['conditional_known_constant_ms'],r['base_known_constant_ms']+sum(x['increment_subtotal_ms'] for x in r['rows']))
        self.assertAlmostEqual(r['base_known_constant_ms'],0.9403975+40*0.2)

    def test_control_per_stage_not_per_flit_or_logical_operator(self):
        r=self.record(); modes=sum(x['GU_passes_per_call']*x['calls'] for x in r['rows'] if x['operator'] not in a.RAW_NAMES)
        self.assertEqual(r['increment']['submissions'],3*modes+288)
        self.assertAlmostEqual(self.record(control=1)['increment']['control_ms'],r['increment']['submissions']/1000)

    def test_unknowns_never_become_zero_totals(self):
        self.assertIsNone(a.known_sum([1.0,None,2.0]))
        self.assertIsNone(a.known_sum([]))
        self.assertEqual(a.known_sum([1.0,2.0]),3.0)
        r=self.record()
        self.assertIsNone(r['conditional_tpot_ms'])
        self.assertIsNone(r['measured_tpot_ms'])
        self.assertIsNone(r['speedup'])
        self.assertTrue(r['unknown_components'])

    def test_average_and_calls_conserve(self):
        r=a.average_records(self.record(),self.record(8193))
        self.assertEqual(r['increment']['calls'],221.5)
        self.assertEqual(sum(x['GU_passes_per_call']*x['calls'] for x in r['rows']),1027.5+288)
        self.assertEqual(r['relay_total_bytes'],self.baseline['input_bytes_per_token']+self.baseline['output_bytes_per_token']+r['increment']['H2F_bytes']+r['increment']['F2H_bytes'])
        self.assertEqual(r['both_pcie_legs_total_bytes'],r['relay_total_bytes']+r['useful_tensor_total_bytes'])
        self.assertNotEqual(r['both_pcie_legs_total_bytes'],2*r['relay_total_bytes'])

    def test_A_nonmatrix_inventory_keeps_conditional_and_fixed_work(self):
        r={x['operator']:x for x in a.a_inventory(self.c,8192)}
        self.assertEqual(r['compressor_norm']['calls'],1)
        self.assertEqual(r['compressor_state_pool']['calls'],3)
        self.assertEqual(r['hc_pre']['calls'],81)
        self.assertEqual(r['sparse_attention_compressed']['calls'],38)
        self.assertTrue(all(x['source']['line']>0 and x['estimated_us'] is None for x in r.values()))


if __name__=='__main__':
    unittest.main()
