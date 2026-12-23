"""Re-analyze successful captures when hardware/probes are byte-identical.

Preserves the capture manifest; binds raw CSV hashes and current analysis/model
sources separately. This never claims that a simulator has been rerun.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from analyze_timing import analyze_file
from frozen_inputs import source_paths


def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()

def hardware(name):
    return name.startswith(('rtl/','tb/','baseline/')) or name.endswith('.sv.inc') or name=='tools/check_rtl.py'


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('manifest',type=Path)
    ap.add_argument('--outdir',type=Path,required=True)
    a=ap.parse_args();capture=json.loads(a.manifest.read_text(encoding='utf-8'))
    if capture.get('status')!='passed' or not capture.get('checks') or capture.get('tool') not in ('vcs','verilator'):
        ap.error('a successful original timing capture is required')
    names=source_paths(ROOT)
    recorded=capture.get('source_hashes',{})
    hw={n for n in names if hardware(n)}
    if hw!={n for n in recorded if hardware(n)}:ap.error('hardware/probe inventory changed')
    for name in sorted(hw):
        if sha(ROOT/name)!=recorded[name]:ap.error('hardware/probe changed: '+name)
    a.outdir.mkdir(parents=True,exist_ok=False)
    r=dict(tool=capture['tool'],status='running',analysis_only=True,VCS='not_rerun',
        scope='reanalysis of byte-identical hardware/probes; observed component contracts only',
        capture_manifest=dict(path=str(a.manifest.resolve()),sha256=sha(a.manifest)),
        capture_source_hashes=recorded,
        source_hashes={n:sha(ROOT/n) for n in sorted(names)},
        stimulus_hashes=capture.get('stimulus_hashes',{}),checks={})
    try:
        for name,old in capture['checks'].items():
            if name not in ('ports','vec0','vec1','vec63','step','activation-tile') or old.get('status')!='passed':
                raise ValueError('invalid capture suite')
            trace=a.manifest.parent/(name+'-timing.csv')
            if sha(trace)!=old['trace_sha256']:raise ValueError('changed capture trace: '+name)
            report=analyze_file(trace,require_ports=name=='ports')
            r['checks'][name]=report
            (a.outdir/(name+'-latency.json')).write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        r['status']='passed';code=0
    except Exception as e:
        r['status']='failed';r['reason']=str(e);code=1
    (a.outdir/'manifest.json').write_text(json.dumps(r,indent=2)+'\n',encoding='utf-8')
    (a.outdir/'exit_code.txt').write_text(str(code)+'\n')
    print(str(a.outdir))
    return code

if __name__=='__main__':raise SystemExit(main())
