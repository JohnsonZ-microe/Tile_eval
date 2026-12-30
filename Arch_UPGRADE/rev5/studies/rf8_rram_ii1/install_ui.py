"""Minimal frontend adaptation. Preserve historical index and all evidence."""
from pathlib import Path
from prepare import ROOT,replace_once
p=ROOT/'static/npu-animation.js'
s=p.read_text(encoding='utf8')
if 'animation-variants.json' in s:raise SystemExit('UI already installed; review changes explicitly')
s=replace_once(s,'let lesson;','let lesson,variantRegistry;')
s=replace_once(s,"const state={batch:4", "const state={variant:'historical',batch:4")
old="const r=await fetch('/animation-snapshot.json');if(!r.ok)throw Error('动画索引不可用');index=await r.json();"
new="""if(!variantRegistry){const vr=await fetch('/animation-variants.json');variantRegistry=vr.ok?await vr.json():{versions:[{id:'historical',label:'历史动画 · Rev4',index_url:'/animation-snapshot.json'}],default:'historical'};state.variant='historical';}
const choice=variantRegistry.versions.find(v=>v.id===state.variant);if(!choice)throw Error('未知架构版本');
const r=await fetch(choice.index_url);if(!r.ok)throw Error('动画索引不可用');const ib=await r.arrayBuffer();
if(choice.index_sha256){const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',ib)),v=>v.toString(16).padStart(2,'0')).join('');if(sha!==choice.index_sha256)throw Error('架构索引哈希不匹配');}
index=JSON.parse(new TextDecoder().decode(ib));cache.clear();pending.clear();"""
s=replace_once(s,old,new)
s=replace_once(s,'<div class="anim-controls"><label>Batch',
    '<div class="anim-controls"><label>架构版本<select id="anim-variant" data-field="variant">${variantRegistry.versions.map(v=>option(v.id,v.label,state.variant)).join(\'\')}</select></label><label>Batch')
s=replace_once(s,'<div id="anim-timers"', '<div id="anim-qualification"></div><div id="anim-comparison"></div><div id="anim-metrics"></div><div id="anim-timers"')
s=replace_once(s,"const resident=c.resident_cycles,full=", """const candidate=state.variant!=='historical';
panel.querySelector('#anim-qualification').innerHTML=candidate?'<p class="anim-warning"><strong>独立候选预览：待 VCS 与完整 Tile 周期／数值校准。</strong>1 GHz / 800 MHz 为建模频率。四组对照使用同一份冻结来源；历史动画的版本差异不计入优化收益。64-tile 为条件模型，不是整芯片 RTL 实测。</p>':'<p>历史冻结回放；原结果和计时口径保留。候选可从架构版本菜单预览。</p>';
const comparison=variantRegistry.summary||{};
panel.querySelector('#anim-comparison').innerHTML=Object.keys(comparison).length?'<details><summary>四组同源对照 · B'+state.batch+'</summary><div class="anim-scroll"><table><thead><tr><th>配置</th><th>resident cycles</th><th>相对同源对照</th></tr></thead><tbody>'+Object.entries(comparison).map(([id,values])=>'<tr><td>'+e(variantRegistry.versions.find(v=>v.id===id)?.label||id)+'</td><td>'+f(values[state.batch],0)+'</td><td>'+f(comparison.baseline[state.batch]/values[state.batch],3)+'×</td></tr>').join('')+'</tbody></table></div></details>':'';
const metric=trace&&catalog.metrics?.[pos.pass.profile];
panel.querySelector('#anim-metrics').innerHTML=metric?'<p class="anim-state"><span>当前 pass PE 接受率 '+f(100*metric.pe_accept_fraction)+'%</span><span>流水活跃率 '+f(100*metric.pe_active_fraction)+'%</span><span>RRAM 发起率 '+f(100*metric.rram_issue_fraction)+'%</span><span>RF 等待 '+f(metric.rf_wait_cycles,0)+' cycles</span><span>RQ 满 '+f(metric.rq_full_cycles,0)+' cycles</span></p>':'';
const resident=c.resident_cycles,full=""")
s=replace_once(s,'同列组最早 E36 再接受。','同目标最早 E${catalog.architecture?.rf_reaccept_cycles??36} 再接受。')
s=replace_once(s,"'PE首结果 accept+35；同列组重接受≥36'", "`PE首结果 accept+35；同目标重接受≥${catalog.architecture?.rf_reaccept_cycles??36}`")
s=replace_once(s,"'D复用PE；Y row RMW17 cycles'", "`D复用PE；Y row RMW ${trace?.profile.timing_parameters?.YACC_ROW??17} cycles`")
s=replace_once(s,'与原 NPU Cycle 严格相等','与所选快照的 NPU 周期严格相等')
s=replace_once(s,'与原 transport + 所选控制开销严格相等','与所选 transport + 控制开销严格相等')
s=replace_once(s,"const key=ev.target.dataset.field;if(!key)return;lesson?.trace();stop();", "const key=ev.target.dataset.field;if(!key)return;lesson?.trace();stop();if(key==='variant'){state.variant=ev.target.value;state.cycle=0;state.override=null;state.skipped=0;renderVersion++;catalog=null;await load();return;}")
p.write_text(s,encoding='utf8')
print('Installed architecture selector and conditional preview; historical default retained')
