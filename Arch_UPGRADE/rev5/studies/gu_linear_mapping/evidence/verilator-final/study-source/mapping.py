"""Mode-0 GU / identity ACT / zero D / discard-DRAIN, with unchanged RTL.
Logical K/N never replace the fixed 5120 x 72-per-Tile physical geometry.
Only converted FP8/FP32-scale format 2 is admitted by this adapter.
"""
import hashlib
import importlib.util
import math
import struct
import sys
from pathlib import Path
HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
sys.path.insert(0,str(ROOT))
spec=importlib.util.spec_from_file_location('gu_mapping_vectors',str(ROOT/'baseline/Tile_eval/rev4/model/vectors.py'))
v=importlib.util.module_from_spec(spec);spec.loader.exec_module(v)
K_PHYS,N_TILE,TILES,N_CHIP=5120,36,64,2304
GU_WORDS,D_WORDS=3000,1494
IDENTITY=(0,0x40000000,0x40000000,0xff800000,0x7f800000,0,0,0)
# Fixed local-clock fence after D sync1, not a Host timing estimate. Covers
# 40 serial YACC rows, fixed arithmetic, slot transitions and valid-bit writes.
COMMIT_GUARD=2048
OPERATORS=(
 ('attention.wq_a',5120,1280,1,40,640),
 ('attention.wq_b',1280,32768,1,40,642),
 ('attention.wkv',5120,512,1,40,643),
 ('attention.wo_a',4096,1024,8,40,787),
 ('indexer.wq_b',1280,4096,1,8,514),
 ('indexer.wk',512,128,1,4,518),
 ('indexer.weights_proj',5120,32,1,8,515),
 ('compressor.l20.wkv',5120,512,1,1,448))
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def bits(x):return struct.unpack('<I',struct.pack('<f',x))[0]
def value(x):return struct.unpack('<f',struct.pack('<I',x))[0]
def ceil(a,b):return (a+b-1)//b
def operator(name):
 for n,k,o,g,l,line in OPERATORS:
  if name==n:return dict(operator=n,K=k,N=o,groups=g,layer_instances=l,source_line=line,bias=False,required_output='BF16')
 raise ValueError('not one of the eight BF16 GU candidates: '+name)

def plan(name,n_tok=1,rram_words=8192):
 o=operator(name)
 if type(n_tok) is not int or not 1<=n_tok<=4:raise ValueError('n_tok must be 1..4')
 if type(rram_words) is not int or not GU_WORDS+D_WORDS<=rram_words<=2**21:raise ValueError('RRAM capacity/address width')
 slots=(rram_words-D_WORDS)//GU_WORDS;passes=[]
 for group in range(o['groups']):
  for segment,start in enumerate(range(0,o['N'],N_CHIP)):
   i=len(passes);slot=i%slots
   # Immutable zero-D stream is shared at [3000,4494); D CMD.base=0.
   base=0 if slot==0 else D_WORDS+slot*GU_WORDS
   passes.append(dict(index=i,group=group,segment=segment,n_start=start,valid_n=min(N_CHIP,o['N']-start),
    chip=i//slots,gu_base=base,d_base=0,input_start=group*o['K'],input_count=o['K'],ctx=i%2,hbank=0,ybank=0,
    tag=(i+1)%256,physical_K=K_PHYS,physical_N=N_CHIP))
 n=len(passes);h=ceil(36*n_tok,8);chips=ceil(n,slots)
 per_chip=[D_WORDS+GU_WORDS*min(slots,n-c*slots) for c in range(chips)]
 down={'ctx':17,'GU_CMD':1,'X':80*n_tok,'XS':3*n_tok,'D_CMD':1,'zero_H':72*n_tok,'discard_DRAIN':n_tok}
 return dict(**o,track='converted_FP8_FP32scale',native_reference_support='not_established',mode=0,n_tok=n_tok,
  passes=passes,pass_count=n,gu_count=n,d_cleanup_count=n,
  physical=dict(K=5120,gate_columns_per_tile=36,up_columns_per_tile=36,tiles=64,VSPLIT=1),
  residency=dict(profile='explicit RRAM_WORDS budget; not a 10GB-chip sizing claim',rram_words_per_tile=rram_words,
   logical_chip_groups=chips,words_per_tile_by_chip=per_chip,bytes_64_tiles=sum(per_chip)*128*64,
   word_components_per_GU=dict(weight=2880,scale=120),shared_cleanup_words_per_tile=dict(weight=1440,scale=54),
   bias_words=0,addresses_within_21_bits=True,whole_model_placement='not_verified'),
  temporary=dict(hbank_data_bytes=9216,hbank_scale_bytes=288,owned_hbanks=1,ybank_capacity_bytes=20480,
   y_used_bytes=80*4*n_tok,A_output_bytes=o['N']*o['groups']*2*n_tok),
  communication=dict(scope='one operator invocation, no layer multiplication',per_pass_down_flits=down,
   down_broadcast_flits=n*sum(down.values()),down_broadcast_payload_bytes=n*sum(down.values())*64,
   down_broadcast_sideband_bytes=n*sum(down.values())*4,H_phits_per_tile_per_pass=h,
   discard_Y_phits_per_tile_per_pass=n_tok,all_tile_up_phits=n*64*(h+n_tok),
   all_tile_up_payload_bytes=n*64*(h+n_tok)*16,all_tile_up_sideband_bytes=n*64*(h+n_tok)*3,
   useful_output_bytes=o['N']*o['groups']*2*n_tok,weight_programming_bytes=None,host_tree_HDMA_overhead_bytes=None),
  fence=dict(after_D_sync1_local_cycles=COMMIT_GUARD,
   before_next_pass='all discard Y packets accepted; H owner and Y V bits clear',
   waits=['GU sync1 and HUP last','D sync1','local commit guard','each DRAIN Y last']),full_TPOT_ms=None,speedup=None)

