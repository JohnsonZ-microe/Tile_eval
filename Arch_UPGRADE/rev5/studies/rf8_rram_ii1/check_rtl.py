"""Local semantic elaboration of isolated candidate roots; never VCS evidence."""
import argparse
import json
from pathlib import Path
from prepare import HERE,VARIANTS,digest

def main(out):
    import pyslang
    from pyslang import ast,syntax
    if out.exists():raise ValueError('new output directory required')
    out.mkdir(parents=True)
    results=[]
    for variant in VARIANTS:
        root=HERE/'variants'/variant/'Tile_eval';rev4=root/'rev4'
        files=[(rev4/line.strip()).resolve() for line in (rev4/'scripts/rtl.f').read_text().splitlines() if line.strip()]
        files += [HERE/'benches-v2'/variant/'tb_tile_v4.sv',root/'rev3/tb/tb_tile_pe_v3.sv',HERE/'tb_rram_continuous.sv']
        sm=pyslang.SourceManager();options=ast.CompilationOptions()
        options.defaultTimeScale=pyslang.TimeScale.fromString('1ns/1ps')
        c=ast.Compilation(pyslang.Bag([options]))
        for f in files:c.addSyntaxTree(syntax.SyntaxTree.fromFile(str(f),sm))
        ds=c.getAllDiagnostics();errors=[d for d in ds if d.isError()]
        (out/(variant+'.log')).write_text(pyslang.DiagnosticEngine.reportAll(sm,ds),encoding='utf8')
        result=dict(variant=variant,errors=len(errors),other_diagnostics=len(ds)-len(errors),
                    sources={p.relative_to(HERE).as_posix():digest(p.read_bytes()) for p in files})
        results.append(result);print(json.dumps(dict(variant=variant,errors=len(errors))),flush=True)
    result=dict(tool='pyslang',version=pyslang.__version__,scope='syntax and semantic elaboration only',
                dynamic_rtl='not_run',passed=all(r['errors']==0 for r in results),variants=results)
    (out/'checks.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    return 0 if result['passed'] else 1

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--out',type=Path,required=True)
    raise SystemExit(main(p.parse_args().out))
