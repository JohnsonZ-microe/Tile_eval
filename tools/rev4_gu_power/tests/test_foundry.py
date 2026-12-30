import ast
import copy
from collections import deque
import importlib.util
import json
from pathlib import Path
import random
import shutil
import sys
import tempfile
import unittest
HERE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(HERE))
from foundry import build
spec=importlib.util.spec_from_file_location('flow_foundry_tests',HERE/'run.py')
flow=importlib.util.module_from_spec(spec);spec.loader.exec_module(flow)

def fixture(root):
 """Parser fixtures only. These are neither simulation models nor .db libraries."""
 m=dict(schema=1,process='UNIT_TEST_ONLY',pvt='TEST_ONLY',nom_voltage_v=0.9,nom_temperature_c=25,macros={})
 doc=root/'normal_modes.txt';doc.write_text('UNIT TEST DOCUMENT, not a foundry specification')
 pages=build.rom_pages(build.REPO)
 entries=dict(build.DP)
 for p in pages:entries[p['key']]=('TEST_'+p['key'],4096,32,4)
 for key,(name,depth,width,count) in entries.items():
  rom=key.startswith('rom')
  pins=dict(RTSEL=0,PTSEL=0,TRB=0,BIST=0,SLP=0,CEBM=1,AM=0) if rom else dict(RTSEL=0,WTSEL=0,PTSEL=0,AWT=0)
  v=root/(key+'.v')
  v.write_text('module '+name+';\nparameter N=%d;\nparameter W=%d;\nparameter M=%d;\n'%(width,depth,12 if rom else 7)+
               ''.join('input '+p+';\n' for p in pins)+'endmodule\n')
  lib=root/(key+'.lib');lib.write_text('library(TEST) { nom_voltage : 0.9; nom_temperature : 25; cell('+name+') { pin(CLK) { clock : true; capacitance : 0.01; } internal_power() {} leakage_power() {} } }')
  db=root/(key+'.db');db.write_text('NOT A REAL DB; parser fixture only')
  e=dict(cell=name,pvt='TEST_ONLY',verilog=[str(v)],liberty=str(lib),db=str(db),normal_pins=pins,
         pin_source=str(doc),pin_source_locator='unit fixture')
  if rom:
   data=next(p['values'] for p in pages if p['key']==key)
   content=root/(key+'.hex');content.write_text(''.join('%08x\n'%x for x in data))
   e.update(content_words=str(content),compile_record=str(doc))
  m['macros'][key]=e
 return m

