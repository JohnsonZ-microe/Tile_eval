#!/usr/bin/env python3
"""Persistent image admission sizes from chip_arch v0.6 section 6.7a.

Control registers are separate from SRAM. This checks the fixed area-0
metadata reservation; it does not estimate physical register area.
"""
import argparse
import json

import ffn_perf as ffn

METADATA_BYTES = 65536
HEADER_BYTES = 256
SLOT_BYTES = 32
CLASS_BYTES = 64
DIRECTORY_BYTES = 288
RECIPE_BYTES = 16
MAX_RECIPES = 64
MAX_CLASS_REGIONS = 177
HUB_SLOT_HEADER_BYTES = 32
HUB_MAX_CLASSES_PER_SLOT = 2
HUB_DIRECTORY_BYTES = 24
MAX_VISIT_SLOTS = 128
HUB_DEDUP_CONTEXTS = 2
HUB_DEDUP_ENTRIES = 1024
HUB_DEDUP_INDEX_BITS = 10
HUB_DEDUP_VALID_BITS = 1
META_USED_BYTES_OFFSET = 20
META_CRC_OFFSET = 36


def crc32c(data):
    """Reflected Castagnoli CRC, initial/final XOR FFFFFFFF, stored byte order."""
    crc = 0xffffffff
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    return crc ^ 0xffffffff


def logical_metadata_crc(image, used_bytes):
    """Logical header CRC masks its own u32 field and excludes unused tail."""
    if type(used_bytes) is not int or not HEADER_BYTES <= used_bytes <= METADATA_BYTES:
        raise ValueError('invalid metadata used_bytes')
    if used_bytes % 16 or len(image) < used_bytes:
        raise ValueError('metadata length must cover aligned used_bytes')
    logical = bytearray(image[:used_bytes])
    logical[META_CRC_OFFSET:META_CRC_OFFSET+4] = bytes(4)
    return crc32c(logical)


def validate_metadata_image_crcs(image, used_bytes):
    """CRC/padding checks only; geometry, recipes and directory require admission.

    Raw SCAN covers ceil(used_bytes/128) words, including the stored logical
    CRC and zero end padding. Its expected CRC is derived from image bytes;
    it is not a new persistent field and is never the masked header CRC.
    """
    if len(image) != METADATA_BYTES:
        raise ValueError('metadata image must contain the complete fixed reservation')
    logical = logical_metadata_crc(image, used_bytes)
    header_used = int.from_bytes(image[META_USED_BYTES_OFFSET:META_USED_BYTES_OFFSET+4], 'little')
    if header_used != used_bytes:
        raise ValueError('header used_bytes mismatch')
    if any(image[used_bytes:]):
        raise ValueError('unused metadata tail/end padding must be zero')
    stored = int.from_bytes(image[META_CRC_OFFSET:META_CRC_OFFSET+4], 'little')
    if stored != logical:
        raise ValueError('logical metadata CRC mismatch')
    words = (used_bytes+127)//128
    return dict(logical_crc32c=logical, raw_meta_scan_expect=crc32c(image[:words*128]),
                scan_words=words, scan_bytes=words*128, checked_area=0)


def metadata_size(classes_per_slot, recipe_count=0, layer_slots=64):
    """Return serialized bytes, rejecting unsupported or overflowing layouts."""
    classes = list(classes_per_slot)
    if layer_slots not in (64, 128) or len(classes) > layer_slots:
        raise ValueError('active visit count exceeds selected 64/128 depth')
    if any(type(n) is not int or not 1 <= n <= HUB_MAX_CLASSES_PER_SLOT for n in classes):
        raise ValueError('each active visit must enable one or two classes')
    if type(recipe_count) is not int or not 0 <= recipe_count <= MAX_RECIPES:
        raise ValueError('EP recipe count exceeds MAX_RECIPES=64')
    used = (HEADER_BYTES + len(classes)*SLOT_BYTES
            + sum(classes)*(CLASS_BYTES + DIRECTORY_BYTES)
            + recipe_count*RECIPE_BYTES)
    if used > METADATA_BYTES:
        raise ValueError('metadata overflow: %d > %d B' % (used, METADATA_BYTES))
    return used


