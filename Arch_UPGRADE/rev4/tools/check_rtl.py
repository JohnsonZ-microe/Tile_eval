"""Syntax/elaboration check, NOT RTL simulation or arithmetic qualification."""
from pathlib import Path
import json
import os
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'.deps'))
import pyslang
from pyslang import ast, syntax

def check():
    os.chdir(ROOT)  # Native Windows library accepts ASCII relative paths.
    sm=pyslang.SourceManager(); compilation=ast.Compilation()
    files=[ROOT/'baseline/rev3/rtl/pe3_pkg.sv',ROOT/'baseline/rev4/rtl/pe4_pkg.sv']
    files += [p for p in sorted((ROOT/'baseline').rglob('*.sv')) if p not in files]
    files += sorted((ROOT/'rtl').glob('*.sv'))
    for path in files:
        compilation.addSyntaxTree(syntax.SyntaxTree.fromFile(str(path.relative_to(ROOT)),sm))
    diagnostics=compilation.getAllDiagnostics()
    errors=[d for d in diagnostics if d.isError()]
    text=pyslang.DiagnosticEngine.reportAll(sm,diagnostics)
    result={'tool':'pyslang','version':pyslang.__version__,'files':len(files),
            'errors':len(errors),'warnings_and_notes':len(diagnostics)-len(errors),
            'scope':'syntax and elaboration only; inherited baseline warnings retained',
            'rtl_simulation':'not_run','synthesis':'not_run'}
    (ROOT/'results').mkdir(exist_ok=True)
    (ROOT/'results/rtl-diagnostics.txt').write_text(text,encoding='utf-8')
    (ROOT/'results/rtl-check.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    print(json.dumps(result))
    if errors:
        print(pyslang.DiagnosticEngine.reportAll(sm,errors))
        raise SystemExit(1)

if __name__=='__main__': check()
