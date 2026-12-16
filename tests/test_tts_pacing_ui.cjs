const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const panel={innerHTML:''};
const ctx=vm.createContext({localStorage:{getItem:()=>null},setTimeout:()=>0,clearTimeout:()=>{},
  document:{querySelectorAll:()=>[],getElementById:()=>panel}});
for(const file of ['core.js','dub-panel.js'])
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../ui/js',file),'utf8'),ctx);
const run=code=>vm.runInContext(code,ctx);
run(`JID=1;ST={selected:1,queue:[{id:1,status:'cần kiểm tra',review_dir:'old-review',
  result_status:'TTS_PACING_REQUIRED',tts_overflow:{natural_pacing:true,source_offset:120,
  clips:[{start:10,end:12,text:'Linh căn cũng thành trò cười.',cut_s:.25}]}}]};`);
const natural=run('ttsOverflowHtml()');
assert.match(natural,/câu chưa vừa thời gian/);
assert.match(natural,/thiếu 0.25s/);
assert.match(natural,/giữ đủ lời ở trần 1.40×/);
assert.doesNotMatch(natural,/bị cắt đuôi/);
assert.match(natural,/jumpTo\(129,true\)/,'playback must use the original video clock for a trimmed project');
assert.equal(run('jobNeedsCaptionReview(ST.queue[0])'),false,'old ASR review folder must not redirect a pacing issue');
run(`ST.queue[0].tts_overflow.natural_pacing=false;`);
assert.match(run('ttsOverflowHtml()'),/clip bị cắt đuôi/,'legacy overflow keeps its truthful warning');
run(`ST.queue[0].tts_overflow.fit_full_text=true;`);
assert.match(run('ttsOverflowHtml()'),/câu chưa vừa thời gian/,'capped full-text mode must report review without claiming speech was cut');
assert.doesNotMatch(run('ttsOverflowHtml()'),/clip bị cắt đuôi/);
run(`ST.queue[0].tts_overflow={};`);
assert.equal(run('ttsOverflowHtml()'),'');
run(`TAB='tts';PR={options:{engine:'edge',max_speed:1.6,natural_pacing:true,natural_max_speed:1.1}};nutNgheThu=()=>'';renderPanel();`);
assert.match(panel.innerHTML,/tăng tốc thêm tối đa 1.10×/);
assert.match(panel.innerHTML,/max="1.4" step="0.05" value="1.10"/,'an existing 1.1 natural ceiling is retained within the new slider bound');
run(`PR.options.natural_pacing=false;renderPanel();`);
assert.match(panel.innerHTML,/max="1.4" step="0.05" value="1.40"/,'legacy mode also respects the hard 1.4 ceiling');
run(`PR.options.fit_full_text=true;PR.options.lock_av=false;renderPanel();`);
assert.match(panel.innerHTML,/Giữ nguyên lời và mốc · tự tăng tốc khi cần/);
assert.match(panel.innerHTML,/chỉ tăng tốc đến trần 1.40×/,'full-text fitting advertises the actual cap');
assert.match(panel.innerHTML,/không cắt lời/);
assert.match(panel.innerHTML,/Trần tăng tốc chống đè/,'full-text fitting exposes its effective ceiling');
assert.match(panel.innerHTML,/max="1.4" step="0.05" value="1.40"/);
assert.match(panel.innerHTML,/oninput="setTtsMaxSpeed\(\+this.value\)"/);
assert.doesNotMatch(panel.innerHTML,/không áp dụng/);
assert.doesNotMatch(panel.innerHTML,/onchange="setOpt\('natural_pacing'/,'natural ceiling controls cannot compete with full-text fitting');
assert.match(panel.innerHTML,/<input type="checkbox" disabled checked\s+onchange="PR.options.lock_av/,'full-text mode always locks the source clocks');
run(`CFG.tts={max_speed:1.35,natural_max_speed:1.3};PR.options={fit_full_text:true};renderPanel();`);
assert.match(panel.innerHTML,/max="1.4" step="0.05" value="1.35"/,'new full-text projects use the saved default');
run(`PR.options.fit_full_text=false;renderPanel();`);
assert.match(panel.innerHTML,/max="1.4" step="0.05" value="1.30"/,'natural mode uses the smaller saved ceiling');
assert.equal(run(`ttsSpeedLimit({max_speed:Infinity,natural_pacing:false})`),1.4);
assert.equal(run(`ttsSpeedLimit({max_speed:.5,fit_full_text:true})`),1);
console.log('TTS UI: intact-speech review, original playback clocks and hard 1.4 ceiling across all modes OK');
