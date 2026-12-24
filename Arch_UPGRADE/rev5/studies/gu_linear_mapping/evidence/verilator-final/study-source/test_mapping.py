import random
import unittest
import mapping as m
import generate as g

class MappingTests(unittest.TestCase):
 def test_all_eight_shapes_groups_and_coverage(self):
  self.assertEqual(len(m.OPERATORS),8)
  expected=[1,15,1,8,2,1,1,1]
  for row,count in zip(m.OPERATORS,expected):
   o=m.plan(row[0]);self.assertEqual(o['pass_count'],count)
   seen=set()
   for p in o['passes']:
    for t in range(64):
     for c in range(36):
      coord=m.coordinate(o,p,t,c)
      if coord:self.assertNotIn(coord,seen);seen.add(coord)
   self.assertEqual(seen,{(gr,n) for gr in range(o['groups']) for n in range(o['N'])})
 def test_resident_ranges_shared_cleanup_capacity(self):
  for budget in (4494,7493,7494,8192,65536,2**21):
   for row in m.OPERATORS:
    o=m.plan(row[0],rram_words=budget);used={}
    for p in o['passes']:
     words=set(range(p['gu_base'],p['gu_base']+3000));old=used.setdefault(p['chip'],set(range(3000,4494)))
     self.assertFalse(old&words);old.update(words);self.assertLess(max(old),budget)
    self.assertEqual([len(used[c]) for c in sorted(used)],o['residency']['words_per_tile_by_chip'])
 def test_reject_unsupported(self):
  for name in ('router','attention.wo_b','engram.wkv','lm_head'):
   with self.assertRaises(ValueError):m.plan(name)
  for nt in (0,5,1.5):
   with self.assertRaises(ValueError):m.plan('attention.wq_a',nt)
  for budget in (4493,2**21+1):
   with self.assertRaises(ValueError):m.plan('attention.wq_a',rram_words=budget)
 def test_actual_weight_word_layout_and_padding(self):
  # Independent address walk via frozen stream decoder plus random coordinates.
  rng=random.Random(817)
  for row in m.OPERATORS:
   o=m.plan(row[0]);p=dict(o['passes'][-1]);tile=(p['valid_n']-1)//36
   w,s,_,_=g.fixture(o);image=dict(m.gu_image(o,p,tile,w,s));ref=m.v.TileRef(image,2)
   self.assertEqual(len(image),3000);scales={};checked=0
   for kind,kb,idx,word in ref._stream(p['gu_base'],160,18):
    if kind=='scale':scales.update(ref._scales(word,idx,72));continue
    for c in range(4):
     pc=idx*4+c;coord=m.coordinate(o,p,tile,pc-36) if pc>=36 else None
     for j in (0,1,31,rng.randrange(32)):
      k=kb*32+j;want=w(*coord,k) if coord and k<o['K'] else 0
      self.assertEqual((word>>(8*(32*c+j)))&255,want);checked+=1
     want_s=s(*coord,kb//4) if coord and (kb//4)*128<o['K'] else 0x3f800000
     self.assertEqual(scales[pc],want_s)
   self.assertGreater(checked,40000)
 def test_zero_cleanup_every_word(self):
  im=dict(m.cleanup_image());self.assertEqual(len(im),1494)
  ref=m.v.TileRef(im,2)
  for kind,kb,idx,w in ref._stream(3000,72,20):
   if kind=='weight':self.assertEqual(w,0)
   else:self.assertTrue(all(s==0x3f800000 for s in ref._scales(w,idx,80).values()))
 def test_full_host_assembly_each_output_and_group(self):
  for row in m.OPERATORS:
   o=m.plan(row[0]);all_rows={}
   for p in o['passes']:
    packets={}
    for tile in range(64):
     vals=[]
     for c in range(36):
      co=m.coordinate(o,p,tile,c);vals.append(((co[0]*177+co[1])%0x7000+1) if co else 0)
     packets[tile]=m.hup_encode([vals],p['tag'],16+tile)
    result=m.collect(o,p,packets,1)[0]
    for j,code in enumerate(result):all_rows[p['group'],p['n_start']+j]=code
   self.assertEqual(len(all_rows),o['groups']*o['N'])
   self.assertTrue(all(code==(gr*177+n)%0x7000+1 for (gr,n),code in all_rows.items()))
 def test_packet_identity_length_padding_rejection(self):
  for nt in range(1,5):
   rows=[[0x3f80+l]*36 for l in range(nt)];p=m.hup_encode(rows,17,79)
   self.assertEqual(m.hup_decode(p,nt,17,79),rows)
   for bit in (0,2,9,17,20):
    b=list(p);b[0]=(b[0][0]^(1<<bit),b[0][1])
    with self.assertRaises(ValueError):m.hup_decode(b,nt,17,79)
   with self.assertRaises(ValueError):m.hup_decode(p[:-1],nt,17,79)
  o=m.plan('indexer.weights_proj');p=o['passes'][0]
  with self.assertRaises(ValueError):m.collect(o,p,{},1)
 def test_wire_accounting_and_cleanup_sequence(self):
  for nt in range(1,5):
   o=m.plan('attention.wo_a',nt);p=o['passes'][7];_,_,x,s=g.fixture(o)
   lines=m.command_sequence(o,p,nt,x,s);flits=[l.split() for l in lines if l.startswith('F ')]
   self.assertEqual(len(flits),sum(o['communication']['per_pass_down_flits'].values()))
   self.assertEqual(lines.count('S'),2);self.assertEqual(lines.count('U'),nt)
   cmd=[int(f[2],16) for f in flits if int(f[1],16)&7==0]
   self.assertEqual([c&3 for c in cmd],[0,1]);self.assertEqual((cmd[1]>>22)&0x1fffff,0)
   self.assertIn('T 2048',lines);self.assertEqual(lines[-1],'Q')
 def test_group_input_and_K_padding(self):
  o=m.plan('attention.wo_a');p=o['passes'][7]
  lines=m.command_sequence(o,p,1,lambda gr,l,k:0x38 if gr==7 else 0xb8,lambda gr,l,b:127)
  x=[(int(s.split()[1],16),int(s.split()[2],16)) for s in lines if s.startswith('F ') and int(s.split()[1],16)&7==1]
  self.assertEqual(len(x),80)
  for sb,data in x:
   idx=(sb>>14)&1023;self.assertEqual(data,int.from_bytes(bytes([0x38 if idx<64 else 0]*64),'little'))
 def test_conversion_and_nonfinite_rejection(self):
  q,s=m.quantize_weights([0.,448.,-448.,1.]);self.assertEqual(s,0x3f800000);self.assertEqual(q[:3],[0,0x7e,0xfe])
  q,s=m.quantize_input([0x3f80]*33);self.assertEqual(len(q),5120);self.assertEqual(len(s),160)
  self.assertEqual(q[33:],[0]*(5120-33))
  for bad in ([float('nan')],[float('inf')]):
   with self.assertRaises(ValueError):m.quantize_weights(bad)
  with self.assertRaises(ValueError):m.quantize_input([0x7f80])
 def test_identity_ACT_independent_finite_reference(self):
  from model.activation import activation
  for b in (0,0x80000000,1,0x007fffff,0x3f808000,0x3f818000,0xbf808001,0x41012345):
   expected=g.bf(g.fp(m.value(b)+0.0))
   self.assertEqual(activation(0,b,0x3f800000,m.IDENTITY),expected)
 def test_fixture_has_real_shapes_and_all_tokens(self):
  cases=g.cases();self.assertEqual({o['operator'] for o,_,_,_ in cases},{r[0] for r in m.OPERATORS})
  self.assertEqual({nt for _,_,_,nt in cases},{1,2,3,4})
  for o,p,t,nt in cases:
   h=g.oracle(o,p,t,nt);self.assertTrue(any(any(x for x in row) for row in h))
if __name__=='__main__':unittest.main()
