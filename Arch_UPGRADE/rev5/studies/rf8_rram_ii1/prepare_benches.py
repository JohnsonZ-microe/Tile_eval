"""Derive versioned candidate checkers without changing frozen RTL or benches.

Python 3.6+ standard library. The policy only changes capacity admission checks;
registered return, data/metadata identity, latency and numerical checks remain.
"""
import argparse
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
REVISION = 'candidate-rq-checker-v2'
VARIANTS = ('baseline', 'rf8', 'rram_ii1', 'rf8_rram_ii1')
OLD_GUARD = '''            if (dut.rram_req && dut.rram_ready &&
                (rq_probe_issued-rq_probe_consumed >= 4 ||
                 rq_probe_issued-rq_probe_returned >= 3))
                $fatal(1, "RQ probe pre-edge capacity violation");'''
NEW_GUARD = '''            // Candidate admission uses resources released on THIS edge.
            // Counts still describe pre-edge occupancy; neither capacity grows.
            if (rq_probe_issued-rq_probe_consumed < 0 ||
                rq_probe_issued-rq_probe_consumed > 4 ||
                rq_probe_issued-rq_probe_returned < 0 ||
                rq_probe_issued-rq_probe_returned > 3)
                $fatal(1, "RQ probe pre-edge occupancy invariant");
            if (dut.rram_req && dut.rram_ready &&
                ((rq_probe_issued-rq_probe_consumed >= 4 &&
                  !(RQ_SAME_EDGE_REUSE && dut.sched_u.cons_fire)) ||
                 (rq_probe_issued-rq_probe_returned >= 3 &&
                  !(RRAM_SAME_EDGE_REUSE && dut.rram_valid))))
                $fatal(1, "RQ probe pre-edge capacity violation");
            if (dut.rram_req && dut.rram_ready) begin
                if (rq_probe_issued-rq_probe_consumed == 4 && dut.sched_u.cons_fire)
                    rq_probe_full_reuse_hits++;
                if (rq_probe_issued-rq_probe_returned == 3 && dut.rram_valid)
                    rq_probe_credit_reuse_hits++;
            end'''
POST_GUARD = '''            // Counters above apply consume, return, then issue. Assert the
            // resulting physical capacities as well as pre-edge admission.
            if (rq_probe_issued-rq_probe_consumed < 0 ||
                rq_probe_issued-rq_probe_consumed > 4 ||
                rq_probe_issued-rq_probe_returned < 0 ||
                rq_probe_issued-rq_probe_returned > 3)
                $fatal(1, "RQ probe post-edge capacity violation");
'''


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError('unreviewed frozen bench structure: ' + old[:80])
    return text.replace(old, new)


def derive(source, policy):
    source = replace_once(source, 'module tb_tile_v4;', '''module tb_tile_v4;
    // RF8 study checker revision 2; derive from the frozen Rev4 bench.
    localparam bit RQ_SAME_EDGE_REUSE = 1'b%d;
    localparam bit RRAM_SAME_EDGE_REUSE = 1'b%d;
    integer rq_probe_full_reuse_hits = 0, rq_probe_credit_reuse_hits = 0;''' %
                          (int(policy['same_edge_pop_push']), int(policy['same_edge_credit'])))
    source = replace_once(source, OLD_GUARD, NEW_GUARD)
    source = replace_once(source,
                          '            rq_probe_issued = 0; rq_probe_returned = 0; rq_probe_consumed = 0;',
                          '            rq_probe_issued = 0; rq_probe_returned = 0; rq_probe_consumed = 0;\n'
                          '            rq_probe_full_reuse_hits = 0; rq_probe_credit_reuse_hits = 0;')
    source = replace_once(source, '            rq_probe_cycle++;', POST_GUARD + '            rq_probe_cycle++;')
    source = replace_once(source, '        calibration_finish();', '''        if (RQ_SAME_EDGE_REUSE && rq_probe_full_reuse_hits == 0)
            $fatal(1, "RQ probe missing full same-edge pop/push coverage");
        if (RRAM_SAME_EDGE_REUSE && rq_probe_credit_reuse_hits == 0)
            $fatal(1, "RQ probe missing same-edge credit reuse coverage");
        $display("RQ_REUSE_COVERAGE full_pop_push=%0d credit_reuse=%0d rq_capacity=4 inflight_capacity=3",
                 rq_probe_full_reuse_hits, rq_probe_credit_reuse_hits);
        calibration_finish();''')
    return source


def prepare(check=False):
    profiles = json.loads((HERE/'profiles.json').read_text(encoding='utf-8'))
    original = HERE/'frozen/Tile_eval/rev4/tb/tb_tile_v4.sv'
    out = HERE/'benches-v2'
    source = original.read_bytes().decode('utf-8').replace('\r\n', '\n')
    manifest = dict(schema=1, revision=REVISION,
                    frozen_bench_sha256=sha(original), sources_sha256=sha(HERE/'sources.json'),
                    profiles_sha256=sha(HERE/'profiles.json'), generator_sha256=sha(Path(__file__)), files={})
    for variant in VARIANTS:
        data = derive(source, profiles[variant]).encode('utf-8')
        rel = variant + '/tb_tile_v4.sv'
        path = out/rel
        if path.exists() and path.read_bytes() != data:
            raise ValueError('versioned bench changed; use a new revision: ' + str(path))
        if check:
            if not path.exists():
                raise ValueError('missing generated bench: ' + str(path))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        manifest['files'][rel] = hashlib.sha256(data).hexdigest()
    data = (json.dumps(manifest, indent=2) + '\n').encode('utf-8')
    target = out/'manifest.json'
    if check or target.exists():
        if not target.exists() or target.read_bytes() != data:
            raise ValueError('bench manifest mismatch; use a new revision')
    else:
        target.write_bytes(data)
    print(json.dumps(dict(revision=REVISION, checked=check, variants=4)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    prepare(parser.parse_args().check)
