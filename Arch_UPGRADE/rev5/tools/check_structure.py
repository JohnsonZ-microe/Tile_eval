"""Count elaborated instances; not a synthesis/area report."""
import os,sys,json
from collections import Counter
from pathlib import Path
from check_rtl import ROOT,source_files
sys.path.insert(0,str(ROOT.parent/'rev4/.deps'))
from pyslang import ast,syntax
def main():
    os.chdir(ROOT);c=ast.Compilation()
    for p in source_files(): c.addSyntaxTree(syntax.SyntaxTree.fromFile(p.relative_to(ROOT).as_posix()))
    if any(d.isError() for d in c.getAllDiagnostics()): raise RuntimeError('elaboration failed')
    top=next(s for s in c.getRoot().topInstances if s.name=='tile_ffn_v5')
    count=Counter();act=Counter();vector_math=[];paths=[]
    def visitor(s):
        if not isinstance(s,ast.InstanceSymbol): return
        name=s.body.definition.name;path=s.hierarchicalPath
        if '.act_i.' in path:act[name]+=1
        if '.yacc_u.' in path:
            count[name]+=1
            if name in ('pe4_fmul','pe3_add','pe4_sram'): paths.append((path,name))
        if any(prefix in path for prefix in ('.norm_u.','.vec_link_u.','.param_u.')) and name in ('pe4_fmul','pe3_add'):
            vector_math.append(path)
    top.visit(visitor)
    assert count['pe4_fmul']==8 and count['pe3_add']==16 and count['pe4_sram']==2 and not vector_math
    expected={'pe4_fmul':24,'pe3_add':12,'pe5_fdiv':8,'pe4_sigmoid_rom':4,'pe5_tanh_rom':8,'pe4_sram':0}
    assert all(act[k]==n for k,n in expected.items()),dict(act)
    result=dict(activation_counts={k:act[k] for k in expected},activation_rom_bytes=1114112,scope='elaborated tile_ffn_v5.act_i and yacc_u; excludes unchanged matrix PE',
                counts=dict(count),vector_extra_math=vector_math,paths=paths,status='passed')
    out=Path(os.environ.get('REV5_RESULTS_DIR',str(ROOT/'results/activation-local')));out.mkdir(parents=True,exist_ok=True)
    (out/'structure.json').write_text(json.dumps(result,indent=2))
    print(json.dumps({'status':'passed','YACC_FP32_multipliers':8,'YACC_FP32_adders':16,'y_banks':2,'extra_vector_arrays':0,'ACT':result['activation_counts'],'ACT_ROM_bytes':1114112}))
if __name__=='__main__': main()
