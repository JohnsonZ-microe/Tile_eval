from prepare import ROOT,replace_once

p=ROOT/'static/npu-animation.js'
s=p.read_text(encoding='utf8')
start=s.index('async function getFile(name){')
end=s.index('\nexport function showNpuAnimation',start)
s=s[:start]+'''async function getFile(name){
 // Bind every in-flight request to its immutable version. A previous draw may
 // finish after the user selects a new architecture; it cannot populate that cache.
 const source=index,key=source.base_url+name;
 if(cache.has(key))return cache.get(key);if(pending.has(key))return pending.get(key);
 const promise=(async()=>{const r=await fetch(key);if(!r.ok)throw Error(`HTTP ${r.status}: ${name}`);const bytes=await r.arrayBuffer();const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),v=>v.toString(16).padStart(2,'0')).join('');if(sha!==source.files[name]?.sha256)throw Error('trace 哈希不匹配：'+name);const value=JSON.parse(new TextDecoder().decode(bytes));if(value.events)prepareTrace(value);if(index===source)cache.set(key,value);return value;})();
 pending.set(key,promise);try{return await promise;}finally{if(pending.get(key)===promise)pending.delete(key);}
}'''+s[end:]
s=replace_once(s,"}catch(err){stop();panel.querySelector('#anim-error').textContent=err.message;}","}catch(err){if(version!==renderVersion)return;stop();const target=panel.querySelector('#anim-error');if(target)target.textContent=err.message;}")
s=replace_once(s,"async function load(){loading=true;", "async function load(){lesson?.pause();loading=true;")
s=replace_once(s,'RRAM outstanding ${s[3]} / 3','RRAM outstanding ${s[3]} / ${catalog.architecture?.rram_credits??3}')
s=replace_once(s,'RQ ${s[4]} / 4','RQ ${s[4]} / ${catalog.architecture?.rq_depth??4}')
s=replace_once(s,'同目标最早 E${catalog.architecture?.rf_reaccept_cycles??36} 再接受。',
 '同目标最早 E${catalog.architecture?.rf_reaccept_cycles??36} 再接受。RRAM 延迟 ${catalog.architecture?.rram_latency??3} cycles；${catalog.architecture?.same_edge_credit?"无反压时 II=1，返回 credit 同拍复用，满 RQ 可同拍出入队":"保留原 credit / RQ 接受规则"}。')
p.write_text(s,encoding='utf8',newline='\n')
print('Bound trace requests to versions; capacities and admission notes read configuration')
