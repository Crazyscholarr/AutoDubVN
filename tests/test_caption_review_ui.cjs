const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ctx = vm.createContext({
  localStorage:{getItem:()=>null}, setTimeout:()=>0, clearTimeout:()=>{},
  document:{querySelectorAll:()=>[]},
});
for(const file of ['core.js','dub-panel.js'])
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../ui/js',file),'utf8'),ctx);
const run = code=>vm.runInContext(code,ctx);
const value = code=>JSON.parse(JSON.stringify(run(code)));

(async()=>{
  run(`fetch=async()=>({ok:false,status:409,json:async()=>({error:'Còn đoạn khác',gaps:[],remaining:[]})})`);
  await assert.rejects(run(`api('/api/caption_review/ack',{id:1})`), e=>
    e.status===409 && e.payload.error==='Còn đoạn khác' && Array.isArray(e.payload.gaps));
  run(`ST={queue:[{id:1,review_dir:'review',result_status:'REVIEW_REQUIRED'}],selected:1,running:false,busy:''};
    JID=1; TAB='asr';
    calls=[]; notifications=[]; refresh=async()=>{}; renderPanel=()=>{};
    toast=(message,kind)=>notifications.push({message,kind});
    clock={start:3820.99,end:3825.98,reason:'recognition_clock_failure',issue_id:'clock',
      blocking:true,resolution:'UNREVIEWED',can_confirm_non_speech:true};
    weak={start:1018.74,end:1021.54,reason:'weak_fragment_alignment',issue_id:'weak',
      blocking:true,resolution:'UNREVIEWED',can_confirm_non_speech:true};
    _captionReview[1]={ok:true,source_id:'movie',review_dir:'review',gaps:[weak,clock],remaining:[weak,clock]};
    api=async(url,body)=>{calls.push({url,body}); return {
      gaps:[weak,{...clock,blocking:false,resolution:'CONFIRMED_NOISE'}],remaining:[weak],source_id:'movie',review_dir:'review'};};`);
  await run('ackNonSpeechAt(1)');
  const sent = value('calls[0].body.ranges[0]');
  assert.equal(sent.issue_id,'clock');
  assert.equal(sent.source_id,'movie');
  assert.equal(sent.reason,'recognition_clock_failure');
  assert.equal(sent.resolution,'CONFIRMED_NOISE');
  assert.equal(run('gapIsAcked(_captionReview[1].gaps[1],[],_captionReview[1].remaining)'),true);
  assert.equal(run('gapIsAcked(_captionReview[1].gaps[0],[],_captionReview[1].remaining)'),false);
  assert.match(run('captionReviewHtml(ST.queue[0])'),/Đã áp dụng: không phải thoại/);

  // Partial resume: saved decisions must remain visible even on HTTP 409.
  run(`api=async()=>{const e=new Error('Còn đoạn khác'); e.payload={ok:false,
    gaps:[{...weak,blocking:false,resolution:'CONFIRMED_NOISE'},clock],remaining:[clock],source_id:'movie'};throw e;}`);
  await run('ackNonSpeech([weak],true)');
  assert.equal(run('_captionReview[1].gaps[0].blocking'),false);
  assert.equal(run('_captionReview[1].remaining[0].issue_id'),'clock');
  assert.equal(run('_captionReviewSaving[1]'),false);

  // Batch confirmation submits only remaining issues, then an empty resume.
  run(`calls=[]; api=async(url,body)=>{calls.push({url,body});return {
    gaps:[{...weak,blocking:false},{...clock,blocking:false}],remaining:[],source_id:'movie'};};`);
  await run('ackNonSpeechAll(true)');
  assert.deepEqual(value('calls[0].body.ranges.map(r=>r.issue_id)'),['clock']);
  assert.match(run('captionReviewHtml(ST.queue[0])'),/>Tiếp tục dịch</);
  await run('ackNonSpeechAll(true)');
  assert.deepEqual(value('calls[1].body.ranges'),[]);
  assert.equal(run('calls[1].body.continue_pipeline'),true);

  // Multiple clicks cannot race or enqueue duplicate continuations.
  run(`calls=[]; api=async(url,body)=>{calls.push({url,body});return new Promise(r=>finishAck=r);};`);
  const saving = run('ackNonSpeech([],true)');
  await run('ackNonSpeech([],true)');
  assert.equal(run('calls.length'),1);
  run(`finishAck({gaps:[{...weak,blocking:false},{...clock,blocking:false}],remaining:[]})`);
  await saving;
  assert.equal(run('_captionReviewSaving[1]'),false);

  // A GET started before acknowledgement cannot overwrite committed decisions.
  run(`invalidateCaptionReview(1);
    api=async(url)=>url.startsWith('/api/caption_review?id')?new Promise(r=>finishLoad=r):
      ({gaps:[{...clock,blocking:false}],remaining:[],source_id:'movie'});`);
  const loading = run('loadCaptionReview(1)');
  await run('ackNonSpeech([clock],false)');
  run(`finishLoad({gaps:[clock],remaining:[clock],review_dir:'review'})`);
  await loading;
  assert.equal(run('_captionReview[1].gaps[0].blocking'),false);
  assert.deepEqual(value('_captionReview[1].remaining'),[]);

  run(`_captionReview[1]={ok:true,gaps:[{...clock,reason:'source_changed',can_confirm_non_speech:false}],remaining:[clock]};calls=[];`);
  assert.match(run('captionReviewHtml(ST.queue[0])'),/Cần sửa lỗi nguồn/);
  await run('ackNonSpeechAll(true)');
  assert.equal(run('calls.length'),0);

  // A trimmed video plays original video time, but commits clip-local clocks.
  run(`ST.queue.push({id:77,review_dir:'cut-review',result_status:'REVIEW_REQUIRED'});
    JID=77; ST.selected=77;
    cutGap={start:10,end:15,reason:'future_local_diagnostic',issue_id:'cut-local',
      blocking:true,can_confirm_non_speech:true,play_start:0};
    _captionReview[77]={ok:true,review_dir:'cut-review',source_id:'cut-source',
      video_offset:120,gaps:[cutGap],remaining:[cutGap]};
    calls=[]; api=async(url,body)=>{calls.push({url,body});return {
      video_offset:120,source_id:'cut-source',gaps:[{...cutGap,blocking:false}],remaining:[]};};`);
  const cutHtml=run('captionReviewHtml(ST.queue[1])');
  assert.match(cutHtml,/jumpTo\(120,true\)/);
  assert.match(cutHtml,/00:02:10\.000 → 00:02:15\.000/);
  await run('ackNonSpeechAt(0)');
  assert.equal(run('calls[0].body.id'),77);
  assert.equal(run('calls[0].body.ranges[0].start'),10);
  assert.equal(run('calls[0].body.ranges[0].end'),15);
  assert.equal(run('calls[0].body.ranges[0].source_id'),'cut-source');
  assert.equal(run('calls[0].body.ranges[0].reason'),'future_local_diagnostic');
  assert.equal(run('_captionReview[1].gaps[0].can_confirm_non_speech'),false);
  console.log('Caption review UI: saved decisions, partial HTTP 409, empty resume, stale GET and duplicate clicks OK');
})().catch(e=>{console.error(e);process.exitCode=1});
