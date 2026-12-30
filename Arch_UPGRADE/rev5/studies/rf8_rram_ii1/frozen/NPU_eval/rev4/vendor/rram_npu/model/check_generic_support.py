#!/usr/bin/env python3
"""Generic-support regression checks, including self-contained cb23e0e bytes.

Run: python3 model/check_generic_support.py
Pure Python standard library. Baseline sources come from the repository git object.
"""
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ffn_perf as ffn

ROOT = Path(__file__).resolve().parents[1]
BASELINE = None


def cli(*args):
    return subprocess.run([sys.executable, str(ROOT / 'model/ffn_perf.py'), *args],
                          capture_output=True, text=True, cwd=ROOT)


def legacy_output(script, *args):
    """Run immutable baseline code without external files or a saved output."""
    with tempfile.TemporaryDirectory(prefix='rram-generic-baseline-') as temporary:
        directory = Path(temporary)
        for filename in ('ffn_perf.py', 'models.json', 'noc_check.py', 'up_tree_sim.py'):
            saved = subprocess.run(['git', 'show', 'cb23e0e:model/' + filename],
                                   capture_output=True, cwd=ROOT, check=True)
            (directory / filename).write_bytes(saved.stdout)
        result = subprocess.run([sys.executable, str(directory / script), *args],
                                capture_output=True, cwd=directory, check=True)
        return result.stdout