class FoundryTests(unittest.TestCase):
 def test_full_rom_reconstruction(self):
  original=build.words(build.REPO/'rev4/rtl/pe4_sigmoid_rom.hex',65536)
  pages=build.rom_pages(build.REPO)
  self.assertEqual(len(pages),9)
  restored=[None]*65536
  for p in pages:
   for page in p['pages']:restored[page*4096:(page+1)*4096]=p['values']
  self.assertEqual(restored,original)

 def test_split_refuses_overwrite_and_records_hashes(self):
  with tempfile.TemporaryDirectory() as td:
   out=Path(td)/'rom';entries=build.split_rom(build.REPO,out)
   for e in entries:self.assertEqual(build.sha(out/e['file']),e['content_sha256'])
   with self.assertRaises(FileExistsError):build.split_rom(build.REPO,out)

 def test_geometry_inventory_and_capacity(self):
  with tempfile.TemporaryDirectory() as td:
   e=build.inspect_manifest(fixture(Path(td)))
   dp=[x for x in e['inventory'] if x['key'].startswith('dp')]
   rom=[x for x in e['inventory'] if x['key'].startswith('rom')]
   self.assertEqual(sum(x['instances'] for x in dp),41)
   self.assertEqual(sum(x['instances'] for x in rom),36)
   self.assertEqual(sum(x['bytes'] for x in dp),70144)
   self.assertEqual(sum(x['bytes'] for x in rom),589824)

 def test_unknown_trim_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));m['macros']['dp80x128']['normal_pins']['WTSEL']=None
   with self.assertRaisesRegex(ValueError,'Unverified normal pin'):build.inspect_manifest(m)

 def test_missing_library_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));m['macros']['dp80x128']['db']=None
   with self.assertRaisesRegex(ValueError,'Missing absolute'):build.inspect_manifest(m)

 def test_wrong_pvt_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));m['macros']['dp128x32']['pvt']='different'
   with self.assertRaisesRegex(ValueError,'PVT mismatch'):build.inspect_manifest(m)

 def test_wrong_macro_geometry_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));p=Path(m['macros']['dp80x128']['verilog'][0])
   p.write_text(p.read_text().replace('W=80','W=128'))
   with self.assertRaisesRegex(ValueError,'parameter not verified'):build.inspect_manifest(m)

 def test_duplicate_rom_cell_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));m['macros']['rom1']['cell']=m['macros']['rom0']['cell']
   with self.assertRaisesRegex(ValueError,'duplicate'):build.inspect_manifest(m)

 def test_wrong_rom_content_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));p=Path(m['macros']['rom3']['content_words']);p.write_text('00000000\n'*4096)
   with self.assertRaisesRegex(ValueError,'ROM content mismatch'):build.inspect_manifest(m)

 def test_contract_models_cannot_be_promoted(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));p=Path(m['macros']['dp80x128']['verilog'][0])
   p.write_text('// PE4_CONTRACT_MODEL_ONLY\n'+p.read_text())
   with self.assertRaisesRegex(ValueError,'not a foundry'):build.inspect_manifest(m)

 def test_default_manifest_fails_closed(self):
  with self.assertRaises(ValueError):build.inspect_manifest(HERE/'foundry/macros.example.json')

 def test_overlay_hash_guard(self):
  with tempfile.TemporaryDirectory() as td:
   out=Path(td)/'overlay';b=build.generate(build.REPO,out,contract=True)
   self.assertTrue(build.verify_build(out)['contract_only'])
   p=out/'pe4_bus.sv';p.write_text(p.read_text()+'\n// changed\n')
   with self.assertRaisesRegex(ValueError,'Generated output changed'):build.verify_build(out)

 def test_external_view_hash_guard(self):
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);m=fixture(root);out=root/'overlay';build.generate(build.REPO,out,m)
   p=Path(m['macros']['rom0']['db']);p.write_text('changed')
   with self.assertRaisesRegex(ValueError,'External macro view changed'):build.verify_build(out)

 def test_behavioral_mode_compatible_and_foundry_no_addons(self):
  c=flow.read_json(HERE/'config.example.json');flow.validate_config(c)
  c.update(memory_impl='foundry',macro_manifest='x',memory_energy_json='energy.json')
  with self.assertRaisesRegex(ValueError,'transaction add-ons'):flow.validate_config(c)

 def test_power_refuses_contract_build(self):
  with tempfile.TemporaryDirectory() as td:
   out=Path(td);build.generate(build.REPO,out/'foundry',contract=True)
   with self.assertRaisesRegex(ValueError,'rejects contract'):flow.rtl_sources(out)

 def test_python36_grammar(self):
  for p in (HERE/'foundry').glob('*.py'):
   ast.parse(p.read_text(encoding='utf-8-sig'),filename=str(p),**({'feature_version':(3,6)} if sys.version_info >= (3,8) else {}))

 def test_actual_liberty_corner_mismatch_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));p=Path(m['macros']['dp80x128']['liberty'])
   p.write_text(p.read_text().replace('nom_voltage : 0.9','nom_voltage : 1.0'))
   with self.assertRaisesRegex(ValueError,'nominal PVT mismatch'):build.inspect_manifest(m)

 def test_nonfinite_pvt_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));m['nom_temperature_c']=float('nan')
   with self.assertRaisesRegex(ValueError,'finite'):build.inspect_manifest(m)

 def test_macro_clock_capacitance_required(self):
  with tempfile.TemporaryDirectory() as td:
   m=fixture(Path(td));p=Path(m['macros']['dp80x128']['liberty'])
   p.write_text(p.read_text().replace('capacitance','not_cap'))
   with self.assertRaisesRegex(ValueError,'clock pin or capacitance'):build.inspect_manifest(m)

 def test_prepare_foundry_snapshot_and_filelists(self):
  import argparse
  with tempfile.TemporaryDirectory() as td:
   root=Path(td);m=fixture(root);manifest=root/'macros.json';build.dump(manifest,m)
   out=root/'run'
   flow.prepare(argparse.Namespace(out=out,config=None,format=None,tokens=None,clock_period_ns=None,
                                  memory_impl='foundry',macro_manifest=manifest))
   flow.load_run(out)
   self.assertTrue((out/'snapshot/rev4/scripts/run.py').is_file())
   sim=flow.rtl_sources(out);syn=flow.rtl_sources(out,synthesis=True)
   self.assertGreater(len(sim),len(syn))
   self.assertFalse(any('contract_models' in p for p in sim))
   self.assertIn('PE4_RRAM_BLACKBOX',(out/'foundry/pe4_sram.sv').read_text())
   self.assertNotIn('PE4_MEM_BLACKBOX',(out/'foundry/pe4_bus.sv').read_text())

 def test_fifo_transition_conservation(self):
  # Independent unbounded deque vs physical ring/registered SRAM-output transitions.
  rng=random.Random(817);q=deque();mem=[None]*128;wp=rp=0;head=None
  full_drop=wrap=0
  stream=[(True,False)]*140+[(True,True)]*140+[(False,True)]*140
  stream += [(bool(rng.getrandbits(1)),bool(rng.getrandbits(1))) for _ in range(30000)]
  for value,(push,pop) in enumerate(stream):
   old=len(q);write=push and old<128;take=pop and old>0
   next_rp=(rp+int(take))%128;next_count=old+int(write)-int(take)
   select=take or (old==0 and write)
   if select and next_count:
    head=value if write and wp==next_rp else mem[next_rp]
   if write:mem[wp]=value;wp=(wp+1)%128;wrap+=int(wp==0)
   rp=next_rp
   if take:q.popleft()
   if write:q.append(value)
   if push and old==128:full_drop+=1
   self.assertEqual(next_count,len(q))
   if q:self.assertEqual(head,q[0])
  self.assertGreater(full_drop,0);self.assertGreater(wrap,10)

if __name__=='__main__':unittest.main()