def validate_class_config(visit_kind, class_mask, recipe_count, map_ids, referenced_map_ids,
                          n_global=1024, recipes=None):
    """Check legal classes and recipe references before TABLE_VALID (M20/M21)."""
    legal = {'ordinary': (1, 3), 'routed': (1,), 'shared': (2,), 'dense': (4,)}
    if visit_kind not in legal or class_mask not in legal[visit_kind]:
        raise ValueError('CLASS_CONFIG: illegal CLASS_MASK for visit kind')
    if type(recipe_count) is not int or not 0 <= recipe_count <= MAX_RECIPES:
        raise ValueError('CLASS_CONFIG: recipe count exceeds MAX_RECIPES=64')
    ids = set(map_ids)
    if any(type(x) is not int or not 0 <= x < 0xffff for x in ids):
        raise ValueError('EP_MAP: invalid map ID')
    if any(x != 0xffff and x not in ids for x in referenced_map_ids):
        raise ValueError('EP_MAP: referenced map does not exist')
    if type(n_global) is not int or not 1 <= n_global <= 1024:
        raise ValueError('CLASS_CONFIG: N_GLOBAL must be in 1..1024')
    if recipes is None:
        return
    if len(recipes) != recipe_count:
        raise ValueError('EP_MAP: recipe count mismatch')
    global_used, local_used = set(), set()
    for recipe in recipes:
        if len(recipe) != 7 or any(type(x) is not int or not 0 <= x <= 0xffff
                                   for x in recipe):
            raise ValueError('EP_MAP: recipe fields must be u16 integers')
        map_id, first, count, stride, owner, local_first, local_stride = recipe
        if map_id not in ids or not 0 <= owner < 65536:
            raise ValueError('EP_MAP: invalid recipe map or owner')
        if any(type(x) is not int or x <= 0 or x & (x-1)
               for x in (stride, local_stride)):
            raise ValueError('EP_MAP: recipe strides must be powers of two')
        if type(count) is not int or count <= 0 or first < 0 or local_first < 0:
            raise ValueError('EP_MAP: invalid recipe bounds')
        for offset in range(count):
            expert = first + offset*stride
            local = local_first + offset*local_stride
            if expert >= n_global or local >= 1024:
                raise ValueError('EP_MAP: recipe exceeds expert bounds')
            global_key, local_key = (map_id, expert), (map_id, owner, local)
            if global_key in global_used or local_key in local_used:
                raise ValueError('EP_MAP: recipes must be disjoint')
            global_used.add(global_key)
            local_used.add(local_key)
    for map_id in set(referenced_map_ids) - {0xffff}:
        covered = {expert for installed, expert in global_used if installed == map_id}
        if covered != set(range(n_global)):
            raise ValueError('EP_MAP: recipes must cover the referenced expert range')


def validate_regions(regions, words_per_area):
    """Check common class ranges plus area-0's fixed metadata reservation.

    Every class region has the same word bounds in all 64 areas. Area 0 is
    therefore the limiting area. Regions are (base_word, n_words) pairs.
    """
    if type(words_per_area) is not int or words_per_area < METADATA_BYTES//128:
        raise ValueError('invalid area capacity')
    limit = words_per_area - METADATA_BYTES//128
    previous_end = 0
    for base, count in sorted(regions):
        if type(base) is not int or type(count) is not int or base < 0 or count <= 0:
            raise ValueError('invalid class region')
        if base < previous_end:
            raise ValueError('class regions overlap')
        if base + count > limit:
            raise ValueError('class region exceeds area-0 payload capacity')
        previous_end = base + count