def coordinate(o,p,tile,col):
 if not 0<=tile<64 or not 0<=col<36:raise ValueError('physical coordinate')
 n=p['n_start']+36*tile+col
 return (p['group'],n) if n<o['N'] else None

def gu_image(o,p,tile,weight,scale):
 """Every physical 128-B word, including zero gate, K/N padding and scales.
 weight(group,output,input) -> E4M3; scale(group,output,block128) -> FP32 bits.
 """
 off=0
 for kb in range(160):
  if kb%4==0:
   for swi in range(3):
    word=0
    for j in range(min(32,72-32*swi)):
     c=swi*32+j;coord=coordinate(o,p,tile,c-36) if c>=36 else None
     s=scale(*coord,kb//4) if coord and kb*32<o['K'] else 0x3f800000
     if type(s) is not int or not 0<s<0x7f800000:raise ValueError('positive finite FP32 scale')
     word|=s<<(32*j)
    yield p['gu_base']+off,word;off+=1
  for wg in range(18):
   word=0
   for c in range(4):
    col=wg*4+c;coord=coordinate(o,p,tile,col-36) if col>=36 else None
    for j in range(32):
     k=kb*32+j;code=weight(*coord,k) if coord and k<o['K'] else 0
     if type(code) is not int or not 0<=code<=255 or code&127==127:raise ValueError('finite E4M3 code')
     word|=code<<(8*(32*c+j))
   yield p['gu_base']+off,word;off+=1
 assert off==GU_WORDS

def cleanup_image():
 off=GU_WORDS
 for kb in range(72):
  if kb%4==0:
   for swi in range(3):
    yield off,sum(0x3f800000<<(32*j) for j in range(min(32,80-32*swi)));off+=1
  for _ in range(20):yield off,0;off+=1
 assert off==GU_WORDS+D_WORDS

def command_sequence(o,p,n_tok,xcode,xscale):
 """Host script F=down flit, S=wait next sync1, T=local clocks, U=Y packet.
 These waits are host actions, not opcodes. No private RTL state drives traffic.
 """
 lines=[];ctx=p['ctx'];tag=p['tag'];bank=p['hbank'];slots=list(range(4))
 def add(line):
  a=line.split();lines.append('F %08x %s'%(int(a[1]),a[3]))
 words=v.make_ctx_words(2,p['gu_base'],False);words[8:]=IDENTITY
 for i,w in enumerate(words):add(v.ctrl_line(0,1,0x100+ctx*0x80+4*i,w))
 add(v.ctrl_line(0,1,0x140+ctx*0x80,0))
 def cmd(phase,base):return v.cmd_payload(phase,n_tok,base,bank,bank,slots,[0x3f800000]*4,p['index'])|(ctx<<11)
 add(v.dn_line('CMD',tag,0,0,cmd(0,p['gu_base'])))
 for grp in range(3):
  for lane in range(n_tok):
   scales=[]
   for j in range(64):
    kb=grp*64+j;s=xscale(p['group'],lane,kb) if kb*32<o['K'] else 127
    if type(s) is not int or not 0<=s<255:raise ValueError('legal UE8M0 activation scale')
    scales.append(s)
   add(v.dn_line('XS',tag,lane,grp,int.from_bytes(bytes(scales),'little')))
  for j in range(16 if grp==2 else 32):
   for lane in range(n_tok):
    start=64*(32*grp+j);codes=[xcode(p['group'],lane,start+z) if start+z<o['K'] else 0 for z in range(64)]
    if any(type(c) is not int or not 0<=c<=255 or c&127==127 for c in codes):raise ValueError('finite activation codes')
    add(v.dn_line('X',tag,lane,32*grp+j,sum(c<<(8*z) for z,c in enumerate(codes))))
 lines.append('S');add(v.dn_line('CMD',tag,0,0,cmd(1,0)))
 # The H bank is scratch: the Linear result already left via HUP.
 for lane in range(n_tok):
  for row in range(72):add(v.dn_line('H',tag,lane,row,0))
 lines.extend(['S','T %d'%COMMIT_GUARD])
 for lane in range(n_tok):
  add(v.ctrl_line(0,0,(bank<<6)|lane,(1<<16)|(1<<8)));lines.append('U')
 lines.append('Q');return lines

def hup_encode(values,tag,source=16):
 if not 1<=len(values)<=4 or any(len(row)!=36 for row in values):raise ValueError('H shape')
 flat=[x for row in values for x in row];out=[]
 if any(type(c) is not int or not 0<=c<65536 for c in flat):raise ValueError('BF16 code')
 for i in range(ceil(len(flat),8)):
  data=sum(c<<(16*j) for j,c in enumerate(flat[i*8:(i+1)*8]))
  out.append(((source<<2)|(tag<<9)|((i==ceil(len(flat),8)-1)<<17),data))
 return out

def hup_decode(packets,n_tok,tag,source):
 count=ceil(36*n_tok,8)
 if not 1<=n_tok<=4 or len(packets)!=count:raise ValueError('H packet count')
 flat=[]
 for i,(sb,data) in enumerate(packets):
  if sb!=((source<<2)|(tag<<9)|((i==count-1)<<17)) or not 0<=data<2**128:raise ValueError('H identity/format/last')
  flat.extend((data>>(16*j))&65535 for j in range(8))
 if any(flat[36*n_tok:]):raise ValueError('nonzero token tail padding')
 return [flat[l*36:(l+1)*36] for l in range(n_tok)]

def collect(o,p,packets_by_tile,n_tok):
 if set(packets_by_tile)!=set(range(64)):raise ValueError('missing/duplicate tile')
 result=[[None]*p['valid_n'] for _ in range(n_tok)]
 for tile in range(64):
  rows=hup_decode(packets_by_tile[tile],n_tok,p['tag'],16+tile)
  for c in range(36):
   coord=coordinate(o,p,tile,c)
   for lane in range(n_tok):
    if coord:result[lane][coord[1]-p['n_start']]=rows[lane][c]
    elif rows[lane][c]!=0:raise ValueError('nonzero N padding')
 assert all(all(x is not None for x in row) for row in result)
 return result

def quantize_input(codes):
 if not codes or len(codes)>5120:raise ValueError('one logical GU input')
 if any(type(c) is not int or not 0<=c<=65535 or c&0x7f80==0x7f80 for c in codes):raise ValueError('finite BF16 input')
 padded=list(codes)+[0]*(5120-len(codes));q=[];s=[]
 for i in range(0,5120,32):
  block,se=v.quantize_block(padded[i:i+32]);q.extend(block);s.append(se)
 return q,s

def quantize_weights(values):
 """FP32(maxabs/448) scale per <=128 K values and E4M3 RNE conversion."""
 from fractions import Fraction
 if not 1<=len(values)<=128 or any(not math.isfinite(x) for x in values):raise ValueError('finite weight block')
 scale=bits(max(abs(x) for x in values)/448) if any(values) else 0x3f800000
 if not 0<scale<0x7f800000:raise ValueError('weight scale underflow/overflow')
 from tile_reference import e4m3_from_value
 q=[e4m3_from_value(Fraction(x)/Fraction(value(scale)),0) for x in values]
 return q,scale
