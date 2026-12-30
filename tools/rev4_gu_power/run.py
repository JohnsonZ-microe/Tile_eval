#!/usr/bin/env python3
"""Rev4 full-GU activity -> DC -> PrimeTime PX. Python 3.6+, stdlib only."""
import argparse
import csv
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))
from foundry import build as foundry_build
FORMATS = {'fp4': 0, 'fp8': 1, 'fp8-f32': 2, 'fp8-bf16': 3, 'int4': 4, 'bf16': 5}
GROUPS = ['pe_dot32', 'pe_scale', 'pe_accumulate', 'pe_rf_control', 'activation',
          'quantizer', 'scheduler', 'bus_fifo_control', 'staging', 'h_buffer',
          'y_accumulator', 'rram_wrapper', 'top_other']
MEMORIES = ([('rram_u/bb_i', 'rram_wrapper', 'RRAM wrapper incl. control; physical array unspecified')]
    + [('stg_u/xtok[%d]/xm/bb_i' % t, 'staging', '512b x 2 X SRAM') for t in range(4)]
    + [('stg_u/xstok[%d]/xs/bb_i' % t, 'staging', '512b x 2 XS SRAM') for t in range(4)]
    + [('hbuf_u/bank%d/bb_i' % t, 'h_buffer', '1024b x 72 SRAM') for t in range(2)]
    + [('yacc_u/ybank%d/bb_i' % t, 'y_accumulator', '256b x 640 SRAM') for t in range(2)]
    + [('bus_u/fmem_i', 'bus_fifo_control', '534b x 128 asynchronous-read FIFO storage')]
    + [('act_i/roms[%d]/sig/bb_i' % t, 'activation', '32b x 65536 sigmoid ROM, read every cycle') for t in range(4)])


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def positive(value, name, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Invalid numeric ' + name)
    if value < 0 or (not zero and value == 0):
        raise ValueError('Invalid nonpositive ' + name)


def validate_config(c):
    if c.get('memory_impl', 'behavioral') not in ('behavioral', 'foundry'):
        raise ValueError('Unsupported memory implementation')
    if c.get('memory_impl') == 'foundry':
        if not c.get('macro_manifest'): raise ValueError('foundry requires macro_manifest')
        if c.get('memory_energy_json'): raise ValueError('foundry uses macro power, not transaction add-ons')
    if c['format'] not in FORMATS or c['tokens'] not in (1, 2, 3, 4):
        raise ValueError('Unsupported format/tokens')
    for key in ('clock_period_ns', 'clock_transition_ns'):
        positive(c[key], key)
    for key in ('input_delay_ns', 'output_delay_ns', 'output_load_pf'):
        positive(c[key], key, True)
    if Decimal(str(c['clock_period_ns']))*1000000 % 10000:
        raise ValueError('Retiming requires period to be a multiple of 0.01 ns')
    for key in ('input_gap_cycles', 'credit_period_cycles'):
        if type(c[key]) is not int or c[key] < 1:
            raise ValueError('Invalid ' + key)
    if not c['clock_max_fanouts'] or any(type(x) is not int or x < 2 for x in c['clock_max_fanouts']):
        raise ValueError('Clock fanout must be >= 2')
    if not isinstance(c['library_db'], list):
        raise ValueError('library_db must be a list of paths')


def preflight(c):
    missing = []
    tools = {name: shutil.which(os.getenv(env, name)) for name, env in
             [('vcs', 'VCS'), ('dc_shell', 'DC_SHELL'), ('pt_shell', 'PT_SHELL')]}
    missing += ['tool: '+name for name, path in tools.items() if not path]
    for key in ('library_db', 'corner_description', 'clock_buffer_lib_cell',
                'clock_wire_load_model', 'clock_wire_load_library'):
        if not c[key]: missing.append('config: '+key)
    for path in c['library_db']:
        if not Path(path).is_file(): missing.append('file: '+path)
    if c.get('memory_impl') == 'foundry':
        try: foundry_build.inspect_manifest(c['macro_manifest'])
        except (ValueError, OSError) as exc: missing.append('foundry: '+str(exc))
    return dict(ready=not missing, tools=tools, missing=missing,
                note='Licenses, tool options, library PVT and cell/WLM names are checked by actual EDA runs')


def tcl_string(value):
    # Literal Tcl word, including paths containing $, brackets, braces or spaces.
    value = '' if value is None else str(value)
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('[', '\\[').replace(']', '\\]').replace('\n', '\\n').replace('\r', '\\r') + '"'


def tcl_value(value):
    if isinstance(value, list):
        return '[list ' + ' '.join(tcl_string(x) for x in value) + ']'
    return tcl_string(value)


def write_tcl(path, values):
    Path(path).write_text('\n'.join('set %s %s' % (k, tcl_value(v)) for k, v in values.items())+'\n', encoding='utf-8')


def run_command(command, directory, log, extra_env=None):
    env = os.environ.copy()
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env.update(extra_env or {})
    write_json(Path(str(log)+'.command.json'), dict(argv=[str(x) for x in command],
        cwd=str(directory), explicit_environment=extra_env or {}))
    print('Running %s; log=%s' % (command[0], log), flush=True)
    with Path(log).open('w', encoding='utf-8') as f:
        result = subprocess.run([str(x) for x in command], cwd=str(directory), env=env,
                                stdout=f, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError('Command failed (%d): %s' % (result.returncode, log))
    text = Path(log).read_text(encoding='utf-8', errors='replace')
    if re.search(r'^\s*(?:GU_FATAL:|Error[-:]|FAIL\b|FATAL\b|Fatal:)', text, re.M):
        raise RuntimeError('Error marker in ' + str(log))
    return text


def prepare(args):
    c = read_json(HERE/'config.example.json')
    if args.config:
        c.update(read_json(args.config))
    for k in ('format', 'tokens', 'clock_period_ns', 'memory_impl', 'macro_manifest'):
        if getattr(args, k, None) is not None:
            c[k] = str(getattr(args,k)) if k == 'macro_manifest' else getattr(args,k)
    validate_config(c)
    if c.get('memory_impl') == 'foundry':
        c['macro_manifest'] = str(Path(c['macro_manifest']).resolve())
        foundry_build.inspect_manifest(c['macro_manifest'])
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    sources = set()
    for directory, patterns in [('rev4/rtl', ('*.sv', '*.hex')), ('rev3/rtl', ('*.sv',)),
                                ('rev4/model', ('*.py',)), ('tools/rev4_gu_power', ('*.py', '*.sv', '*.tcl', '*.json', '*.md'))]:
        for pattern in patterns:
            sources.update((REPO/directory).glob(pattern))
    sources.update(REPO/p for p in ('rev4/scripts/rtl.f', 'rev4/tb/tb_tile_v4.sv',
        'model/reference.py', 'rev4/docs/SPEC.md', 'rev4/docs/VALIDATION.md'))
    sources.update(p for p in (HERE/'foundry').rglob('*') if p.is_file()
                   and '__pycache__' not in p.parts and p.suffix in ('.py','.sv','.in','.json','.md','.csv','.tcl'))
    sources.update((REPO/'rev4/tb').glob('*.sv'))
    sources.update((REPO/'rev4/scripts').glob('*.py'))
    hashes = {}
    for source in sorted(sources):
        rel = source.relative_to(REPO)
        target = out/'snapshot'/rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(str(source), str(target))
        hashes[rel.as_posix()] = digest(target)
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=str(REPO)).decode().strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    overlay_hash = None
    if c.get('memory_impl') == 'foundry':
        foundry_build.generate(out/'snapshot', out/'foundry', c['macro_manifest'])
        overlay_hash = digest(out/'foundry/build.json')
    write_json(out/'config.json', c)
    write_json(out/'manifest.json', dict(schema=2, overlay_build_sha256=overlay_hash, memory_impl=c.get('memory_impl','behavioral'), prepared_unix=time.time(), git_head=revision,
        source_sha256=hashes, config_sha256=digest(out/'config.json'),
        simulation='not run', synthesis='not run', primetime='not run',
        scope=('Rev4 foundry overlay' if c.get('memory_impl') == 'foundry' else 'original Rev4')+', synthetic full-size single GU, pre-CTS conditional power',
        rram_words=262144, rram_note='bench address-space parameter; not a physical macro capacity or energy model'))
    print(str(out))


def load_run(path):
    out = path.resolve()
    c, m = read_json(out/'config.json'), read_json(out/'manifest.json')
    validate_config(c)
    if digest(out/'config.json') != m['config_sha256']:
        raise ValueError('Prepared config changed; prepare a NEW run directory')
    for rel, expected in m['source_sha256'].items():
        if digest(out/'snapshot'/rel) != expected:
            raise ValueError('Snapshot hash mismatch: ' + rel)
    if c.get('memory_impl') == 'foundry':
        if digest(out/'foundry/build.json') != m.get('overlay_build_sha256'):
            raise ValueError('Overlay manifest changed')
        foundry_build.verify_build(out/'foundry')
    return out, c, m


def vectors(out, c):
    target = out/'vectors'
    if target.exists():
        raise FileExistsError(str(target))
    run_command([sys.executable, '-B', out/'snapshot/tools/rev4_gu_power/generate_vectors.py',
                 '--repo', out/'snapshot', '--out', target, '--format-id', FORMATS[c['format']],
                 '--tokens', c['tokens'], '--seed', c['seed']], out, out/'vectors.log')
    write_json(out/'vectors.sha256.json', {p.name: digest(p) for p in target.iterdir() if p.is_file()})


def verify_vectors(out):
    for name, expected in read_json(out/'vectors.sha256.json').items():
        if digest(out/'vectors'/name) != expected:
            raise ValueError('Vector hash mismatch: '+name)


def normalize_vcd(source, dest, meta, target_period_ns):
    """Keep initial values; remove dumpoff Xs; retime exact cycles to 1 fs ticks."""
    start, end = meta['start_ps'], meta['end_ps']
    cycles = meta['cycles']
    if not meta.get('complete') or end-start != cycles*10000 or cycles <= 0:
        raise ValueError('Not a complete integral-cycle 10 ns GU window')
    ratio = Decimal(str(target_period_ns))*1000000/10000
    duration_fs = int(Decimal(end-start)*ratio)
    timescale = None
    in_header, header, enabled, last_stamp = True, [], False, -1
    with Path(source).open(encoding='ascii') as src, Path(dest).open('x', encoding='ascii', newline='\n') as dst:
        for line in src:
            if in_header:
                header.append(line)
                if '$enddefinitions' in line:
                    content = ''.join(header)
                    match = re.search(r'\$timescale\s+(\d+)\s*(fs|ps|ns|us|ms|s)\s+\$end', content)
                    if not match or match.group(1)+match.group(2) != '1ps':
                        raise ValueError('Expected 1 ps VCS timescale')
                    timescale = '1ps'
                    content = re.sub(r'\$timescale.*?\$end', '$timescale 1fs $end', content, flags=re.S)
                    dst.write(content)
                    in_header = False
                continue
            if line.startswith('#'):
                stamp = int(line[1:].strip())
                if stamp < last_stamp:
                    raise ValueError('VCD timestamps are not monotonic')
                last_stamp = stamp
                if stamp >= end:
                    break
                enabled = stamp >= start
                if enabled:
                    if not (Decimal(stamp-start)*ratio == int(Decimal(stamp-start)*ratio)):
                        raise ValueError('Nonintegral retimed VCD tick')
                    dst.write('#%d\n' % int(Decimal(stamp-start)*ratio))
            elif enabled:
                if '$dumpoff' in line:
                    raise ValueError('Dump disabled inside GU window')
                dst.write(line)
        if not timescale or last_stamp < end:
            raise ValueError('VCD truncated before GU end')
        dst.write('#%d\n' % duration_fs)
    return duration_fs


def rtl_sources(out, synthesis=False):
    if (out/'foundry/build.json').is_file():
        b = foundry_build.verify_build(out/'foundry')
        if b['contract_only']: raise ValueError('Power flow rejects contract test doubles')
        return b['core_sources' if synthesis else 'simulation_sources']
    rev4 = out/'snapshot/rev4'
    return [(rev4/line.strip()).resolve().as_posix() for line in
            (rev4/'scripts/rtl.f').read_text().splitlines() if line.strip() and not line.startswith('#')]


def simulate(out, c, m):
    if not (out/'vectors').exists():
        vectors(out, c)
    verify_vectors(out)
    if c.get('memory_impl') == 'foundry':
        from foundry.regress import run_storage
        m['macro_validation'] = run_storage(out/'foundry', out/'macro_validation')
        m['macro_validation_sha256'] = digest(out/'macro_validation/result.json')
    sim = out/'simulation'
    sim.mkdir(exist_ok=False)
    scenario = read_json(out/'vectors/scenario.json')
    exe = shutil.which(os.getenv('VCS', 'vcs'))
    if not exe:
        raise RuntimeError('VCS is unavailable; run on the licensed Linux host')
    source_dir = out/'snapshot/tools/rev4_gu_power'
    binary = sim/'simv'
    command = [exe, '-full64', '-sverilog', '-timescale=1ns/1ps', '-debug_access+all']
    command += rtl_sources(out)+[str(out/'snapshot/rev4/tb/tb_tile_v4.sv'), str(source_dir/'gu_probe.sv'),
                               '-top', 'tb_tile_v4', '-top', 'rev4_gu_power_probe',
                               '-Mdir='+str(sim/'csrc'), '-o', str(binary)]
    run_command(command, sim, sim/'compile.log')
    command = [binary, '+VECTORS='+str(out/'vectors'),
        '+SIGMOID_HEX='+str(out/'snapshot/rev4/rtl/pe4_sigmoid_rom.hex'),
        '+POWER_VCD='+str(sim/'gu_raw.vcd'), '+POWER_META='+str(sim/'window.json'),
        '+POWER_COUNTS='+str(sim/'memory_counts.csv'),
        '+POWER_EXPECT_PE='+str(scenario['pe_transactions']),
        '+POWER_EXPECT_RRAM='+str(scenario['rram_reads']),
        '+GAP='+str(c['input_gap_cycles']), '+CRED_PERIOD='+str(c['credit_period_cycles'])]
    log = run_command(command, sim, sim/'run.log')
    if not re.search(r'^PASS tile\b', log, re.M) or not re.search(r'^POWER_GU_COMPLETE\b', log, re.M):
        raise RuntimeError('Both golden-output PASS and complete GU markers are required')
    window = read_json(sim/'window.json')
    fs = normalize_vcd(sim/'gu_raw.vcd', sim/'gu.vcd', window, c['clock_period_ns'])
    window.update(analysis_duration_ns=fs/1e6, analysis_period_ns=c['clock_period_ns'],
                  activity_kind='RTL retimed; no gate delays or glitch validation',
                  normalized_vcd_sha256=digest(sim/'gu.vcd'))
    write_json(sim/'window.json', window)
    m['simulation'] = 'passed'
    m['simulation_evidence_sha256'] = {p.name: digest(p) for p in
        [sim/'window.json', sim/'gu.vcd', sim/'memory_counts.csv', sim/'run.log']}


def ensure_units(report):
    text = Path(report).read_text(errors='replace')
    if not re.search(r'Time\s+Units?\s*:\s*1(?:\.0+)?\s*ns\b', text, re.I):
        raise ValueError('This harness requires library time unit 1ns; inspect '+str(report))
    if not re.search(r'(?:Capacitive Load|Capacitance)\s+Units?\s*:\s*1(?:\.0+)?\s*pf\b', text, re.I):
        raise ValueError('This harness requires capacitance unit 1pF; inspect '+str(report))


def eda(out, c, m, stage):
    directory = out/stage
    directory.mkdir(exist_ok=False)
    report = directory/'reports'
    report.mkdir()
    logic_libs = [str(Path(p).resolve()) for p in c['library_db']]
    macro_specs, macro_libs = [], []
    if c.get('memory_impl') == 'foundry':
        b = foundry_build.verify_build(out/'foundry')
        macro_libs = b['external']['library_db']
        macro_specs = [x['cell']+':'+str(x['instances']) for x in b['external']['inventory']]
    libs = sorted(set(logic_libs + macro_libs))
    if not libs or not c['corner_description']:
        raise ValueError('Set library_db and corner_description in a NEW prepared run config')
    for p in libs:
        if not Path(p).is_file():
            raise ValueError('Library missing: '+p)
    lib_hashes = {p: digest(p) for p in libs}
    if stage == 'primetime' and m.get('library_sha256') != lib_hashes:
        raise ValueError('PT library bytes differ from synthesis')
    m['library_sha256'] = lib_hashes
    for name in ('name_map_tcl',):
        if c[name] and not Path(c[name]).is_file():
            raise ValueError('Missing '+name)
    if c['name_map_tcl']:
        m['external_name_map_sha256'] = digest(c['name_map_tcl'])
    source = out/'snapshot/tools/rev4_gu_power'
    synthesis = out/'synthesis'
    settings = dict(library_db=libs, logic_library_db=logic_libs, macro_specs=macro_specs, memory_impl=c.get('memory_impl','behavioral'), search_dirs=sorted(set(str(Path(p).parent) for p in libs)),
        operating_condition=c['operating_condition'], rtl_sources=rtl_sources(out, synthesis=True),
        netlist=(synthesis/'netlist.v').as_posix(), sdc=(synthesis/'design.sdc').as_posix(),
        generated_name_map=(synthesis/'name_map.tcl').as_posix(),
        foundry_checks_tcl=(source/'foundry/check_cells.tcl').as_posix(),
        constraints_tcl=(directory/'constraints.tcl').as_posix(),
        report_dir=report.as_posix(), done_marker=(directory/'COMPLETED').as_posix(),
        activity_vcd=(out/'simulation/gu.vcd').as_posix(),
        name_map=c['name_map_tcl'] or ((synthesis/'name_map.tcl').as_posix() if (synthesis/'name_map.tcl').exists() else ''),
        clock_buffer_lib_cell=c['clock_buffer_lib_cell'], clock_wire_load_model=c['clock_wire_load_model'],
        clock_wire_load_library=c['clock_wire_load_library'], clock_max_fanouts=c['clock_max_fanouts'],
        clock_transition_ns=c['clock_transition_ns'])
    write_tcl(directory/'config.tcl', settings)
    constraints = ('create_clock -name core_clk -period {clock_period_ns} [get_ports clk]\n'
        'set_clock_transition {clock_transition_ns} [get_clocks core_clk]\n'
        'set_clock_uncertainty 0.05 [get_clocks core_clk]\n'
        'set gu_inputs [remove_from_collection [all_inputs] [get_ports clk]]\n'
        'set_input_delay {input_delay_ns} -clock core_clk $gu_inputs\n'
        'set_input_transition {clock_transition_ns} $gu_inputs\n'
        'set_output_delay {output_delay_ns} -clock core_clk [all_outputs]\n'
        'set_load {output_load_pf} [all_outputs]\n').format(**c)
    (directory/'constraints.tcl').write_text(constraints)
    if stage == 'synthesis':
        executable, script = os.getenv('DC_SHELL', 'dc_shell'), 'synth.tcl'
    else:
        if m['simulation'] != 'passed' or m['synthesis'] != 'completed':
            raise ValueError('Verified VCS and completed synthesis are required')
        for name, expected in m['simulation_evidence_sha256'].items():
            if digest(out/'simulation'/name) != expected:
                raise ValueError('Activity evidence changed: '+name)
        for name, expected in m['synthesis_sha256'].items():
            if digest(synthesis/name) != expected:
                raise ValueError('Synthesis evidence changed: '+name)
        if c.get('memory_impl') == 'foundry':
            if digest(out/'macro_validation/result.json') != m.get('macro_validation_sha256'):
                raise ValueError('Macro validation evidence changed')
            if m.get('macro_validation', {}).get('contract_only') or m.get('macro_validation', {}).get('status') != 'passed':
                raise ValueError('Actual vendor storage-model PASS required')
        executable, script = os.getenv('PT_SHELL', 'pt_shell'), 'primetime.tcl'
    exe = shutil.which(executable)
    if not exe:
        raise RuntimeError(executable+' is unavailable')
    run_command([exe, '-f', source/script], directory, directory/'console.log',
                {'GU_CONFIG_TCL': str(directory/'config.tcl')})
    if not (directory/'COMPLETED').is_file():
        raise RuntimeError('EDA stage did not produce its completion marker')
    ensure_units(report/'units.rpt')
    m[stage] = 'completed'
    if stage == 'synthesis':
        m['synthesis_sha256'] = {p.name: digest(p) for p in
            [synthesis/'netlist.v', synthesis/'design.sdc'] + list(synthesis.glob('name_map.tcl'))}


def category(path):
    if path.startswith('pe_u/'):
        for pattern, group in (('dot', 'pe_dot32'), ('scale_unit', 'pe_scale'), ('add_unit', 'pe_accumulate')):
            # DC can render generate scopes with dots or escaped double underscores.
            if re.search(r'(?:^|[/.]|__)'+pattern+r'/', path):
                return group
        return 'pe_rf_control'
    for prefix, group in [('sched_u/quant_unit/', 'quantizer'), ('sched_u/', 'scheduler'),
        ('act_i/', 'activation'), ('bus_u/', 'bus_fifo_control'), ('stg_u/', 'staging'),
        ('hbuf_u/', 'h_buffer'), ('yacc_u/', 'y_accumulator'), ('rram_u/', 'rram_wrapper')]:
        if path.startswith(prefix):
            return group
    return 'top_other'


def write_csv(path, rows, fields):
    with Path(path).open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def aggregate(rows):
    totals = {g: dict(group=g, mapped_cells=0, missing_cells=0, internal_w=0., switching_w=0., leakage_w=0., total_w=0.) for g in GROUPS}
    paths = set()
    unknown = []
    for row in rows:
        if row['path'] in paths:
            raise ValueError('Duplicate leaf cell: '+row['path'])
        paths.add(row['path'])
        dest = totals[category(row['path'])]
        numbers = {}
        try:
            if not row['library_cell'] or row['ref_name'].startswith('pe4_bb_'):
                raise ValueError('Uncharacterized macro')
            for key in ('internal_w', 'switching_w', 'leakage_w', 'total_w'):
                numbers[key] = float(row[key])
                positive(numbers[key], key, True)
        except (ValueError, TypeError):
            dest['missing_cells'] += 1
            unknown.append(row)
            continue
        if not math.isclose(numbers['total_w'], numbers['internal_w']+numbers['switching_w']+numbers['leakage_w'], rel_tol=1e-5, abs_tol=1e-12):
            raise ValueError('Leaf power component sum mismatch')
        dest['mapped_cells'] += 1
        for key in numbers:
            dest[key] += numbers[key]
    return list(totals.values()), unknown


def memory_budget(counts, models, duration_ns):
    rows = []
    if sorted(int(r['id']) for r in counts) != list(range(18)):
        raise ValueError('Expected exactly 18 memory event records')
    for counts_row in counts:
        idx = int(counts_row['id'])
        path, group, description = MEMORIES[idx]
        row = dict(id=idx, path=path, group=group, description=description,
            reads=int(counts_row['reads']), writes=int(counts_row['writes']), clock_cycles=int(counts_row['clock_cycles']),
            estimated_mw=None, energy_nj=None, status='unknown', source=None)
        model = models.get(str(idx))
        if model:
            if not model.get('source'):
                raise ValueError('Memory energy requires source attribution')
            for key in ('read_pj', 'write_pj', 'clock_cycle_pj', 'leakage_mw'):
                positive(model[key], key, True)
            pj = row['reads']*model['read_pj'] + row['writes']*model['write_pj'] + row['clock_cycles']*model['clock_cycle_pj']
            row.update(estimated_mw=pj/duration_ns+model['leakage_mw'],
                       energy_nj=(pj+model['leakage_mw']*duration_ns)/1000,
                       status='conditional transaction model', source=model['source'])
        rows.append(row)
    return rows


def report(out, c, m):
    if m['primetime'] != 'completed':
        raise ValueError('PrimeTime has not completed; do not invent power numbers')
    dest = out/'summary'
    dest.mkdir(exist_ok=False)
    pt = out/'primetime/reports'
    window = read_json(out/'simulation/window.json')
    with (pt/'leaf_power.csv').open(encoding='utf-8-sig') as f:
        groups, unknown = aggregate(list(csv.DictReader(f)))
    duration = window['analysis_duration_ns']
    for g in groups:
        g['known_mapped_mw'] = g['total_w']*1000
        g['known_mapped_energy_nj'] = g['total_w']*duration
        g['status'] = 'conditional mapped logic; macros and RTL annotation require review'
    write_csv(dest/'submodule_power.csv', groups, list(groups[0]))
    write_json(dest/'uncharacterized_cells.json', unknown)
    with (out/'simulation/memory_counts.csv').open() as f:
        counts = list(csv.DictReader(f))
    models = read_json(c['memory_energy_json']) if c['memory_energy_json'] else {}
    memories = memory_budget(counts, models, duration)
    if c.get('memory_impl') == 'foundry':
        for row in memories:
            if row['id'] != 0:
                row['status'] = 'included in mapped leaf power; no transaction add-on'
                row['path'] = row['path'].replace('/bb_i','')
                if 1 <= row['id'] <= 8: row['description'] = 'X/XS register staging'
                if row['id'] == 13: row['description'] = '534b x 128 synchronous-macro FIFO with registered head bypass'
                if row['id'] >= 14: row['description'] = 'nine ROM pages per lane, one page selected per cycle'
        with (pt/'leaf_power.csv').open(encoding='utf-8-sig') as f: leaf_rows = list(csv.DictReader(f))
        inventory = foundry_build.verify_build(out/'foundry')['external']['inventory']
        wanted = {x['cell'] for x in inventory}
        write_csv(dest/'macro_power.csv', [x for x in leaf_rows if x['ref_name'] in wanted], list(leaf_rows[0]))
        write_json(dest/'macro_inventory.json', inventory)
    write_csv(dest/'memory_power.csv', memories, list(memories[0]))
    top = list(csv.DictReader((pt/'design_power.csv').open()))[0]
    leaf_sum = sum(g['total_w'] for g in groups)
    top_total = float(top['total_w']) if top['total_w'] else None
    conservation = (top_total is not None and math.isclose(leaf_sum, top_total, rel_tol=1e-4, abs_tol=1e-10))
    # A discrepancy is retained, never silently hidden in a scaling factor.
    summary = dict(qualification='conditional pre-CTS, RTL activity, synthetic stimulus',
        full_tile_power_mw=None, full_tile_reason='unbound macros / activity coverage / virtual CTS / no physical parasitics',
        mapped_logic_mw=leaf_sum*1000, mapped_logic_energy_nj=leaf_sum*duration,
        duration_ns=duration, cycles=window['cycles'], tokens=c['tokens'],
        known_energy_per_token_nj=leaf_sum*duration/c['tokens'],
        design_total_w=top_total, leaf_power_sum_w=leaf_sum, leaf_vs_design_conservation=conservation,
        clock_estimate_status=(pt/'clock_estimate_status.txt').read_text().strip(),
        clock_reports=[p.name for p in sorted(pt.glob('clock_tree_fanout_*.rpt'))],
        missing_memory_models=sum(r['status']=='unknown' for r in memories),
        memory_model_sha256=digest(c['memory_energy_json']) if c['memory_energy_json'] else None,
        review_required=['activity_read.rpt + activity_after.rpt: actual annotation coverage and X propagation',
            'check_power.rpt: unresolved macros or propagation failures',
            'timing.rpt: target frequency is conditional until timing is met',
            'clock tree estimates exclude register internal power, but may include sink capacitive switching; do not add blindly'])
    write_json(dest/'summary.json', summary)
    lines = ['# Rev4 单 Tile 完整 GU 功耗分析', '',
        '**资格：合成激励、RTL 活动驱动、综合后布局前的条件估计。整 Tile 功耗仍为未知。**', '',
        '工作负载：%s，%d token，K=5120，36 Gate + 36 Up，bias 开启。' % (c['format'], c['tokens']),
        'GU 窗口：%d cycles；按 %.4g ns 周期重定时后 %.6g ns。排除初始化与 D。' % (window['cycles'], c['clock_period_ns'], duration),
        '', '| 模块 | 已映射逻辑 mW | 单次 GU 能量 nJ | 未表征叶单元 |', '|---|---:|---:|---:|']
    lines += ['| %s | %.6g | %.6g | %d |' % (g['group'], g['known_mapped_mw'], g['known_mapped_energy_nj'], g['missing_cells']) for g in groups]
    lines += ['', '已映射部分合计：%.6g mW；%.6g nJ/GU。它不是完整 Tile 总功耗。' % (leaf_sum*1000, leaf_sum*duration),
        '叶单元求和与 design total 守恒：%s。' % conservation,
        '', '存储器详见 memory_power.csv：缺失参数保留空值，不能当成零；RRAM wrapper 的缺口还包括其被整体黑盒化的控制部分。',
        '', '时钟树：'+summary['clock_estimate_status'],
        '扇出扫描的原始报告位于 ../primetime/reports/clock_tree_fanout_*.rpt。与模块功耗独立列出，避免重复加入寄存器及 sink 负载。',
        '', '必须人工复核 activity、check_power 和 timing 报告；RTL VCD 不提供门级毛刺/真实延时资格。',
        '四路 sigmoid ROM 无读使能，计入每个 GU 周期的读取；不能只计 36 次有效 ACT。',
        '本结果不代表真实模型数据功耗，也不代表 post-CTS/post-route 或整芯片签核。']
    if c.get('memory_impl') == 'foundry':
        summary['known_mapped_logic_and_macros_mw'] = summary['mapped_logic_mw']
        summary['memory_impl'] = 'foundry'
        summary['full_tile_reason'] = 'RRAM wrapper unbound; pre-CTS RTL-activity qualification'
        write_json(dest/'summary.json', summary)
        lines = [line.replace('四路 sigmoid ROM 无读使能，计入每个 GU 周期的读取', '四路 sigmoid 每拍各选中九个 ROM 中的一片，计入每个 GU 周期的读取') for line in lines]
        lines += ['', 'Foundry: X/XS registers; 41 DPSRAM and 36 ROM cells included in leaf power, no transaction add-on.',
                  'Macro CLK load coverage is recorded in macro_clock_coverage.csv; missing sinks remain explicit. RRAM wrapper remains unbound; virtual CTS is not routed CTS.']
    (dest/'REPORT.md').write_text('\n'.join(lines)+'\n', encoding='utf-8')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command')
    prep = sub.add_parser('prepare')
    prep.add_argument('--out', type=Path, required=True)
    prep.add_argument('--config', type=Path)
    prep.add_argument('--format', choices=FORMATS)
    prep.add_argument('--tokens', type=int, choices=range(1, 5))
    prep.add_argument('--clock-period-ns', type=float)
    prep.add_argument('--memory-impl', choices=('behavioral','foundry'))
    prep.add_argument('--macro-manifest', type=Path)
    split = sub.add_parser('rom-split')
    split.add_argument('--out', type=Path, required=True)
    inspect = sub.add_parser('macro-inspect')
    inspect.add_argument('--manifest', type=Path, required=True)
    for name in ('preflight', 'vectors', 'simulate', 'synthesis', 'primetime', 'report', 'all'):
        command = sub.add_parser(name)
        command.add_argument('--run', type=Path, required=True)
    args = p.parse_args()
    if args.command == 'rom-split':
        foundry_build.split_rom(REPO, args.out.resolve())
        return
    if args.command == 'macro-inspect':
        print(json.dumps(foundry_build.inspect_manifest(args.manifest), indent=2))
        return
    if args.command == 'prepare':
        prepare(args)
        return
    if not args.command:
        p.error('choose a command')
    out, c, m = load_run(args.run)
    if args.command in ('preflight', 'all'):
        check = preflight(c)
        print(json.dumps(check, indent=2))
        if not check['ready']:
            raise ValueError('EDA preflight incomplete; configure a new run before executing all')
        if args.command == 'preflight': return
    stages = ('simulate', 'synthesis', 'primetime', 'report') if args.command == 'all' else (args.command,)
    for stage in stages:
        try:
            if stage == 'vectors': vectors(out, c)
            elif stage == 'simulate': simulate(out, c, m)
            elif stage in ('synthesis', 'primetime'): eda(out, c, m, stage)
            else: report(out, c, m)
            m['last_completed_stage'] = stage
        except Exception as exc:
            m['last_failure'] = dict(stage=stage, error=str(exc))
            raise
        finally:
            write_json(out/'manifest.json', m)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('ERROR: '+str(error), file=sys.stderr)
        sys.exit(1)
