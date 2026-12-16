const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const elements = [{innerHTML:''}, {innerHTML:''}];
const ctx = vm.createContext({
  localStorage:{getItem:()=>null}, setTimeout:()=>0, clearTimeout:()=>{},
  document:{querySelectorAll:selector=>selector==='[data-xkiro-model]'?elements:[]},
});
for (const file of ['core.js', 'dub-panel.js']) {
  vm.runInContext(fs.readFileSync(path.join(root, 'ui/js', file), 'utf8'), ctx);
}
const run = code => vm.runInContext(code, ctx);
run(`XKIRO_CATALOG={source:'snapshot',updated_at:'2026-09-28',models:[
  {id:'deepseek/free',label:'DeepSeek',provider:'deepseek'},
  {id:'qwen/free',label:'Qwen <script>',provider:'qwen'}]};
  CFG.translation={provider:'xkiro',xkiro_model:'deepseek/free'};`);
assert.match(run('xkiroModelOptions()'), /value="deepseek\/free" selected/);
assert.match(run('xkiroModelOptions()'), /Qwen &lt;script&gt;/);
assert.match(run('xkiroModelPicker("settings")'), /selectXkiroModel\(this.value,'settings'\)/);
assert.match(run('xkiroModelPicker("panel")'), /selectXkiroModel\(this.value,'panel'\)/);
run(`selectXkiroModel('qwen/free','settings')`);
assert.equal(run('CFG.translation.xkiro_model'), 'qwen/free');
assert.equal(elements[0].innerHTML, elements[1].innerHTML);
assert.match(elements[0].innerHTML, /value="qwen\/free" selected/);
run(`selectXkiroModel('custom/saved','panel')`);
assert.match(run('xkiroModelOptions()'), /value="custom\/saved" selected/);
(async()=>{
  run(`api=async()=>{throw new Error('offline')}`);
  await run('refreshXkiroModels()');
  assert.equal(run('XKIRO_CATALOG.models.length'), 2);
  assert.match(run('xkiroCatalogStatus()'), /offline/);
  assert.equal(run('xkiroLoading'), false);
  run(`api=async()=>({source:'live',updated_at:'2026-09-28',models:[{id:'new/free',label:'New',provider:'new'}]})`);
  await run('refreshXkiroModels()');
  assert.equal(run('XKIRO_CATALOG.models[0].id'), 'new/free');
  assert.equal(run('CFG.translation.xkiro_model'), 'custom/saved');
  assert.match(elements[0].innerHTML, /value="custom\/saved" selected/);
  console.log('Xkiro picker: rendering, selection sync, saved model, refresh and offline fallback OK');
})().catch(e=>{console.error(e);process.exitCode=1});