def examples():
    cases = [('64 one-class visits', 64, 1, 64),
             ('64 two-class visits', 64, 2, 64),
             ('64 three-class visits', 64, 3, 64),
             ('128 one-class visits', 128, 1, 128),
             ('128 two-class visits', 128, 2, 128),
             ('K3 93 one-class visits', 93, 1, 128)]
    rows = []
    for label, slots, classes, depth in cases:
        try:
            used = metadata_size([classes]*slots, layer_slots=depth)
            rows.append(dict(layout=label, slots=slots, depth=depth,
                             used_bytes=used, max_recipes=min(MAX_RECIPES, (METADATA_BYTES-used)//RECIPE_BYTES),
                             admitted=True))
        except ValueError as exc:
            rows.append(dict(layout=label, slots=slots, depth=depth,
                             admitted=False, reason=str(exc)))
    return rows


def added_tile_registers(reuse=4, tiles=64, rram_lat=1, prefetch_words=None,
                         bias_bytes=256, up_slice_bytes=576, h_up_bytes=288):
    """Incremental tile data flops (M18/M19/M22); no block or cross-phase bias bank.

    Bias uses one phase-local <=2-word context. Up path has two shared 288 B
    slice slots plus one dedicated 288 B H_UP slot. Tags, execution contexts and control bits are excluded.
    """
    if reuse != 4 or tiles != 64:
        raise ValueError('implemented storage contract is R=4 and 64 tiles')
    if type(rram_lat) is not int or not 1 <= rram_lat <= 4:
        raise ValueError('RRAM latency must be in 1..4')
    depth = rram_lat + 1
    if prefetch_words is not None and prefetch_words != depth:
        raise ValueError('prefetch depth must equal RRAM_LAT+1')
    if not 0 <= bias_bytes <= 256 or up_slice_bytes != 576 or h_up_bytes != 288:
        raise ValueError('bias context <=256 B; shared slots total 576 B; H_UP slot is 288 B')
    scales = 256
    prefetch = depth * 128
    parts = {'added_scale_control': scales, 'prefetch_data': prefetch,
             'bias_phase_data': bias_bytes, 'up_slice_data': up_slice_bytes,
             'dedicated_h_up_data': h_up_bytes}
    result = {'rram_lat': rram_lat, 'prefetch_words': depth,
              'minimum_latency_depth_words': rram_lat,
              'prefetch_rtl_margin_bytes_per_tile': 128,
              'prefetch_rtl_margin_bytes_per_chip': 128 * tiles}
    for name, value in parts.items():
        result[name + '_bytes_per_tile'] = value
        result[name + '_bytes_per_chip'] = value * tiles
    result['total_added_bytes_per_tile'] = sum(parts.values())
    result['total_added_bytes_per_chip'] = sum(parts.values()) * tiles
    # P3-11 (user 2026-10-07): D-commit buffer, 80 rows x R FP32, drains one y row/cycle.
    # Counted separately from the M18/M19/M22 additions above (chip_arch section 9 row).
    d_commit = 80 * reuse * 4
    result['d_commit_buffer_bytes_per_tile'] = d_commit
    result['d_commit_buffer_bytes_per_chip'] = d_commit * tiles
    return result


def hub_registers():
    """Packed RF tables and named validity masks (M21/M24).

    APB record strides do not determine physical RF allocation. Expected
    area CRCs remain in firmware/metadata, outside these hardware tables.
    Metadata directory records stay 288 B; each RF mirror keeps only 24 B.
    """
    maximum_legal = max(c for c in range(METADATA_BYTES // CLASS_BYTES + 1)
                        if (c+1)//2 <= MAX_VISIT_SLOTS
                        and HEADER_BYTES + ((c+1)//2)*SLOT_BYTES
                        + c*(CLASS_BYTES+DIRECTORY_BYTES) <= METADATA_BYTES)
    visits = MAX_VISIT_SLOTS * (HUB_SLOT_HEADER_BYTES
                               + HUB_MAX_CLASSES_PER_SLOT*CLASS_BYTES)
    recipes = MAX_RECIPES * RECIPE_BYTES
    directory = MAX_CLASS_REGIONS * HUB_DIRECTORY_BYTES
    valid_bits = MAX_VISIT_SLOTS + MAX_RECIPES + MAX_CLASS_REGIONS
    validity_bytes = (valid_bits + 7)//8
    scan_valid = 64//8
    # Actual SCAN results use the existing result bank for firmware reads.
    # Expected per-area CRCs are not copied into the hub directory RF.
    scan_results = 64 * 4
    dedup_index_per_context = (HUB_DEDUP_ENTRIES * HUB_DEDUP_INDEX_BITS + 7)//8
    dedup_valid_per_context = (HUB_DEDUP_ENTRIES * HUB_DEDUP_VALID_BITS + 7)//8
    dedup_per_context = dedup_index_per_context + dedup_valid_per_context
    dedup_index_rf = HUB_DEDUP_CONTEXTS * dedup_index_per_context
    dedup_valid_flops = HUB_DEDUP_CONTEXTS * dedup_valid_per_context
    return dict(max_recipes=MAX_RECIPES, max_class_regions=MAX_CLASS_REGIONS,
                metadata_max_legal_class_regions=maximum_legal,
                max_classes_per_slot=HUB_MAX_CLASSES_PER_SLOT,
                packed_slot_header_bytes=HUB_SLOT_HEADER_BYTES,
                visit_table_rf_bytes=visits, recipe_flop_bytes=recipes,
                directory_mirror_rf_bytes=directory,
                dedup_index_rf_bytes=dedup_index_rf,
                dedup_valid_flop_bytes=dedup_valid_flops,
                dedup_contexts=HUB_DEDUP_CONTEXTS,
                dedup_entries_per_context=HUB_DEDUP_ENTRIES,
                dedup_index_bits_per_entry=HUB_DEDUP_INDEX_BITS,
                dedup_valid_bits_per_entry=HUB_DEDUP_VALID_BITS,
                dedup_bytes_per_context=dedup_per_context,
                dedup_total_bytes=HUB_DEDUP_CONTEXTS * dedup_per_context,
                total_hub_control_rf_bytes=visits+directory+dedup_index_rf,
                table_validity_flop_bits=valid_bits,
                table_validity_flop_bytes=validity_bytes,
                scan_valid_flop_bytes=scan_valid,
                total_validity_mask_flop_bytes=validity_bytes+scan_valid,
                scan_crc_result_flop_bytes=scan_results,
                total_named_hub_control_flop_bytes=(validity_bytes+scan_valid+scan_results
                                                   + recipes+dedup_valid_flops),
                expected_area_crc_storage='firmware / serialized metadata',
                recipe_lookup='64 parallel flop recipes; 1 cycle per distinct expert ID; '
                              'power-of-two strides; fully charged, no overlap',
                dedup_pass='1 valid-clear cycle + 1 cycle per ranked ID occurrence')


def check():
    assert crc32c(b'123456789') == 0xe3069283
    good = [(7, 0, 2, 2, 0, 0, 1), (7, 1, 2, 2, 1, 0, 1)]
    validate_class_config('routed', 1, 2, [7], [7], 4, good)
    for row in [(7, 0, 1, 65536, 0, 0, 1), (7, 0, 1, 1, 0, 0, 65536),
                (7, 0, 1, 1, 0.5, 0, 1)]:
        try:
            validate_class_config('routed', 1, 1, [7], [7], 1, [row])
        except ValueError:
            pass
        else:
            raise AssertionError('recipe field outside u16 encoding accepted')
    bad = [(7, 0, 2, 3, 0, 0, 1)]
    for count, maximum, rows in [(1, 4, bad), (2, 4, [good[0], good[0]]),
                                  (2, 4, [good[0], (7, 1, 2, 2, 0, 0, 1)]),
                                  (2, 1025, good), (1, 4, [good[0]])]:
        try:
            validate_class_config('routed', 1, count, [7], [7], maximum, rows)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid recipe geometry/global bound accepted')
    validate_class_config('ordinary', 3, 64, [7], [7, 0xffff])
    for kind, mask, count, ids, refs in [('ordinary', 7, 0, [], []), ('dense', 3, 0, [], []),
                                         ('shared', 2, 65, [7], [7]), ('routed', 1, 1, [7], [8])]:
        try:
            validate_class_config(kind, mask, count, ids, refs)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid class/recipe/map config accepted')
    assert metadata_size([1]*128, 64, 128) == 50432
    assert metadata_size([2]*64, 64, 64) == 48384
    try:
        metadata_size([1], 65)
    except ValueError as exc:
        assert 'MAX_RECIPES' in str(exc)
    else:
        raise AssertionError('recipe65 accepted')
    try:
        metadata_size([3])
    except ValueError as exc:
        assert 'one or two' in str(exc)
    else:
        raise AssertionError('three classes per slot accepted')
    state = added_tile_registers()
    assert state['total_added_bytes_per_tile'] == 1632
    assert state['total_added_bytes_per_chip'] == 104448
    for latency in (1, 2, 4):
        data = added_tile_registers(rram_lat=latency)
        assert data['prefetch_words'] == latency + 1
        assert data['total_added_bytes_per_tile'] == 1632 + (latency-1)*128
    hub = hub_registers()
    assert hub['total_hub_control_rf_bytes'] == 27288
    assert hub['total_validity_mask_flop_bytes'] == 55
    assert hub['total_named_hub_control_flop_bytes'] == 1591
    assert hub['metadata_max_legal_class_regions'] == 177


def striped_capacity(total_bytes=None, tiles=64):
    """Common class-region capacity is limited by area0's metadata tail."""
    if total_bytes is None:
        total_bytes = ffn.RRAM_BYTES
    area_words = total_bytes // (tiles*128)
    payload_words = area_words - METADATA_BYTES//128
    if payload_words < 0:
        raise ValueError('RRAM area is smaller than metadata reservation')
    return dict(physical_bytes=total_bytes, words_per_area=area_words,
                common_payload_words_per_area=payload_words,
                common_payload_bytes=payload_words*tiles*128,
                physical_free_after_metadata_bytes=total_bytes-METADATA_BYTES)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--slots', type=int)
    parser.add_argument('--classes', type=int, default=1)
    parser.add_argument('--layer-slots', type=int, choices=(64, 128), default=64)
    parser.add_argument('--recipes', type=int, default=0)
    parser.add_argument('--tile-registers', action='store_true',
                        help='report added tile data flops (R=4, 64 tiles)')
    parser.add_argument('--prefetch-words', type=int, default=None,
                        help='optional consistency check; must equal RRAM_LAT+1')
    parser.add_argument('--rram-lat', type=int, default=1)
    parser.add_argument('--hub-registers', action='store_true',
                        help='report packed hub RF and named control masks (M21/M24)')
    parser.add_argument('--capacity', action='store_true',
                        help='report physical versus common striped-region RRAM capacity')
    args = parser.parse_args()
    check()
    if not 1 <= args.rram_lat <= 4:
        parser.error('--rram-lat must be in 1..4')
    if args.prefetch_words is not None and args.prefetch_words != args.rram_lat + 1:
        parser.error('--prefetch-words must equal --rram-lat + 1')
    if args.tile_registers:
        print(json.dumps(added_tile_registers(prefetch_words=args.prefetch_words,
                                             rram_lat=args.rram_lat), indent=2))
    elif args.hub_registers:
        print(json.dumps(hub_registers(), indent=2))
    elif args.capacity:
        print(json.dumps(striped_capacity(), indent=2))
    elif args.slots is None:
        print(json.dumps(examples(), indent=2))
    elif args.slots < 0:
        parser.error('--slots must be nonnegative')
    else:
        try:
            used = metadata_size([args.classes]*args.slots, args.recipes, args.layer_slots)
        except ValueError as exc:
            parser.error(str(exc))
        print('%d B used; %d B free' % (used, METADATA_BYTES-used))


if __name__ == '__main__':
    main()
