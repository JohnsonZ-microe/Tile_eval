"""Prepare an isolated RF8 RTL experiment; never edit the frozen core."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from rf8_vectors import generate

ROOT=Path(__file__).resolve().parents[2]
BASE_SHA='6122752665ef426512914f76e53c47d94d307acc55beead8ea9168e42d90d5d2'


def variant(source):
    if hashlib.sha256(source.encode()).hexdigest()!=BASE_SHA:
        raise ValueError('frozen core source changed; review release indexing before generating')
    start=source.index('            if (metadata[COMMIT_DELAY-1].valid')
    end=source.index('\n        end',start)
    release=source[start:end]
    if release.count('metadata[COMMIT_DELAY-1]')!=6 or 'release_mask[' not in release:
        raise ValueError('unexpected release-mask structure')
    return (source[:start]+release.replace('metadata[COMMIT_DELAY-1]','metadata[6]')+source[end:]).replace(
        'module tile_pe_v3 (','module tile_pe_rf8 (',1)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--suite',choices=['smoke','full'],default='smoke')
    parser.add_argument('--seed',type=int,default=817)
    args=parser.parse_args()
    if args.output.exists():parser.error('output must be new')
    source=(ROOT/'Tile_eval/rev3/rtl/tile_pe_v3.sv').read_text()
    candidate=variant(source)
    args.output.mkdir(parents=True)
    shutil.copy2(Path(__file__).with_name('rf8_evidence.py'),args.output/'rf8_evidence.py')
    rtl=args.output/'rtl'
    rtl.mkdir()
    files=['pe3_pkg.sv','pe3_cpa.sv','pe3_round.sv','pe3_float.sv','pe3_dot32.sv']
    for name in files:shutil.copy2(ROOT/'Tile_eval/rev3/rtl'/name,rtl/name)
    (rtl/'tile_pe_rf8.sv').write_text(candidate)
    shutil.copy2(ROOT/'Tile_eval/rev4/tb/tb_rf8_candidate.sv',args.output/'tb_rf8_candidate.sv')
    array_source=(ROOT/'Tile_eval/rev3/tb/tb_tile_pe_v3.sv').read_text()
    array_source=array_source.replace('tb_tile_pe_v3','tb_rf8_array').replace('tile_pe_v3 dut','tile_pe_rf8 dut')
    (args.output/'tb_rf8_array.sv').write_text(array_source)
    vector_stats=generate(args.output/'vectors',args.seed,args.suite)
    syn=args.output/'syn'
    syn.mkdir()
    scripts=args.output/'scripts'
    scripts.mkdir()
    for name in ('constraints.tcl','run_dc.tcl'):
        shutil.copy2(ROOT/'Tile_eval/rev3/syn'/name,syn/name)
    shutil.copy2(ROOT/'Tile_eval/rev3/rtl/tile_pe_v3.sv',rtl/'tile_pe_v3.sv')
    (scripts/'rtl.f').write_text('\n'.join('rtl/'+name for name in files+['tile_pe_v3.sv','tile_pe_rf8.sv'])+'\n')
    (args.output/'rtl.f').write_text('\n'.join('rtl/'+name for name in files+['tile_pe_rf8.sv'])+'\n')
    script='''#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
"${PYTHON:-python3}" -B rf8_evidence.py start
trap 'code=$?; if [ "$code" -ne 0 ]; then "${PYTHON:-python3}" -B rf8_evidence.py fail "$code" || true; fi' EXIT
"${VCS:-vcs}" -full64 -sverilog -timescale=1ns/1ps -f rtl.f tb_rf8_candidate.sv -top tb_rf8_candidate -o simv_rf8 > compile.log 2>&1
timeout "${TIMEOUT_SECONDS:-1800}" ./simv_rf8 > run.log 2>&1
if grep -Eq 'Fatal:|FAIL|Error-' run.log; then exit 1; fi
grep -q '^PASS rf8 formats=6 requests=48 commits=48$' run.log
"${VCS:-vcs}" -full64 -sverilog -timescale=1ns/1ps -f rtl.f tb_rf8_array.sv -top tb_rf8_array -o simv_array > compile_array.log 2>&1
timeout "${TIMEOUT_SECONDS:-1800}" ./simv_array +VECTORS=vectors > run_array.log 2>&1
if grep -Eq 'Fatal:|FAIL|Error-' run_array.log; then exit 1; fi
grep -q '^PASS array ' run_array.log
"${PYTHON:-python3}" -B rf8_evidence.py finish
'''
    with (args.output/'run_vcs.sh').open('w',newline='\n') as stream:stream.write(script)
    dc_script='''#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")" && pwd)
cd "$root"
: "${TARGET_DB:?Set TARGET_DB to the exact reviewed .db file, not a directory}"
test -f "$TARGET_DB"
TARGET_DB=$(cd -- "$(dirname -- "$TARGET_DB")" && printf '%s/%s' "$PWD" "$(basename -- "$TARGET_DB")")
export TARGET_DB
export DC_CORES="${DC_CORES:-16}"
"${PYTHON:-python3}" -B rf8_evidence.py require-pass
grep -q '^PASS rf8 formats=6 requests=48 commits=48$' run.log
grep -q '^PASS array ' run_array.log
if grep -Eq 'Fatal:|FAIL|Error-' run.log run_array.log; then exit 1; fi
out="$root/dc-$(date -u +%Y%m%dT%H%M%SZ)-$$"
mkdir "$out"
sha256sum "$TARGET_DB" > "$out/library.sha256"
for top in tile_pe_v3 tile_pe_rf8; do
    mkdir "$out/$top"
    export TOP="$top" DC_RUN_DIR="$out/$top"
    "${DC_SHELL:-dc_shell}" -f "$root/syn/run_dc.tcl" > "$out/$top/console.log" 2>&1
    test -f "$out/$top/SYNTHESIS_COMPLETED"
done
printf 'Mapped both designs: %s\\nTiming, equivalence and power acceptance remain separate.\\n' "$out"
'''
    with (args.output/'run_dc_compare.sh').open('w',newline='\n') as stream:stream.write(dc_script)
    manifest=dict(status='prepared; RTL unverified',base_sha256=BASE_SHA,vector_stats=vector_stats,
                  scope='isolated core only; no Tile integration or PPA claim',
                  files={str(path.relative_to(args.output)).replace('\\','/'):hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in args.output.rglob('*') if path.is_file()})
    (args.output/'manifest.json').write_text(json.dumps(manifest,indent=2))
    print(json.dumps(dict(output=str(args.output),status=manifest['status'])))


if __name__=='__main__':main()
