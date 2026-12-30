#!/usr/bin/env python3
"""Field-width check for every flit/packet layout in docs/data_bus.md (plan_rtl_readiness G4).

Parses each `**Layout NAME (W b)**` / `**Layout NAME (W b at bit B)**` caption and the
`| LSB | Width | Field | Meaning |` table that follows it, then checks:
  * every required layout exists with its stated width;
  * fields are contiguous from the base bit, never overlap, and sum to the stated width;
  * cross-checks against the models: phit and flit widths, up-link credit depths
    (= round trip 2S+4 in model/up_tree_sim.py), CMD lane-record stride, SCAN overlay base,
    context copy length (16 class words + 1 mode word = pass_sched_sim context_words) and
    the tile CTX registers in spec/regs/tile.json.

Pure Python 3.9 stdlib. Usage: python3 model/flit_check.py   (prints PASS or the errors, exit 1)
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

REQUIRED = {  # name: (width, base)
    'DN_SB': (32, 0), 'CMD': (512, 0), 'CMD_SCAN': (256, 256), 'X': (512, 0), 'XS': (512, 0),
    'H': (512, 0), 'CTRL': (512, 0), 'CTRL_DRAIN_ADDR': (12, 0), 'CTRL_DRAIN_DATA': (32, 0),
    'PGM': (512, 0), 'UP_SB': (24, 0), 'UP_SB_Y': (24, 0), 'Y_TAG': (8, 0), 'H_UP_PHIT': (128, 0),
    'Y_UP_PHIT_BF16': (128, 0), 'Y_UP_PHIT_FP32': (128, 0), 'STATUS_REG': (128, 0),
    'STATUS_PGM_CREDIT': (128, 0), 'STATUS_PGM_EVENT': (128, 0), 'STATUS_SCAN_CRC': (128, 0),
    'STATUS_ALARM': (128, 0), 'SYNC': (5, 0),
}
CAPTION = re.compile(r'^\*\*Layout ([A-Z0-9_]+) \((\d+) b(?: at bit (\d+))?\)\*\*')
ROW = re.compile(r'^\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*`?([^|`]+?)`?\s*\|')


def parse(path):
    layouts, current = {}, None
    for line in open(path, encoding='utf-8'):
        m = CAPTION.match(line)
        if m:
            name = m.group(1)
            if name in layouts:
                raise SystemExit('duplicate layout %s' % name)
            current = layouts[name] = dict(width=int(m.group(2)), base=int(m.group(3) or 0), fields=[])
            continue
        if current is None:
            continue
        r = ROW.match(line)
        if r:
            current['fields'].append((int(r.group(1)), int(r.group(2)), r.group(3).strip()))
        elif current['fields'] and not line.startswith('|'):
            current = None
    return layouts


def check_layout(name, lay, errs):
    pos = lay['base']
    if not lay['fields']:
        errs.append('%s: no field rows' % name)
        return {}
    names = {}
    for lsb, width, field in lay['fields']:
        if width <= 0:
            errs.append('%s.%s: width %d' % (name, field, width))
        if lsb != pos:
            errs.append('%s.%s: LSB %d, expected %d (%s)' % (name, field, lsb, pos, 'gap' if lsb > pos else 'overlap'))
        if field in names:
            errs.append('%s: duplicate field %s' % (name, field))
        names[field] = (lsb, width)
        pos = lsb + width
    if pos - lay['base'] != lay['width']:
        errs.append('%s: fields sum to %d b, stated %d b' % (name, pos - lay['base'], lay['width']))
    return names


def main():
    import up_tree_sim as up
    import pass_sched_sim as ps
    errs = []
    layouts = parse(os.path.join(ROOT, 'docs', 'data_bus.md'))
    fields = {n: check_layout(n, lay, errs) for n, lay in layouts.items()}
    for name, (width, base) in REQUIRED.items():
        if name not in layouts:
            errs.append('missing layout %s' % name)
        elif (layouts[name]['width'], layouts[name]['base']) != (width, base):
            errs.append('%s: %d b at %d, expected %d b at %d' % (name, layouts[name]['width'],
                                                               layouts[name]['base'], width, base))
    if errs:
        return report(errs, layouts)
    # Model cross-checks.
    if up.PHIT_B * 8 != layouts['H_UP_PHIT']['width']:
        errs.append('phit width != up_tree_sim.PHIT_B')
    cmd = fields['CMD']
    for lane in range(4):
        if cmd.get('lane%d_y_slot' % lane, (None,))[0] != 96 + 40 * lane:
            errs.append('CMD lane %d record not at 96 + 40*lane' % lane)
    if cmd['step_id'][0] != layouts['CMD_SCAN']['base']:
        errs.append('SCAN overlay must start at CMD.step_id')
    if fields['CMD']['n_tok'][1] < 3:
        errs.append('n_tok must hold 1..4')
    for f in ('y_slot', 'ybank', 'segment'):
        if fields['CTRL_DRAIN_ADDR'][f][1] != (fields['UP_SB_Y'][f][1] if f == 'segment' else fields['Y_TAG'][f][1]):
            errs.append('DRAIN %s width differs from Y_UP' % f)
    if fields['UP_SB']['tag'] != fields['UP_SB_Y']['tag'] or fields['UP_SB']['type'] != fields['UP_SB_Y']['type']:
        errs.append('UP_SB and UP_SB_Y common fields differ')
    for (stages, depth), name in ((up.TILE_L1, 'tile->L1'), (up.L1_L2, 'L1->L2'), (up.L2_HUB, 'L2->hub')):
        if depth != 2 * stages + 4:
            errs.append('%s FIFO depth %d != 2S+4 (S=%d)' % (name, depth, stages))
    cfg = ps.Pipeline()
    tile = json.load(open(os.path.join(ROOT, 'spec', 'regs', 'tile.json')))
    regs = {r['name']: r for r in tile['registers']}
    for c in (0, 1):
        rec, mode = regs.get('CTX%d_CLASS_RECORD' % c), regs.get('CTX%d_VISIT_MODE' % c)
        if not rec or not mode:
            errs.append('tile.json lacks CTX%d registers' % c)
            continue
        if rec['count'] + 1 != cfg.context_words:
            errs.append('CTX%d words %d + 1 != pass_sched_sim context_words %d' % (c, rec['count'], cfg.context_words))
        if int(mode['offset'], 0) - int(rec['offset'], 0) != 4 * rec['count']:
            errs.append('CTX%d mode word not directly after the class record' % c)
    return report(errs, layouts)


def report(errs, layouts):
    if errs:
        print('\n'.join('FAIL: ' + e for e in errs))
        return 1
    print('PASS: %d layouts, %d fields; widths, contiguity and model cross-checks OK' % (
        len(layouts), sum(len(l['fields']) for l in layouts.values())))
    return 0


if __name__ == '__main__':
    sys.exit(main())
