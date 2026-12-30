"""Record original-audit mismatches separately, without rewriting old evidence."""
import argparse,json
from pathlib import Path
from prepare import HERE,ROOT,digest,derive,VARIANTS

def audit(out):
    if out.exists():raise ValueError('new evidence file required')
    original=ROOT/'Tile_eval'
    baseline=json.loads((original/'rev4/docs/baseline.json').read_text())['sha256']
    rows=[]
    for relative,expected in baseline.items():
        p=(original/'rev4'/relative) if relative.startswith('rtl/') else original/relative
        data=p.read_bytes() if p.exists() else b''
        exact=digest(data);normalized=digest(data.replace(b'\r\n',b'\n'))
        rows.append(dict(path=relative,expected=expected,exact=exact,normalized=normalized,
                         exact_match=exact==expected,normalized_match=normalized==expected))
    manifest=json.loads((HERE/'sources.json').read_text())['sources']
    stable=all(digest((HERE/'frozen'/n).read_bytes())==h and digest((ROOT/n).read_bytes())==h for n,h in manifest.items())
    derived=[]
    for v in VARIANTS:
        vm=json.loads((HERE/'variants'/v/'manifest.json').read_text())
        ok=True
        for rel,expected in vm['files'].items():
            data=(HERE/'frozen'/rel).read_bytes()
            if rel.endswith('.sv'):data=derive(rel,data.decode('utf8'),v).encode('utf8')
            ok &= digest(data)==expected and data==(HERE/'variants'/v/rel).read_bytes()
        derived.append(dict(variant=v,derivation_exact=ok))
    result=dict(schema=1,source_freeze_matches_original=stable,derived=derived,
                existing_rev4_audit=rows,existing_audit_pass=all(r['exact_match'] for r in rows),
                action='read-only audit; original manifests and source files unchanged')
    out.parent.mkdir(parents=True,exist_ok=True);out.write_text(json.dumps(result,indent=2),encoding='utf8')
    print(json.dumps(dict(source_freeze_matches_original=stable,derivations_exact=all(r['derivation_exact'] for r in derived),
                         existing_failures=[r['path'] for r in rows if not r['exact_match']])))
    return 0 if stable and all(r['derivation_exact'] for r in derived) else 1

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True)
    raise SystemExit(audit(p.parse_args().out))
