const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const pickers = [{innerHTML:''}, {innerHTML:''}];
const settings = {innerHTML:''};
const panel = {innerHTML:''};
const ctx = vm.createContext({
  localStorage:{getItem:()=>null}, setTimeout:()=>0, clearTimeout:()=>{},
  document:{getElementById:id=>id==='settingsBody'?settings:id==='panel'?panel:null,
    querySelectorAll:selector=>selector==='[data-intern-model]'?pickers:[]},
});
for (const file of ['core.js', 'dub-panel.js']) {
  vm.runInContext(fs.readFileSync(path.join(root, 'ui/js', file), 'utf8'), ctx);
}
const run = code => vm.runInContext(code, ctx);
run(`CFG.translation={provider:'intern',intern_model:'Agents-A1'};
  CFG.intern_catalog=[{id:'Agents-A1',label:'Agents-A1'},
    {id:'deepseek-v4-pro-0813',label:'DeepSeek <Pro>'}, {id:'glm-5.3',label:'GLM-5.3'}];`);
assert.match(run('internModelOptions()'), /value="Agents-A1" selected/);
assert.match(run('internModelOptions()'), /DeepSeek &lt;Pro&gt;/);
run(`selectInternModel('glm-5.3','settings')`);
assert.equal(run('CFG.translation.intern_model'), 'glm-5.3');
assert.equal(pickers[0].innerHTML, pickers[1].innerHTML);
assert.match(pickers[0].innerHTML, /value="glm-5.3" selected/);
run(`selectInternModel('custom/saved','panel')`);
assert.match(run('internModelOptions()'), /value="custom\/saved" selected/);
run('renderSettingsModal()');
assert.match(settings.innerHTML, /value="intern" selected/);
assert.match(settings.innerHTML, /type="password"/);
assert.match(settings.innerHTML, /intern_base_url/);
assert.match(settings.innerHTML, /intern_timeout/);
run(`PR={segments:[],options:{},sub_style:{}};TAB='tr';
  translationRecoveryHtml=()=>'';segs=()=>[];renderPanel()`);
assert.match(panel.innerHTML, /value="intern" selected/);
assert.match(panel.innerHTML, /Thử kết nối Intern Discovery/);
assert.match(panel.innerHTML, /selectInternModel\(this.value,'panel'\)/);
(async()=>{
  run(`var apiFeedback=[];toast=(message,kind)=>apiFeedback.push({message,kind});
    api=async()=>({ok:false,error:'JSON dịch không hợp lệ'})`);
  await run('testTrCfg()');
  assert.equal(run('apiFeedback[0].kind'), 'err');
  assert.match(run('apiFeedback[0].message'), /JSON dịch không hợp lệ/);
  run(`api=async()=>({ok:true,message:'API key/model hoạt động'})`);
  await run('testTrCfg()');
  assert.equal(run('apiFeedback[1].kind'), 'ok');
  console.log('Intern provider UI: model sync, escaping, settings, panel and truthful connection status OK');
})().catch(error=>{console.error(error);process.exitCode=1});
