"use strict";
function translationRecoveryHtml(project){
  const report=project?.options?.last_translation_status;
  const warnings=translationWarningsHtml(project);
  if(report?.status!=="TRANSLATION_INCOMPLETE") return warnings;
  const ids=report.missing_cue_ids||[];
  const preview=ids.slice(0,8).join(", ")+(ids.length>8?", …":"");
  const exhausted=report.retry_exhausted===true;
  const browserFallback=CFG.translation?.browser_fallback_on_error===true;
  return `<div class="hint" role="status"><b>Đã giữ ${Number(report.completed_cues||0)} / ${Number(report.total_cues||0)} câu đạt.</b>
    <br>Còn ${ids.length} câu cần dịch${preview?` (ID ${esc(preview)})`:""}.
    ${exhausted&&!browserFallback?"Các cue này đã hết lượt tự động. Sửa lời Việt hoặc bấm Thử lại cue này cho từng câu.":"Bấm <b>Dịch tiếp các câu còn thiếu</b> để dùng lại các lô đã đạt, hoặc sửa các câu này trong bảng Sửa từng dòng."}
    ${browserFallback?"Gemini sẽ tự mở để xử lý câu còn lỗi khi API không dịch được.":""}
    Giọng đọc và xuất video chạy khi mọi câu có lời Việt và tỷ lệ câu cảnh báo nằm trong ngưỡng cấu hình.</div>
    ${exhausted&&!browserFallback?"":`<button class="btn pri" style="width:100%;text-align:center" onclick="run(['translate'])"
      ${ST.running?"disabled":""}>▶ Dịch tiếp các câu còn thiếu</button>`}${warnings}`;
}
function translationWarningsHtml(project){
  const report=project?.options?.last_translation_status||{}, missing=new Set(report.missing_cue_ids||[]);
  const entries=(project?.segments||[]).map((row,i)=>({row,i})).filter(x=>x.row.translation_warning||missing.has(x.i+1));
  const warnings=entries.filter(x=>x.row.translation_warning);
  if(!entries.length) return "";
  const total=Number(report.total_cues||(project?.segments||[]).length);
  const accepted=Number(report.accepted_cues??Math.max(0,Number(report.completed_cues??total)-warnings.length));
  const ids=warnings.slice(0,8).map(x=>x.i+1).join(", ")+(warnings.length>8?", …":"");
  const blocked=warnings.length/Math.max(1,total)>Number(CFG.translation?.semantic_error_threshold??.02)||!!report.missing_cue_ids?.length;
  return `<details open style="margin:10px 0"><summary><b>Cue cần xem lại: ${entries.length}</b></summary>
    <div class="hint" role="status">Đã dịch ${accepted}/${total}${warnings.length?`, ${warnings.length} cue cảnh báo (${esc(ids)})`:""}${blocked?"; cần sửa trước khi tiếp tục":", có thể tiếp tục"}.</div>
    <div class="hint">Sửa lời Việt rồi bấm Lưu; mốc gốc được giữ nguyên. Lời bạn sửa được giữ theo câu, không bị glossary máy ép lại tên.
    ${CFG.translation?.browser_fallback_on_error===true?"Chạy dịch tiếp sẽ tự mở Gemini cho câu còn lỗi khi API không dịch được.":"Chạy dịch tiếp sẽ không tự gọi API lại cho cue cảnh báo."}</div>
    <div style="max-height:360px;overflow:auto">${entries.map(({row,i})=>`<div class="lrow">
      <div class="lmeta"><b>Cue ${i+1}</b> · ${fmtms(row.start)} → ${fmtms(row.end)} <button class="btn sm" onclick="V_seek(${Number(row.start)||0})">▶ nghe</button></div>
      <div class="hint">${esc(row.translation_warning||"Chưa có bản dịch đạt; cần sửa hoặc thử lại riêng.")}</div><div class="lsrc">${esc(row.src||"")}</div>
      <input id="translationReview${i}" value="${esc(row.vi||"")}" ${ST.running?"disabled":""}>
      <button class="btn sm" ${ST.running?"disabled":""} onclick="saveTranslationReview(${i})">Lưu lời đã sửa</button>
      <button class="btn sm" ${ST.running||row.translation_edited||row.translation_author==="human"?"disabled":""} onclick="retryTranslationCue(${i})">Thử lại cue này</button>
    </div>`).join("")}</div>
    <button class="btn pri" ${ST.running||blocked?"disabled":""} onclick="continueTranslationWarnings()">Tiếp tục dù còn cảnh báo</button></details>`;
}
async function saveTranslationReview(i){
  const row=PR?.segments?.[i], input=document.getElementById(`translationReview${i}`);
  if(!row||!input) return;
  return commitTranslationReview(i,input.value);
}
async function commitTranslationReview(i,value){
  const project=PR, id=JID, row=project?.segments?.[i]; if(!row) return;
  const text=value.trim();
  if(!text) return toast("Lời Việt không được trống","warn");
  if(ST.running) return toast("Hãy dừng pipeline trước khi sửa lời Việt.","warn");
  _projectSaveInFlight++;
  try{
    await saveNow();
    const result=await api("/api/translation_review/edit",{id,cue_id:i+1,start:row.start,end:row.end,source:row.src,text_vi:text});
    row.vi=result.text_vi; row.translation_warning=""; row.translation_edited=true; row.translation_author="human";
    project.options=project.options||{};
    if(result.translation_status) project.options.last_translation_status=result.translation_status;
    delete project.options.last_tts_signature; delete project.options.last_sync_check;
    delete project.options.last_tts_pacing_status;
    if(PR!==project||JID!==id) return;
    await saveNow(); renderPanel(); renderLines(); draw(); toast("Đã lưu câu đã sửa; dựng lại giọng để áp dụng.");
  }catch(e){toast(e.message,"err");}
  finally{_projectSaveInFlight--;}
}
function setTranslationLine(i,value){
  return commitTranslationReview(i,value);
}
/* ======================= bảng bên phải ======================= */
const DUB_SUB_FONTS = [
  "Be Vietnam Pro", "Arial", "Segoe UI", "Roboto", "Tahoma", "Times New Roman",
  "Arial Black", "Arial Narrow", "Bahnschrift", "Calibri", "Calibri Light",
  "Cambria", "Consolas", "Georgia", "Palatino Linotype", "Trebuchet MS",
  "Verdana", "Segoe UI Light", "Segoe UI Semibold", "Segoe UI Black",
  "Segoe Print", "Segoe Script"
];
const DUB_SUB_COLORS = [
  ["#FFFFFF", "Trắng"], ["#F1F5F9", "Trắng khói"], ["#CBD5E1", "Xám sáng"],
  ["#64748B", "Xám"], ["#1E293B", "Xám đậm"], ["#000000", "Đen"],
  ["#FFF4CC", "Kem"], ["#FFFF00", "Vàng tươi"], ["#FFD700", "Vàng gold"],
  ["#F59E0B", "Hổ phách"], ["#FB923C", "Cam sáng"], ["#EA580C", "Cam đậm"],
  ["#FDA4AF", "Hồng nhạt"], ["#F472B6", "Hồng"], ["#EF4444", "Đỏ"],
  ["#BE123C", "Đỏ hồng"], ["#C4B5FD", "Tím nhạt"], ["#A855F7", "Tím"],
  ["#7DD3FC", "Xanh da trời"], ["#38BDF8", "Xanh sáng"], ["#2563EB", "Xanh dương"],
  ["#5EEAD4", "Xanh ngọc"], ["#86EFAC", "Xanh lá nhạt"], ["#22C55E", "Xanh lá"]
];
function setSubColor(value){
  let color=String(value||"").trim();
  if(!color.startsWith("#")) color="#"+color;
  if(/^#[0-9a-f]{3}$/i.test(color)) color="#"+[...color.slice(1)].map(c=>c+c).join("");
  if(!/^#[0-9a-f]{6}$/i.test(color)){
    toast("Mã màu chưa hợp lệ. Ví dụ: #FFD700", "err");
    renderPanel();
    return;
  }
  setSt("color",color.toUpperCase());
}
function setTab(t){
  TAB=t;
  if(t==="tts") loadVoices(false);
  if(t==="manual"){ loadManualVoices(false); loadNhacNen(false); }
  document.querySelectorAll("#tabs .tab-item, #tabs .btn").forEach(b=>
    b.classList.toggle("on",b.dataset.t===t));
  renderPanel();
}
const REVIEW_REASON={
  suspicious_chunk:"Đoạn nhận dạng rỗng dù máy nghe có tiếng",
  unresolved_speech_gap:"Lỗ tiếng chưa có phụ đề (≥ 1.2s)",
  invalid_source_clock:"Mốc thời gian nguồn sai",
  invalid_clock:"Mốc thời gian sai",
  missing_speech_marks:"Thiếu mốc lời nói",
  overlapping_clock:"Hai dòng chồng mốc",
  weak_fragment_alignment:"Khớp mảnh yếu",
  recognition_clock_failure:"Không xác định được mốc lời ở đoạn này",
  source_changed:"Video hoặc đoạn cắt đã thay đổi",
  review_state_corrupt:"Dữ liệu kiểm tra bị lỗi",
  review_artifact_missing:"Thiếu dữ liệu kiểm tra"
};
let _captionReview={};
let _captionReviewLoad=0;
let _captionReviewGeneration={};
let _captionReviewSaving={};
function invalidateCaptionReview(id){
  _captionReviewGeneration[id]=(_captionReviewGeneration[id]||0)+1;
  delete _captionReview[id];
  if(_captionReviewLoad===id) _captionReviewLoad=0;
}
function selectedQueueJob(){
  return (ST.queue||[]).find(j=>j.id===JID) || (ST.queue||[]).find(j=>j.id===ST.selected) || null;
}
function jobNeedsCaptionReview(job){
  return !!(job && (job.result_status==="REVIEW_REQUIRED" ||
    (job.status==="cần kiểm tra" && !!job.review_dir &&
     !["TTS_PACING_REQUIRED","SYNC_CHECK_FAILED","TRANSLATION_INCOMPLETE","complete_with_warnings"].includes(job.result_status))));
}
let _ttsPacingReview={job:null,query:"",page:0,open:-1};
const TTS_PACING_PAGE_SIZE=20;
function ttsPacingState(){
  if(_ttsPacingReview.job!==JID) _ttsPacingReview={job:JID,query:"",page:0,open:-1};
  return _ttsPacingReview;
}
function ttsPacingCueRows(clip,data){
  const start=(Number(clip.start)||0)+(Number(data.source_offset)||0);
  const end=(Number(clip.end)||0)+(Number(data.source_offset)||0);
  const spanStart=Number(data.source_offset)||0;
  const spanEnd=PR?.options?.trim_enabled && Number(PR.options.trim_end)>spanStart?
    Number(PR.options.trim_end):Number(PR?.picture_duration||PR?.duration)||Infinity;
  // A speech unit can contain several subtitle cues. Use its source clocks,
  // never the speech-unit index as a subtitle row ID.
  return (PR?.segments||[]).map((row,i)=>({row,i})).filter(({row})=>{
    const rs=Math.max(Number(row.start),spanStart), re=Math.min(Number(row.end),spanEnd);
    return rs>=start-.051 && re<=end+.051 && re>start && rs<end;
  });
}
function ttsPacingSearch(value){
  const state=ttsPacingState(); state.query=String(value||"").trim(); state.page=0; state.open=-1;
  renderPanel();
}
function ttsPacingPage(delta){
  const state=ttsPacingState(); state.page=Math.max(0,state.page+delta); state.open=-1; renderPanel();
}
function openTtsPacingClip(index){
  const state=ttsPacingState(); state.open=state.open===index?-1:index; renderPanel();
}
function openTtsPacingCue(i){
  const row=PR?.segments?.[i]; if(!row) return;
  setTab("sub"); V_seek(Number(row.start)+.001); renderLines();
}
function saveTtsPacingCue(i){
  const input=document.getElementById(`ttsPacingVi${i}`); if(!input) return;
  return commitTranslationReview(i,input.value);
}
function ttsOverflowHtml(){
  const job=selectedQueueJob()||{}, data=job.tts_overflow||{};
  const clips=Array.isArray(data.clips)?data.clips.filter(c=>c&&typeof c==="object"):[];
  if(!clips.length) return "";
  const state=ttsPacingState(), natural=data.natural_pacing===true||data.fit_full_text===true||PR?.options?.fit_full_text===true;
  const query=state.query.toLocaleLowerCase("vi"), offset=Number(data.source_offset)||0;
  const entries=clips.map((clip,index)=>({clip,index})).filter(({clip})=>{
    if(!query) return true;
    const queryRow=/^\d+$/.test(query)?PR?.segments?.[Number(query)-1]:null;
    if(queryRow){
      const spanEnd=PR?.options?.trim_enabled && Number(PR.options.trim_end)>offset?
        Number(PR.options.trim_end):Number(PR?.picture_duration||PR?.duration)||Infinity;
      const start=(Number(clip.start)||0)+offset,end=(Number(clip.end)||0)+offset;
      const rs=Math.max(Number(queryRow.start),offset),re=Math.min(Number(queryRow.end),spanEnd);
      return rs>=start-.051 && re<=end+.051 && re>start && rs<end;
    }
    const cueIds=Array.isArray(clip.cue_ids)?clip.cue_ids.join(" "):"";
    const value=[cueIds,clip.index,clip.text,fmtms((Number(clip.start)||0)+offset),
      fmtms((Number(clip.end)||0)+offset)].join(" ").toLocaleLowerCase("vi");
    return value.includes(query);
  });
  const pages=Math.max(1,Math.ceil(entries.length/TTS_PACING_PAGE_SIZE));
  state.page=Math.min(state.page,pages-1);
  const first=state.page*TTS_PACING_PAGE_SIZE;
  const rows=entries.slice(first,first+TTS_PACING_PAGE_SIZE).map(({clip:c,index})=>{
    const start=(Number(c.start)||0)+offset, end=(Number(c.end)||0)+offset;
    const cues=ttsPacingCueRows(c,data), ids=cues.map(({i})=>i+1);
    const edited=c.edited===true;
    const editor=state.open===index?`<div class="hint">${edited?"Lời đã đổi sau lần đo này. ":""}Sửa riêng các cue thuộc cụm; lời được lưu là bản người sửa. Dựng lại giọng để đo thời lượng mới.</div>
      ${cues.length?cues.map(({row,i})=>`<div class="lrow"><div class="lmeta"><b>Cue ${i+1}</b> · ${fmtms(row.start)} → ${fmtms(row.end)}
        <button class="btn sm" onclick="openTtsPacingCue(${i})">Vị trí phụ đề</button></div>
        <div class="lsrc">${esc(row.src||"")}</div>
        <textarea id="ttsPacingVi${i}" aria-label="Lời Việt cue ${i+1}" rows="2" style="width:100%;resize:vertical" ${ST.running?"disabled":""}>${esc(row.vi||"")}</textarea>
        <button class="btn sm" ${ST.running?"disabled":""} onclick="saveTtsPacingCue(${i})">Lưu lời đã sửa</button>
        ${row.translation_edited||row.translation_author==="human"?'<span class="stat">người sửa</span>':""}</div>`).join(""):
        '<div class="hint">Không tìm thấy cue khớp mốc trong phụ đề hiện tại. Dựng lại giọng để cập nhật báo cáo.</div>'}`:"";
    return `<div class="lrow" data-tts-overflow="${index}"><div class="lmeta"><b>Cụm ${c.index??index+1}</b> · ${fmtms(start)} → ${fmtms(end)}</div>
      <div class="hint">${ids.length?`Cue ${ids.join(", ")} · `:""}${natural?"thiếu":"cắt"} ${(Number(c.cut_s)||0).toFixed(2)}s${edited?" · lời đã đổi, cần đo lại":""}
      ${Number.isFinite(Number(c.natural_s))?` · bản đọc ${Number(c.natural_s).toFixed(2)}s`:""}</div>
      <div>${esc(c.text||"")}</div><div class="rowbtns">
        <button type="button" class="btn sm" onclick="jumpTo(${Math.max(0,start-1)},true)">▶ Nghe đoạn gốc</button>
        <button type="button" class="btn sm" onclick="openTtsPacingClip(${index})">${state.open===index?"Đóng":"Xem / sửa cue"}</button></div>${editor}</div>`;
  }).join("");
  return `<div class="hint"><b>${clips.length} ${natural?"câu chưa vừa thời gian":"clip bị cắt đuôi"}</b> — ${natural?`giữ đủ lời ở trần ${ttsRescueCeiling(PR?.options||{}).toFixed(2)}×; rà các cụm chưa vừa trước khi dựng lại giọng.`:"nghe trước khi chấp nhận mất lời."}
    File <b>tts_overflow.json</b> trong thư mục output.</div>
    <div class="hint">AI dịch sẽ rút gọn riêng các cụm chưa vừa, giữ nghĩa, mốc gốc và trần tốc độ ${ttsRescueCeiling(PR?.options||{}).toFixed(2)}×, rồi dựng và đo lại giọng. Lời người sửa được giữ lại. Có sử dụng API dịch.</div>
    <button class="btn pri" ${ST.running?"disabled":""} onclick="repairTtsPacing()">Tự rút gọn và dựng lại</button>
    <label>Tìm cue ID, mốc hoặc lời<input aria-label="Tìm cụm lời chưa vừa" value="${esc(state.query)}" onchange="ttsPacingSearch(this.value)"
      onkeydown="if(event.key==='Enter')ttsPacingSearch(this.value)"></label>
    <div class="rowbtns"><button class="btn sm" ${state.page===0?"disabled":""} onclick="ttsPacingPage(-1)">‹ Trước</button>
      <span class="stat">${entries.length?first+1:0}–${Math.min(first+TTS_PACING_PAGE_SIZE,entries.length)} / ${entries.length} · trang ${state.page+1}/${pages}</span>
      <button class="btn sm" ${state.page>=pages-1?"disabled":""} onclick="ttsPacingPage(1)">Sau ›</button></div>
    <div style="max-height:500px;overflow:auto">${rows||'<div class="hint">Không có cụm khớp tìm kiếm.</div>'}</div>
    <button class="btn pri" ${ST.running?"disabled":""} onclick="run(['tts'])">Dựng lại giọng sau khi sửa</button>`;
}
function jsPathArg(p){
  return esc(p||"").replace(/\\/g,"\\\\");
}
function reviewGapsFor(job){
  const cached=(job && _captionReview[job.id]) || {};
  const gaps=cached.gaps || (job && job.review_gaps) || [];
  return Array.isArray(gaps)?gaps:[];
}
function reviewAckedFor(job){
  const cached=(job && _captionReview[job.id]) || {};
  return Array.isArray(cached.acked)?cached.acked:[];
}
function gapIsAcked(g, acked, remaining){
  // Only the committed backend state grants permission to continue.
  if(Array.isArray(remaining)){
    if(g.issue_id) return !remaining.some(r=>r.issue_id===g.issue_id);
    return !remaining.some(r=>+r.start<+g.end && +r.end>+g.start);
  }
  if(typeof g.blocking==='boolean') return !g.blocking;
  const start=+g.start||0, end=+g.end||0, dur=Math.max(0.001,end-start);
  return (acked||[]).some(a=>{
    if(a.resolution && !["CONFIRMED_NOISE","CONFIRMED_EFFECT","IGNORED","RESOLVED"].includes(a.resolution)) return false;
    const lo=Math.max(start, +a.start||0), hi=Math.min(end, +a.end||0);
    return hi>lo && (hi-lo)/dur>=0.9;
  });
}
function applyCaptionReviewResponse(id, result){
  invalidateCaptionReview(id);
  if(result && Array.isArray(result.gaps)) _captionReview[id]=Object.assign({},result,{ok:true});
}
async function loadCaptionReview(id){
  if(!id || (_captionReview[id] && _captionReview[id].ok) || _captionReviewLoad===id) return;
  _captionReviewLoad=id;
  const generation=_captionReviewGeneration[id]||0;
  const reviewDir=((ST.queue||[]).find(j=>j.id===id)||{}).review_dir;
  try{
    const r=await api("/api/caption_review?id="+id);
    const current=(ST.queue||[]).find(j=>j.id===id);
    if(generation===(_captionReviewGeneration[id]||0) && current && current.review_dir===reviewDir && jobNeedsCaptionReview(current)){
      _captionReview[id]=Object.assign({ok:true}, r||{});
    }
  }catch(e){
    const current=(ST.queue||[]).find(j=>j.id===id);
    if(generation===(_captionReviewGeneration[id]||0) && current && current.review_dir===reviewDir && jobNeedsCaptionReview(current)){
      _captionReview[id]={ok:false, error:e.message, gaps:[]};
    }
  }finally{
    if(_captionReviewLoad===id && generation===(_captionReviewGeneration[id]||0)) _captionReviewLoad=0;
  }
  if(TAB==="asr" && JID===id) renderPanel();
}
async function ackNonSpeech(ranges, resume){
  const job=selectedQueueJob();
  if(!job || !jobNeedsCaptionReview(job)) return toast("Không có đoạn cần kiểm tra","warn");
  if(_captionReviewSaving[job.id]) return;
  if((!ranges || !ranges.length) && !resume) return toast("Chưa có mốc để xác nhận","warn");
  _captionReviewSaving[job.id]=true;
  if(TAB==="asr") renderPanel();
  try{
    const cached=_captionReview[job.id]||{};
    const r=await api("/api/caption_review/ack",{
      id:job.id,
      ranges:(ranges||[]).map(g=>({start:+g.start,end:+g.end,
        reason:g.reason||"unresolved_speech_gap",issue_id:g.issue_id,
        source_id:cached.source_id,resolution:"CONFIRMED_NOISE",
        note:"tạp âm / hiệu ứng, không phải thoại"})),
      continue_pipeline:!!resume
    });
    applyCaptionReviewResponse(job.id,r);
    if(r && r.started){
      toast("Đã xác nhận tạp âm. Tiếp tục dịch, không nhận dạng lại.","ok");
    }else if(r && (r.remaining||[]).length){
      toast("Đã ghi nhận. Còn "+r.remaining.length+" đoạn chưa xác nhận.","warn");
    }else{
      toast("Đã ghi nhận: không phải thoại.","ok");
    }
  }catch(e){
    // A 409 may follow a committed selection when another issue still blocks.
    // Show those saved decisions immediately, including on a partial resume.
    applyCaptionReviewResponse(job.id,e.payload);
    toast(e.message||String(e),"err");
  }finally{
    _captionReviewSaving[job.id]=false;
    try{await refresh();}catch(e){}
    if(TAB==="asr") renderPanel();
  }
}
function ackNonSpeechAt(i){
  const g=reviewGapsFor(selectedQueueJob())[i];
  if(!g) return;
  return ackNonSpeech([g], false);
}
async function ackNonSpeechAll(resume){
  const job=selectedQueueJob();
  if(!job) return;
  await loadCaptionReview(job.id);
  const gaps=reviewGapsFor(job);
  if(!gaps.length) return toast("Đang đọc danh sách đoạn…","warn");
  const cached=_captionReview[job.id]||{};
  const remaining=gaps.filter(g=>!gapIsAcked(g,reviewAckedFor(job),cached.remaining));
  if(remaining.some(g=>g.can_confirm_non_speech===false))
    return toast("Còn lỗi nguồn hoặc mốc thời gian cần sửa trước khi tiếp tục.","err");
  return ackNonSpeech(remaining, !!resume);
}
async function rerecognizeGap(i){
  const job=selectedQueueJob();
  const g=reviewGapsFor(job)[i];
  if(!job||!g) return toast("Không có đoạn cần nhận dạng lại","warn");
  try{
    await api("/api/caption_review/rerecognize",{
      id:job.id, start:+g.start, end:+g.end
    });
    invalidateCaptionReview(job.id);
    toast("Đang nhận dạng lại đoạn này (cắt nhỏ ~12s, không bịa chữ, không chạy cả phim).","ok");
    if(typeof refresh==="function") await refresh();
  }catch(e){
    toast(e.message||String(e),"err");
  }
}
function captionReviewHtml(job){
  if(!jobNeedsCaptionReview(job)) return "";
  const cached=_captionReview[job.id]||{};
  const dir=cached.review_dir||job.review_dir||"";
  const gaps=reviewGapsFor(job);
  const acked=reviewAckedFor(job);
  if(dir && !_captionReview[job.id]) loadCaptionReview(job.id);
  const remaining=gaps.filter(g=>!gapIsAcked(g,acked,cached.remaining));
  const busy=!!(ST.running||ST.busy||_captionReviewSaving[job.id]);
  const ready=!!cached.ok;
  const offset=Number.isFinite(+cached.video_offset)?Math.max(0,+cached.video_offset):0;
  const rows=gaps.map((g,i)=>{
    const start=+g.start||0, end=+g.end||0;
    const why=REVIEW_REASON[g.reason]||esc(g.reason||"cần kiểm tra");
    const done=gapIsAcked(g,acked,cached.remaining);
    const confirmable=g.can_confirm_non_speech!==false;
    const contextStart=Number.isFinite(+g.play_start)?+g.play_start:start-1.5;
    const play=offset+Math.max(0,contextStart);
    return `<div class="review-gap${done?" acked":""}">
      <button type="button" class="review-seek" onclick="jumpTo(${play},true)">
        <b>${fmtms(offset+start)} → ${fmtms(offset+end)}</b>
        <span>${why} · ${Math.max(0.1,end-start).toFixed(1)}s</span>
        <em>Tua &amp; nghe (kèm ngữ cảnh)</em>
      </button>
      <div class="review-gap-actions">
        <button type="button" class="btn sm pri" ${done||busy||!ready||!confirmable?"disabled":""}
          onclick="rerecognizeGap(${i})">Nhận dạng lại đoạn này</button>
        <button type="button" class="btn sm" ${done||busy||!ready||!confirmable?"disabled":""}
          onclick="ackNonSpeechAt(${i})">${done?"Đã áp dụng: không phải thoại":confirmable?"Không phải thoại":"Cần sửa lỗi nguồn"}</button>
      </div>
    </div>`;
  }).join("");
  const open=dir?`<button class="btn" style="width:100%;text-align:center"
      onclick="openOut('${jsPathArg(dir)}')">📂 Mở thư mục kiểm tra</button>`:"";
  const cont=gaps.length?`<button class="btn pri" style="width:100%;text-align:center;margin-top:8px"
      ${busy||!ready||remaining.some(g=>g.can_confirm_non_speech===false)?"disabled":""}
      onclick="ackNonSpeechAll(true)">${remaining.length?"Xác nhận các đoạn còn lại là tạp âm và tiếp tục dịch":"Tiếp tục dịch"}</button>`:"";
  return `<div class="review-card">
    <div class="sect">CẦN KIỂM TRA PHỤ ĐỀ TRUNG</div>
    <div class="hint">Nếu nghe thấy lời Trung lẫn nhạc/hiệu ứng, bấm <b>Nhận dạng lại đoạn này</b>
      (cắt nhỏ ~12s, không chạy cả phim, không bịa chữ).
      Chỉ bấm <b>Không phải thoại</b> khi chắc không có lời.
      Thoại Trung v2 kiểm tra lại bằng bằng chứng âm thanh, không yêu cầu phụ đề phủ kín khoảng nhạc hoặc im lặng.</div>
    ${open}
    <div class="review-gaps">${rows||'<div class="hint">Đang đọc danh sách đoạn…</div>'}</div>
    ${remaining.length?`<div class="hint">Còn <b>${remaining.length}</b> / ${gaps.length} đoạn chưa xác nhận.</div>`:`<div class="hint">Đã xác nhận hết đoạn tạp âm.</div>`}
    ${cont}
  </div>`;
}
function fld(label,html){return `<div class="fld"><label>${label}</label>${html}</div>`;}
function rng(label,val,unit,min,max,step,fn){
  return `<div class="rng"><div class="top"><span>${label}</span><b>${val}${unit||""}</b></div>
    <input type="range" min="${min}" max="${max}" step="${step||1}" value="${val}"
      oninput="${fn}"></div>`;
}
function renderManualPanel(P){
  const eng=MANUAL.engine||"edge", vs=VOICES[eng]||[];
  const voiceOpts=vs.length
    ? vs.map(v=>`<option value="${esc(v.id)}" ${MANUAL.voice===v.id?"selected":""}>${v.status==="ok"?"✓ ":v.status==="failed"?"✕ ":""}${esc(v.name)}</option>`).join("")
    : `<option value="${esc(MANUAL.voice||"")}">${MANUAL.voice?esc(MANUAL.voice):"(đang nạp danh sách giọng…)"}</option>`;
  const audioPath=MANUAL.audio_path||"";
  const outputPath=MANUAL.output_path||"";
  const busy=!!(ST.manual&&ST.manual.working);
  const selectedVideo=PR&&PR.video ? PR.video : "";
  P.innerHTML=`<div class="sect">TẠO ÂM THANH TỪ VĂN BẢN</div>
    ${fld("Nội dung truyện / văn bản",`<textarea id="manualText"
      placeholder="Dán hoặc viết nội dung cần đọc tại đây…"
      oninput="MANUAL.text=this.value;updateManualCharCount()">${esc(MANUAL.text||"")}</textarea>`)}
    <div class="rowbtns" style="align-items:center;margin-top:8px">
      <button class="btn" ${busy?"disabled":""} onclick="pickManualText()">
        T&#7843;i file v&#259;n b&#7843;n</button>
      <span id="manualCharCount" style="color:var(--muted);font-size:11px;white-space:nowrap">
        ${(MANUAL.text||"").length.toLocaleString("vi-VN")} k&#253; t&#7921;</span>
    </div>
    <div class="hint">H&#7895; tr&#7907; file <b>TXT, MD</b> (UTF-8/UTF-16), t&#7889;i &#273;a
      200.000 k&#253; t&#7921; m&#7895;i l&#7847;n t&#7841;o audio.</div>
    <div class="grid2">
      ${fld("Tên file",`<input value="${esc(MANUAL.name||"")}" placeholder="ví dụ: Chuyện ngắn số 1"
        oninput="MANUAL.name=this.value">`)}
      ${fld("Bộ giọng",`<select onchange="setManualEngine(this.value)">
        <option value="edge" ${eng==="edge"?"selected":""}>edge-tts</option>
        <option value="vieneu" ${eng==="vieneu"?"selected":""}>VieNeu-TTS (offline)</option>
        <option value="capcut" ${eng==="capcut"?"selected":""}>CapCut TTS</option>
      </select>`)}
    </div>
    ${fld(`Giọng đọc &nbsp;<span style="color:var(--accent)">${vs.length} giọng</span>`,
      `<select onchange="MANUAL.voice=this.value">${voiceOpts}</select>`)}
    <div style="height:7px"></div>
    ${eng==="edge"?rng("Cao độ giọng",parseInt(MANUAL.pitch||"0")," Hz",-200,200,10,
      "MANUAL.pitch=(this.value>=0?'+':'')+this.value+'Hz';this.previousElementSibling.querySelector('b').textContent=this.value+' Hz'"):""}
    ${rng("Tốc độ đọc",parseInt(MANUAL.rate||"0"),"%",-30,50,5,
      "MANUAL.rate=(this.value>0?'+':'')+this.value+'%';this.previousElementSibling.querySelector('b').textContent=this.value+'%'")}
    ${nutNgheThu("story")}
    <div class="hint">Nghe thử đọc một câu bằng đúng giọng/tốc độ đang chọn (có văn bản
      thì đọc chính đoạn đầu của bạn), khỏi phải tạo cả file mới biết giọng có hợp không.</div>
    <button class="btn pri" style="width:100%;text-align:center;margin-bottom:12px" ${busy?"disabled":""}
      onclick="createManualAudio()">▶ Tạo file MP3</button>
    <div class="hint" id="manualStatus"><b>${esc(MANUAL.status||"Sẵn sàng")}</b>
      ${MANUAL.error?`<br><span style="color:var(--red)">${esc(MANUAL.error)}</span>`:""}
      ${audioPath?`<br>${MANUAL.audio_duration?fmt(MANUAL.audio_duration)+" · ":""}${esc(audioPath)}`:""}</div>
    ${audioPath?`<audio controls preload="metadata" style="width:100%;margin-bottom:12px"
      src="/api/manual/audio?v=${_manualRev}"></audio>`:""}
    <div class="rowbtns">
      <button class="btn" onclick="pickManualAudio()">Chọn audio có sẵn</button>
      <button class="btn" ${audioPath?"":"disabled"} onclick="openManualFolder('audio')">Mở thư mục audio</button>
    </div>

    <div class="sect" style="margin-top:17px">NHẠC NỀN</div>
    <div class="hint">Nhạc chỉ lấy loại <b>CC0 / Public Domain</b> nên dùng thương mại thoải mái.
      Nguồn từng bài ghi trong <b>assets/nhac_nen/nguon.json</b>; muốn dùng nhạc riêng thì
      cứ chép file vào thư mục đó.</div>
    ${fld("Bài nhạc",`<select onchange="MANUAL.nhac_bai=this.value">
      <option value="">— tự chọn ngẫu nhiên trong kho —</option>
      ${NHAC_LIST.map(x=>`<option value="${esc(x.ten)}" ${MANUAL.nhac_bai===x.ten?"selected":""}
        >${esc(x.ten)}${x.giay_phep?" · "+esc(x.giay_phep):""}</option>`).join("")}
    </select>`)}
    <div class="rowbtns" style="margin-bottom:8px">
      <button class="btn" ${busy?"disabled":""} onclick="taiNhacNen()">Tải thêm nhạc CC0</button>
      <button class="btn" onclick="loadNhacNen(true)">Làm mới danh sách</button>
      <span style="color:var(--muted);font-size:11px;align-self:center">${NHAC_LIST.length} bài trong máy</span>
    </div>
    ${rng("Mức nhạc nền",MANUAL.nhac_db," dB",-50,-20,1,
      "MANUAL.nhac_db=+this.value;this.previousElementSibling.querySelector('b').textContent=this.value+' dB'")}
    <div class="hint">-40 chỉ đủ lấp khoảng lặng, -35 nghe rõ hơn chút. Trên -30 là bắt đầu tranh với giọng đọc.</div>
    <label style="display:flex;gap:7px;align-items:center;margin:8px 0">
      <input type="checkbox" ${MANUAL.nhac_duck?"checked":""}
        onchange="MANUAL.nhac_duck=this.checked">
      <span>Nhạc tự nhỏ lại khi có lời (ducking)</span></label>
    <button class="btn pri" style="width:100%;text-align:center;margin-bottom:10px"
      ${(!audioPath||busy)?"disabled":""} onclick="tronNhacNen()">▶ Trộn nhạc nền vào giọng đọc</button>
    ${MANUAL.nhac_ten?`<div class="hint">Đang dùng nhạc: <b>${esc(MANUAL.nhac_ten)}</b></div>`:""}

    <div class="sect" style="margin-top:17px">DỰNG VIDEO TỪ ẢNH</div>
    <div class="hint">Dùng khi không có sẵn video. Ảnh được chia đều theo độ dài giọng đọc nên
      video ra luôn vừa khít. Ảnh lệch tỉ lệ khung hình sẽ đặt giữa, hai bên lấp bằng chính
      ảnh đó làm nền mờ.</div>
    ${fld("Ảnh hoặc thư mục ảnh (mỗi dòng một mục)",`<textarea id="manualAnh" style="min-height:60px"
      placeholder="Ví dụ: E:\\anh\\truyen1"
      oninput="MANUAL.anh=this.value">${esc(MANUAL.anh||"")}</textarea>`)}
    <div class="rowbtns" style="margin-bottom:8px">
      <button class="btn" ${busy?"disabled":""} onclick="pickAnh()">Chọn thư mục ảnh</button>
      ${fld("Kiểu hình",`<select onchange="MANUAL.slide_kieu=this.value">
        <option value="chuyen_dong" ${MANUAL.slide_kieu==="chuyen_dong"?"selected":""}>Ảnh trôi và phóng chậm</option>
        <option value="tinh" ${MANUAL.slide_kieu==="tinh"?"selected":""}>Ảnh đứng yên (dựng nhanh)</option>
      </select>`)}
    </div>
    <button class="btn pri" style="width:100%;text-align:center;margin-bottom:12px"
      ${(!audioPath||busy)?"disabled":""} onclick="dungVideoTuAnh()">▶ Dựng video từ ảnh</button>

    <div class="sect" style="margin-top:17px">GHÉP AUDIO VÀO VIDEO</div>
    <div class="hint">Video đang chọn: <b>${selectedVideo?esc(selectedVideo):"chưa chọn"}</b><br>
      Khi ghép, ứng dụng vẫn áp dụng phần cắt video, vùng mờ, logo, phụ đề và mức âm nền gốc
      trong tab <b>Xuất file</b>. Audio ngắn hơn sẽ được chèn lặng ở cuối; audio dài hơn video sẽ bị cắt.</div>
    <button class="btn pri" style="width:100%;text-align:center;margin-bottom:10px"
      ${(!JID||!audioPath||busy)?"disabled":""} onclick="muxManualAudio()">▶ Ghép audio vào video đang chọn</button>
    ${outputPath?`<button class="btn" style="width:100%;text-align:center"
      onclick="openManualFolder('output')">Mở video đã ghép</button>`:""}`;
}
function renderPanel(){
  const P=document.getElementById("panel");
  if(TAB==="manual"){ renderManualPanel(P); return; }
  if(!PR){ P.innerHTML=`<div class="hint">Chọn một video để bắt đầu chỉnh.</div>`; return; }
  const st=PR.sub_style||{}, op=PR.options||{};

  if(TAB==="sub"){
    const box=st.box||{x:0,y:0,w:PR.w,h:60};
    const font=st.font||"Be Vietnam Pro";
    const fonts=DUB_SUB_FONTS.includes(font)?DUB_SUB_FONTS:[font,...DUB_SUB_FONTS];
    const color=/^#[0-9a-f]{6}$/i.test(st.color||"")?st.color.toUpperCase():"#FFFFFF";
    P.innerHTML=`<div class="sect">PHỤ ĐỀ TIẾNG VIỆT (LỚP 3)</div>
    <div class="grid2">
      ${fld("Font chữ",`<select aria-label="Font chữ phụ đề" onchange="setSt('font',this.value)">
        ${fonts.map(f=>`<option value="${esc(f)}" ${font===f?"selected":""}>${esc(f)}</option>`).join("")}</select>`)}
      ${fld("Cỡ chữ",`<input type="number" min="8" max="200" value="${st.size||30}"
        onchange="setSt('size',+this.value)">`)}
    </div>
    <div class="hint">Chọn font đã cài trên máy để xem trước và xuất video đúng kiểu chữ. Font chưa có sẽ được thay bằng font dự phòng.</div>
    ${fld("Màu chữ",`<div class="sub-color-palette">${DUB_SUB_COLORS.map(([c,name])=>
      `<button type="button" class="sub-color-swatch ${color===c?"on":""}" style="background:${c}"
        title="${name} · ${c}" aria-label="${name} ${c}" aria-pressed="${color===c}"
        onclick="setSubColor('${c}')"></button>`).join("")}</div>
      <div class="sub-custom-color">
        <input type="color" aria-label="Chọn màu chữ tuỳ ý" value="${color}" onchange="setSubColor(this.value)">
        <input type="text" aria-label="Mã HEX màu chữ" value="${color}" maxlength="7" spellcheck="false"
          placeholder="#FFD700" onchange="setSubColor(this.value)"
          onkeydown="if(event.key==='Enter'){this.blur()}">
        <span>Tuỳ chọn</span>
      </div>`)}
    <div style="margin-top:12px">
      ${fld("Viền / bóng",`<select onchange="setOutline(this.value)">
        <option value="2,1" ${st.outline==2?"selected":""}>Viền đen 2px + bóng</option>
        <option value="3,0" ${st.outline==3?"selected":""}>Viền đen 3px dày</option>
        <option value="1,0" ${st.outline==1?"selected":""}>Viền mảnh 1px</option>
        <option value="0,0" ${st.outline==0?"selected":""}>Không viền</option>
      </select>`)}
    </div>
    <div class="sect">VỊ TRÍ TRÊN KHUNG HÌNH</div>
    <div class="g9">${GRID.flat().map(g=>
      `<button class="${st.align===g?"on":""}" onclick="setSt('align','${g}')"></button>`).join("")}</div>
    ${rng("Vị trí ngang",Math.round(box.x+box.w/2)," px",0,PR.w,1,"setBoxCenter(+this.value,null)")}
    ${rng("Vị trí dọc",Math.round(box.y+box.h)," px",0,PR.h,1,"setBoxBottom(+this.value)")}
    <button class="btn" style="width:100%;text-align:center;margin-bottom:12px"
      onclick="resetSubBox()">Đưa về đáy giữa (mặc định)</button>
    <label class="chk2"><input type="checkbox" ${op.hardsub?"checked":""}
      onchange="setOpt('hardsub',this.checked)"> Ghi cứng phụ đề vào video</label>
    <label class="chk2"><input type="checkbox" ${op.export_srt?"checked":""}
      onchange="setOpt('export_srt',this.checked)"> Xuất kèm file .srt</label>
    <div id="lines"></div>`;
    renderLines();
  }

  else if(TAB==="blur"){
    const a=ACT&&ACT.kind==="rgn"?PR.regions[ACT.i]:null;
    P.innerHTML=`<div class="sect">LỚP 2 · CHE SUB GỐC / XOÁ LOGO</div>
    <div class="hint">Sub tiếng Trung <b>cháy cứng</b> trong hình (lớp 1) không xoá được,
      nên ta <b>phủ mờ</b> lên. Bấm <b>Tự dò sub cứng</b> để máy tự khoanh vùng,
      hoặc kéo–thả khung đỏ ngay trên video.</div>
    <div class="rowbtns">
      <button class="btn on" onclick="autoDetect()">✦ Tự dò</button>
      <button class="btn" onclick="addRegion('blur')">+ Vùng mờ</button>
      <button class="btn" onclick="addRegion('delogo')">+ Xoá logo</button>
    </div>
    ${(PR.regions||[]).length?"":`<div class="hint">Chưa có vùng nào.</div>`}
    ${(PR.regions||[]).map((r,i)=>`
      <div class="lrow ${ACT&&ACT.kind==='rgn'&&ACT.i===i?'cur':''}"
           onclick="ACT={kind:'rgn',i:${i}};draw();renderPanel()">
        <div class="lmeta"><span class="lid">${i+1}</span>
          ${r.type==="delogo"?"Xoá logo":"Làm mờ"} · ${r.w}×${r.h} @ (${r.x},${r.y})
          <span class="lplay" onclick="event.stopPropagation();PR.regions.splice(${i},1);ACT=null;save();draw();renderPanel()">xoá</span>
        </div>
        ${r.type==="delogo"?"":rng("Độ mờ",r.strength||20,"",4,60,1,
          `PR.regions[${i}].strength=+this.value;save();draw()`)}
        <div class="grid2" style="margin-top:7px">
          ${fld("Tu giay",`<input type="number" min="0" step="0.1" value="${r.start??""}"
            placeholder="0" onchange="setRgnAt(${i},'start',this.value)">`)}
          ${fld("Den giay",`<input type="number" min="0" step="0.1" value="${r.end??""}"
            placeholder="toan video" onchange="setRgnAt(${i},'end',this.value)">`)}
        </div>
        <div class="rowbtns" style="margin-top:7px">
          <button class="btn" onclick="event.stopPropagation();setRgnAt(${i},'start',V().currentTime)">Lay bat dau</button>
          <button class="btn" onclick="event.stopPropagation();setRgnAt(${i},'end',V().currentTime)">Lay ket thuc</button>
        </div>
      </div>`).join("")}
    ${a?`<div class="sect" style="margin-top:8px">TOẠ ĐỘ CHÍNH XÁC</div>
    <div class="grid2">
      ${fld("X",`<input type="number" value="${a.x}" onchange="setRgn('x',+this.value)">`)}
      ${fld("Y",`<input type="number" value="${a.y}" onchange="setRgn('y',+this.value)">`)}
      ${fld("Rộng",`<input type="number" value="${a.w}" onchange="setRgn('w',+this.value)">`)}
      ${fld("Cao",`<input type="number" value="${a.h}" onchange="setRgn('h',+this.value)">`)}
    </div>`:""}`;
  }

  else if(TAB==="logo"){
    const l=PR.logo;
    P.innerHTML=`<div class="sect">CHÈN LOGO CỦA BẠN</div>
    ${l?`${fld("Ảnh logo (.png nền trong)",`<input id="logopath" value="${esc(l.path||"")}"
        placeholder="chưa chọn ảnh" oninput="PR.logo.path=this.value;save();draw()">`)}
      <button class="btn" style="width:100%;text-align:center;margin:7px 0 4px"
        onclick="pickLogo()">📂 Chọn ảnh logo…</button>
      <div style="height:11px"></div>
      ${rng("Độ mờ",Math.round((l.opacity??1)*100),"%",5,100,1,
        "PR.logo.opacity=+this.value/100;save();draw()")}
      <div class="grid2">
        ${fld("X",`<input type="number" value="${l.x}" onchange="setLogoGeometry('x',+this.value)">`)}
        ${fld("Y",`<input type="number" value="${l.y}" onchange="setLogoGeometry('y',+this.value)">`)}
        ${fld("Rộng",`<input type="number" value="${l.w}" onchange="setLogoGeometry('w',+this.value)">`)}
        ${fld("Cao",`<input type="number" value="${l.h}" onchange="setLogoGeometry('h',+this.value)">`)}
      </div>
      <button class="btn danger" style="width:100%" onclick="PR.logo=null;ACT=null;save();draw();renderPanel()">Bỏ logo</button>`
    :`<div class="hint">Chưa chèn logo. Bấm nút dưới rồi kéo khung tím tới vị trí mong muốn.</div>
      <button class="btn" style="width:100%;text-align:center" onclick="addLogoBox()">▤ Chèn logo</button>`}`;
  }

  else if(TAB==="cut"){
    const b=trimBounds();
    P.innerHTML=`<div class="sect">CẮT VIDEO THEO ĐOẠN GIỮ</div>
    <label class="chk2"><input type="checkbox" ${b.on?"checked":""}
      onchange="setTrimEnabled(this.checked)"> Bật cắt theo đoạn đang chọn</label>
    <div class="grid2">
      ${fld("Giữ từ",`<input value="${fmt(b.start)}"
        placeholder="00:00:30" onchange="setTrimPoint('start',this.value)">`)}
      ${fld("Giữ đến",`<input value="${fmt(b.end)}"
        placeholder="hết video" onchange="setTrimPoint('end',this.value)">`)}
    </div>
    <div class="rowbtns">
      <button class="btn" onclick="setTrimFromNow('start')">Lấy đầu</button>
      <button class="btn" onclick="setTrimFromNow('end')">Lấy cuối</button>
    </div>
    <div class="rowbtns">
      <button class="btn" onclick="seekTrim('start')">Tới đầu</button>
      <button class="btn" onclick="seekTrim('end')">Tới cuối</button>
    </div>
    <div class="hint">Đoạn xuất: <b>${fmt(b.duration)}</b> / video gốc ${fmt(b.full)}.
      Có thể kéo hai tay nắm ở track <b>ĐOẠN GIỮ</b> bên dưới video.</div>
    <button class="btn" style="width:100%;text-align:center;margin-bottom:9px"
      onclick="trimFull()">Dùng toàn bộ video</button>
    <button class="btn pri" style="width:100%;text-align:center"
      onclick="runAll()">▶ Chạy đoạn đã chọn</button>`;
  }

  else if(TAB==="asr"){
    const job=selectedQueueJob()||{};
    const a=CFG.asr||{};
    P.innerHTML=`<div class="sect">NHẬN DẠNG PHỤ ĐỀ GỐC</div>
    ${fld("Bộ nhận dạng",`<select aria-label="Bộ nhận dạng" onchange="setAsrCfg('backend',this.value);renderPanel()">
      ${[["auto","Tự động thông minh (có sub cứng dùng OCR · không có dùng Thoại v2 giọng sạch)"],["dialogue","Thoại Trung/Nhật v2 · tách giọng sạch, lọc nhạc, tách lượt người nói"],["hardsub_ocr","Phụ đề cứng trên hình (OCR · cực chuẩn cho phim có sub Trung/Anh sẵn)"],["paraformer","Paraformer · bản cũ"],["faster-whisper","Whisper · đa ngôn ngữ"],["sensevoice","SenseVoice"],["whisperx","WhisperX"]].map(([id,label])=>`<option value="${id}" ${(a.backend||"dialogue")===id?"selected":""}>${label}</option>`).join("")}
    </select>`)}
    ${fld("Model cho Thoại Trung v2",`<select aria-label="Model cho Thoại Trung v2" onchange="setAsrCfg('dialogue_model',this.value);renderPanel()">
      <option value="qwen3" ${(a.dialogue_model||"qwen3")==="qwen3"?"selected":""}>Qwen3-ASR 1.7B + căn thời gian · chất lượng</option>
      <option value="paraformer" ${a.dialogue_model==="paraformer"?"selected":""}>Paraformer · nhẹ hơn cho CPU</option>
    </select>`)}
    ${fld("Thiết bị xử lý",`<select aria-label="Thiết bị xử lý" onchange="setAsrCfg('device',this.value)">
      ${[["auto","Tự chọn GPU / CPU"],["cuda","GPU NVIDIA"],["cpu","CPU"]].map(([id,label])=>`<option value="${id}" ${(a.device||"auto")===id?"selected":""}>${label}</option>`).join("")}
    </select>`)}
    ${((a.backend||"dialogue")==="dialogue"||a.backend==="auto")&&(a.dialogue_model||"qwen3")==="qwen3"?`
    ${fld("Tốc độ nhận dạng",`<select aria-label="Tốc độ nhận dạng" onchange="setAsrSpeed(this.value)">
      <option value="fast" ${a.visual_verify===false?"selected":""}>Nhanh · Qwen3 + căn thời gian, bỏ OCR</option>
      <option value="thorough" ${a.visual_verify!==false?"selected":""}>Kỹ · thêm đối chiếu chữ trên hình</option>
    </select>`)}
    ${fld("Số đoạn nhận dạng cùng lúc",`<select aria-label="Số đoạn nhận dạng cùng lúc" onchange="setAsrCfg('dialogue_batch_size',Number(this.value))">
      ${[[1,"1 · từng đoạn"],[2,"2 · ít VRAM"],[3,"3 · cân bằng"],[4,"4 · khuyên dùng GPU 12 GB"]].map(([id,label])=>`<option value="${id}" ${(a.dialogue_batch_size||4)===id?"selected":""}>${label}</option>`).join("")}
    </select>`)}
    <div class="hint">Qwen3 nhận dạng theo lô, tự giảm lô khi thiếu VRAM; cửa sổ khó được gom vào 1 lượt Whisper duy nhất. Chế độ Kỹ chạy OCR song song trên CPU. Áp dụng cho lần chạy tiếp theo.</div>`:""}
    ${fld("Ngôn ngữ gốc",`<select aria-label="Ngôn ngữ gốc" onchange="setAsrCfg('source_language',this.value)">
      ${[["zh","Tiếng Trung"],["auto","Tự nhận diện"],["en","Tiếng Anh"],["ja","Tiếng Nhật"],["ko","Tiếng Hàn"]].map(([id,label])=>`<option value="${id}" ${(a.source_language||"auto")===id?"selected":""}>${label}</option>`).join("")}
    </select>`)}
    <label class="chk2"><input type="checkbox" ${a.vocal_clean_asr!==false?"checked":""} onchange="setAsrCfg('vocal_clean_asr',this.checked)"> Tách giọng sạch bằng Demucs trước khi nghe (lọc BGM/nhạc cực sạch, tái dùng khi xuất)</label>
    <label class="chk2"><input type="checkbox" ${a.speaker_turn_split!==false?"checked":""} onchange="setAsrCfg('speaker_turn_split',this.checked)"> Tự tách câu khi đổi người nói (cao độ giọng F0, không gộp 2 nhân vật)</label>
    <label class="chk2"><input type="checkbox" ${a.include_singing?"checked":""} onchange="setAsrCfg('include_singing',this.checked)"> Lấy cả lời bài hát (Thoại Trung v2)</label>
    <label class="chk2"><input type="checkbox" ${a.visual_verify!==false?"checked":""} onchange="setAsrCfg('visual_verify',this.checked);renderPanel()"> Đối chiếu chữ trên video (Qwen3, phụ đề Trung ở dưới hình)</label>
    <label class="chk2"><input type="checkbox" ${a.reuse_existing?"checked":""} onchange="setAsrCfg('reuse_existing',this.checked)"> Dùng lại SRT cũ nếu có</label>
    <div class="hint">Thoại Trung v2 nhận dạng từng đoạn có ngữ cảnh, tự lưu tiến độ và kiểm tra lại đoạn khó. Giữ thoại có nhạc nền; mặc định bỏ nhạc và tiếng hát khi có bằng chứng rõ. Đối chiếu hình chỉ sửa câu gần khớp audio được đọc rõ trên nhiều khung hình. Tắt dùng lại SRT để nhận dạng bằng bản mới. Model tải một lần, chạy tại máy; Qwen3 nên dùng GPU.</div>
    <button class="btn pri" style="width:100%;text-align:center"
      onclick="run(['asr'])">${jobNeedsCaptionReview(job)?"▶ Chạy nhận dạng lại":"▶ Chạy nhận dạng"}</button>
    <div style="height:9px"></div>
    <div class="hint">Số dòng hiện có: <b>${segs().length}</b></div>
    ${jobNeedsCaptionReview(job)?`<details style="margin-top:14px"><summary style="cursor:pointer">Xem các đoạn cần kiểm tra của lần nhận dạng trước</summary>${captionReviewHtml(job)}</details>`:""}`;
  }

  else if(TAB==="tr"){
    const tr=CFG.translation||{};
    const provider=tr.provider||"custom_api";
    const providerFields = provider==="openrouter" ? `
      ${fld("OpenRouter API key",`<input type="password" autocomplete="off"
        value="${esc(tr.openrouter_api_key||"")}" placeholder="sk-or-v1-…"
        onchange="setTrCfg('openrouter_api_key',this.value)">`)}
      ${openrouterModelPicker("panel")}
      ${fld("Base URL",`<input value="${esc(tr.openrouter_base_url||"https://openrouter.ai/api/v1")}" onchange="setTrCfg('openrouter_base_url',this.value)">`)}
      ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" step="15" value="${Number(tr.openrouter_timeout||180)}" onchange="setTrCfg('openrouter_timeout',Math.max(30,+this.value||180))">`)}
      <button class="btn" onclick="testTrCfg()">Thử kết nối OpenRouter</button>`
    : provider==="custom_api" ? `
      <div class="grid2">
        ${fld("Custom / Local API key",`<input type="password" autocomplete="off"
          value="${esc(tr.custom_api_key||"")}" placeholder="sk-…"
          onchange="setTrCfg('custom_api_key',this.value)">`)}
        ${customApiModelPicker("panel")}
      </div>
      ${fld("Base URL (Local / Tunnel)",`<input value="${esc(tr.custom_api_base_url||"http://localhost:20128/v1")}" onchange="setTrCfg('custom_api_base_url',this.value)">`)}
      ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" step="15" value="${Number(tr.custom_api_timeout||180)}" onchange="setTrCfg('custom_api_timeout',Math.max(30,+this.value||180))">`)}
      <div class="hint">Tương thích mọi endpoint OpenAI (9router Local / Tunnel). Bấm <b>↻ Tải</b> để lấy danh sách model đang bật (vd: <b>ag/gemini-4-neon-medium</b>, <b>ag/gemini-4-hydrogen-high</b>).</div>
      <button class="btn" onclick="testTrCfg()">Thử kết nối Custom API</button>`
    : provider==="intern" ? `
      ${fld("Intern Discovery API key",`<input type="password" autocomplete="off"
        value="${esc(tr.intern_api_key||"")}" placeholder="sk-…"
        onchange="setTrCfg('intern_api_key',this.value)">`)}
      ${internModelPicker("panel")}
      ${fld("Base URL",`<input value="${esc(tr.intern_base_url||"https://discovery-api.intern-ai.org.cn/v1")}" onchange="setTrCfg('intern_base_url',this.value)">`)}
      ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" step="15" value="${Number(tr.intern_timeout||120)}" onchange="setTrCfg('intern_timeout',Math.max(30,+this.value||120))">`)}
      <button class="btn" onclick="testTrCfg()">Thử kết nối Intern Discovery</button>`
    : provider==="zai" ? `
      ${fld("Z.AI API key",`<input type="password" autocomplete="off"
        value="${esc(tr.zai_api_key||"")}" placeholder="key.xxxx"
        onchange="setTrCfg('zai_api_key',this.value)">`)}
      ${fld("Model miễn phí",`<select onchange="setTrCfg('zai_model',this.value)">
        <option value="glm-4.7-flash" ${(tr.zai_model||"glm-4.7-flash")==="glm-4.7-flash"?"selected":""}>GLM-4.7-Flash · Free (đã kiểm thử)</option>
        <option value="glm-4.5-flash" ${tr.zai_model==="glm-4.5-flash"?"selected":""}>GLM-4.5-Flash · Free, chậm hơn</option>
        <option value="glm-4.6v-flash" ${tr.zai_model==="glm-4.6v-flash"?"selected":""}>GLM-4.6V-Flash · vision, hay quá tải</option>
      </select>`)}
      ${fld("Base URL",`<input value="${esc(tr.zai_base_url||"https://api.z.ai/api/paas/v4")}" onchange="setTrCfg('zai_base_url',this.value)">`)}
      ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" step="15" value="${Number(tr.zai_timeout||120)}" onchange="setTrCfg('zai_timeout',Math.max(30,+this.value||120))">`)}
      <div class="hint">Z.AI official <b>/api/paas/v4/chat/completions</b>. GLM-4.7-Flash miễn phí, JSON dịch ổn hơn Qwen free trên Xkiro.</div>
      <button class="btn" onclick="testTrCfg()">Thử kết nối Z.AI</button>`
    : provider==="xkiro" ? `
      ${fld("Xkiro API key",`<input type="password" autocomplete="off"
        value="${esc(tr.xkiro_api_key||"")}" placeholder="sk-xt-…"
        onchange="setTrCfg('xkiro_api_key',this.value)">`)}
      ${xkiroModelPicker("panel")}
      ${fld("Base URL",`<input value="${esc(tr.xkiro_base_url||"https://api.xkiro.com/v1")}" onchange="setTrCfg('xkiro_base_url',this.value)">`)}
      ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" step="15" value="${Number(tr.xkiro_timeout||120)}" onchange="setTrCfg('xkiro_timeout',Math.max(30,+this.value||120))">`)}
      <button class="btn" onclick="testTrCfg()">Thử kết nối Xkiro</button>`
    : provider==="tokenharbor" ? `
      <div class="grid2">
        ${fld("TokenHarbor API key",`<input type="password" autocomplete="off"
          value="${esc(tr.tokenharbor_api_key||"")}" placeholder="thk_live_..."
          onchange="setTrCfg('tokenharbor_api_key',this.value)">`)}
        ${fld("Model",`<input value="${esc(tr.tokenharbor_model||"deepseek-v4-flash:free")}"
          onchange="setTrCfg('tokenharbor_model',this.value)">`)}
      </div>
      ${fld("Base URL",`<input value="${esc(tr.tokenharbor_base_url||"https://tokenharbor.ai/v1")}"
        onchange="setTrCfg('tokenharbor_base_url',this.value)">`)}
      ${fld("Timeout mỗi request",`<input type="number" min="30" step="15"
        value="${Number(tr.tokenharbor_timeout||120)}"
        onchange="setTrCfg('tokenharbor_timeout',Math.max(30,+this.value||120))">`)}
      <div class="hint">Token Harbor: OpenAI <b>/v1/chat/completions</b>, lỗi thì tự chuyển Anthropic <b>/v1/messages</b>. Model free <b>deepseek-v4-flash:free</b>.</div>`
    : provider==="zenmux" ? `
      <div class="grid2">
        ${fld("ZenMux API key",`<input type="password" autocomplete="off"
          value="${esc(tr.zenmux_api_key||"")}" placeholder="sk-mg-v1-..."
          onchange="setTrCfg('zenmux_api_key',this.value)">`)}
        ${fld("Model",`<input value="${esc(tr.zenmux_model||"z-ai/glm-4.7-flash-free")}"
          onchange="setTrCfg('zenmux_model',this.value)">`)}
      </div>
      ${fld("Base URL",`<input value="${esc(tr.zenmux_base_url||"https://zenmux.ai/api/v1")}"
        onchange="setTrCfg('zenmux_base_url',this.value)">`)}
      ${fld("Timeout mỗi request",`<input type="number" min="60" step="30"
        value="${Number(tr.zenmux_timeout||420)}"
        onchange="setTrCfg('zenmux_timeout',Math.max(60,+this.value||420))">`)}
      <div class="hint">ZenMux dùng chuẩn OpenAI-compatible. Model mặc định <b>z-ai/glm-4.7-flash-free</b>; khóa chỉ lưu cục bộ trong config.yaml.</div>`
    : provider==="nvidia" ? `<div class="hint">NVIDIA đang bật. Key và model chỉnh ở ô gắn sẵn phía trên.</div>`
    : provider==="tokenrouter" ? `
      <div class="grid2">
        ${fld("TokenRouter API key",`<input type="password" autocomplete="off"
          value="${esc(tr.tokenrouter_api_key||"")}" placeholder="tr_..."
          onchange="setTrCfg('tokenrouter_api_key',this.value)">`)}
        ${fld("Model",`<input value="${esc(tr.tokenrouter_model||"moonshotai/kimi-k3-free")}"
          onchange="setTrCfg('tokenrouter_model',this.value)">`)}
      </div>
      ${fld("Base URL",`<input value="${esc(tr.tokenrouter_base_url||"https://api.tokenrouter.com/v1")}"
        onchange="setTrCfg('tokenrouter_base_url',this.value)">`)}
      ${fld("Timeout mỗi request",`<input type="number" min="60" step="30"
        value="${Number(tr.tokenrouter_timeout||420)}"
        onchange="setTrCfg('tokenrouter_timeout',Math.max(60,+this.value||420))">`)}
      <div class="hint">TokenRouter dùng chuẩn OpenAI-compatible /v1/chat/completions. Mặc định là <b>moonshotai/kimi-k3-free</b>.</div>`
    : provider==="inferx" ? `
      <div class="grid2">
        ${fld("InferX API key",`<input type="password" autocomplete="off"
          value="${esc(tr.inferx_api_key||"")}" placeholder="ix_..."
          onchange="setTrCfg('inferx_api_key',this.value)">`)}
        ${fld("InferX model",`<input value="${esc(tr.inferx_model||"deepseek-v4-flash")}"
          onchange="setTrCfg('inferx_model',this.value)">`)}
      </div>
      ${fld("InferX Base URL",`<input value="${esc(tr.inferx_base_url||"https://model.inferx.net/endpoints/v1")}"
        onchange="setTrCfg('inferx_base_url',this.value)">`)}
      ${fld("Timeout mỗi request",`<input type="number" min="60" step="30"
        value="${Number(tr.inferx_timeout||420)}"
        onchange="setTrCfg('inferx_timeout',Math.max(60,+this.value||420))">`)}
      <div class="hint">InferX dùng endpoint OpenAI-compatible /chat/completions, model mặc định <b>deepseek-v4-flash</b>.</div>`
    : provider==="tokenrouter_gemini" ? `
      <div class="grid2">
        ${fld("TokenRouter Gemini key",`<input type="password" autocomplete="off"
          value="${esc(tr.tokenrouter_gemini_api_key||"")}" placeholder="sk-..."
          onchange="setTrCfg('tokenrouter_gemini_api_key',this.value)">`)}
        ${fld("Gemini model",`<input value="${esc(tr.tokenrouter_gemini_model||"google/gemini-3.6-flash")}"
          onchange="setTrCfg('tokenrouter_gemini_model',this.value)">`)}
      </div>
      ${fld("Gemini Base URL",`<input value="${esc(tr.tokenrouter_gemini_base_url||"https://api.tokenrouter.com/v1beta/models")}"
        onchange="setTrCfg('tokenrouter_gemini_base_url',this.value)">`)}
      ${fld("Timeout mỗi request",`<input type="number" min="60" step="30"
        value="${Number(tr.tokenrouter_gemini_timeout||420)}"
        onchange="setTrCfg('tokenrouter_gemini_timeout',Math.max(60,+this.value||420))">`)}
      <div class="hint">Dùng endpoint native Gemini của TokenRouter: /v1beta/models/google/gemini-3.6-flash:generateContent.</div>`
    : provider==="gemini" ? `
      <div class="grid2">
        ${fld("Gemini API key",`<input type="password" autocomplete="off"
          value="${esc(tr.gemini_api_key||"")}" placeholder="AIza..."
          onchange="setTrCfg('gemini_api_key',this.value)">`)}
        ${fld("Gemini model",`<input value="${esc(tr.gemini_model||"gemini-3.6-flash")}"
          onchange="setTrCfg('gemini_model',this.value)">`)}
      </div>`
    : `<div class="hint">Dùng Gemini qua trình duyệt Edge/Chrome đã đăng nhập, không cần API key.
      Hồ sơ trình duyệt dùng chung với kho ý tưởng nên <b>chat/tab mới</b> dễ rơi về dịch văn bản.
      App tự bấm <b>Chat mới</b>, gieo khóa <b>lồng tiếng phim</b>, và dán khóa đó vào mọi lô.
      Bản dịch cũ kiểu bài báo không tái sử dụng (cache v7) — xóa <b>*.vi.srt</b> nếu đang reuse.</div>`;

    P.innerHTML=`<div class="sect">DỊCH SANG TIẾNG VIỆT</div>
    ${translationRecoveryHtml(PR)}
    <div class="grid2">
      ${fld("Chế độ dịch (API)",`<select onchange="setTrCfg('provider',this.value,true)">
        <option value="custom_api" ${provider==="custom_api"?"selected":""}>Custom / Local API · Gemini 4 / Tunnel</option>
        <option value="openrouter" ${provider==="openrouter"?"selected":""}>OpenRouter · Gemma 4 / GLM 5.3 / Muse Ember</option>
        <option value="nvidia" ${provider==="nvidia"?"selected":""}>NVIDIA NIM · Qwen4 35B / Nemotron Ultra</option>
        <option value="intern" ${provider==="intern"?"selected":""}>Intern Discovery · DeepSeek V4.1 / GLM / Kimi</option>
        <option value="gemini" ${provider==="gemini"?"selected":""}>Google Gemini API</option>
        ${!["custom_api","openrouter","nvidia","intern","gemini"].includes(provider)?`<option value="${esc(provider)}" selected>${esc(provider)} (cũ)</option>`:""}
      </select>`)}
      ${fld("Số dòng mỗi lượt",tr.semantic_translation!==false ? `<input type="number" min="6" max="50" step="1"
        value="${Number(tr.semantic_batch_cues||30)}"
        onchange="setTrCfg('semantic_batch_cues',Math.min(50,Math.max(6,+this.value||30)))">`
        : `<input type="number" min="1" step="1" value="${Number(tr.chunk_size||80)}"
        onchange="setTrCfg('chunk_size',Math.max(1,+this.value||80))">`)}
      ${fld("Nhịp ký tự / giây",`<input type="number" min="0" step="1"
        value="${Number(tr.chars_per_sec??14)}"
        onchange="setTrCfg('chars_per_sec',Math.max(0,+this.value||0))">`)}
    </div>
    ${nvidiaReadyPanel("tr")}
    ${providerFields}
    <label class="chk2"><input type="checkbox" ${tr.api_fallback_on_error!==false?"checked":""}
      onchange="setTrCfg('api_fallback_on_error',this.checked)"> Tự cứu câu lỗi qua API dự phòng (không mở trình duyệt)</label>
    <div class="hint">Khi API chính có câu lỗi/cảnh báo, hệ thống tự chuyển riêng câu đó sang API dự phòng đã điền key (Intern / NVIDIA / OpenRouter / Gemini), hoàn toàn chạy ngầm không bật cửa sổ web.</div>
    <div class="grid2">
      ${fld("Luồng dịch song song",`<input type="number" min="1" max="16" value="${Number(tr.semantic_workers??4)}"
        onchange="setTrCfg('semantic_workers',Math.min(16,Math.max(1,+this.value||4)))">`)}
      ${fld("Lần sửa sau lượt đầu",`<input type="number" min="0" max="2" value="${Number(tr.semantic_repair_attempts??2)}"
        onchange="setTrCfg('semantic_repair_attempts',Math.min(2,Math.max(0,+this.value||0)))">`)}
      ${fld("Tổng lần thử mỗi cue",`<input type="number" min="1" max="100" value="${Number(tr.semantic_total_attempts??4)}"
        onchange="setTrCfg('semantic_total_attempts',Math.min(100,Math.max(1,+this.value||4)))">`)}
      ${fld("Lần thử mỗi lượt chạy",`<input type="number" min="1" max="3" value="${Number(tr.semantic_run_attempts??3)}"
        onchange="setTrCfg('semantic_run_attempts',Math.min(3,Math.max(1,+this.value||3)))">`)}
      ${fld("Chữ Hán lẻ còn sót",`<select onchange="setTrCfg('semantic_han_residue_mode',this.value)">
        <option value="han_viet" ${tr.semantic_han_residue_mode!=="remove"?"selected":""}>Đổi sang âm Hán Việt</option>
        <option value="remove" ${tr.semantic_han_residue_mode==="remove"?"selected":""}>Xóa và ghi cảnh báo</option></select>`)}
      ${fld("Ngưỡng cue lỗi (%)",`<input type="number" min="0" max="100" step="0.1" value="${Number(tr.semantic_error_threshold??.02)*100}"
        onchange="setTrCfg('semantic_error_threshold',Math.min(100,Math.max(0,+this.value||0))/100)">`)}
      ${fld("Lô lớn nhất",`<input type="number" min="6" max="50" value="${Number(tr.semantic_batch_max_cues??50)}"
        onchange="setTrCfg('semantic_batch_max_cues',Math.min(50,Math.max(6,+this.value||50)))">`)}
    </div>
    <label class="chk2"><input type="checkbox" ${tr.semantic_glossary_prepass!==false?"checked":""}
      onchange="setTrCfg('semantic_glossary_prepass',this.checked)"> Chốt glossary trước khi dịch</label>
    <div class="hint">API mặc định 4 luồng; tự giảm khi quá tải. Mỗi cue tự thử tối đa 3 lần/lượt và 4 lần tổng mặc định. Cue cảnh báo được giữ qua lần mở app; chỉ nút Thử lại cue này mới gọi API lại.</div>
    <div class="grid2">
      ${fld("Ép tên nam chính",`<input value="${esc(tr.male_lead_name||"")}"
        placeholder="để trống = không ép"
        onchange="setTrCfg('male_lead_name',this.value)">`)}
      ${fld("Ép tên nữ chính",`<input value="${esc(tr.female_lead_name||"")}"
        placeholder="để trống = không ép"
        onchange="setTrCfg('female_lead_name',this.value)">`)}
    </div>
    <label class="chk2"><input type="checkbox" ${tr.keep_source_timing!==false?"checked":""}
      onchange="setTrCfg('keep_source_timing',this.checked)"> Giữ mốc gốc trong dữ liệu dịch</label>
    <label class="chk2"><input type="checkbox" ${tr.sentence_captions!==false?"checked":""}
      onchange="setTrCfg('sentence_captions',this.checked)"> Ghép mảnh nối thành câu Việt ngắn hoàn chỉnh</label>
    <label class="chk2"><input type="checkbox" ${tr.semantic_fast_mode?"checked":""}
      onchange="setTrCfg('semantic_fast_mode',this.checked,true)"> Dịch nhanh · không thêm lượt AI rút gọn</label>
    <div class="hint">Chạy tiếp giữ mọi cue đã đạt. Với cue mới, yêu cầu lời gọn ngay trong lượt dịch; câu còn dài có thể cần chỉnh lời hoặc tăng tốc giọng.</div>
    <label class="chk2"><input type="checkbox" ${tr.semantic_fast_mode?"disabled":""} ${tr.shorten_long_lines!==false?"checked":""}
      onchange="setTrCfg('shorten_long_lines',this.checked)"> Rút gọn câu vượt nhịp đọc</label>
    ${tr.semantic_translation===false?`<label class="chk2"><input type="checkbox" ${tr.reuse_existing!==false?"checked":""}
      onchange="setTrCfg('reuse_existing',this.checked)"> Dùng lại bản dịch đã có</label>`:""}
    <div class="hint">Chạy dịch tiếp tục checkpoint của từng cue. Để xóa cache và glossary, dùng Dịch lại từ đầu bên dưới.</div>
    <div class="hint">Bật (mặc định): mỗi câu Việt <b>cùng start/end</b> với SRT Trung — không gộp nhiều câu Trung thành một câu Việt dài.
      Tắt thì app gộp mảnh ASR rồi chia lại sub Việt theo ý (câu Việt dài hơn miệng Trung).
      Sau khi dịch, app <b>chia lại chữ Việt trong đúng mốc</b> theo ngữ pháp (không cắt <b>tôi / đã...</b>), 环 bắn đích = <b>điểm</b>.</div>
    <div class="rowbtns">
      <button class="btn" onclick="testTrCfg()">Test API</button>
      <button class="btn" onclick="saveTrCfg(true)">Lưu cấu hình dịch</button>
    </div>
    <button class="btn pri" style="width:100%;text-align:center"
      ${ST.running?"disabled":""} onclick="run(['translate'])">▶ Chạy dịch · tiếp tục</button>
    <button class="btn" style="width:100%;text-align:center;margin-top:6px"
      ${ST.running?"disabled":""} onclick="resetTranslation()">Dịch lại toàn bộ…</button>
    <div style="height:9px"></div>
    <div class="hint">Đã dịch: <b>${segs().filter(s=>s.vi&&s.vi.trim()).length}</b>
      / ${segs().length} dòng</div>`;
  }

  else if(TAB==="tts"){
    const eng=op.engine||"edge";
    const speedLimit=ttsSpeedLimit(op);
    const vs=VOICES[eng]||[];
    const cur=op.narrator_voice||"";
    const opts=vs.length
      ? vs.map(v=>`<option value="${esc(v.id)}" ${cur===v.id?"selected":""}>${esc(v.name)}</option>`).join("")
      : `<option value="">(chưa lấy được danh sách giọng)</option>`;
    P.innerHTML=`<div class="sect">GIỌNG ĐỌC TIẾNG VIỆT</div>
    ${competitorVoicePresetsHtml("dub")}
    <div class="grid2">
      ${fld("Bộ giọng (engine)",`<select onchange="setEngine(this.value)">
        <option value="capcut" ${eng==="capcut"?"selected":""}>CapCut TTS (22 giọng đối thủ · miễn phí)</option>
        <option value="edge" ${eng==="edge"?"selected":""}>edge-tts (siêu nhanh · miễn phí)</option>
        <option value="fpt" ${eng==="fpt"?"selected":""}>FPT.AI TTS (Ban Mai · Minh Quang · Lê Minh)</option>
        <option value="elevenlabs" ${eng==="elevenlabs"?"selected":""}>ElevenLabs (Multilingual v2 · Pro / Clone)</option>
        <option value="vieneu" ${eng==="vieneu"?"selected":""}>VieNeu-TTS (offline local)</option>
      </select>`)}
      ${fld("Kiểu giọng",`<select onchange="setOpt('voice_mode',this.value)">
        <option value="gender" ${op.voice_mode==="gender"?"selected":""}>Tự nhận nam/nữ theo nhân vật</option>
        <option value="narrator" ${op.voice_mode==="narrator"?"selected":""}>1 giọng kể</option>
        <option value="alternate" ${op.voice_mode==="alternate"?"selected":""}>Nam/nữ luân phiên</option>
        <option value="per-speaker" ${op.voice_mode==="per-speaker"?"selected":""}>Mỗi nhân vật 1 giọng</option>
      </select>`)}
    </div>
    ${fld(`Giọng chính &nbsp;<span style="color:var(--accent)">${vs.length} giọng</span>`,
      `<select onchange="setOpt('narrator_voice',this.value)">${opts}</select>`)}
    ${voiceEqSelectHtml("dub")}
    <div style="height:8px"></div>
    <div class="rowbtns">
      <button class="btn" onclick="loadVoices(true)">⟳ Nạp lại danh sách giọng</button>
      ${eng==="fpt"||eng==="elevenlabs"?`<button class="btn" onclick="openSettings('voice')">🔑 Nhập API Key ${eng==="fpt"?"FPT.AI":"ElevenLabs"}</button>`:""}
      ${eng==="vieneu"?`<button class="btn on" onclick="prefetch()">⬇ Tải model về máy</button>`:""}
    </div>
    ${nutNgheThu("dub")}
    <label class="chk2"><input type="checkbox" ${op.fit_full_text===true?"checked":""}
      onchange="setFullTextMode(this.checked)"> Giữ nguyên lời và mốc · tự tăng tốc khi cần</label>
    <div class="hint">Lựa chọn này cũng được lưu làm mặc định cho video mới. Video đã lưu giữ lựa chọn riêng.</div>
    ${op.fit_full_text===true?`<div class="hint">Giữ nguyên bản dịch và đủ lời; ${ttsMeasuredPacing(op)?`ưu tiên trần thường ${speedLimit.toFixed(2)}×, cứu câu theo bậc tối đa ${ttsRescueCeiling(op).toFixed(2)}×; phụ đề xuất theo giọng, giữ mốc nguồn để chạy lại`:`giữ mốc phụ đề, chỉ tăng tốc đến trần ${speedLimit.toFixed(2)}×`}. Cụm vẫn không vừa sẽ được báo để rà lại, không cắt lời.</div>`:""}
    ${eng==="vieneu"&&!vs.length?`<div class="hint">Chưa thấy giọng nào. Model
      VieNeu-TTS chưa tải xong — bấm <b>Tải model về máy</b> (vài GB, chỉ một
      lần), hoặc chạy <b>tai_model.bat</b>. Trong lúc chờ vẫn dùng được
      <b>edge-tts</b>.</div>`:""}
    ${eng==="capcut"?`<div class="hint">CapCut TTS dùng API online, nhiều giọng hơn nhưng có thể bị queue/rate-limit.
      Nếu mạng hoặc CapCut lỗi, file <b>tts_loi.txt</b> sẽ ghi rõ dòng hỏng.</div>`:""}
    ${ttsOverflowHtml()}
    ${rng("Cao độ giọng (pitch)",parseInt(op.narrator_pitch||"0")," Hz",-200,200,10,
      "setOpt('narrator_pitch',(this.value>=0?'+':'')+this.value+'Hz')")}
    <div class="hint">Tăng <b>pitch</b> = giọng cao hơn (giọng trẻ, nữ). Giảm = giọng trầm hơn (giọng già, nam).
      Chỉ có hiệu lực với engine <b>edge-tts</b>.</div>
    ${rng("Tốc độ nói nền",parseInt(op.base_rate||"+0%"),"%",-30,50,5,
      "setOpt('base_rate',(this.value>0?'+':'')+this.value+'%')")}
    ${op.fit_full_text===true?"":`
      <label class="chk2"><input type="checkbox" ${op.natural_pacing!==false?"checked":""}
        onchange="setOpt('natural_pacing',this.checked)"> Đọc tự nhiên, giữ đủ lời</label>
      ${op.natural_pacing!==false?`<div class="hint">Ghép mảnh nối để đọc liền câu, tăng tốc thêm tối đa ${speedLimit.toFixed(2)}×. Dùng khoảng nghỉ phía sau; câu vẫn không vừa sẽ được báo để sửa.</div>`:""}`}
    ${rng("Trần tăng tốc chống đè",speedLimit.toFixed(2),"×",1,ttsSpeedCeiling(op),.05,
      "setTtsMaxSpeed(+this.value)")}
    <div class="hint">${ttsSpeedPolicyHint(op)} Lựa chọn được lưu cho video này và làm mặc định cho video mới.</div>
    ${rng("Khoảng nghỉ giữa câu",(op.min_gap||.08).toFixed(2)," s",0,.6,.01,
      "setOpt('min_gap',+this.value)")}
    ${rng("Được đọc quá cuối câu",(op.max_overhang_seconds??.75).toFixed(2)," s",0,2,.05,
      "setOpt('max_overhang_seconds',+this.value)")}
    <label class="chk2"><input type="checkbox" ${op.fit_full_text===true?"disabled":""} ${op.fit_full_text===true||op.lock_av!==false?"checked":""}
      onchange="PR.options.lock_av=this.checked;PR.options.sync_mode=this.checked?'strict':'cascade';save();renderPanel()"> Khóa cứng lời thoại với hình</label>
    <div class="hint">${ttsMeasuredPacing(op)?`Bám mốc gốc từng cụm; khi thiếu thời gian, được dịch sớm/trễ tối đa ${Number({...CFG.tts?.pacing,...op.pacing}.lock_av_tolerance??.15).toFixed(2)}s trong khoảng trống, không cộng dồn lệch.`:'Bật (mặc định): mỗi câu bắt đầu đúng timestamp gốc, không dồn lệch câu-này-kéo-câu-kia.'}
      Chương trình còn <b>khóa đồng hồ hình với tiếng</b>: lệch thấy sau ~1 phút rồi càng về sau càng nặng
      là hai đồng hồ chạy khác tốc độ (PTS hình ≠ audio), không phải một câu trượt. App đo tỉ lệ một lần,
      kéo mọi mốc thoại + track giọng xuyên suốt. Thiếu vài giây ở đuôi thì đệm im lặng, không kéo chậm cả phim.
      Track cũ: bấm <b>Dựng lại giọng đọc</b> (không cần nhận dạng/dịch)
      rồi <b>Xuất video</b> — hoặc chỉ Xuất nếu 3 đoạn mẫu đã nghe khớp.</div>
    ${dubSyncCheckHtml(op)}
    <button class="btn pri" style="width:100%;text-align:center"
      onclick="run(['tts'])">▶ Dựng giọng đọc</button>`;
  }

  else if(TAB==="export"){
    const legacyVol=op.keep_original_volume==null?null:+op.keep_original_volume;
    const origDb=op.keep_original_db!=null ? +op.keep_original_db
      : legacyVol!=null&&legacyVol>0 ? Math.round(20*Math.log10(legacyVol/10)) : -30;
    const origMuted=!!op.keep_original_muted ||
      (op.keep_original_db==null && (legacyVol==null || legacyVol<=0));
    P.innerHTML=`<div class="sect">XUẤT FILE</div>
    <label class="chk2"><input type="checkbox" ${op.use_gpu?"checked":""}
      onchange="setOpt('use_gpu',this.checked)"> Dùng GPU (NVENC) cho nhanh</label>
    <label class="chk2"><input type="checkbox" ${op.hardsub?"checked":""}
      onchange="setOpt('hardsub',this.checked)"> Ghi cứng phụ đề Việt</label>
    <label class="chk2"><input type="checkbox" ${op.render_chunked?"checked":""}
      onchange="setOpt('render_chunked',this.checked)"> Chia render rồi tự ghép lại</label>
    ${fld("Mỗi phần render",`<input type="number" min="10" step="10"
      value="${op.render_chunk_minutes||120}"
      onchange="setOpt('render_chunk_minutes',Math.max(10,+this.value||120))"> phút`)}
    <label class="chk2"><input type="checkbox" ${op.export_srt?"checked":""}
      onchange="setOpt('export_srt',this.checked)"> Xuất kèm .srt</label>
    <label class="chk2"><input type="checkbox" ${(op.auto_dub_thumbnail!==undefined?op.auto_dub_thumbnail:(CFG.dang_youtube||{}).auto_dub_thumbnail===true)?"checked":""}
      onchange="setOpt('auto_dub_thumbnail',this.checked);settingsSetYt('auto_dub_thumbnail',this.checked)"> Tự cắt cảnh trong phim làm thumbnail + tiêu đề</label>
    <div class="hint">Mặc định tắt; chạy hoàn toàn local (cắt cảnh phim + chèn chữ lớn), không mở trình duyệt.</div>
    <div style="height:8px"></div>
    <label class="chk2"><input type="checkbox" ${origMuted?"checked":""}
      onchange="setOriginalMuted(this.checked)"> Tắt hẳn âm thanh gốc</label>
    ${rng("Âm lượng nền gốc",Math.max(-60,Math.min(0,Math.round(origDb)))," dB",-60,0,1,
      "setOriginalDb(+this.value)")}
    <div class="hint"><b>-60 dB</b> = gần như im, <b>-40 dB</b> = rất nhỏ,
      <b>-30 dB</b> = nền nhỏ (khuyến nghị), <b>-20 dB</b> vẫn có thể nghe khá rõ,
      <b>0 dB</b> = giữ nguyên âm lượng gốc.</div>
    <div style="height:4px"></div>
    ${fld("Màu phim / Bộ lọc hình ảnh",`<select aria-label="Màu phim / Bộ lọc hình ảnh" onchange="setOpt('film_look',this.value)">
      ${[["none","Giữ nguyên hình gốc"],["vhs_1978","📼 Băng VHS / Phim Nhựa 1978 · Hồ Sơ Mật (Màu lạnh + Hạt + REC ● 1978)"],["vhs_1978_clean","🎞️ Phim Nhựa Cổ 1978 (Màu lạnh + Hạt nhiễu · không chữ REC)"],["noir_archive","🖤 Phim Đen Trắng Giải Mật 1960s (Tương phản cao + Hạt 16mm)"]].map(([id,label])=>`<option value="${id}" ${(op.film_look||"none")===id?"selected":""}>${label}</option>`).join("")}
    </select>`)}
    <div class="hint">Bộ lọc màu áp trước phụ đề nên chữ Việt vẫn sắc nét. Chọn <b>VHS 1978</b> để biến clip stock sạch bản quyền thành băng hồ sơ giải mật.</div>
    <div style="height:4px"></div>
    ${rng("Chất lượng (thấp = nét hơn)",op.crf||20,"",14,30,1,"setOpt('crf',+this.value)")}
    <div class="hint">Không có vùng phủ nào và tắt ghi cứng phụ đề →
      video được <b>copy nguyên luồng hình</b>, xuất gần như tức thì.
      Phim dài: 3 đoạn mẫu kiểm tra khớp &lt; 1 phút. Chỉ thay tiếng thường mất vài phút đến khoảng 10–20% thời lượng phim.
      Ghi cứng phụ đề/làm mờ có thể gần bằng cả tập — chỉ xuất khi 3 đoạn mẫu đã ổn.</div>
    ${dubSyncCheckHtml(op)}
    <button class="btn" style="width:100%;text-align:center;margin-bottom:9px"
      onclick="run(['sync_check'])">▶ Kiểm tra khớp hình (3 đoạn mẫu)</button>
    <button class="btn" style="width:100%;text-align:center;margin-bottom:9px"
      onclick="cleanupTemp()">Dọn file tạm (_tmp)</button>
    <div class="hint">Giữ audio ASR (<b>audio16k</b>) và checkpoint nhận dạng để không tách/nhận dạng lại cả phim. Chỉ xóa bản lồng tiếng tạm và đoạn render.</div>
    <button class="btn pri" style="width:100%;text-align:center"
      onclick="run(['render'])">▶ Xuất video</button>`;
  }
}
async function pickLogo(){
  if(!DESK()) return toast("Dán đường dẫn ảnh vào ô phía trên","warn");
  const p=await pywebview.api.pick_image();
  if(!p||p.error) return;
  PR.logo.path=p; save(); renderPanel(); draw();
  toast("Đã chọn logo","ok");
}
const VOICES={edge:[],vieneu:[],capcut:[],fpt:[],elevenlabs:[]};
const VOICE_RECS={analysis:null,items:[],cast:[],coverage:0,loading:false,engine:""};
let VOICE_LIBRARY_OPEN=false;
const VOICE_PRESETS_DATA={loaded:false,loading:false,presets:[],voice_eq:[]};
const VOICE_PRESET_CAT={story:"story",dub:"reup"};
async function loadVoicePresets(){
  if(VOICE_PRESETS_DATA.loaded||VOICE_PRESETS_DATA.loading) return;
  VOICE_PRESETS_DATA.loading=true;
  try{
    const r=await api("/api/voice_presets");
    if(r&&Array.isArray(r.presets)) VOICE_PRESETS_DATA.presets=r.presets;
    if(r&&Array.isArray(r.voice_eq)) VOICE_PRESETS_DATA.voice_eq=r.voice_eq;
    VOICE_PRESETS_DATA.loaded=true;
  }catch(_e){}
  finally{
    VOICE_PRESETS_DATA.loading=false;
    if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
    else if(MODE==="dub"&&TAB==="tts"&&typeof renderPanel==="function") renderPanel();
  }
}
function setVoicePresetCategory(scope,cat){
  VOICE_PRESET_CAT[scope]=cat;
  if(scope==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
  else if(typeof renderPanel==="function") renderPanel();
}
function voiceEqSelectHtml(scope){
  const list=VOICE_PRESETS_DATA.voice_eq.length?VOICE_PRESETS_DATA.voice_eq:[
    {id:"none",name:"Giữ nguyên giọng gốc"},
    {id:"truyen_ma",name:"👻 Radio Truyện Ma Đêm Khuya (Trầm · Vang Nhẹ)"},
    {id:"dem_khuya",name:"🌙 Kể Chuyện Đêm Khuya 45+ (Ấm Mượt · Dễ Ngủ)"},
    {id:"review_phim",name:"🎬 Review Phim / Reup (Trong Rõ · Nổi Giọng)"},
    {id:"studio",name:"🎙 MC Phòng Thu / Phóng Sự (Cân Bằng)"},
    {id:"ho_so_mat",name:"📁 Hồ Sơ Tuyệt Mật 1978 (Băng Ghi Âm · Phòng Kín Lạnh)"},
  ];
  const cur=scope==="dub"?((PR&&PR.options&&PR.options.voice_eq)||"none"):(MANUAL.voice_eq||"none");
  const handler=scope==="dub"
    ?"setOpt('voice_eq',this.value)"
    :"MANUAL.voice_eq=this.value";
  return fld("Hiệu ứng phòng thu (Voice EQ)",`<select onchange="${handler}">
    ${list.map(item=>`<option value="${esc(item.id)}" ${cur===item.id?"selected":""}>${esc(item.name)}</option>`).join("")}
  </select>`);
}
function competitorVoicePresetsHtml(scope){
  if(!VOICE_PRESETS_DATA.loaded&&!VOICE_PRESETS_DATA.loading) setTimeout(()=>loadVoicePresets(),0);
  const cat=VOICE_PRESET_CAT[scope]||(scope==="dub"?"reup":"story");
  const all=VOICE_PRESETS_DATA.presets||[];
  const items=cat==="all"?all:all.filter(p=>p.category===cat);
  const curEng=scope==="dub"?((PR&&PR.options&&PR.options.engine)||"edge"):(MANUAL.engine||"edge");
  const curVoice=scope==="dub"?((PR&&PR.options&&PR.options.narrator_voice)||""):(MANUAL.voice||"");
  const curEq=scope==="dub"?((PR&&PR.options&&PR.options.voice_eq)||"none"):(MANUAL.voice_eq||"none");
  return `<div class="vp-box">
    <div class="vp-head">
      <b>🔥 Giọng Hot Đối Thủ YouTube (chọn 1 bấm)</b>
      <div class="vp-tabs">
        <button type="button" class="btn sm ${cat==="story"?"on":""}" onclick="setVoicePresetCategory('${scope}','story')">👻 Kể chuyện / Ma</button>
        <button type="button" class="btn sm ${cat==="reup"?"on":""}" onclick="setVoicePresetCategory('${scope}','reup')">🎬 Review / Reup</button>
        <button type="button" class="btn sm ${cat==="all"?"on":""}" onclick="setVoicePresetCategory('${scope}','all')">Tất cả</button>
      </div>
    </div>
    ${items.length?`<div class="vp-grid">${items.map(p=>{
      const active=(curEng===p.engine&&curVoice===p.voice&&(curEq||"none")===(p.voice_eq||"none"));
      return `<div class="vp-card${active?" on":""}">
        <div class="vp-top"><span class="vp-badge">${esc(p.badge||"HOT")}</span>
          <span class="vp-eng">${esc(String(p.engine||"").toUpperCase())} · ${esc(p.rate||"+0%")}</span></div>
        <b class="vp-name">${esc(p.name)}</b>
        <small class="vp-comp">Đối thủ: ${esc(p.competitors||"")}</small>
        <small class="vp-desc">${esc(p.description||"")}</small>
        <div class="vp-acts">
          <button type="button" class="btn sm ${active?"pri":""}" onclick="applyCompetitorVoicePreset('${esc(p.id)}','${scope}',false)">${active?"✓ Đang dùng":"✓ Chọn giọng"}</button>
          <button type="button" class="btn sm" onclick="applyCompetitorVoicePreset('${esc(p.id)}','${scope}',true)">▶ Nghe thử</button>
        </div>
      </div>`;
    }).join("")}</div>`:`<div class="hint">Đang nạp bộ giọng đối thủ YouTube…</div>`}
  </div>`;
}
async function applyCompetitorVoicePreset(presetId,scope,playSample){
  const p=(VOICE_PRESETS_DATA.presets||[]).find(x=>x.id===presetId);
  if(!p) return;
  if(scope==="dub"){
    if(!PR||!PR.options) return toast("Hãy chọn một video trước khi áp giọng","warn");
    PR.options.engine=p.engine;
    PR.options.narrator_voice=p.voice;
    PR.options.narrator_pitch=p.pitch||"+0Hz";
    PR.options.base_rate=p.rate||"+0%";
    PR.options.voice_eq=p.voice_eq||"none";
    save();
    await loadVoices(false);
    renderPanel();
  }else{
    MANUAL.engine=p.engine;
    MANUAL.voice=p.voice;
    MANUAL.pitch=p.pitch||"+0Hz";
    MANUAL.rate=p.rate||"+0%";
    MANUAL.voice_eq=p.voice_eq||"none";
    await loadManualVoices(false);
    MANUAL.voice=p.voice;
    renderStoryPanel();
  }
  toast(`Đã áp giọng: ${p.name} (${p.rate}, EQ: ${p.voice_eq})`,"ok");
  if(playSample){
    ngheThuGiong(scope,{
      engine:p.engine, voice:p.voice, pitch:p.pitch||"+0Hz",
      rate:p.rate||"+0%", voice_eq:p.voice_eq||"none", text:p.sample||""
    });
  }
}
async function loadVoices(force){
  const eng=(PR&&PR.options&&PR.options.engine)||"edge";
  if(!force && VOICES[eng] && VOICES[eng].length) return;
  try{
    const r=await api("/api/voices?engine="+encodeURIComponent(eng));
    VOICES[eng]=r.voices||[];
    if(force) toast(`Có ${VOICES[eng].length} giọng cho ${eng}`, VOICES[eng].length?"ok":"warn");
  }catch(e){ if(force) toast(e.message,"err"); }
  if(TAB==="tts") renderPanel();
}
function setEngine(v){
  PR.options.engine=v;
  const vs=VOICES[v]||[];
  if(vs.length) PR.options.narrator_voice=vs[0].id;   // giọng cũ có thể không thuộc engine mới
  save(); renderPanel(); loadVoices(false);
}
async function loadManualVoices(force){
  const eng=MANUAL.engine||"edge";
  if(!force && VOICES[eng] && VOICES[eng].length){
    if(!VOICES[eng].some(v=>v.id===MANUAL.voice)) MANUAL.voice=VOICES[eng][0].id;
    return;
  }
  try{
    const r=await api("/api/voices?engine="+encodeURIComponent(eng));
    VOICES[eng]=r.voices||[];
    if(VOICES[eng].length && !VOICES[eng].some(v=>v.id===MANUAL.voice))
      MANUAL.voice=VOICES[eng][0].id;
    if(force) toast(`Có ${VOICES[eng].length} giọng cho ${eng}`,
                    VOICES[eng].length?"ok":"warn");
  }catch(e){ if(force) toast(e.message,"err"); }
  if(MODE==="story") renderStory();
}
function setManualEngine(v){
  MANUAL.engine=v;
  const vs=VOICES[v]||[];
  MANUAL.voice=vs.length?vs[0].id:"";
  rerenderMode(); loadManualVoices(false);
}
function voiceRecommendationHtml(eng,vs,busy){
  const a=VOICE_RECS.analysis, items=VOICE_RECS.engine===eng?VOICE_RECS.items:[];
  const summary=a?`<div class="hint" style="margin-top:7px"><b>Phân tích:</b>
    ${esc(a.genre_label||"đời thường")} · ${(a.word_count||0).toLocaleString("vi-VN")} từ
    · khoảng ${a.estimated_minutes||0} phút · ${a.dialogue_ratio||0}% đoạn đối thoại.</div>`:"";
  const cards=items.length?`<div style="display:grid;gap:6px;margin-top:7px">
    ${items.map((r,i)=>`<div style="border:1px solid var(--line);border-radius:7px;padding:7px">
      <div style="display:flex;gap:6px;align-items:center"><b style="flex:1">${i+1}. ${esc(r.name)}</b>
        <button class="btn sm" onclick="chooseRecommendedVoice(${i},false)">Chọn</button>
        <button class="btn sm" ${busy?"disabled":""} onclick="chooseRecommendedVoice(${i},true)">▶ Nghe</button></div>
      <div class="hint" style="margin-top:3px">${esc((r.reasons||[]).join(" · "))}</div>
    </div>`).join("")}</div>`:"";
  const cast=VOICE_RECS.engine===eng?VOICE_RECS.cast:[];
  const castHtml=cast.length?`<div style="margin-top:8px;border-top:1px solid var(--line);padding-top:7px">
    <div class="hint"><b>Dàn nhân vật tự chọn:</b> ${cast.length} giọng riêng · nhận diện chắc
      ${Number(VOICE_RECS.coverage||0).toFixed(1)}% lượt thoại.</div>
    <div style="display:grid;gap:5px;margin-top:6px">${cast.map(c=>`
      <div style="border:1px solid var(--line);border-radius:7px;padding:6px 7px">
        <div style="display:flex;align-items:center;gap:5px"><b style="flex:1">${esc(c.character||"")}</b>
          <span class="hint">${c.dialogue_lines||0} lượt</span>
          <button class="btn sm" ${busy?"disabled":""} onclick="previewCastVoice(${VOICE_RECS.cast.indexOf(c)})">▶ Nghe</button></div>
        <span style="color:var(--accent)">${esc(c.voice_name||c.voice_id||"")}</span>
        ${c.description?`<div class="hint" style="margin-top:2px">${esc(c.description)}</div>`:""}
      </div>`).join("")}</div></div>`:"";
  const library=VOICE_LIBRARY_OPEN?`<div style="max-height:210px;overflow:auto;display:grid;gap:4px;margin-top:7px">
    ${vs.map((v,i)=>`<button class="btn sm ${MANUAL.voice===v.id?"pri":""}"
      style="text-align:left;${v.status==="failed"?"opacity:.62":""}" ${busy?"disabled":""}
      title="${esc(v.status_error||"")}" onclick="previewVoiceAt(${i})">▶ ${v.status==="ok"?"✓ ":v.status==="failed"?"✕ ":""}${esc(v.name)}</button>`).join("")}
    ${vs.length?"":`<div class="hint">Đang nạp catalog giọng…</div>`}</div>`:"";
  return `<label style="display:flex;gap:7px;align-items:center;margin-top:7px">
      <input type="checkbox" ${STORY.auto_voice?"checked":""}
        onchange="STORY.auto_voice=this.checked;localStorage.setItem('advn_auto_voice',this.checked?'1':'0')">
      <span>Tự phân tích truyện và chọn giọng kể phù hợp</span></label>
    <label style="display:flex;gap:7px;align-items:center;margin-top:7px">
      <input type="checkbox" ${STORY.multi_voice?"checked":""}
        onchange="STORY.multi_voice=this.checked;localStorage.setItem('advn_multi_voice',this.checked?'1':'0');renderStoryPanel()">
      <span><b>Đa giọng:</b> mỗi nhân vật một giọng, lời dẫn giữ giọng kể</span></label>
    <div class="rowbtns" style="margin-top:7px">
      <button class="btn" ${busy||VOICE_RECS.loading?"disabled":""} onclick="analyseStoryVoice()">
        ${VOICE_RECS.loading?"Đang phân tích…":"✨ Phân tích & đề xuất giọng"}</button>
      <button class="btn" onclick="VOICE_LIBRARY_OPEN=!VOICE_LIBRARY_OPEN;renderStoryPanel()">
        🎧 ${VOICE_LIBRARY_OPEN?"Đóng":"Mở"} thư viện ${vs.length} giọng</button>
    </div>${summary}${cards}${castHtml}${library}`;
}
async function analyseStoryVoice(){
  const ta=document.getElementById("manualText");
  if(ta) MANUAL.text=ta.value;
  if(!String(MANUAL.text||"").trim()) return toast("Hãy nạp nội dung truyện trước","warn");
  VOICE_RECS.loading=true; renderStoryPanel();
  try{
    const r=await api("/api/story/voice_recommendations",{
      text:MANUAL.text,engine:MANUAL.engine||"capcut",voice:MANUAL.voice||"",
      txt_path:MANUAL.script_path||"",max_character_voices:8});
    VOICE_RECS.analysis=r.analysis||null;
    VOICE_RECS.items=r.recommendations||[];
    VOICE_RECS.cast=r.cast||[];
    VOICE_RECS.coverage=+r.assignment_coverage||0;
    VOICE_RECS.engine=r.engine||MANUAL.engine;
    toast(`Đã chọn giọng kể và ${VOICE_RECS.cast.length} giọng nhân vật`,"ok");
  }catch(e){ toast(e.message||String(e),"err"); }
  finally{ VOICE_RECS.loading=false; renderStoryPanel(); }
}
async function chooseRecommendedVoice(i,play){
  const r=VOICE_RECS.items[i]; if(!r) return;
  MANUAL.engine=r.engine||VOICE_RECS.engine||MANUAL.engine;
  await loadManualVoices(false);
  MANUAL.voice=r.id;
  renderStoryPanel();
  if(play) ngheThuGiong("story");
}
function previewVoiceAt(i){
  const vs=VOICES[MANUAL.engine||"edge"]||[], v=vs[i]; if(!v) return;
  MANUAL.voice=v.id; renderStoryPanel(); ngheThuGiong("story");
}
async function previewCastVoice(i){
  const c=VOICE_RECS.cast[i]; if(!c||!c.voice_id) return;
  const old=MANUAL.voice;
  MANUAL.voice=c.voice_id;
  try{ await ngheThuGiong("story"); }
  finally{ MANUAL.voice=old; }
}

/* ---------- nghe thử giọng ----------
   Đối tượng Audio giữ ở biến JS, KHÔNG đặt trong panel: panel bị vẽ lại mỗi
   khi trạng thái đổi (1,2 giây một lần), thẻ <audio> nằm trong đó sẽ bị xoá
   giữa lúc đang phát. */
let _NT_AUDIO=null, _NT_URL="", _NT_BUSY=false;
function ngheThuTrangThai(msg,mau){
  document.querySelectorAll(".nthu").forEach(el=>{
    el.textContent=msg||"";
    el.style.color=mau||"var(--muted)";
  });
}
function ngheThuDung(){
  if(_NT_AUDIO){ try{_NT_AUDIO.pause();}catch(e){} }
  if(_NT_URL){ URL.revokeObjectURL(_NT_URL); _NT_URL=""; }
  _NT_AUDIO=null;
}
async function ngheThuGiong(nguon,overrideOpts){
  if(_NT_BUSY) return;
  const dub=(nguon==="dub");
  const op=(PR&&PR.options)||{};
  const o=overrideOpts?Object.assign({engine:"capcut",voice:"",pitch:"+0Hz",rate:"+0%",voice_eq:"none",text:""},overrideOpts)
    :(dub
      ? {engine:op.engine||"edge", voice:op.narrator_voice||"",
         pitch:op.narrator_pitch||"+0Hz", rate:op.base_rate||"+0%",
         voice_eq:op.voice_eq||"none", text:""}
      : {engine:MANUAL.engine||"edge", voice:MANUAL.voice||"",
         pitch:MANUAL.pitch||"+0Hz", rate:MANUAL.rate||"+0%",
         voice_eq:MANUAL.voice_eq||"none",
         text:String(MANUAL.text||"").slice(0,400)});
  if(!o.voice) return toast("Chưa chọn giọng đọc","warn");
  ngheThuDung();
  _NT_BUSY=true;
  ngheThuTrangThai("Đang đọc thử… (vài giây)");
  try{
    const r=await fetch("/api/nghe_thu?"+new URLSearchParams(o).toString());
    if(!r.ok){
      let msg="Không tạo được bản nghe thử";
      try{ msg=(await r.json()).error||msg; }catch(e){}
      throw new Error(msg);
    }
    _NT_URL=URL.createObjectURL(await r.blob());
    _NT_AUDIO=new Audio(_NT_URL);
    _NT_AUDIO.onended=()=>ngheThuTrangThai(
      o.text?"Xong — đó là giọng đọc truyện của bạn":"Xong — bấm lại để nghe lần nữa");
    await _NT_AUDIO.play();
    ngheThuTrangThai("Đang phát…","var(--accent)");
  }catch(e){
    toast(e.message||String(e),"err");
    ngheThuTrangThai("");
  }finally{ _NT_BUSY=false; }
}
function nutNgheThu(nguon){
  return `<div class="rowbtns" style="align-items:center;margin:6px 0 4px">
    <button class="btn" onclick="ngheThuGiong('${nguon}')">🔊 Nghe giọng đang chọn</button>
    <button class="btn sm" style="flex:0 0 auto" title="Dừng phát"
      onclick="ngheThuDung();ngheThuTrangThai('')">■</button></div>
  <div class="nthu" style="font-size:11px;color:var(--muted);margin:0 0 8px"></div>`;
}
function updateManualCharCount(){
  const n=(MANUAL.text||"").length;
  const out=document.getElementById("manualCharCount");
  if(out){
    out.textContent=n.toLocaleString("vi-VN")+" k\u00fd t\u1ef1";
    out.style.color=n>200000?"var(--red)":"var(--muted)";
  }
}
function applyManualTextFile(file){
  const text=String((file&&file.text)||"").replace(/^\uFEFF/,"");
  if(!text.trim()) return toast("File v\u0103n b\u1ea3n \u0111ang tr\u1ed1ng","warn");
  if(text.length>200000)
    return toast("V\u0103n b\u1ea3n v\u01b0\u1ee3t qu\u00e1 200.000 k\u00fd t\u1ef1; h\u00e3y chia th\u00e0nh nhi\u1ec1u file","warn");
  MANUAL.text=text;
  if(!String(MANUAL.name||"").trim() && file.name) MANUAL.name=file.name;
  MANUAL.status=`\u0110\u00e3 n\u1ea1p ${file.filename||"file v\u0103n b\u1ea3n"} \u00b7 ${text.length.toLocaleString("vi-VN")} k\u00fd t\u1ef1`;
  MANUAL.error="";
  rerenderMode();
  toast("\u0110\u00e3 n\u1ea1p n\u1ed9i dung t\u1eeb file","ok");
}
async function pickManualText(){
  if(DESK()){
    try{
      const r=await pywebview.api.pick_text();
      if(!r) return;
      if(r.error) return toast(r.error,"err");
      applyManualTextFile(r);
    }catch(e){ toast(e.message||String(e),"err"); }
    return;
  }

  const input=document.createElement("input");
  input.type="file";
  input.accept=".txt,.md,text/plain,text/markdown";
  input.onchange=async()=>{
    const f=input.files&&input.files[0];
    if(!f) return;
    if(f.size>10*1024*1024) return toast("File v\u0103n b\u1ea3n qu\u00e1 l\u1edbn (t\u1ed1i \u0111a 10 MB)","warn");
    try{
      const text=await f.text();
      applyManualTextFile({text,name:f.name.replace(/\.[^.]+$/,""),filename:f.name});
    }catch(e){ toast("Kh\u00f4ng \u0111\u1ecdc \u0111\u01b0\u1ee3c file v\u0103n b\u1ea3n","err"); }
  };
  input.click();
}
async function createManualAudio(){
  const ta=document.getElementById("manualText");
  if(ta) MANUAL.text=ta.value;
  if(!MANUAL.text.trim()) return toast("Hãy nhập văn bản cần đọc","warn");
  try{
    await api("/api/manual/tts",{
      text:MANUAL.text,name:MANUAL.name,engine:MANUAL.engine,
      voice:MANUAL.voice,pitch:MANUAL.pitch,rate:MANUAL.rate,
      voice_eq:MANUAL.voice_eq||"none",
      txt_path:MANUAL.script_path||"",
      voice_auto:STORY.auto_voice,multi_voice:STORY.multi_voice,
      max_character_voices:8
    });
    ST.manual={...(ST.manual||{}),working:true};
    MANUAL.status="Đang tổng hợp giọng…"; MANUAL.error="";
    rerenderMode(); toast("Đã bắt đầu tạo file MP3","ok");
  }catch(e){ toast(e.message,"err"); }
}
async function pickManualAudio(){
  let path="";
  if(DESK()){
    const r=await pywebview.api.pick_audio();
    if(r&&r.error) return toast(r.error,"err");
    path=Array.isArray(r)?(r[0]||""):(r||"");
  }else{
    path=prompt("Dán đường dẫn file MP3/WAV/M4A:")||"";
  }
  if(!path) return;
  try{
    const r=await api("/api/manual/use_audio",{path});
    MANUAL.audio_path=r.path||path;
    MANUAL.audio_duration=+r.duration||0;
    MANUAL.output_path="";
    MANUAL.status="Đã chọn audio có sẵn";
    rerenderMode(); toast("Đã chọn file âm thanh","ok");
  }catch(e){ toast(e.message,"err"); }
}
async function muxManualAudio(){
  if(!JID||!PR) return toast("Hãy chọn video cần ghép","warn");
  if(!MANUAL.audio_path) return toast("Hãy tạo hoặc chọn audio trước","warn");
  try{
    await saveNow();
    await api("/api/manual/mux",{id:JID,audio_path:MANUAL.audio_path});
    ST.manual={...(ST.manual||{}),working:true};
    MANUAL.status="Đang xuất video…"; MANUAL.error="";
    rerenderMode(); toast("Đã bắt đầu ghép audio vào video","ok");
  }catch(e){ toast(e.message,"err"); }
}
async function loadNhacNen(thongBao){
  try{
    const r=await fetch("/api/nhac_nen").then(x=>x.json());
    if(r.error) throw new Error(r.error);
    NHAC_LIST=r.bai||[];
    rerenderMode();
    if(thongBao) toast(`Kho nhạc có ${NHAC_LIST.length} bài`,"ok");
  }catch(e){ if(thongBao) toast(e.message||String(e),"err"); }
}
async function taiNhacNen(){
  try{
    await api("/api/nhac_nen/tai",{so_bai:(NHAC_LIST.length||0)+3});
    toast("Đang tìm và tải nhạc CC0… xem thanh tiến độ dưới cùng","ok");
    setTimeout(()=>loadNhacNen(true),9000);
  }catch(e){ toast(e.message,"err"); }
}
async function tronNhacNen(){
  if(!MANUAL.audio_path) return toast("Hãy tạo giọng đọc trước","warn");
  try{
    await api("/api/manual/nhac_nen",{
      audio_path:MANUAL.audio_path,bai:MANUAL.nhac_bai,
      muc_db:MANUAL.nhac_db,duck:MANUAL.nhac_duck
    });
    ST.manual={...(ST.manual||{}),working:true};
    MANUAL.status="Đang trộn nhạc nền…"; MANUAL.error="";
    rerenderMode(); toast("Đã bắt đầu trộn nhạc nền","ok");
  }catch(e){ toast(e.message,"err"); }
}
async function pickAnh(){
  let path="";
  if(DESK()){
    try{
      const r=await pywebview.api.pick_folder();
      if(r&&r.error) return toast(r.error,"err");
      path=Array.isArray(r)?(r[0]||""):(r||"");
    }catch(e){ return toast(e.message||String(e),"err"); }
  }else{
    path=prompt("Dán đường dẫn thư mục chứa ảnh:")||"";
  }
  if(!path) return;
  MANUAL.anh=(MANUAL.anh?MANUAL.anh.replace(/\s+$/,"")+"\n":"")+path;
  renderPanel();
}
async function dungVideoTuAnh(){
  const ta=document.getElementById("manualAnh");
  if(ta) MANUAL.anh=ta.value;
  const list=String(MANUAL.anh||"").split(/[\r\n]+/).map(s=>s.trim()).filter(Boolean);
  if(!list.length) return toast("Hãy chọn ảnh hoặc thư mục ảnh","warn");
  if(!MANUAL.audio_path) return toast("Hãy tạo giọng đọc trước","warn");
  try{
    await api("/api/manual/slideshow",{
      audio_path:MANUAL.audio_path,anh:list,
      kieu:MANUAL.slide_kieu,name:MANUAL.name
    });
    ST.manual={...(ST.manual||{}),working:true};
    MANUAL.status="Đang dựng video từ ảnh…"; MANUAL.error="";
    rerenderMode(); toast("Đã bắt đầu dựng video từ ảnh","ok");
  }catch(e){ toast(e.message,"err"); }
}
async function openManualFolder(kind){
  const path=kind==="output"?MANUAL.output_path:MANUAL.audio_path;
  if(!path) return;
  await openOut(path);
}
async function prefetch(){
  try{ await api("/api/prefetch",{}); toast("Đang tải model về máy… xem thanh tiến độ dưới cùng"); }
  catch(e){ toast(e.message,"err"); }
}
async function cleanupTemp(){
  try{
    const r=await api("/api/cleanup_temp",{});
    const gb=((r.bytes||0)/1073741824).toFixed(2);
    const free=((r.free||0)/1073741824).toFixed(2);
    toast(`Đã dọn ${r.files||0} file tạm, giải phóng ${gb} GB. Còn trống ${free} GB.`,"ok");
  }catch(e){ toast(e.message,"err"); }
}
function setSt(k,v){ PR.sub_style[k]=v; save(); draw(); renderPanel(); }
function setOutline(v){
  const [o,s]=v.split(",").map(Number);
  PR.sub_style.outline=o; PR.sub_style.shadow=s; save(); draw(); renderPanel();
}
function setOpt(k,v){ PR.options[k]=v; save(); renderPanel(); }
const TTS_MAX_SPEED=1.4;
function ttsMeasuredPacing(op={}){
  return (op.measured_tts_budget??CFG.tts?.measured_tts_budget)===true;
}
function ttsPacingPolicy(op={}){
  const policy={...CFG.tts?.pacing,...op.pacing};
  const nominal=Number(policy.speed_cap??1.25), soft=Number(policy.speed_soft_max??1.35);
  return {nominal:Number.isFinite(nominal)&&nominal>=1?nominal:1.25,
    soft:Number.isFinite(soft)&&soft>=1?soft:1.35};
}
function ttsSpeedCeiling(op={}){
  return ttsMeasuredPacing(op)?ttsPacingPolicy(op).soft:TTS_MAX_SPEED;
}
function ttsDefaultSpeed(op={}){
  return ttsMeasuredPacing(op)?Math.min(ttsPacingPolicy(op).nominal,ttsSpeedCeiling(op)):TTS_MAX_SPEED;
}
function boundedTtsSpeed(value,op=PR?.options||{},legacy=false){
  const speed=Number(value);
  const maximum=ttsSpeedCeiling(op), fallback=ttsDefaultSpeed(op);
  // Older GUI ceilings such as 1.40x select the measured default, as the server does.
  if(legacy&&ttsMeasuredPacing(op)&&Number.isFinite(speed)&&speed>maximum) return fallback;
  return Math.min(maximum,Math.max(1,Number.isFinite(speed)?speed:fallback));
}
function ttsSpeedLimit(op={}){
  const maximum=op.max_speed??CFG.tts?.max_speed??ttsDefaultSpeed(op);
  const natural=op.natural_max_speed??CFG.tts?.natural_max_speed??ttsDefaultSpeed(op);
  const full=(op.fit_full_text??CFG.tts?.fit_full_text)===true;
  const flowing=(op.natural_pacing??CFG.tts?.natural_pacing)!==false;
  if(full||!flowing) return boundedTtsSpeed(maximum,op,true);
  if(ttsMeasuredPacing(op)){
    const number=value=>Number.isFinite(Number(value))?Number(value):ttsDefaultSpeed(op);
    return boundedTtsSpeed(Math.min(number(maximum),number(natural)),op,true);
  }
  return Math.min(boundedTtsSpeed(maximum,op,true),boundedTtsSpeed(natural,op,true));
}
function ttsSpeedPolicyHint(op={}){
  if(!ttsMeasuredPacing(op)) return 'Trần tối đa 1.40×, áp dụng cả khi giữ nguyên lời và mốc.';
  return `Nhịp đọc có đo: trần thường ${ttsSpeedLimit(op).toFixed(2)}×; trần cứu câu ${ttsRescueCeiling(op).toFixed(2)}×. Ưu tiên dịch mốc nhỏ trước khi dùng tốc độ cứu cao hơn; giữ đủ lời.`;
}
function ttsRescueCeiling(op={}){
  const nominal=ttsSpeedLimit(op);
  if(!ttsMeasuredPacing(op)) return nominal;
  const policy=ttsPacingPolicy(op);
  return nominal<policy.nominal?nominal:policy.soft;
}
let _ttsModeSave=Promise.resolve();
function saveTtsDefaults(updates){
  _ttsModeSave=_ttsModeSave.then(async()=>{
    try{
      const saved=await api('/api/config',{tts:updates});
      CFG.tts={...CFG.tts,...saved.tts};
    }catch(e){
      toast('Đã chọn cho video này; chưa lưu được mặc định video mới: '+e.message,'warn');
    }
  });
  return _ttsModeSave;
}
function clearTtsOptionResults(op){
  delete op.last_tts_signature;
  delete op.last_sync_check;
  delete op.last_tts_pacing_status;
}
function setFullTextMode(enabled){
  if(PR.options.fit_full_text!==enabled) clearTtsOptionResults(PR.options);
  setOpt('fit_full_text',enabled);
  return saveTtsDefaults({fit_full_text:enabled});
}
function setTtsMaxSpeed(value){
  const speed=boundedTtsSpeed(value);
  if(PR.options.max_speed!==speed||PR.options.natural_max_speed!==speed) clearTtsOptionResults(PR.options);
  PR.options.max_speed=speed;
  PR.options.natural_max_speed=speed;
  save(); renderPanel();
  return saveTtsDefaults({max_speed:speed,natural_max_speed:speed});
}
function dubSyncCheckHtml(op){
  const sc=(op&&op.last_sync_check)||{};
  const v=sc.verdict||"";
  const previews=Array.isArray(sc.previews)?sc.previews:[];
  const title=v==="ok"?"Khớp hình":v==="fail"?"Chưa khớp":v==="warn"?"Gần khớp":"";
  let html=`<div class="hint">Sau dựng giọng, nghe <b>3 đoạn mẫu</b> đầu/giữa/cuối (~10 giây). Đó là sản phẩm kiểm tra — file cả phim (*.vietsub_dub.mp4) chỉ ra khi bấm <b>Xuất video</b>.
    Lệch thì <b>Dựng lại giọng đọc</b>, không nhận dạng/dịch lại. Khớp thì Xuất (không cần tắt chương trình).</div>`;
  if(title) html+=`<div class="hint"><b>${title}</b>${sc.message?": "+esc(sc.message):""}</div>`;
  if(previews.length){
    html+=`<div class="rowbtns">${previews.map(p=>`<button class="btn" onclick="openOut('${esc(p.path||"").replace(/\\/g,"\\\\")}')">▶ ${esc(p.label||"Mẫu")}</button>`).join("")}</div>`;
  }
  if(v==="fail"){
    html+=`<label class="chk2"><input type="checkbox" ${op.force_export?"checked":""}
      onchange="setOpt('force_export',this.checked)"> Xuất bất chấp (track thiếu thoại)</label>
      <div class="hint">Mặc định không xuất khi kiểm tra fail. Chỉ bật sau khi đã nghe 3 đoạn mẫu và chấp nhận video thiếu giọng.</div>`;
  }
  return html;
}
function setOriginalDb(v){
  if(!PR) return;
  PR.options.keep_original_db=Math.max(-60,Math.min(0,+v||-60));
  PR.options.keep_original_muted=false;
  PR.options.keep_original_volume=null;
  save(); renderPanel();
}
function setOriginalMuted(on){
  if(!PR) return;
  PR.options.keep_original_muted=!!on;
  PR.options.keep_original_volume=null;
  if(!on && PR.options.keep_original_db==null) PR.options.keep_original_db=-30;
  save(); renderPanel();
}
function setRgn(k,v){ if(ACT&&ACT.kind==="rgn"){PR.regions[ACT.i][k]=v;save();draw();renderPanel();} }
function setLogoGeometry(k,v){
  if(!PR?.logo) return;
  PR.logo[k]=v;PR.logo.motion=false;save();draw();
}
function setRgnAt(i,k,v){
  if(!PR||!PR.regions||!PR.regions[i]) return;
  if(v===""||v===null||Number.isNaN(Number(v))) delete PR.regions[i][k];
  else PR.regions[i][k]=Math.max(0,Math.round(Number(v)*10)/10);
  save(); draw(); renderPanel();
}
function setBoxCenter(cx){
  const b=PR.sub_style.box; b.x=Math.max(0,Math.min(PR.w-b.w,Math.round(cx-b.w/2)));
  save(); draw(); renderPanel();
}
function setBoxBottom(y){
  const b=PR.sub_style.box; b.y=Math.max(0,Math.min(PR.h-b.h,Math.round(y-b.h)));
  save(); draw(); renderPanel();
}
function resetSubBox(){
  PR.sub_style.box={x:Math.round(PR.w*0.08),y:Math.round(PR.h*0.44),
                    w:Math.round(PR.w*0.84),h:Math.round(PR.h*0.12)};
  PR.sub_style.align="mid-center"; save(); draw(); renderPanel();
}

/* ---------- sửa từng dòng ---------- */
function renderLines(){
  const el=document.getElementById("lines"); if(!el) return;
  const s=segs();
  if(!s.length){ el.innerHTML=`<div class="hint">Chưa có phụ đề.
    Sang thẻ <b>Nhận dạng</b> để bốc sub từ video.</div>`; return; }
  const ci=curIndex(), from=Math.max(0,ci-2);
  el.innerHTML=`<div class="lhd"><div class="sect" style="margin:0">SỬA TỪNG DÒNG</div>
    <span class="stat">${s.length} dòng</span></div>`+
    s.slice(from,from+14).map((x,k)=>{const i=from+k;return `
    <div class="lrow ${i===ci?"cur":""}" data-i="${i}">
      <div class="lmeta"><span class="lid">${String(i+1).padStart(4,"0")}</span>
        ${fmtms(x.start)} — ${fmtms(x.end)}
        ${x.translation_edited||x.translation_author==="human"?'<span class="stat">người sửa</span>':""}
        <span class="lplay" onclick="V_seek(${x.start})">▶ nghe</span></div>
      ${x.src?`<div class="lsrc" title="${esc(x.src)}">${esc(x.src)}</div>`:""}
      ${x.translation_warning?`<div class="hint">⚠ ${esc(x.translation_warning)}</div>`:""}
      <input value="${esc(x.vi||"")}" placeholder="bản dịch tiếng Việt…" ${ST.running?"disabled":""}
        onchange="setTranslationLine(${i},this.value)">
    </div>`}).join("");
}
function renderLinesHighlight(){
  const ci=curIndex();
  document.querySelectorAll("#lines .lrow").forEach(r=>
    r.classList.toggle("cur",+r.dataset.i===ci));
}
function esc(s){return String(s||"").replace(/&/g,"&amp;").replace(/"/g,"&quot;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/'/g,"&#39;").replace(/`/g,"&#96;");}
function fmtms(s){
  s=s||0; const m=Math.floor(s/60), x=(s%60).toFixed(3);
  return `${String(Math.floor(m/60)).padStart(2,"0")}:${String(m%60).padStart(2,"0")}:${x.padStart(6,"0")}`;
}
function V_seek(t){ V().currentTime=t; tick(); }
