"""Static elaboration only. This does not replace VCS or physical macro timing."""
import argparse
import csv
from collections import Counter
from pathlib import Path
import sys
try:
 from . import build, regress
except ImportError:
 import build, regress

def elaborate(overlay,out):
 from pyslang.driver import Driver
 from pyslang.ast import (InstanceSymbol,VariableSymbol,ProceduralBlockSymbol,ProceduralBlockKind,
  AssignmentExpression,NamedValueExpression,ElementSelectExpression,RangeSelectExpression,
  MemberAccessExpression,ConcatenationExpression)
 b=build.verify_build(overlay);repo=Path(b['source_repo'])
 out.mkdir(parents=True,exist_ok=False)
 refs=regress.references(repo,out)
 tests=[('storage','tb_foundry_storage',refs+[str(repo/'tools/rev4_gu_power/foundry/tb_storage.sv')]),
        ('reject','tb_foundry_reject',[str(repo/'tools/rev4_gu_power/foundry/tb_reject.sv')])]
 for name,top in regress.TESTS.items():
  if name=='modules':continue  # same static top as math; separate runtime contract
  extra=[str(repo/'rev4/tb'/(top+'.sv'))]
  if name=='yacc_direct':extra.append(str(repo/'rev4/tb/tb_yacc_v4.sv'))
  tests.append((name,top,extra))
 tests += [('power_probe','tb_tile_v4 --top rev4_gu_power_probe',
            [str(repo/'rev4/tb/tb_tile_v4.sv'),str(repo/'tools/rev4_gu_power/gu_probe.sv')]),
           ('inventory','tile_ffn_v4',[])]
 result=dict(qualification='static elaboration only',contract_only=b['contract_only'],tests={},inventory={})
 for label,top,extra in tests:
  d=Driver();d.addStandardArgs()
  cmd='slang '+' '.join('"'+Path(x).as_posix()+'"' for x in b['simulation_sources']+extra)+' --top '+top+' --timescale 1ns/1ps'
  if not(d.parseCommandLine(cmd) and d.processOptions() and d.parseAllSources()):raise RuntimeError('Static parsing failed')
  c=d.createCompilation();d.reportCompilation(c,False)
  if not d.reportDiagnostics(False):raise RuntimeError('Elaboration failed: '+label)
  result['tests'][label]='passed'
  if label=='inventory':
   counts=Counter();rows={}
   def visit(x):
    if isinstance(x,InstanceSymbol):counts[x.definition.name]+=1
    if isinstance(x,VariableSymbol) and x.name in ('row0','row1') and '.stg_u.' in x.hierarchicalPath:
     rows[x.hierarchicalPath]=x.type.bitWidth
   c.getRoot().topInstances[0].visit(visit)
   expected={n:c for n,w,h,c in build.DP.values()}
   manifest=build.contract_manifest() if b['contract_only'] else b['external']['manifest']
   expected.update({manifest['macros']['rom%d'%i]['cell']:4 for i in range(9)})
   for n,count in expected.items():
    if counts[n]!=count:raise ValueError('Elaborated macro count mismatch: '+n)
   if sum(rows.values())!=8192:raise ValueError('Staging data register bits mismatch: '+str(rows))
   result['inventory']=dict(macros={n:counts[n] for n in expected},staging_data_bits=sum(rows.values()),staging_rows=rows)
   state={}
   def lhs(expr):
    if isinstance(expr,NamedValueExpression):
     var=expr.symbol;path=var.hierarchicalPath
     if isinstance(var,VariableSymbol) and '.macro_cell.' not in path and not path.startswith('tile_ffn_v4.rram_u.'):
      bits=var.type.bitstreamWidth
      if not bits:raise ValueError('Unknown state declaration width: '+path)
      state[path]=dict(path=path,declared_bits=bits,module=var.declaringDefinition.name,
                       group=path.split('.')[1] if path.count('.')>1 else 'top',
                       physical_flipflops=None)
    elif isinstance(expr,(ElementSelectExpression,RangeSelectExpression,MemberAccessExpression)):lhs(expr.value)
    elif isinstance(expr,ConcatenationExpression):
     for operand in expr.operands:lhs(operand)
    else:raise ValueError('Unsupported state assignment target: '+str(expr.kind))
   def assignment(node):
    if isinstance(node,AssignmentExpression) and node.isNonBlocking:lhs(node.left)
   def procedure(node):
    if isinstance(node,ProceduralBlockSymbol) and node.procedureKind==ProceduralBlockKind.AlwaysFF:
     node.body.visit(assignment)
   c.getRoot().topInstances[0].visit(procedure)
   state_rows=[state[k] for k in sorted(state)]
   with (out/'state_registers.csv').open('w',encoding='utf-8-sig',newline='') as f:
    writer=csv.DictWriter(f,fieldnames=list(state_rows[0]));writer.writeheader();writer.writerows(state_rows)
   groups=Counter()
   for row in state_rows:groups[row['group']]+=row['declared_bits']
   result['state_inventory']=dict(declarations=len(state_rows),declared_bits=sum(groups.values()),by_group=dict(groups),
     method='Unique variables targeted by nonblocking assignments in always_ff; whole declarations, including pipeline and control.',
     exclusions='Macro model internals and unchanged RRAM wrapper; not optimized flop count or area.',
     actual_mapped_flipflop_bits=None)

 # Unsupported dimensions must fail elaboration instead of inferring an array.
 bad=out/'unsupported_geometry.sv'
 bad.write_text("module tb_bad_geometry; pe4_sram #(.WIDTH(64),.DEPTH(8),.LAT(2)) dut(); endmodule\n",encoding='utf-8')
 d=Driver();d.addStandardArgs()
 cmd='slang '+' '.join('"'+Path(x).as_posix()+'"' for x in b['simulation_sources']+[str(bad)])+' --top tb_bad_geometry --timescale 1ns/1ps'
 if not(d.parseCommandLine(cmd) and d.processOptions() and d.parseAllSources()):raise RuntimeError('Negative-case parsing failed')
 c=d.createCompilation();d.reportCompilation(c,False)
 if d.reportDiagnostics(False):raise RuntimeError('Unsupported SRAM geometry was accepted')
 result['negative_static_test']='unsupported geometry rejected; expected missing PE4_UNSUPPORTED_MEMORY_GEOMETRY'
 build.dump(out/'result.json',result)
 return result

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--build',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
 a=p.parse_args()
 try:elaborate(a.build.resolve(),a.out.resolve())
 except Exception as exc:print('ERROR: '+str(exc),file=sys.stderr);sys.exit(1)
