"""Logical storage inventory; physical standard-cell results stay unknown until DC."""
import argparse
import csv
import json
from pathlib import Path
ROWS=[
('X staging','pe4_staging.xtok',4096,'register','two 512-bit rows per token; LAT=2','rev4/rtl/pe4_staging.sv'),
('XS staging','pe4_staging.xstok',4096,'register','two 512-bit rows per token; LAT=2','rev4/rtl/pe4_staging.sv'),
('PE RF','rf',10240,'register','up to 32 parallel FP32 read/write values; existing PE pipeline','rev3/rtl/tile_pe_v3.sv'),
('GU snapshot','gu_snap',9216,'register','wide PE capture, concurrent Gate/Up reads','rev4/rtl/pe4_sched.sv'),
('D commit buffer','dbuf',10240,'register','wide masked capture, lane/row reads','rev4/rtl/pe4_yacc.sv'),
('weight-scale holds','wsh',5120,'register','parallel scale consumption and command-slot promotion','rev4/rtl/pe4_sched.sv'),
('H_UP slot','hup_slot',2304,'register','parallel lane writes, packet reads, existing clear contract','rev4/rtl/pe4_sched.sv'),
('H scales','hscale',4608,'register; future SRAM adapter possible','existing reset and read contract retained','rev4/rtl/pe4_hbuf.sv'),
('operand holds','hold_x/hold_xs/hold_h/hold_hs',4224,'register','stable operands during repeated PE issues','rev4/rtl/pe4_sched.sv'),
('return queue','rq',4284,'register','4 x (1024 data + 47 descriptor bits); independent push/fill/consume','rev4/rtl/pe4_sched.sv'),
('capture tags','cap_q',128,'register','64 x 2-bit tags; asynchronous head','rev4/rtl/pe4_sched.sv'),
('bias contexts','bias_gb/bias_ub/bias_db',2432,'register; future SRAM adapter possible','36+36+80 BF16 values, wide capture/read','rev4/rtl/pe4_sched.sv'),
('D latched bias','db_lat',1280,'register','80 BF16 captured together','rev4/rtl/pe4_yacc.sv'),
('CTX words','ctx_word',1024,'register; future SRAM adapter possible','2 x 16 x 32; existing combinational validation','rev4/rtl/pe4_sched.sv'),
('CTX modes','ctx_mode',64,'register','2 x 32','rev4/rtl/pe4_sched.sv'),
('H row/lane validity','lane_seen',576,'register','parallel readiness reduction and bank clear','rev4/rtl/pe4_hbuf.sv'),
('Y validity','vbit',128,'register','per-slot set/clear and snapshots','rev4/rtl/pe4_yacc.sv'),
('PE occupancy','occupied',320,'register','parallel claim/release/hazard detection','rev3/rtl/tile_pe_v3.sv'),
('performance counters','cnt',416,'register','13 x 32 counters','rev4/rtl/pe4_sched.sv'),
('FIFO head bypass','bypass_data',534,'register','first word and single-item replacement bypass','tools/rev4_gu_power/foundry/fifo_store.sv'),
('FIFO bypass select','use_bypass',1,'register','select follows synchronous read/bypass edge','tools/rev4_gu_power/foundry/fifo_store.sv'),
('remaining pipelines and control','various',None,'register','valid/tag pipelines, CMD slots, arithmetic stages, addresses, counts; not included in partial data sum','rev4/rtl')]
MEMORIES=[
 dict(block='H data',cell='TSDN28HPCPUHDB80X128M4MWA',instances=16,words=80,bits=128,logical_bits=2*72*1024,physical_bytes=20480),
 dict(block='Y data',cell='TSDN28HPCPUHDB128X128M4MWA',instances=20,words=128,bits=128,logical_bits=2*640*256,physical_bytes=40960),
 dict(block='FIFO payload',cell='TSDN28HPCPUHDB128X128M4MWA',instances=4,words=128,bits=128,logical_bits=128*512,physical_bytes=8192),
 dict(block='FIFO metadata',cell='TSDN28HPCPUHDB128X32M4MWA',instances=1,words=128,bits=32,logical_bits=128*22,physical_bytes=512),
 dict(block='sigmoid',cell='nine distinct ROM contents, four copies each',instances=36,words=4096,bits=32,logical_bits=4*65536*32,physical_bytes=589824)]

def emit(repo,out):
 out.mkdir(parents=True,exist_ok=False)
 records=[dict(name=n,symbol=s,logical_bits=b,implementation=i,reason=r,source=src,
               actual_mapped_sequential_cells=None,actual_mapped_flipflop_bits=None) for n,s,b,i,r,src in ROWS]
 data=dict(registers=records,memories=MEMORIES,staging_data_bits=8192,dpsram_instances=41,rom_instances=36,
  dpsram_physical_bytes=70144,rom_physical_bytes=589824,
  register_bit_sum_is_partial=True,
  qualification='logical inventory; no DC area, sequential-cell count or flip-flop count yet',
  weight_array='unchanged and unbound; not included in macro capacity')
 (out/'inventory.json').write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
 for name,rows in [('registers.csv',records),('memories.csv',MEMORIES)]:
  with (out/name).open('w',encoding='utf-8-sig',newline='') as f:
   w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
 return data

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
 emit(Path(__file__).resolve().parents[3],a.out)
