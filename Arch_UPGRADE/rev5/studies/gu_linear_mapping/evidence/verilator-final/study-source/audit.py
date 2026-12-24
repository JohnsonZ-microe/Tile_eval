"""Source-bound eight-operator lowering report, programs and evidence audit.
Only existing GU/D/CTRL are emitted. No opcode, RTL or frozen API changes.
"""
import argparse
import csv
import json
from pathlib import Path
import re
import subprocess
import sys
import mapping as m
import generate as g
from model.tile_cycles import TileCycleModel

def sources():
 root=m.HERE/'sources';records=json.loads((root/'provenance.json').read_text())
 for r in records:
  if m.sha(root/r['local_file'])!=r['sha256']:raise ValueError('source snapshot changed')
 c=json.loads((root/'official_config.json').read_text())['text_config']
 text=(root/'official_model.py.txt').read_text();lines=text.splitlines()
 assert c['hidden_size']==5120 and c['num_hidden_layers']==40
 dims={
  'attention.wq_a':(c['hidden_size'],c['q_lora_rank'],1),
  'attention.wq_b':(c['q_lora_rank'],c['num_attention_heads']*c['head_dim'],1),
  'attention.wkv':(c['hidden_size'],c['head_dim'],1),
  'attention.wo_a':(c['num_attention_heads']*c['head_dim']//c['o_groups'],c['o_lora_rank'],c['o_groups']),
  'indexer.wq_b':(c['q_lora_rank'],c['index_n_heads']*c['index_head_dim'],1),
  'indexer.wk':(c['head_dim'],c['index_head_dim'],1),
  'indexer.weights_proj':(c['hidden_size'],c['index_n_heads'],1),
  'compressor.l20.wkv':(c['hidden_size'],c['head_dim'],1)}
 assert 'assert bias is None' in text and 'if self.owns_k:' in text
 assert 'self.owns_k = layer_id in args.kv_source_layers' in text
 assert 'torch.einsum("bsgd,grd->bsgr", o, wo_a)' in text
 assert c['compress_ratios'][20]==1 and 20 in c['kv_source_layer_ids']
 out={}
 for row in m.OPERATORS:
  o=m.operator(row[0]);name=o['operator'];assert dims[name]==(o['K'],o['N'],o['groups'])
  if name=='indexer.wk':layers=sorted(set(c['kv_source_layer_ids'])&set(c['index_source_layer_ids']))
  elif name.startswith('indexer.'):layers=c['index_source_layer_ids']
  elif name.startswith('compressor.'):layers=[20]
  else:layers=list(range(c['num_hidden_layers']))
  assert len(layers)==o['layer_instances']
  needles={'attention.wo_a':['self.wo_a =','torch.einsum("bsgd,grd->bsgr"'],
   'compressor.l20.wkv':['self.wkv = Linear(args.dim','if ratio == 1:'],
   'indexer.wk':['self.owns_k =','self.wk =','if self.owns_k and latent is not None:']}.get(name,
   ['self.'+name.split('.')[-1]+' ='])
  evidence=[dict(line=i+1,text=l.strip()) for i,l in enumerate(lines) if any(n in l for n in needles)]
  out[name]=dict(layers=layers,implementation=records[1]['url'],config=records[0]['url'],evidence=evidence,
   decode_frequency='only when latent is produced; ratio2 in layers2/8/14, ratio1 in20' if name=='indexer.wk' else 'per invocation, not assumed every decode token',
   excluded_consumers='Norm/RoPE/dynamic attention, subsequent scales and other FP32 paths remain A')
 return dict(records=records,operators=out,correction='indexer.wk exists on 4 KV-owning indexer layers, not 8')

def verify_evidence(path):
 if path is None:return dict(status='not_run',VCS='not_run'),[]
 r=json.loads((path/'manifest.json').read_text())
 if r['status']!='passed' or any(v!=0 for v in r['exit_codes'].values()):raise ValueError('RTL evidence not passed')
 for name,h in r['source_hashes'].items():
  if m.sha(m.ROOT/name)!=h:raise ValueError('RTL evidence source mismatch: '+name)
 for name,h in r['stimulus_hashes'].items():
  if m.sha(path/'vectors'/name)!=h:raise ValueError('stimulus mismatch: '+name)
 log=(path/'run.log').read_text()
 match=re.search(r'GU_MAPPING_PASS cases=(\d+) phits=(\d+) phases=(\d+) reusable=(\d+) stalls=(\d+) requests=(\d+) pe=(\d+)',log)
 if not match:raise ValueError('missing mapping PASS and conservation counts')
 cases,phits,phases,reusable,stalls,req,pe=map(int,match.groups())
 meta=json.loads((path/'vectors/manifest.json').read_text())
 assert cases==len(meta['cases'])==13 and phits==meta['total_phits']
 assert phases==2*cases and reusable==cases and stalls>0 and req==4494*cases and pe==4320*cases
 rows=list(csv.DictReader((path/'vectors/timing.csv').open()))
 timings=[]
 for case in meta['cases']:
  events=[r for r in rows if int(r['case'])==case['case']]
  def one(name):
   xs=[int(x['cycle']) for x in events if x['event']==name];assert len(xs)==1,(name,xs);return xs[0]
  start=one('GU_cmd');h=one('H_last');d=one('D_cmd');guard=one('guard_complete');end=one('quiescent')
  sync=[int(x['cycle']) for x in events if x['event']=='sync1'];ys=[int(x['cycle']) for x in events if x['event']=='Y_last']
  assert len(sync)==2 and len(ys)==case['n_tok']
  assert start<=h<=d<=sync[1]<=guard<=ys[-1]<=end
  assert guard-sync[1]>=2048
  stages=[h-start,d-h,sync[1]-d,guard-sync[1],ys[-1]-guard,end-ys[-1]]
  assert sum(stages)==end-start
  assert one('H_take')<one('H_release')<=sync[1]
  timings.append(dict(**case,GU_to_H_last=h-start,D_command_to_sync1=sync[1]-d,
   full_lowering_cycles=end-start,component_edges=stages,
   component_names=['GU_and_export','host_gap','D_cleanup','commit_guard','discard_DRAIN','final_quiet_fence'],
   critical_path_conserved=True,origin='external GU CMD sampled to reusable state; preload and CTX excluded',
   environment=dict(down_flit_spacing=2,up_credit_period=19,post_D_guard=2048,post_Y_fence=8)))
 return dict(status='supplementary_RTL_passed' if r['tool']=='verilator' else 'VCS_single_Tile_passed',
  tool=r['tool'],VCS=r['VCS'],whole_chip='not_run',cases=cases,phits=phits,stalls=stalls,
  source_files_checked=len(r['source_hashes']),manifest_sha256=m.sha(path/'manifest.json'),
  timing_sha256=m.sha(path/'vectors/timing.csv'),run_log_sha256=m.sha(path/'run.log')),timings

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--operators',default='all')
 p.add_argument('--format',choices=['converted-fp8-fp32scale'],default='converted-fp8-fp32scale')
 p.add_argument('--n-tok',type=int,default=1);p.add_argument('--rram-words',type=int,default=8192)
 p.add_argument('--rtl-evidence',type=Path);p.add_argument('--out',type=Path,required=True)
 a=p.parse_args();out=a.out.resolve()
 if out.exists():raise FileExistsError('choose a new output directory')
 source=sources();qual,timings=verify_evidence(a.rtl_evidence)
 names=[r[0] for r in m.OPERATORS] if a.operators=='all' else a.operators.split(',')
 plans=[m.plan(name,a.n_tok,a.rram_words) for name in names]
 out.mkdir(parents=True);(out/'programs').mkdir()
 # Run independent mapping tests; old frozen verification never changes inputs.
 with (out/'mapping-tests.log').open('w') as log:
  test=subprocess.run([sys.executable,'-B','-m','unittest','discover','-s',str(m.HERE),'-p','test_mapping.py','-v'],stdout=log,stderr=subprocess.STDOUT)
 if test.returncode:raise RuntimeError('mapping tests failed')
 with (out/'frozen-inputs.log').open('w') as log:
  frozen=subprocess.run([sys.executable,'-B',str(m.ROOT/'tools/frozen_inputs.py')],stdout=log,stderr=subprocess.STDOUT)
 if frozen.returncode:raise RuntimeError('frozen inputs changed')
 cycle_templates={nt:TileCycleModel(fmt=2,n_tok=nt,activation=m.IDENTITY,environment=dict(x_gap=2,h_gap=2,up_credit_period=19,hub_turn=2)).run_step(1).summary() for nt in sorted({a.n_tok}|{t['n_tok'] for t in timings})}
 for o in plans:
  o['source']=source['operators'][o['operator']]
  o['preconditions']=['quiescent Tile, no vector lease or other CMD',
   'H bank0 free and Y bank0 slots0..3 invalid/reserved for this operation',
   'weights and shared zero-D stream already programmed; actual programming latency excluded',
   'global unsharded logical matrix (world_size=1); TP shard lowering not supplied']
  o['status']='mapped_converted_format_single_tile_checked' if timings else 'mapping_model_checked_RTL_pending'
  o['RTL_cases']=[t for t in timings if t['operator']==o['operator']]
  if timings and not o['RTL_cases']:raise ValueError('operator lacks RTL case')
  # Scripts contain synthetic quantized inputs, not checkpoint data.
  _,_,x,xs=g.fixture(o)
  for ps in o['passes']:
   f=out/'programs'/('%s-g%d-s%d.txt'%(o['operator'],ps['group'],ps['segment']))
   f.write_text('\n'.join(m.command_sequence(o,ps,a.n_tok,x,xs))+'\n',encoding='ascii')
  o['numerical']=dict(execution_format='E4M3 activation/UE8M0 per32; E4M3 weights/FP32 scale per output per128 K',
   output='BF16 RNE via identity ACT; zero gate, zero bias, unit route weight',
   official_format='FP8/UE8M0 per32x32 or BF16 according to module; not preserved natively by this adapter',
   quality='no real-weight inference or task accuracy validation',native_equivalence='not_claimed',
   conversion='explicit maxabs/448 FP32 scale and E4M3 RNE, finite inputs only')
  o['cycle_template_reference']=str(a.n_tok)
 record=dict(model='deepseek-v4.1-flash',scope='eight original GU candidates; existing mode0 lowering',
  conditions=dict(B=a.n_tok,context=8192,R=4,clock_hz=1000000000),qualification=qual,sources=source,
  operators=plans,cycle_templates=cycle_templates,cycle_template_scope='Existing STEP estimate only; different host sequence, full DRAIN and no explicit2048 guard. Not this lowering total or calibration.',
  tests=dict(mapping='passed',frozen='passed'),full_TPOT_ms=None,speedup=None,
  missing=['real checkpoint conversion/images','physical tree/HUB/HDMA collection','whole-model residency','input quantization and Host timing','new lowering VCS' if qual['VCS']=='not_run' else 'whole-chip VCS'])
 (out/'operators.json').write_text(json.dumps(record,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
 keys=['operator','K','N','groups','layer_instances','GU_passes','D_cleanup_passes','resident_bytes','up_payload_bytes','status']
 with (out/'summary.csv').open('w',newline='',encoding='utf-8-sig') as f:
  w=csv.DictWriter(f,keys);w.writeheader()
  for o in plans:w.writerow(dict(operator=o['operator'],K=o['K'],N=o['N'],groups=o['groups'],layer_instances=o['layer_instances'],
   GU_passes=o['pass_count'],D_cleanup_passes=o['pass_count'],resident_bytes=o['residency']['bytes_64_tiles'],
   up_payload_bytes=o['communication']['all_tile_up_payload_bytes'],status=o['status']))
 lines=['# 八项原 GU 候选的 F 侧映射验证','',
  '当前输出是固定权重 Linear 的现有格式映射。RTL、opcode、冻结模型 API 及原报告均未改动。矩阵侧使用原 GU，ACT 采用恒等配置；结果以 BF16 HUP 导出。',
  '', '## 逐项结果','',
  '|算子|K × N（每组）|组数|层数|GU / 清理 D 次数|B=%d 上行 payload（含清理）|'%a.n_tok,
  '|---|---|---:|---:|---:|---:|']
 for o in plans:lines.append('|%s|%d × %d|%d|%d|%d / %d|%d B|'%(o['operator'],o['K'],o['N'],o['groups'],o['layer_instances'],o['pass_count'],o['pass_count'],o['communication']['all_tile_up_payload_bytes']))
 lines+=['','次数与字节按单次算子调用计算，不含跨层重复。indexer.wk 只在 KV/indexer 交集的 2、8、14、20 层存在；旧表 8 层修正为 4 层，且前3层仅在压缩 latent 产生时调用。',
  '', '## 完整命令与资源生命周期','',
  '前置条件：Tile静止、无向量租约或其他CMD，H bank0空闲，Y bank0的slot0..3预留且无有效旧数据。这里映射的是world_size=1的全局逻辑矩阵；未额外实现Tensor Parallel分片。',
  '1. 固定 K=5120、36 gate+36 up/Tile、64 Tile、VSPLIT=1；逻辑 K 尾部和 N 尾部显式补零。wo_a 的8组独立输入、独立权重、按组拼接，不能跨组求和。',
  '2. 写入17个 CTX/ACT/mode 寄存器；mode=0，零 gate 权重、BIAS_EN=0、route weight=+1。恒等 ACT 为 alpha=0、gate钳位[2,2]、up无界、offset/beta=0。',
  '3. GU 后发送原 X/XS，等待 GU sync1 和 HUP 完整包。每个 Tile 返回 ceil(36×B/8) 个 BF16 phit；收集端按 chip/组/N段/source/tag 拼接并裁掉补零。',
  '4. H bank 在 GU 后仍有 owner。发送原 D 命令，向 scratch H bank 广播72×B个全零 H flit，使用共享零 D 权重；不将 Linear 结果再送入 D。',
  '5. D sync1 后等待2048个本地周期，覆盖 YACC 提交；每个 lane 发 count=1、last_seg=1 的 DRAIN，收到1个无用 Y phit后清除该 slot。最终8拍 fence后才复用资源。不存在借 reset 清理或强制修改 DUT 状态。',
  '', '## 容量与数值','',
  '每次 GU/Tile 为2880权重字+120 scale字；零 D 为1440权重字+54 scale字，同芯片各段共享。每字128B，零 gate、K/N padding均实际计入。当前报告显式采用 RRAM_WORDS=%d 的容量预算，不能把21-bit地址上限或仿真参数当成10GB产品容量；超预算按独立逻辑芯片组放置。该数量不代表整模型实际芯片数。'%a.rram_words,
  'H scratch占一个9216B数据bank及288B scale；Y使用80×4×B字节，低于20KiB/bank。每个片上分段都能在预算内放置；真实checkpoint、全模型权重驻留及元数据尚未验收。',
  '输入按现有每32元素 E4M3/UE8M0 量化，新增投影按每128 K 的 FP8/FP32-scale 转换。官方FP8的32×32 UE8M0或BF16 GEMM数值轨未原生保留；BF16舍入、输入量化、转换和累加顺序差异明确存在。独立小规模算术参考和合成权重测试不等于真实权重质量验收。',
  '', '## 验证与周期','',
  '映射测试与冻结输入检查通过。RTL证据状态：`%s`；VCS：`%s`。'%(qual['status'],qual['VCS']),
  '13个完整Tile合成用例覆盖全部8项、K边界、N尾段、wo_a首末组、CTX0/1、1..4 token、共享D地址、背压及连续bank复用。物理实例为Tile0；其他逻辑Tile的权重窗口可重定位到这个实例验证，64 source输出拼接另由模型测试覆盖，不称64 Tile系统RTL验证。' if timings else '尚未附加当前源码匹配的动态证据。']
 if timings:
  lines+=['','|用例|算子|B|GU→H last|D→sync1|GU命令→可复用状态|','|---:|---|---:|---:|---:|---:|']
  for t in timings:lines.append('|%d|%s|%d|%d|%d|%d|'%(t['case'],t['operator'],t['n_tok'],t['GU_to_H_last'],t['D_command_to_sync1'],t['full_lowering_cycles']))
 lines+=['','周期是本次单Tile测试台测量：下行间隔2拍、上行返信用周期19拍；包括零D、2048拍提交保护和清理，排除权重预装载及CTX编程。六段关键路径相加必须等于总跨度。它不是GPU/Host/整芯片TPOT。',
  '原周期模型模板单独保留 estimated/not_calibrated；其输入调度和完整DRAIN与本映射不同，不能直接按段数相乘或用固定偏移标称校准。完整TPOT/加速比保持未知。',
  '', '## 复现','', '从 Rev5 目录运行：','', '```text',
  'python -B -m unittest discover -s studies/gu_linear_mapping -p test_mapping.py -v',
  'python -B studies/gu_linear_mapping/audit.py --operators all --rram-words %d --out <新报告目录>'%a.rram_words,
  'python -B studies/gu_linear_mapping/generate.py --out <新刺激目录>',
  '# 在服务器本地Products的完整源码快照中：',
  'python -B studies/gu_linear_mapping/run_rtl.py --tool vcs --out <新的Linux本地结果目录>',
  '```','', '本次研究bench是独立入口，原 launch_vcs.csh 的 --suite all 不自动包含它。未将本次映射的 VCS 资格继承自已有 FFN 回归。','']
 (out/'REPORT.md').write_text('\n'.join(lines),encoding='utf-8')
 try:commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=m.ROOT,stderr=subprocess.DEVNULL,universal_newlines=True).strip()
 except (OSError,subprocess.CalledProcessError):commit=None
 manifest=dict(source_hashes={str(f.relative_to(m.ROOT)):m.sha(f) for f in sorted(m.HERE.glob('*.py'))+[m.HERE/'tb_gu_mapping.sv']},
  source_commit=commit,
  outputs={str(f.relative_to(out)):m.sha(f) for f in out.rglob('*') if f.is_file()})
 (out/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
 print(json.dumps(dict(out=str(out),operators=len(plans),qualification=qual),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