class FormatChecks(unittest.TestCase):
    def test_preset_policy(self):
        for key, model in ffn.load_models().items():
            self.assertEqual(set(model['chip_formats']), {'routed', 'shared', 'dense'}, key)
            for cls, fmt in model['chip_formats'].items():
                present = {'routed': bool(model['n_routed']),
                           'shared': bool(model['n_shared']),
                           'dense': bool(model['layers_dense'])}[cls]
                self.assertEqual(fmt is not None, present, (key, cls))
        self.assertEqual(ffn.load_models()['deepseek-v4.1-flash']['chip_formats'],
                         {'routed': 'fp4', 'shared': 'fp8', 'dense': None})

    def test_partial_scale_blocks_and_padding(self):
        self.assertEqual(ffn.matrix_words(64, 128, 8, 32/128, scale_block=128), (64, 4))
        self.assertEqual(ffn.matrix_words(64, 128, 8, 16/128, scale_block=128), (64, 2))
        for k in (32, 64, 128, 160, 256):
            for cols in (1, 4, 8, 45, 72, 80, 128):
                for fmt, (wb, sb, block) in ffn.WFORMATS.items():
                    cpw = 32 // wb
                    stored = ffn.cdiv(cols, cpw) * cpw
                    weights = ffn.cdiv(k, 32) * (stored // cpw)
                    scales = (ffn.cdiv(k, block) * ffn.cdiv(stored*sb, 1024)
                              if block == 128 else ffn.cdiv(ffn.cdiv(k, block)*stored*sb, 1024))
                    self.assertEqual(ffn.matrix_words(k, cols, wb, sb/block, scale_block=block),
                                     (weights, scales), (fmt, k, cols))
        self.assertEqual(ffn.pass_words(5120, 2304, 4, 8/32), (1530, 765))

    def test_default_and_imported_overrides(self):
        m = ffn.load_models()['deepseek-v4.1-flash']
        ffn.configure(m)
        self.assertEqual((ffn.W_BITS, ffn.SH_W_BITS), (4, 8))
        self.assertEqual((ffn.PASS, ffn.SH_PASS), (2295, 4455))
        # Hand counts: 160 GU k-blocks / 72 D k-blocks and 72 / 80 columns.
        pass_words = {'fp4': 2295, 'fp8': 4455, 'fp8-f32': 4494,
                      'fp8-bf16': 4436, 'int4': 2430, 'bf16': 8640}
        for fmt, (wb, sb, block) in ffn.WFORMATS.items():
            ffn.configure(m, routed=fmt)
            self.assertEqual(ffn.W_BITS, wb)
            self.assertEqual(ffn.SH_W_BITS, 8)
            self.assertEqual(ffn.SCALE_BITS_PER_W, sb/block)
            self.assertEqual(ffn.PASS, pass_words[fmt])
        ffn.configure(m, routed='fp8-f32', shared='bf16')
        self.assertEqual((ffn.W_BITS, ffn.SH_W_BITS), (8, 16))

    def test_cli_all_weight_formats(self):
        for fmt in ffn.WFORMATS:
            result = cli('--model', 'deepseek-v4.1-flash', '--wdtype', fmt, '--trials', '1')
            self.assertEqual(result.returncode, 0, (fmt, result.stderr))

    def test_absent_class_imported_errors(self):
        cases = [('minimax-m2', {'shared': 'fp8'}),
                 ('qwen3-32b', {'routed': 'fp8'}),
                 ('qwen3-32b', {'shared': 'fp8'}),
                 ('deepseek-v4.1-flash', {'dense': 'fp8'})]
        for key, flags in cases:
            with self.assertRaises(ValueError, msg=(key, flags)):
                ffn.configure(ffn.load_models()[key], **flags)

    def test_mixed_overrides_survive_derived_layers(self):
        model = ffn.load_models()['deepseek-v3.2']
        for kind, _, preset in ffn.layer_presets(model):
            ffn.configure(preset, routed='int4', shared='fp8', dense='bf16')
            self.assertEqual(ffn.FORMATS, {'routed': 'int4', 'shared': 'fp8', 'dense': 'bf16'})
            if kind == 'dense':
                self.assertEqual((ffn.N_ROUTED, ffn.N_SHARED, ffn.W_BITS, ffn.SH_W_BITS), (0, 1, 16, 16))
            else:
                self.assertEqual((ffn.W_BITS, ffn.SH_W_BITS), (4, 8))

    def test_k3_visit_shapes_and_shared_class(self):
        import model_fit
        model = ffn.load_models()['kimi-k3']
        visits = ffn.visit_presets(model)
        self.assertEqual([name for name, _ in visits], ['routed', 'shared'])
        routed, shared = [preset for _, preset in visits]
        ffn.configure(routed, shared='bf16')
        self.assertEqual((ffn.HIDDEN, ffn.N_ROUTED, ffn.TOP_K, ffn.N_SHARED), (3584, 896, 16, 0))
        self.assertEqual(ffn.OUT_BYTES, 7168)
        routed_bytes = ffn.layer_bytes()
        ffn.configure(shared, shared='bf16')
        self.assertEqual(ffn.ACTIVE_CLASS, 'shared')
        self.assertEqual((ffn.HIDDEN, ffn.INTER, ffn.N_ROUTED, ffn.N_SHARED), (7168, 6144, 0, 1))
        self.assertEqual((ffn.SH_VSPLIT, ffn.vinter(ffn.SHARED_INTER)), (3, 2048))
        self.assertEqual((ffn.W_BITS, ffn.SH_W_BITS), (16, 16))
        self.assertEqual((ffn.OUT_BYTES, ffn.IN_BYTES), (14336, 7424))
        shared_bytes = ffn.layer_bytes()
        self.assertEqual(model_fit.fit_row(shared, None, 4, shared='bf16')['b_fit'], 45)
        kinds = ffn.layer_presets(model)
        self.assertEqual([(name, n) for name, n, _ in kinds], [('dense', 1), ('routed', 92), ('shared', 92)])
        summed = 0
        for name, _, preset in kinds:
            if name != 'dense':
                ffn.configure(preset, shared='bf16')
                summed += ffn.layer_bytes()
        self.assertEqual(summed, routed_bytes + shared_bytes)


    def test_packing_tie_break_includes_dedicated_chip(self):
        import model_fit as engine
        rows = [{'bytes': 3e9, 'service_s': t, 'class': cls}
                for t, cls in [(1, 'dense'), (1, 'dense'), (10, 'moe'), (10, 'moe')]]
        # One dedicated EP chip masks all services below 100 s. The optimum
        # packs dense together and MoE together, with no within-chip change.
        result = engine.pack_frontier(rows, service_floor=100)[0]
        self.assertEqual((result['chips']+1, result['max_service_s'], result['class_changes']), (3, 100, 0))
        self.assertEqual([b['end_layer'] for b in result['bins']], [2, 4])


    def test_model_fit_overrides_skip_absent_classes(self):
        result = subprocess.run([sys.executable, str(ROOT / 'model/model_fit.py'),
                                 '--models', 'qwen3-32b,minimax-m2', '--wdtype', 'fp8',
                                 '--shared-wdtype', 'fp8', '--dense-wdtype', 'bf16', '--trials', '1'],
                                capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('qwen3-32b d=bf16', result.stdout)
        self.assertIn('minimax-m2 r=fp8', result.stdout)

    def test_cli_native_and_class_errors(self):
        result = cli('--model', 'deepseek-v3.2', '--wdtype', 'int4',
                     '--shared-wdtype', 'fp8', '--dense-wdtype', 'bf16', '--trials', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        result = cli('--model', 'qwen3-32b', '--dense-wdtype', 'bf16', '--trials', '1')
        self.assertEqual(result.returncode, 0, result.stderr)
        for args in [('--model','minimax-m2','--shared-wdtype','fp8'),
                     ('--model','qwen3-32b','--wdtype','fp4'),
                     ('--model','deepseek-v4.1-flash','--dense-wdtype','fp8')]:
            result = cli(*args)
            self.assertNotEqual(result.returncode, 0, args)

    def test_saved_legacy_bytes(self):
        actual = cli('--shared-wdtype', 'fp4', '--overhead', '64', '--rram-lat', '1', '--step-edge', '0')
        self.assertEqual(actual.returncode, 0, actual.stderr)
        expected = (Path(BASELINE).read_bytes() if BASELINE else
                    legacy_output('ffn_perf.py', '--shared-wdtype', 'fp4', '--overhead', '64', '--rram-lat', '1'))
        # The legacy concurrent-request column was wrong (R3: it omitted
        # t_other); compare everything else byte for byte.
        def strip_concurrency(text):
            return b'\n'.join(line.rsplit(None, 1)[0] if line.startswith((b'  pipeline ', b'  ep ')) else line
                              for line in text.split(b'\n'))
        self.assertEqual(strip_concurrency(actual.stdout.encode()), strip_concurrency(expected))

    def test_default_noc_and_up_legacy_bytes(self):
        for script in ('noc_check.py', 'up_tree_sim.py'):
            actual = subprocess.run([sys.executable, str(ROOT / 'model' / script)],
                                    capture_output=True, cwd=ROOT, check=True)
            self.assertEqual(actual.stdout, legacy_output(script), script)


    def test_metadata_depth_and_fixed_capacity(self):
        import metadata_check as metadata
        self.assertEqual(metadata.metadata_size([1]*128, layer_slots=128), 49408)
        self.assertEqual(metadata.metadata_size([1]*93, layer_slots=128), 35968)
        self.assertEqual(metadata.metadata_size([2]*64), 47360)
        self.assertEqual(metadata.metadata_size([1]*128, 64, 128), 50432)
        for classes, recipes, depth in [([1]*65, 0, 64), ([1]*129, 0, 128),
                                         ([3]*64, 0, 64), ([2]*128, 0, 128),
                                         ([1]*128, 65, 128), ([0], 0, 64)]:
            with self.assertRaises(ValueError):
                metadata.metadata_size(classes, recipes, depth)
        metadata.validate_regions([(0, 100), (100, 100)], 712)
        for regions in [[(0, 101), (100, 100)], [(200, 1)], [(-1, 2)], [(0, 0)]]:
            with self.assertRaises(ValueError):
                metadata.validate_regions(regions, 712)

    def test_accepted_timing_edges_sweeps_and_bias(self):
        self.assertEqual((ffn.OVERHEAD, ffn.STEP_EDGE, ffn.COLD_START, ffn.SWEEP_OVERHEAD),
                         (16, 0, 121, 8))
        overlap = ffn.effective_overhead(16, 1)
        self.assertEqual(overlap, 16)
        self.assertEqual(ffn.effective_overhead(64, 1), 65)
        self.assertEqual(ffn.bias_words(2880, 1472, True), 2)
        self.assertEqual(ffn.bias_words(8192, 2304, True), 4)
        for disabled in (False, None, 'UNVERIFIED'):
            self.assertEqual(ffn.bias_words(2880, 1472, disabled), 0)
        for floor in (False, True):
            for hidden in (5120, 7168, 8192):
                for fmt in ffn.WFORMATS:
                    wb, sb, block = ffn.WFORMATS[fmt]
                    scale = ffn.ScalePerWeight(sb, block)
                    gu, down = ffn.pass_words(hidden, 2048, wb, scale)
                    words = max(gu+down, ffn.bus_cycles(4, hidden, 2048),
                                gu+4*2*2048/64+ffn.H_LAT) if floor else gu+down
                    actual = ffn.pass_compute_cycles(hidden, 2048, wb, scale, 4,
                                                     overlap, bus_floor=floor)
                    self.assertEqual(actual, words+16+(ffn.d_sweeps(hidden)-1)*8)
        ffn.configure(ffn.load_models()['deepseek-v4.1-flash'])
        warm = ffn.step_cycles([1, 8, 20], 20, 4, overlap)[0]
        self.assertEqual(ffn.step_cycles([1, 8, 20], 20, 4, overlap,
                                        cold_start=True)[0]-warm, 121)
        self.assertEqual(ffn.step_cycles([1, 8, 20], 20, 4, overlap,
                                        step_edge=7)[0]-warm, 7)

    def test_numeric_modes(self):
        import numeric_check
        result = numeric_check.check()
        self.assertGreaterEqual(result['cases'], 32)
        self.assertEqual(result['cancellation_vacc0'][0], 0.0)
        self.assertEqual(result['cancellation_vacc1'][0], 256.0)

    def test_all_header_buffer_admission_corners(self):
        import model_fit
        # Hand limits from fixed 339968 B ingress and 40960 B y banks.
        expected = {(5120, 32): 64, (5120, 64): 63, (5120, 96): 63,
                    (7168, 32): 45, (7168, 64): 45, (7168, 96): 45,
                    (8192, 32): 40, (8192, 64): 39, (8192, 96): 39}
        for (hidden, header), limit in expected.items():
            self.assertEqual(model_fit.record_limits(hidden, header)['b_max'], limit)
            self.assertEqual(model_fit.admit_batch(hidden, header, limit), limit)
            with self.assertRaises(ValueError, msg=(hidden, header, limit)):
                model_fit.admit_batch(hidden, header, limit+1)


    def test_metadata_logical_crc_and_raw_scan_are_separate(self):
        import metadata_check as metadata
        import struct
        self.assertEqual(metadata.crc32c(b'123456789'), 0xe3069283)
        used = metadata.metadata_size([1], recipe_count=1)
        self.assertEqual(used, 656)
        image = bytearray(metadata.METADATA_BYTES)
        struct.pack_into('<I', image, metadata.META_USED_BYTES_OFFSET, used)
        image[256:used] = bytes((index*17+3) % 256 for index in range(used-256))
        logical = metadata.logical_metadata_crc(image, used)
        struct.pack_into('<I', image, metadata.META_CRC_OFFSET, logical)
        result = metadata.validate_metadata_image_crcs(image, used)
        self.assertEqual(result['scan_words'], 6)
        self.assertEqual(result['scan_bytes'], 768)
        self.assertEqual(result['checked_area'], 0)
        self.assertEqual(result['logical_crc32c'], logical)
        self.assertEqual(result['raw_meta_scan_expect'], metadata.crc32c(image[:768]))
        self.assertNotEqual(result['raw_meta_scan_expect'], logical)
        for offset in (10, metadata.META_CRC_OFFSET, 500, 700, 900):
            damaged = bytearray(image)
            damaged[offset] ^= 1
            with self.assertRaises(ValueError, msg=offset):
                metadata.validate_metadata_image_crcs(damaged, used)

    def test_striped_capacity_and_register_state(self):
        import metadata_check as meta
        result = meta.striped_capacity()
        self.assertEqual(result['common_payload_words_per_area'], 1220191)
        self.assertEqual(result['common_payload_bytes'], 9995804672)
        self.assertEqual(meta.added_tile_registers(rram_lat=1)
                         ['total_added_bytes_per_chip'], 104448)
        self.assertEqual(meta.MAX_CLASS_REGIONS, 177)
        with self.assertRaises(ValueError):
            meta.metadata_size([3])

    def test_trimmed_y_packets_and_supported_hidden_bound(self):
        import up_tree_sim as up
        # FP32 splits 40/6 columns: first segment 190 beats, second 64.
        for fmt, expected in [('bf16', 127), ('fp32', 254)]:
            geometry = up.shape_geometry(2912, 2304, partial_y=fmt)
            self.assertEqual(sum(up.lower_bound(s['tile_phits'])
                                 for s in geometry['y_segments']), expected)
            pieces = sorted((p['offset'], p['length']) for s in geometry['y_segments']
                            for p in s['dma_pieces'])
            cursor = 0
            for offset, length in pieces:
                self.assertEqual(offset, cursor)
                cursor += length
            self.assertEqual(cursor, geometry['output_bytes'])
        tiny = up.shape_geometry(32, 64)
        self.assertEqual(tiny['y_segments'][0]['tile_payloads'][32:], [0]*32)
        self.assertEqual(tiny['y_segments'][0]['tile_phits'][32:], [1]*32)
        for weight_format in ffn.WFORMATS:
            with self.assertRaises(ValueError):
                up.shape_geometry(8224, 2304, wdtype=weight_format)


class FinalPackingChecks(unittest.TestCase):
    def test_worklist_preparation_hand_values(self):
        self.assertEqual(ffn.worklist_prep_cost([5, 5, 8], ep_enabled=True),
                         dict(ranked_id_occurrences=3, distinct_expert_ids=[5, 8],
                              distinct_expert_count=2, dedup_cycles=4,
                              ep_lookup_cycles=2, worklist_prep_cycles=6))
        self.assertEqual(ffn.worklist_prep_cost([5, 5, 8])['worklist_prep_cycles'], 4)
        self.assertEqual(ffn.worklist_prep_cost([], ep_enabled=True)['worklist_prep_cycles'], 0)
        self.assertEqual(ffn.worklist_prep_cost([5, 5, 8], True, True)['worklist_prep_cycles'], 0)
        with self.assertRaises(ValueError):
            ffn.worklist_prep_cost([1024])

    def test_fit_rejects_oversized_global_expert_table(self):
        import model_fit as fit
        preset = dict(ffn.load_models()['gpt-oss-20b'], n_routed=1025)
        with self.assertRaisesRegex(ValueError, 'N_GLOBAL'):
            fit.final_shape(preset, (None, None, None), self.options())

    def test_fit_preserves_duplicate_and_remote_ranked_ids(self):
        from unittest import mock
        import model_fit as fit
        import pass_sched_sim as scheduler
        args = self.options(batch=2, trials=1)
        shape = fit.final_shape(ffn.load_models()['gpt-oss-20b'], (None, None, None), args)
        observed = []
        original = scheduler.estimate_service

        def estimate(*positional, **keywords):
            observed.append((keywords['ranked_ids'], positional[0]))
            return original(*positional, **keywords)

        fit._FINAL_VISIT_CACHE.clear()
        with mock.patch.object(fit.random.Random, 'sample', return_value=[0, 1, 16, 17]):
            with mock.patch.object(scheduler, 'estimate_service', side_effect=estimate):
                result = fit.final_visit(shape, 2, 'replicate', args)
        self.assertTrue(observed)
        for ids, specs in observed:
            self.assertEqual(ids, [0, 1, 16, 17, 0, 1, 16, 17])
            self.assertLess(len({s['expert'] for s in specs if s['class'] == 'routed'}), 4)
        for chip in result['per_chip']:
            self.assertEqual((chip['ranked_id_occurrences'], chip['distinct_expert_count'],
                              chip['dedup_cycles'], chip['ep_lookup_cycles'], chip['worklist_prep_cycles']),
                             (8, 4, 9, 4, 13))

    def test_balanced_contiguous_ep_mapping_and_recipes(self):
        import model_fit as fit
        ranges = [(0, 4), (4, 7), (7, 10)]
        for chip, bounds in enumerate(ranges):
            self.assertEqual(ffn.ep_expert_range(10, 3, chip), bounds)
            for expert in range(*bounds):
                self.assertEqual(ffn.ep_owner(expert, 10, 3), chip)
        recipes = fit.ep_recipes({'experts': 10}, 3, 5, 20)
        self.assertEqual(recipes, [(5, 0, 4, 1, 20, 0, 1, 0),
                                   (5, 4, 3, 1, 21, 0, 1, 0),
                                   (5, 7, 3, 1, 22, 0, 1, 0)])

    def test_service_source_hash_reuses_reads_and_invalidates_edits(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest import mock
        import model_fit as fit
        names = ('model_fit.py', 'ffn_perf.py', 'metadata_check.py',
                 'pass_sched_sim.py', 'up_tree_sim.py', 'models.json')
        original_read = Path.read_bytes
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for index, name in enumerate(names):
                (root/name).write_text('source %d' % index)
            with mock.patch.object(fit, '__file__', str(root/'model_fit.py')):
                with mock.patch.object(Path, 'read_bytes', autospec=True,
                                       side_effect=original_read) as reads:
                    before = fit.service_source_hash()
                    self.assertEqual(reads.call_count, 6)
                    self.assertEqual(fit.service_source_hash(), before)
                    self.assertEqual(reads.call_count, 6)
                    changed = root/'ffn_perf.py'
                    old_stat = changed.stat()
                    replacement = root/'replacement.py'
                    replacement.write_text('Source 1')
                    os.utime(str(replacement), ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
                    replacement.replace(changed)
                    self.assertEqual(changed.stat().st_size, old_stat.st_size)
                    self.assertEqual(changed.stat().st_mtime_ns, old_stat.st_mtime_ns)
                    self.assertNotEqual(fit.service_source_hash(), before)
                    self.assertEqual(reads.call_count, 12)
                    after_replacement = fit.service_source_hash()
                    changed.write_text('source edited')
                    self.assertNotEqual(fit.service_source_hash(), after_replacement)
                    self.assertEqual(reads.call_count, 18)

    @staticmethod
    def options(**overrides):
        from types import SimpleNamespace
        values = dict(batch=4, reuse=4, freq=1e9, overhead=ffn.OVERHEAD,
                      rram_lat=1, step_edge=0, trials=2, seed=1, t_other=100e-6,
                      link=ffn.link_bw(3, 4, 0.8), partial_y='bf16', layer_slots=64,
                      packing_mode='min-chips', chip_budget=None, occupancy_target_us=None,
                      comparison_budget_multiplier=None)
        values.update(overrides)
        return SimpleNamespace(**values)

    def assert_manifest(self, result):
        import metadata_check as metadata
        import model_fit as fit
        packing = result['packing']
        chips = packing['per_chip']
        self.assertEqual(len(chips), packing['selected_chips'])
        self.assertAlmostEqual(max(c['service_s'] for c in chips), packing['max_service_s'])
        for chip in chips:
            self.assertTrue(all(len(slot['regions']) <= 2 for slot in chip['slots']))
            self.assertLessEqual(len(chip['regions']), metadata.MAX_CLASS_REGIONS)
            recipes = [tuple(recipe[key] for key in ('map_id', 'global_first', 'count', 'global_stride',
                                                     'owner_chip', 'local_first', 'local_stride'))
                       for recipe in chip['recipes']]
            maps = {recipe['map_id'] for recipe in chip['recipes']}
            for slot in chip['slots']:
                metadata.validate_class_config('ordinary' if slot['kind'] == 'moe' else slot['kind'],
                                               slot['class_mask'], len(recipes), maps, [slot['map_id']],
                                               n_global=slot['n_global'],
                                               recipes=recipes if slot['map_id'] != 0xffff else None)
            for recipe in chip['recipes']:
                self.assertGreater(recipe['global_stride'], 0)
                self.assertEqual(recipe['global_stride'] & (recipe['global_stride']-1), 0)
                self.assertGreater(recipe['local_stride'], 0)
                self.assertEqual(recipe['local_stride'] & (recipe['local_stride']-1), 0)
            self.assertLessEqual(chip['capacity_bytes'], fit.COMMON_PAYLOAD_BYTES)
            self.assertLessEqual(len(chip['slots']), result['layer_slots'])
            self.assertEqual(chip['capacity_bytes'], sum(r['words'] for r in chip['regions'])*8192)
            self.assertEqual(chip['metadata_bytes'], metadata.metadata_size(
                [len(slot['regions']) for slot in chip['slots']], chip['recipe_count'], result['layer_slots']))
            metadata.validate_regions([(r['base_word'], r['words']) for r in chip['regions']],
                                      fit.WORDS_PER_AREA)

    def test_customer_budget_and_target_selectors(self):
        import model_fit as engine
        model = ffn.load_models()['gpt-oss-20b']
        minimum = engine.final_case(model, (None, None, None), self.options())
        budget = engine.final_case(model, (None, None, None), self.options(
            packing_mode='occupancy', chip_budget=minimum['packing']['minimum_chips']+1))
        target = engine.final_case(model, (None, None, None), self.options(
            packing_mode='occupancy', occupancy_target_us=budget['packing']['max_service_s']*1e6+1e-6))
        for result in (minimum, budget, target):
            self.assert_manifest(result)
        self.assertLessEqual(budget['packing']['max_service_s'], minimum['packing']['max_service_s'])
        self.assertLessEqual(target['packing']['selected_chips'], budget['packing']['selected_chips'])
        with self.assertRaises(ValueError):
            engine.final_case(model, (None, None, None), self.options(
                packing_mode='occupancy', chip_budget=minimum['packing']['minimum_chips']-1))

    def test_k3_unique_weights_visit_outputs_and_placements(self):
        import model_fit as engine
        model = ffn.load_models()['kimi-k3']
        expected = 0
        for _, count, preset in ffn.layer_presets(model):
            ffn.configure(preset)
            expected += count*ffn.layer_bytes()
        cases = []
        for depth in (64, 128):
            for placement in ('colocated', 'disjoint'):
                result = engine.final_case(model, (None, None, None),
                                           self.options(layer_slots=depth), k3_placement=placement)
                self.assert_manifest(result)
                chips = result['packing']['per_chip']
                self.assertEqual(sum(c['capacity_bytes'] for c in chips), expected)
                visits = {v['kind']: v for v in result['visits']}
                self.assertEqual(set(visits), {'dense', 'routed', 'shared'})
                self.assertEqual(visits['routed']['shape']['shared_count'], 0)
                self.assertEqual(visits['routed']['shape']['hidden'], 3584)
                self.assertEqual(visits['shared']['shape']['hidden'], 7168)
                self.assertEqual(visits['shared']['shape']['shared']['vsplit'], 3)
                self.assertEqual(visits['shared']['shape']['shared']['iv'], 2048)
                self.assertEqual(visits['shared']['shape']['b_max'], 45)
                self.assertEqual(result['t_other_charges'], 93)
                self.assertGreater(visits['routed']['result']['aggregate_input_bytes'], 0)
                self.assertGreater(visits['shared']['result']['aggregate_output_bytes'], 0)
                completion = []
                for routed, shared in zip(visits['routed']['result']['completion_trials_s'],
                                          visits['shared']['result']['completion_trials_s']):
                    if placement == 'colocated':
                        local = list(routed)
                        local[0] += shared[0]
                        completion.append(max(local))
                    else:
                        completion.append(max(max(routed), shared[0]))
                self.assertAlmostEqual(result['main_layer_latency_s'], sum(completion)/len(completion))
                associations = {}
                for chip in chips:
                    for slot in chip['slots']:
                        associations.setdefault(slot['logical_layer'], []).append(slot['kind'])
                self.assertEqual(associations[0], ['dense'])
                for layer in range(1, 93):
                    self.assertEqual(associations[layer].count('shared'), 1)
                    self.assertGreaterEqual(associations[layer].count('routed'), 2)
                cases.append(result)
        self.assertEqual(len({r['main_layer_weight_bytes'] for r in cases}), 1)

    def test_final_ep_precision_replication_owner_and_links(self):
        import model_fit as engine
        model = ffn.load_models()['qwen3.8-2.4t']
        args = self.options()
        shape = engine.final_shape(model, (None, None, None), args)
        chips = engine.final_required_chips(shape)
        self.assertEqual(chips, 2)
        self.assertEqual(shape['experts'] % 2, 0)
        narrow = engine.final_visit(shape, chips, 'replicate', args)
        wide = engine.final_visit(shape, chips, 'replicate', self.options(partial_y='fp32'))
        self.assertEqual(wide['aggregate_output_bytes'], narrow['aggregate_output_bytes']*2)
        self.assertEqual(wide['aggregate_input_bytes'], narrow['aggregate_input_bytes'])
        for left, right in zip(narrow['per_chip'], wide['per_chip']):
            self.assertEqual(left['capacity_bytes'], right['capacity_bytes'])
            self.assertTrue(any(r['weight_class'] == 'shared' for r in left['regions']))
        # Replicated shared passes cover all tokens once, on one expert home.
        routed_only = dict(shape, shared_count=0)
        routed_only.pop('shared')
        routed = engine.final_visit(routed_only, chips, 'replicate', args)
        import random
        import math
        rng = random.Random(args.seed)
        expected = [0.0]*chips
        for _ in range(args.trials):
            owners = [0]*chips
            for _ in range(args.batch):
                rank = rng.sample(range(shape['experts']), shape['top_k'])
                # This fixture has two equal contiguous expert ranges.
                owners[0 if rank[0] < shape['experts']//2 else 1] += 1
            for chip, count in enumerate(owners):
                expected[chip] += math.ceil(count/4)*shape['shared_count']*shape['shared']['vsplit']/args.trials
        for chip in range(chips):
            extra = narrow['per_chip'][chip]['passes']-routed['per_chip'][chip]['passes']
            self.assertAlmostEqual(extra, expected[chip])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--legacy-baseline')
    args = parser.parse_args()
    BASELINE = args.legacy_baseline
    unittest.main(argv=[sys.argv[0]], verbosity=2)
