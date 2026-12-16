const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const context = vm.createContext({
  localStorage:{getItem:()=>null}, setTimeout:()=>0, clearTimeout:()=>{},
  document:{querySelectorAll:()=>[]},
});
for(const file of ['core.js','dub-panel.js'])
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../ui/js',file),'utf8'),context);
const run = code=>vm.runInContext(code,context);
run(`ST={running:false,queue:[]}; PR={options:{last_translation_status:{status:'TRANSLATION_INCOMPLETE',
  total_cues:5485,completed_cues:5483,missing_cue_ids:[3774,4432]}}};`);
const notice=run('translationRecoveryHtml(PR)');
assert.match(notice,/5483 \/ 5485/);
assert.match(notice,/3774, 4432/);
assert.match(notice,/run\(\['translate'\]\)/);
assert.doesNotMatch(notice,/run\(\['asr'\]\)/);
assert.equal(run(`jobNeedsCaptionReview({status:'cần kiểm tra',review_dir:'old-asr',result_status:'TRANSLATION_INCOMPLETE'})`),false);
run('ST.running=true');
assert.match(run('translationRecoveryHtml(PR)'),/disabled/);
run(`PR.options.last_translation_status.status='complete'`);
assert.equal(run('translationRecoveryHtml(PR)'), '');
console.log('Translation recovery UI: accepted count, source IDs, translate-only action, busy gate and completion clearing OK');
