from pathlib import Path
import os,sys,json,datetime
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT.parent/'rev4/.deps'))
def source_files():
    base=ROOT/'baseline/Tile_eval'
    files=[base/'rev3/rtl/pe3_pkg.sv',base/'rev4/rtl/pe4_pkg.sv',ROOT/'rtl/pe5_pkg.sv']
    files += [p for area in ('rev3/rtl','rev4/rtl') for p in sorted((base/area).glob('*.sv')) if p not in files]
    files += [p for p in sorted((ROOT/'rtl').glob('*.sv')) if p not in files]
    return files
def main():
    import pyslang
    from pyslang import ast,syntax
    os.chdir(ROOT)
    sm=pyslang.SourceManager()
    options=ast.CompilationOptions();options.defaultTimeScale=pyslang.TimeScale.fromString('1ns/1ps')
    c=ast.Compilation(pyslang.Bag([options]))
    files=source_files()+sorted((ROOT/'tb').glob('*.sv'))
    for f in files: c.addSyntaxTree(syntax.SyntaxTree.fromFile(f.relative_to(ROOT).as_posix(),sm))
    ds=c.getAllDiagnostics(); errors=[d for d in ds if d.isError()]
    result={'tool':'pyslang','version':pyslang.__version__,'files':len(files),
        'errors':len(errors),'other_diagnostics':len(ds)-len(errors),'kind':'syntax_and_elaboration',
        'dynamic_simulation':'not_implied','synthesis':'not_run'}
    out=Path(os.environ.get('REV5_RESULTS_DIR',str(ROOT/'results/activation-local')));out.mkdir(parents=True,exist_ok=True)
    (out/'rtl-check.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    (out/'rtl-diagnostics.txt').write_text(pyslang.DiagnosticEngine.reportAll(sm,ds),encoding='utf-8')
    print(json.dumps(result)); print(pyslang.DiagnosticEngine.reportAll(sm,errors))
    if errors: raise SystemExit(1)
if __name__=='__main__': main()
