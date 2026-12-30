#!/usr/bin/env python3
"""Hash-pinned Rev4 adapters. Python 3.6+. No vendor files are bundled."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import sys
HERE=Path(__file__).resolve().parent
REPO=HERE.parents[2]
PINNED={
'rev4/rtl/pe4_sram.sv':'5f3fa94b574cdd06c635ca0c51b41f375ee4dde2f1c4ab5e16bc635729d48b53',
'rev4/rtl/pe4_bus.sv':'4bb1f2cf489ecbe3e4289cc242b50197643166f441e0adf140784f9ac6546b8e',
'rev4/rtl/pe4_act.sv':'2e203ec73b0a3237f27b23dc8d3c773428db25bd2185e402fc4b18be74ac9d61',
'rev4/rtl/pe4_staging.sv':'64b0738bfbb3a10cd884a409887bb4da627821ddc942d14351a115a2d43204cd'}
ROM_SHA='b041becb8f31067459f0f9d9935d10af7cbe036817dc010a6624b41b89c6692c'
PAGE_GROUPS=[[0,1,2,8,9,10],[3],[4],[5,6],[7],[11],[12],[13,14],[15]]
DP={'dp80x128':('TSDN28HPCPUHDB80X128M4MWA',80,128,16),
    'dp128x128':('TSDN28HPCPUHDB128X128M4MWA',128,128,24),
    'dp128x32':('TSDN28HPCPUHDB128X32M4MWA',128,32,1)}
IDENT=re.compile(r'^[A-Za-z_][A-Za-z_0-9]*$')

def sha(path):
 h=hashlib.sha256()
 with Path(path).open('rb') as f:
  for block in iter(lambda:f.read(1024*1024),b''):h.update(block)
 return h.hexdigest()

def dump(path,obj):
 Path(path).write_text(json.dumps(obj,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')

def load(path):
 return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def words(path,count):
 text=Path(path).read_text(encoding='ascii').split()
 if len(text)!=count or any(not re.fullmatch('[0-9a-fA-F]{8}',w) for w in text):
  raise ValueError('Expected %d plain 32-bit hex words: %s'%(count,path))
 return [int(w,16) for w in text]

def word_hash(values):
 return hashlib.sha256(''.join('%08x\n'%v for v in values).encode('ascii')).hexdigest()

def rom_pages(repo):
 source=repo/'rev4/rtl/pe4_sigmoid_rom.hex'
 if sha(source)!=ROM_SHA:raise ValueError('Frozen sigmoid source changed')
 values=words(source,65536);pages=[]
 for i,group in enumerate(PAGE_GROUPS):
  data=values[4096*group[0]:4096*(group[0]+1)]
  if any(values[4096*g:4096*(g+1)]!=data for g in group):raise ValueError('ROM grouping mismatch')
  pages.append(dict(key='rom%d'%i,pages=group,words=4096,bits=32,content_sha256=word_hash(data),values=data))
 return pages

def split_rom(repo,out):
 pages=rom_pages(repo);out.mkdir(parents=True,exist_ok=False);entries=[]
 for page in pages:
  name=page['key']+'.hex'
  (out/name).write_bytes(''.join('%08x\n'%v for v in page['values']).encode('ascii'))
  entries.append(dict((k,v) for k,v in page.items() if k!='values'))
  entries[-1].update(file=name,instances_per_tile=4,suggested_cell='REV4_SIGMOID_'+page['key'].upper())
 dump(out/'pages.json',dict(source_sha256=ROM_SHA,logical_pages=16,physical_macros=36,
      content_format='readmemh 32-bit words; use verified compiler conversion',pages=entries))
 return entries

def check_sources(repo):
 for name,expected in PINNED.items():
  if hashlib.sha256((repo/name).read_text(encoding='utf-8').encode()).hexdigest()!=expected:
   raise ValueError('Frozen source mismatch: '+name)
 rom_pages(repo)

def required_file(value,label,observed):
 if not value or not Path(value).is_absolute() or not Path(value).is_file():
  raise ValueError('Missing absolute file path for '+label)
 p=Path(value).resolve();observed[str(p)]=sha(p);return p

def liberty_group(text,kind,name):
 match=re.search(r'\b'+kind+r'\s*\(\s*"?'+re.escape(name)+r'"?\s*\)\s*\{',text)
 if not match: raise ValueError('Liberty group missing: '+kind+' '+name)
 start=match.end();depth=1;quoted=False;escaped=False
 for i in range(start,len(text)):
  c=text[i]
  if quoted:
   if escaped: escaped=False
   elif c==chr(92): escaped=True
   elif c=='"': quoted=False
  elif c=='"': quoted=True
  elif c=='{': depth+=1
  elif c=='}':
   depth-=1
   if depth==0:return text[start:i]
 raise ValueError('Unbalanced Liberty group: '+name)

def inspect_manifest(manifest,repo=REPO):
 m=load(manifest) if isinstance(manifest,(str,Path)) else manifest
 if m.get('schema')!=1 or not m.get('pvt') or not m.get('process'):
  raise ValueError('Manifest needs schema=1, process and pvt')
 pages=rom_pages(repo)
 for field in ('nom_voltage_v','nom_temperature_c'):
  if type(m.get(field)) not in (int,float) or not math.isfinite(m[field]):raise ValueError('Manifest requires finite '+field)
 expected=dict(DP)
 for page in pages:expected[page['key']]=(None,4096,32,4)
 if set(m.get('macros',{}))!=set(expected):raise ValueError('Require three DPSRAM and nine ROM entries')
 observed={};names=set();simulation=[];libraries=[];inventory=[]
 for key,(fixed,depth,width,count) in expected.items():
  e=m['macros'][key];name=e.get('cell','')
  if not IDENT.fullmatch(name) or (fixed and name!=fixed) or name in names:
   raise ValueError('Invalid, duplicate or incompatible cell: '+key)
  names.add(name)
  if e.get('pvt')!=m['pvt']:raise ValueError('PVT mismatch: '+key)
  paths=e.get('verilog',[])
  if not isinstance(paths,list) or not paths:raise ValueError('Verilog model list missing: '+key)
  texts=[]
  for value in paths:
   p=required_file(value,key+'.verilog',observed);text=p.read_text(errors='replace')
   if 'PE4_CONTRACT_MODEL_ONLY' in text:raise ValueError('Contract model is not a foundry model')
   texts.append(text);simulation.append(str(p))
  matches=re.findall(r'\bmodule\s+'+re.escape(name)+r'\b(.*?)\bendmodule\b','\n'.join(texts),re.S)
  if len(matches)!=1:raise ValueError('Missing or repeated complete module: '+name)
  body=matches[0]
  for param,value in [('N',width),('W',depth),('M',12 if key.startswith('rom') else 7)]:
   if not re.search(r'\bparameter\s+(?:(?:int|integer)\s+)?'+param+r'\s*=\s*'+str(value)+r'\s*;',body):
    raise ValueError('Macro parameter not verified: %s.%s'%(name,param))
  pins=e.get('normal_pins',{})
  wanted={'RTSEL':2,'PTSEL':2,'TRB':2,'BIST':1,'SLP':1,'CEBM':1,'AM':12} if key.startswith('rom') else {'RTSEL':2,'WTSEL':2,'PTSEL':2,'AWT':1}
  if set(pins)!=set(wanted):raise ValueError('Normal-mode pin map incomplete: '+key)
  for pin,bits in wanted.items():
   if type(pins[pin]) is not int or not 0<=pins[pin]<(1<<bits):raise ValueError('Unverified normal pin '+key+'.'+pin)
   if not re.search(r'\binput\b[^;]*\b'+pin+r'\b',body):raise ValueError('Missing macro input '+pin)
  safe={'BIST':0,'SLP':0,'CEBM':1,'AM':0} if key.startswith('rom') else {'AWT':0}
  if any(pins[k]!=v for k,v in safe.items()):raise ValueError('Disable BIST/sleep/AWT in normal mode')
  required_file(e.get('pin_source'),key+'.pin_source',observed)
  if not e.get('pin_source_locator'):raise ValueError('Document normal pin values and locator: '+key)
  lib=required_file(e.get('liberty'),key+'.liberty',observed);libtext=lib.read_text(errors='replace')
  if not re.search(r'\bcell\s*\(\s*"?'+re.escape(name)+r'"?\s*\)',libtext):raise ValueError('Liberty cell mismatch: '+key)
  celltext=liberty_group(libtext,'cell',name)
  for feature in ('internal_power','leakage_power'):
   if feature not in celltext:raise ValueError('Liberty cell power data missing: '+key)
  clocktext=liberty_group(celltext,'pin','CLK')
  if not re.search(r'\bclock\s*:\s*true\s*;',clocktext) or 'capacitance' not in clocktext:
   raise ValueError('Liberty clock pin or capacitance missing: '+key)
  for libfield,field in [('nom_voltage','nom_voltage_v'),('nom_temperature','nom_temperature_c')]:
   v=re.search(r'\b'+libfield+r'\s*:\s*([-+0-9.eE]+)\s*;',libtext)
   if not v or abs(float(v.group(1))-m[field])>1e-9:raise ValueError('Liberty nominal PVT mismatch: '+key)

  db=required_file(e.get('db'),key+'.db',observed);libraries.append(str(db))
  for kind in ('lef','gds'):
   if e.get(kind):required_file(e[kind],key+'.'+kind,observed)
  if e.get('lef') and not re.search(r'\bMACRO\s+'+re.escape(name)+r'\b',Path(e['lef']).read_text(errors='replace')):
   raise ValueError('LEF cell mismatch: '+key)
  if key.startswith('rom'):
   content=required_file(e.get('content_words'),key+'.content_words',observed)
   page=next(p for p in pages if p['key']==key)
   if word_hash(words(content,4096))!=page['content_sha256']:raise ValueError('ROM content mismatch: '+key)
   required_file(e.get('compile_record'),key+'.compile_record',observed)
  inventory.append(dict(key=key,cell=name,words=depth,bits=width,instances=count,bytes=depth*width*count//8))
 return dict(schema=1,manifest=m,external_sha256=observed,simulation_sources=sorted(set(simulation)),
             library_db=sorted(set(libraries)),inventory=inventory,
             qualification='views inspected; actual ROM model content/latency needs VCS; db cells checked by DC/PT')

def binding_text(m):
 chunks=[]
 for key,(fixed,depth,width,count) in DP.items():
  e=m['macros'][key];p=e['normal_pins']
  chunks.append('''module pe4_foundry_%s(input wire clk,wr,input wire [6:0] wa,
 input wire [%d:0] wd,mask_n,input wire rd,input wire [6:0] ra,output wire [%d:0] q);
 %s macro_cell(.CLK(clk),.AA(wa),.DA(wd),.BWEBA(mask_n),.WEBA(~wr),.CEBA(~wr),
 .AB(ra),.DB(%d'b0),.BWEBB({%d{1'b1}}),.WEBB(1'b1),.CEBB(~rd),.QA(),.QB(q),
 .RTSEL(2'd%d),.WTSEL(2'd%d),.PTSEL(2'd%d),.AWT(1'b%d));
endmodule
'''%(key,width-1,width-1,e['cell'],width,width,p['RTSEL'],p['WTSEL'],p['PTSEL'],p['AWT']))
 for i in range(9):
  e=m['macros']['rom%d'%i];p=e['normal_pins']
  chunks.append('''module pe4_foundry_rom%d(input wire clk,enable,input wire [11:0] addr,output wire [31:0] q);
 %s macro_cell(.CLK(clk),.A(addr),.CEB(~enable),.Q(q),.AM(12'd%d),.CEBM(1'b%d),
 .BIST(1'b%d),.SLP(1'b%d),.RTSEL(2'd%d),.PTSEL(2'd%d),.TRB(2'd%d));
endmodule
'''%(i,e['cell'],p['AM'],p['CEBM'],p['BIST'],p['SLP'],p['RTSEL'],p['PTSEL'],p['TRB']))
 return '\n'.join(chunks)

def sigmoid_text():
 lines=['module pe4_sigmoid_rom #(parameter HEXFILE="unused_in_foundry") (',
 'input logic clk,input logic [15:0] code,output wire [31:0] value);',
 'logic [3:0] page, page_q; wire [31:0] q [0:8];',
 'always_comb begin'," page=4'd0;",' case(code[15:12])']
 for i,g in enumerate(PAGE_GROUPS):lines.append('  '+','.join("4'h%x"%x for x in g)+": page=4'd%d;"%i)
 lines+=["  default: page=4'bx;",' endcase','end','always_ff @(posedge clk) page_q<=page;']
 for i in range(9):lines.append("pe4_foundry_rom%d page%d(.clk(clk),.enable(page==4'd%d),.addr(code[11:0]),.q(q[%d]));"%(i,i,i,i))
 return '\n'.join(lines+['assign value=q[page_q];','endmodule',''])

def contract_manifest():
 # These pin zeros belong ONLY to labelled test doubles, never vendor bindings.
 m=dict(schema=1,process='CONTRACT_ONLY',pvt='NOT_CHARACTERIZED',macros={})
 for k,(n,w,b,c) in DP.items():m['macros'][k]=dict(cell=n,normal_pins=dict(RTSEL=0,WTSEL=0,PTSEL=0,AWT=0))
 for i in range(9):m['macros']['rom%d'%i]=dict(cell='PE4_TEST_ROM%d'%i,normal_pins=dict(RTSEL=0,PTSEL=0,TRB=0,BIST=0,SLP=0,CEBM=1,AM=0))
 return m

def contract_text(out):
 text=['// PE4_CONTRACT_MODEL_ONLY: functional test doubles, never foundry qualification.']
 for k,(name,depth,width,count) in DP.items():
  text.append('''module %s(input wire [1:0] RTSEL,WTSEL,PTSEL,
 input wire [6:0] AA,AB,input wire [%d:0] DA,DB,BWEBA,BWEBB,
 input wire WEBA,CEBA,CLK,WEBB,CEBB,AWT,output logic [%d:0] QA,QB);
 logic [%d:0] mem [0:%d];
 always @(posedge CLK) begin
  if (!CEBA) begin
   if (AA>=%d) $fatal(1,"contract A address");
   if (!WEBA) begin
    for(int i=0;i<%d;i++) if(!BWEBA[i]) mem[AA][i]<=DA[i];
   end else QA<=mem[AA];
  end
  if (!CEBB) begin
   if (AB>=%d) $fatal(1,"contract B address");
   if (!WEBB) $fatal(1,"contract unexpected B write");
   if (!CEBA && !WEBA && AA==AB) $fatal(1,"FOUNDRY cross-port read/write collision (contract model)");
   QB<=mem[AB];
  end
 end
endmodule
'''%(name,width-1,width-1,width-1,depth-1,depth,width,depth))
 for i in range(9):
  f=(out/'rom'/('rom%d.hex'%i)).resolve().as_posix().replace('"','\\"')
  text.append('''module PE4_TEST_ROM%d(input wire [11:0] A,AM,input wire CEBM,BIST,CEB,CLK,SLP,
 input wire [1:0] RTSEL,PTSEL,TRB,output logic [31:0] Q);
 logic [31:0] mem [0:4095];
 initial $readmemh("%s",mem);
 always @(posedge CLK) if (!CEB && !SLP) Q<=mem[A];
endmodule
'''%(i,f))
 return '\n'.join(text)

def generate(repo,out,manifest=None,contract=False):
 repo=Path(repo).resolve();out=Path(out).resolve();check_sources(repo)
 evidence=None if contract else inspect_manifest(manifest,repo)
 m=contract_manifest() if contract else evidence['manifest']
 out.mkdir(parents=True,exist_ok=False);split_rom(repo,out/'rom')
 try: from .inventory import emit
 except ImportError: from inventory import emit
 emit(repo,out/'inventory')
 original=(repo/'rev4/rtl/pe4_sram.sv').read_text()
 rram=original[original.index('module pe4_rram'):].replace('PE4_MEM_BLACKBOX','PE4_RRAM_BLACKBOX')
 (out/'pe4_sram.sv').write_text((HERE/'pe4_sram.sv.in').read_text()+'\n'+rram,encoding='utf-8')
 act=(repo/'rev4/rtl/pe4_act.sv').read_text()
 start=act.index('module pe4_sigmoid_rom');end=act.index('endmodule',start)+len('endmodule')
 (out/'pe4_act.sv').write_text(act[:start]+sigmoid_text()+act[end:],encoding='utf-8')
 bus=(repo/'rev4/rtl/pe4_bus.sv').read_text()
 start=bus.index(chr(96)+'ifdef PE4_MEM_BLACKBOX');end=bus.index('    assign xfifo_empty',start)
 bus=bus[:start]+(HERE/'fifo_overlay.sv.in').read_text()+bus[end:]
 write=chr(96)+'ifndef PE4_MEM_BLACKBOX\n                    fmem[fhead] <= fifo_wd;\n'+chr(96)+'endif'
 if bus.count(write)!=1:raise ValueError('FIFO write replacement anchor changed')
 bus=bus.replace(write,'// Write performed by macro adapter.')
 (out/'pe4_bus.sv').write_text(bus,encoding='utf-8')
 (out/'fifo_store.sv').write_text((HERE/'fifo_store.sv').read_text(),encoding='utf-8')
 (out/'bindings.sv').write_text(binding_text(m),encoding='utf-8')
 core=[]
 for line in (repo/'rev4/scripts/rtl.f').read_text().splitlines():
  if line.strip() and not line.startswith('#'):
   f=(repo/'rev4'/line).resolve()
   core.append(str(out/f.name) if f.name in ('pe4_sram.sv','pe4_act.sv','pe4_bus.sv') else str(f))
 core += [str(out/'fifo_store.sv'),str(out/'bindings.sv')]
 if contract:
  (out/'contract_models.sv').write_text(contract_text(out),encoding='utf-8')
  simulation=core+[str(out/'contract_models.sv')]
 else:simulation=core+evidence['simulation_sources']
 for name,files in [('rtl_sim.f',simulation),('rtl_synth.f',core)]:
  (out/name).write_text('\n'.join('"'+Path(x).as_posix()+'"' for x in files)+'\n',encoding='utf-8')
 result=dict(schema=1,source_repo=str(repo),contract_only=contract,core_sources=core,simulation_sources=simulation,
 source_sha256={n:sha(repo/n) for n in PINNED},external=evidence,expected_dp_macros=41,
 expected_rom_macros=36,staging_data_register_bits=8192,
 rram='behavioral simulation; unbound synthesis wrapper; capacity unchanged')
 result['source_sha256'].update({str(Path(x).relative_to(repo)):sha(x) for x in core if not Path(x).parent==out})
 generator_root=repo/'tools/rev4_gu_power/foundry'
 result['generator_sha256']={str(p.relative_to(repo)):sha(p) for p in generator_root.iterdir() if p.is_file() and p.suffix in ('.py','.in','.sv','.tcl')}
 result['generated_sha256']={str(p.relative_to(out)):sha(p) for p in out.rglob('*') if p.is_file()}
 dump(out/'build.json',result);return result

def verify_build(out):
 b=load(Path(out)/'build.json')
 for name,h in dict(b['source_sha256'],**b.get('generator_sha256',{})).items():
  if sha(Path(b['source_repo'])/name)!=h:raise ValueError('Build source changed: '+name)
 for name,h in b['generated_sha256'].items():
  if sha(Path(out)/name)!=h:raise ValueError('Generated output changed: '+name)
 if b.get('external'):
  for name,h in b['external']['external_sha256'].items():
   if sha(name)!=h:raise ValueError('External macro view changed: '+name)
 return b

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--repo',type=Path,default=REPO)
 sub=p.add_subparsers(dest='command')
 for name in ('split-rom','generate','contract-build'):
  s=sub.add_parser(name);s.add_argument('--out',type=Path,required=True)
  if name=='generate':s.add_argument('--manifest',type=Path,required=True)
 s=sub.add_parser('inspect');s.add_argument('--manifest',type=Path,required=True)
 s=sub.add_parser('check');s.add_argument('--out',type=Path,required=True)
 a=p.parse_args();contract_only=None
 if a.command=='split-rom':split_rom(a.repo,a.out)
 elif a.command=='inspect':print(json.dumps(inspect_manifest(a.manifest,a.repo),indent=2))
 elif a.command=='check':contract_only=verify_build(a.out)['contract_only']
 elif a.command in ('generate','contract-build'):
  contract_only=generate(a.repo,a.out,getattr(a,'manifest',None),a.command=='contract-build')['contract_only']
 else:p.error('choose a command')
 print(json.dumps(dict(command=a.command,status='completed',contract_only=contract_only)))
if __name__=='__main__':
 try:main()
 except Exception as exc:print('ERROR: '+str(exc),file=sys.stderr);sys.exit(1)
