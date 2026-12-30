from prepare import ROOT,replace_once
s=(ROOT/'tools/check-animation-browser.mjs').read_text(encoding='utf8')
s=replace_once(s,"'reports/npu-animation/20261102'","'reports/npu-animation/20261230-rf8-rram-ii1'")
extra=r'''
 await page.locator('#anim-mode').selectOption('resident');
 await page.locator('#anim-batch').selectOption('4');
 const totals={baseline:'224,338',rf8:'99,218',rram_ii1:'224,182',rf8_rram_ii1:'78,598'};
 for(const [variant,total] of Object.entries(totals)){
  await page.locator('#anim-variant').selectOption(variant);
  await page.waitForFunction(t=>document.querySelector('#anim-total')?.textContent.includes(t),total);
  assert.match(await page.locator('#anim-qualification').innerText(),/待 VCS/);
  await page.locator('[data-step="4"]').click();
  await page.waitForFunction(()=>document.querySelector('#anim-tile').open&&document.querySelector('.anim-slots .occupied'));
  assert.match(await page.locator('#anim-pipeline').innerText(),variant.startsWith('rf8')?/同目标最早 E8/:/同目标最早 E36/);
  assert.match(await page.locator('#anim-metrics').innerText(),/PE 接受率/);
  assert.match(await page.locator('#anim-scene').innerText(),/RRAM outstanding .* \/ 3/);
  await page.locator('[data-action="end"]').click();await page.waitForFunction(t=>document.querySelector('#anim-time').textContent.startsWith(t+' /'),total);
 }
 for(const [batch,total] of [[1,'23,322'],[20,'360,915'],[4,'78,598']]){
  await page.locator('#anim-batch').selectOption(String(batch));
  await page.waitForFunction(t=>document.querySelector('#anim-total').textContent.includes(t),total);
 }
 for(const mhz of ['1000','800'])for(const mode of ['resident','transport']){
  await page.locator('[data-field="mhz"]').selectOption(mhz);
  await page.locator('#anim-mode').selectOption(mode);
  await page.waitForFunction(m=>document.querySelector('#anim-time').textContent.includes('equivalent')===(m==='transport'),mode);
  await page.locator('[data-step="4"]').click();await page.waitForTimeout(150);
  for(const width of [1440,390]){
   await page.setViewportSize({width,height:1000});
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`candidate overflow ${width}`);
   assert.match(await page.locator('#anim-scene').innerText(),/有效载荷带宽假设，共享/);
   await page.screenshot({path:resolve(output,`candidate-${mode}-${mhz}-${width}.png`)});
  }
 }
 await page.setViewportSize({width:1440,height:1000});
 await page.locator('#anim-tile').screenshot({path:resolve(output,'candidate-pipeline.png')});
 // Same cycle produces the same visible state after rewinding in either mode.
 for(const mode of ['resident','transport']){
  await page.locator('#anim-mode').selectOption(mode);await page.waitForTimeout(150);
  const seek=async cycle=>{await page.locator('#anim-seek').evaluate((el,c)=>{el.value=String(c);el.dispatchEvent(new Event('input',{bubbles:true}));},cycle);await page.waitForTimeout(150);};
  await seek(17000);const state=await page.locator('#anim-scene').innerText();await seek(10000);await seek(17000);
  assert.equal(await page.locator('#anim-scene').innerText(),state);
 }
 const sources=page.locator('#anim-downloads a').filter({hasText:'sources.zip'});
 assert.equal((await page.request.get(new URL(await sources.getAttribute('href'),url).href)).status(),200);
 await page.locator('#anim-variant').selectOption('historical');
 await page.locator('#anim-mode').selectOption('resident');
 await page.waitForFunction(()=>document.querySelector('#anim-total').textContent.includes('222,804'));
 assert.equal(await page.locator('#anim-error').innerText(),'');
'''
s=replace_once(s,' const failed=await browser.newPage();',extra+'\n const failed=await browser.newPage();')
s=replace_once(s,'transport:true,playPause:true','transport:true,candidateVariants:4,candidateClocks:[800,1000],candidateSeekDeterminism:true,playPause:true')
(ROOT/'tools/check-rf8-animation-browser.mjs').write_text(s,encoding='utf8',newline='\n')
print('Created independent RF8 desktop/mobile offline browser checks')
