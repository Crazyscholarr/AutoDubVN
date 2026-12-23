"use strict";
/* ======================= trạng thái ======================= */
let ST={queue:[],selected:null,running:false,progress:{}};
let PR=null;            // dự án hiện tại
let JID=null;
let TAB="sub";
let ACT=null;           // vùng đang chọn {kind,index}
let CFG={translation:{},tts:{},content_pipeline:{},dang_youtube:{},story_writer:{},nvidia_catalog:[],hardware:{}};
let IDEAS={items:[],detail:null,selectedId:"",search:"",provider:"auto",server:{},loaded:false,
  tab:localStorage.getItem("advn_ideas_tab")==="library"?"library":"collect",
  catalogLoaded:false,sources:[],chineseKeywords:[],tones:[],sourceResults:[],
  onlineKeyword:"",sourceGroup:"auto_best",keywordIndex:-1,
  tone:localStorage.getItem("advn_idea_tone")||"auto",
  brainstormTone:localStorage.getItem("advn_idea_bs_tone")||"horror_extreme",
  usageFilter:localStorage.getItem("advn_idea_usage_filter")||"unused"};
let MANUAL={text:"",name:"",engine:"edge",voice:"",pitch:"+0Hz",rate:"+0%",voice_eq:"none",
             audio_path:"",audio_duration:0,output_path:"",status:"Sẵn sàng",error:"",
             image_status:"",image_ready:0,image_total:0,
             flow_status:"",flow_ready:0,flow_total:0,flow_project_url:"",flow_mode:"text_to_video",
             nhac_bai:"",nhac_db:-38,nhac_duck:true,nhac_ten:"",
             anh:"",slide_kieu:"chuyen_dong",writer_title:"",
             script_path:"",script_title:"",script_words:0,
             content_idea_id:"",content_outline:"",rewrite_brief:"",
             youtube_description:"",youtube_tags:[],calendar_path:"",
             thumbnail_path:"",description_path:""};
let STORY_MEDIA_MODE = localStorage.getItem("advn_story_media_mode") || "image";
let NHAC_LIST=[];
let saveTimer=null;
let _projectSaveInFlight=0, _editorRevision=0;
let configTimer=null;
let SETTINGS_TAB="api";
let XKIRO_CATALOG={models:[],source:"snapshot",updated_at:""};
let xkiroLoading=false, xkiroAttempted=false, xkiroCatalogError="";
function internModelOptions(){
  const current=String((CFG.translation||{}).intern_model||"deepseek-v4-pro-0813");
  const models=Array.isArray(CFG.intern_catalog)?[...CFG.intern_catalog]:[];
  if(!models.some(model=>model.id===current)) models.push({id:current,label:current});
  return models.map(model=>`<option value="${esc(model.id)}" ${model.id===current?"selected":""}>${esc(model.label||model.id)}</option>`).join("");
}
function internModelPicker(mode){
  return fld("Model Intern Discovery",`<select data-intern-model onchange="selectInternModel(this.value,'${mode}')">${internModelOptions()}</select>`);
}
function selectInternModel(value,mode){
  if(mode==="settings") settingsSetTr("intern_model",value);
  else setTrCfg("intern_model",value);
  document.querySelectorAll("[data-intern-model]").forEach(el=>el.innerHTML=internModelOptions());
}
function openrouterModelOptions(){
  const current=String((CFG.translation||{}).openrouter_model||"google/gemma-4-31b-it:free");
  const models=Array.isArray(CFG.openrouter_catalog)?[...CFG.openrouter_catalog]:[];
  if(!models.some(m=>m.id===current)) models.push({id:current,label:current});
  return models.map(m=>`<option value="${esc(m.id)}" ${m.id===current?"selected":""}>${esc(m.label||m.id)}</option>`).join("");
}
function openrouterModelPicker(mode){
  return fld("Model OpenRouter (miễn phí tốt cho phim)",`<select data-openrouter-model onchange="selectOpenrouterModel(this.value,'${mode}')">${openrouterModelOptions()}</select>`);
}
function selectOpenrouterModel(value,mode){
  if(mode==="settings") settingsSetTr("openrouter_model",value);
  else setTrCfg("openrouter_model",value);
  document.querySelectorAll("[data-openrouter-model]").forEach(el=>el.innerHTML=openrouterModelOptions());
}
let CUSTOM_API_MODELS=[];
let _CUSTOM_API_AUTOFETCHED="";
function customApiModelPicker(mode){
  const tr=CFG.translation||{};
  const cur=String(tr.custom_api_model||"ag/gemini-4-neon-medium");
  const base=String(tr.custom_api_base_url||"http://localhost:20128/v1");
  if(!CUSTOM_API_MODELS.length&&base&&_CUSTOM_API_AUTOFETCHED!==base){
    _CUSTOM_API_AUTOFETCHED=base;
    refreshCustomApiModels(mode,true);
  }
  const list=[...new Set([cur,...CUSTOM_API_MODELS].filter(Boolean))];
  const fn=mode==="settings"?"settingsSetTr":"setTrCfg";
  return fld("Model (Endpoint OpenAI)",`<div style="display:flex;gap:6px;align-items:center">
    <select data-custom-api-model style="flex:1;min-width:0" onchange="${fn}('custom_api_model',this.value)">
      ${list.map(m=>`<option value="${esc(m)}" ${m===cur?"selected":""}>${esc(m)}</option>`).join("")}
    </select>
    <button type="button" class="btn sm" onclick="refreshCustomApiModels('${mode}')" title="Tải danh sách model đang bật từ /v1/models">↻ Tải</button>
  </div>`);
}
async function refreshCustomApiModels(mode,silent=false){
  const tr=CFG.translation||{};
  try{
    const r=await api("/api/custom_api/models",{base_url:tr.custom_api_base_url||"",api_key:tr.custom_api_key||""});
    if(Array.isArray(r.models)&&r.models.length){
      CUSTOM_API_MODELS=r.models;
      if(mode==="settings") renderSettingsBody(); else renderPanel();
      if(!silent) toast(`Đã tải ${r.models.length} model từ endpoint`,"ok");
    }else if(!silent) toast("Endpoint không trả về model nào","warn");
  }catch(e){ if(!silent) toast(String(e&&e.message||e),"err"); }
}
function xkiroModelOptions(){
  const current=String((CFG.translation||{}).xkiro_model||"qwen/qwen3.5-flash:free");
  const groups=new Map();
  for(const model of XKIRO_CATALOG.models){
    const group=model.provider||model.id.split("/")[0];
    if(!groups.has(group)) groups.set(group,[]);
    groups.get(group).push(model);
  }
  let html="";
  if(!XKIRO_CATALOG.models.some(m=>m.id===current)){
    html+=`<option value="${esc(current)}" selected>Đang dùng · ${esc(current)} (chưa có trong catalog miễn phí)</option>`;
  }
  for(const [group,models] of groups){
    html+=`<optgroup label="${esc(group)}">${models.map(m=>
      `<option value="${esc(m.id)}" ${m.id===current?"selected":""}>${esc(m.label)} · ${esc(m.id)}</option>`).join("")}</optgroup>`;
  }
  return html;
}
function xkiroCatalogStatus(){
  if(xkiroLoading) return "Đang cập nhật danh sách model miễn phí từ Xkiro…";
  const source=XKIRO_CATALOG.source==="live"?"Catalog trực tiếp":"Danh sách dự phòng";
  return `${XKIRO_CATALOG.models.length} model chat miễn phí · ${source} ${XKIRO_CATALOG.updated_at.slice(0,10)}. ${xkiroCatalogError}`;
}
function xkiroModelPicker(mode){
  if(!xkiroAttempted){
    xkiroAttempted=true;
    setTimeout(()=>refreshXkiroModels(),0);
  }
  return `<div>${fld("Model Xkiro miễn phí",`<select data-xkiro-model onchange="selectXkiroModel(this.value,'${mode}')">${xkiroModelOptions()}</select>`)}
    <div class="hint" data-xkiro-status role="status">${esc(xkiroCatalogStatus())}</div>
    <button class="btn" type="button" data-xkiro-refresh ${xkiroLoading?"disabled":""} onclick="refreshXkiroModels()">Cập nhật danh sách model</button>
    <div class="hint">Miễn phí theo catalog Xkiro, áp dụng hạn mức tài khoản. Chọn model rồi bấm kiểm tra kết nối để thử trước khi dịch.</div></div>`;
}
function updateXkiroPickers(){
  document.querySelectorAll("[data-xkiro-model]").forEach(el=>el.innerHTML=xkiroModelOptions());
  document.querySelectorAll("[data-xkiro-status]").forEach(el=>el.textContent=xkiroCatalogStatus());
  document.querySelectorAll("[data-xkiro-refresh]").forEach(el=>el.disabled=xkiroLoading);
}
function selectXkiroModel(value,mode){
  if(mode==="settings") settingsSetTr("xkiro_model",value);
  else setTrCfg("xkiro_model",value);
  updateXkiroPickers();
}
async function refreshXkiroModels(){
  if(xkiroLoading) return;
  xkiroLoading=true;
  xkiroCatalogError="";
  updateXkiroPickers();
  try{
    const catalog=await api("/api/xkiro/models/refresh",{});
    if(!Array.isArray(catalog.models)||!catalog.models.length) throw new Error("Danh sách model trống.");
    XKIRO_CATALOG=catalog;
  }catch(e){
    xkiroCatalogError=e.message;
  }finally{
    xkiroLoading=false;
    updateXkiroPickers();
  }
}
const NVIDIA_MODEL_CHOICES=[
  ["google/gemma-4-31b-it","Gemma 4 31B · dịch (ổn, ít treo)"],
  ["nvidia/nemotron-3-super-120b-a12b","Nemotron Super 120B · kho / dự phòng"],
  ["deepseek-ai/deepseek-v4-flash-0731","DeepSeek V4 Flash · hay nhưng hay kẹt cổng"],
  ["deepseek-ai/deepseek-v4-pro-0813","DeepSeek V4 Pro · chậm, dễ treo"],
  ["nvidia/nemotron-3.5-lightning-30b-a3b","Nemotron Lightning 30B · JSON rất nhanh"]
];
function nvidiaChoices(){
  const cat=Array.isArray(CFG.nvidia_catalog)?CFG.nvidia_catalog:[];
  if(cat.length) return cat.map(x=>[x.id, x.label||x.id]);
  return NVIDIA_MODEL_CHOICES;
}
function nvidiaModelSelect(cur, onchange){
  const val=String(cur||"google/gemma-4-31b-it");
  const choices=nvidiaChoices();
  const known=choices.some(x=>x[0]===val);
  const extra=known?"":`<option value="${esc(val)}" selected>Đang dùng · ${esc(val)}</option>`;
  return `<select onchange="${onchange}">
    ${choices.map(([id,lb])=>`<option value="${esc(id)}" ${val===id?"selected":""}>${lb}</option>`).join("")}
    ${extra}
  </select>`;
}
function nvidiaEnabled(){
  return String((CFG.translation||{}).provider||"")==="nvidia";
}
function nvidiaReadyPanel(mode){
  const tr=CFG.translation||{};
  const on=nvidiaEnabled();
  // Chỉ hiện ô NVIDIA khi đang chọn NVIDIA; dịch vụ khác chọn ở danh sách phía trên.
  if(!on) return "";
  const setKey=mode==="settings"?"settingsSetTr":"setTrCfg";
  const modelOn=mode==="settings"
    ?"settingsSetTr('nvidia_model',this.value)"
    :"setTrCfg('nvidia_model',this.value)";
  const fastOn=mode==="settings"
    ?"settingsSetTr('nvidia_fast_model',this.value)"
    :"setTrCfg('nvidia_fast_model',this.value)";
  return `<div class="nvidia-ready">
    <label class="ready-line" style="cursor:pointer">
      <input type="checkbox" ${on?"checked":""} onchange="setNvidiaEnabled(this.checked)">
      <div><b>Đang dùng NVIDIA NIM</b>
      <small>${on?"Đang bật: dịch dùng Gemma 4 31B; kho dùng Nemotron Super. Treo thì tự chuyển Super."
        :"Bỏ chọn để quay về Gemini Web."}</small></div>
    </label>
    <div class="grid2">
      ${fld("NVIDIA API key",`<input type="password" autocomplete="off" value="${esc(tr.nvidia_api_key||"")}"
        placeholder="nvapi-..." onchange="${setKey}('nvidia_api_key',this.value)">`)}
      ${fld("Model dịch / viết", nvidiaModelSelect(
        tr.nvidia_model||"google/gemma-4-31b-it", modelOn))}
    </div>
    ${fld("Model nhanh (kho ý tưởng)", nvidiaModelSelect(
      tr.nvidia_fast_model||"nvidia/nemotron-3-super-120b-a12b", fastOn))}
    <div class="rowbtns">
      <button class="btn" type="button" onclick="testNvidiaCfg()">Thử kết nối NVIDIA</button>
    </div>
  </div>`;
}
async function setNvidiaEnabled(on){
  CFG.translation=CFG.translation||{};
  CFG.translation.provider=on?"nvidia":"browser";
  applyProviderSideEffects(CFG.translation.provider);
  await saveTrCfg(false);
  if(document.getElementById("settingsBody")&&SETTINGS_TAB==="api") renderSettingsModal();
  if(TAB==="tr") renderPanel();
  toast(on?"Đã bật NVIDIA NIM":"Đã tắt NVIDIA, về Gemini Web","ok");
}
async function testNvidiaCfg(){
  try{
    const r=await api("/api/test_translation",{
      translation:{...(CFG.translation||{}), provider:"nvidia"}});
    toast(r.message||"NVIDIA hoạt động","ok");
  }catch(e){
    toast("NVIDIA lỗi: "+e.message,"err");
  }
}
function setIdeaProvider(v){
  IDEAS.provider=v;
  CFG.content_pipeline=CFG.content_pipeline||{};
  CFG.content_pipeline.provider=v;
  saveTrCfg(false);
}
let _lastRev=-1;
let _manualRev=-1;
let _videoToolsRev=-1;
let _ideasRev=-1;
let _ideasWorking=false;
let _ideasLastActive="";
let _manualWorking=false;
let _cancelPending=false;
let _lastScriptPath="";
let _queuePrev={};
const V=()=>document.getElementById("video");

const COLORS=["#FFFFFF","#FFD700","#7DD3FC","#FDA4AF","#86EFAC","#C4B5FD"];
const GRID=[["top-left","top-center","top-right"],["mid-left","mid-center","mid-right"],
            ["bottom-left","bottom-center","bottom-right"]];

/* ======================= tiện ích ======================= */
function toast(msg,kind){
  const d=document.createElement("div");
  d.className="tst "+(kind||"");
  d.textContent=msg;
  document.getElementById("toast").appendChild(d);
  setTimeout(()=>d.remove(),4200);
}
function showEmpty(title,msg){
  const e=document.getElementById("empty");
  e.innerHTML="";
  const b=document.createElement("b");
  b.textContent=title;
  e.appendChild(b);
  e.appendChild(document.createTextNode(msg||""));
  e.style.display="";
  document.getElementById("vwrap").style.display="none";
}
function fmt(s){
  s=Math.max(0,s||0);
  const h=Math.floor(s/3600),m=Math.floor(s%3600/60),x=Math.floor(s%60);
  return String(h).padStart(2,"0")+":"+String(m).padStart(2,"0")+":"+String(x).padStart(2,"0");
}
function parseTime(v){
  if(v==null) return null;
  const raw=String(v).trim().toLowerCase().replace(",",".");
  if(!raw) return null;
  const clean=raw.endsWith("s")?raw.slice(0,-1):raw;
  if(clean.includes(":")){
    const parts=clean.split(":").map(x=>Number(x.trim()));
    if(parts.some(x=>!Number.isFinite(x))) return null;
    return parts.reduce((acc,x)=>acc*60+x,0);
  }
  const n=Number(clean);
  return Number.isFinite(n)?n:null;
}
function dur(){ return V().duration||(PR&&PR.duration)||0; }
function trimBounds(){
  const d=Math.max(.1,dur()||0);
  const op=(PR&&PR.options)||{};
  let s=Math.max(0,Number(op.trim_start)||0);
  let e=(op.trim_end===""||op.trim_end==null)?d:Number(op.trim_end);
  if(!Number.isFinite(e)) e=d;
  s=Math.min(Math.max(0,s),Math.max(0,d-.1));
  e=Math.min(Math.max(s+.1,e),d);
  return {on:!!op.trim_enabled,start:s,end:e,duration:Math.max(.1,e-s),full:d};
}
function setTrimEnabled(on){
  if(!PR) return;
  const b=trimBounds();
  PR.options.trim_enabled=!!on;
  PR.options.trim_start=Math.round(b.start*10)/10;
  PR.options.trim_end=Math.round(b.end*10)/10;
  save(); drawTracks(true); renderPanel();
}
function setTrimPoint(k,v,quiet){
  if(!PR) return;
  const d=Math.max(.1,dur()||PR.duration||0), b=trimBounds();
  let s=b.start, e=b.end, n=parseTime(v);
  if(n==null) n=k==="end"?d:0;
  if(k==="start") s=Math.min(Math.max(0,n),Math.max(0,e-.1));
  else e=Math.min(Math.max(s+.1,n),d);
  PR.options.trim_enabled=true;
  PR.options.trim_start=Math.round(s*10)/10;
  PR.options.trim_end=Math.round(e*10)/10;
  if(!quiet){ save(); drawTracks(true); renderPanel(); }
}
function setTrimFromNow(k){ setTrimPoint(k,V().currentTime||0); }
function trimFull(){
  if(!PR) return;
  PR.options.trim_enabled=false;
  PR.options.trim_start=0;
  PR.options.trim_end=null;
  save(); drawTracks(true); renderPanel();
}
function seekTrim(k){
  const b=trimBounds();
  V().currentTime=k==="end"?Math.max(0,b.end-.15):b.start;
  tick();
}
async function api(path,body){
  const o=body?{method:"POST",headers:{"Content-Type":"application/json"},
                body:JSON.stringify(body)}:{};
  const r=await fetch(path,o);
  let j;
  try{j=await r.json()}catch(e){throw new Error(`Phản hồi máy chủ không hợp lệ (HTTP ${r.status}).`);}
  if(!r.ok || (j&&j.error)){
    const error=new Error((j&&j.error)||`Máy chủ trả lỗi HTTP ${r.status}.`);
    error.status=r.status;
    error.payload=j;
    throw error;
  }
  return j;
}
async function loadConfig(){
  try{
    const r=await api("/api/config");
    CFG.translation=r.translation||{};
    CFG.asr=r.asr||{};
    CFG.tts=r.tts||{};
    CFG.content_pipeline=r.content_pipeline||{};
    CFG.dang_youtube=r.dang_youtube||{};
    CFG.story_writer=r.story_writer||{};
    CFG.nvidia_catalog=Array.isArray(r.nvidia_catalog)?r.nvidia_catalog:[];
    CFG.intern_catalog=Array.isArray(r.intern_catalog)?r.intern_catalog:[];
    CFG.hardware=r.hardware||{};
    if(r.xkiro_catalog&&Array.isArray(r.xkiro_catalog.models)) XKIRO_CATALOG=r.xkiro_catalog;
    if(CFG.content_pipeline.provider)
      IDEAS.provider=CFG.content_pipeline.provider;
    if(CFG.dang_youtube.auto_thumbnail!==undefined)
      STORY.auto_youtube_thumb=!!CFG.dang_youtube.auto_thumbnail;
    if(CFG.dang_youtube.auto_description!==undefined)
      STORY.auto_youtube_desc=!!CFG.dang_youtube.auto_description;
    const t=CFG.tts;
    MANUAL.engine=t.engine||"edge";
    MANUAL.voice=t.voice||"";
    MANUAL.pitch=t.pitch||"+0Hz";
    MANUAL.rate=t.rate||"+0%";
    MANUAL.voice_eq=t.voice_eq||"none";
  }catch(e){
    toast("Không đọc được config.yaml: "+e.message,"warn");
  }
}
async function saveTrCfg(showToast){
  clearTimeout(configTimer);
  try{
    const r=await api("/api/config",{
      translation:CFG.translation||{},
      asr:CFG.asr||{},
      tts:CFG.tts||{},
      content_pipeline:CFG.content_pipeline||{},
      dang_youtube:CFG.dang_youtube||{}});
    CFG.translation=r.translation||CFG.translation||{};
    if(r.asr) CFG.asr=r.asr;
    if(r.tts) CFG.tts=r.tts;
    if(r.content_pipeline) CFG.content_pipeline=r.content_pipeline;
    if(r.dang_youtube) CFG.dang_youtube=r.dang_youtube;
    if(showToast) toast("Đã lưu cấu hình dịch","ok");
    return true;
  }catch(e){
    toast("Lỗi lưu cấu hình dịch: "+e.message,"err");
    return false;
  }
}
function applyProviderSideEffects(v){
  CFG.content_pipeline=CFG.content_pipeline||{};
  if(!CFG.content_pipeline.provider || CFG.content_pipeline.provider==="browser"){
    CFG.content_pipeline.provider="auto";
    IDEAS.provider="auto";
  }
  const sel=document.getElementById("ideaProvider");
  if(sel) sel.value=IDEAS.provider||"auto";
}
function setTrCfg(k,v,rerender){
  CFG.translation=CFG.translation||{};
  CFG.translation[k]=v;
  if(k==="provider") applyProviderSideEffects(v);
  clearTimeout(configTimer);
  configTimer=setTimeout(()=>saveTrCfg(false),250);
  if(rerender) renderPanel();
}
function setAsrCfg(k,v){
  CFG.asr=CFG.asr||{};
  CFG.asr[k]=v;
  clearTimeout(configTimer);
  configTimer=setTimeout(()=>saveTrCfg(false),250);
}
function setAsrSpeed(mode){
  if(!["fast","thorough"].includes(mode)) return;
  setAsrCfg('visual_verify',mode==="thorough");
  renderPanel();
}
async function testTrCfg(){
  clearTimeout(configTimer);
  try{
    const r=await api("/api/test_translation",{translation:CFG.translation||{}});
    if(r.ok!==true) throw new Error(r.error||r.message||"API chưa trả bản dịch JSON hợp lệ");
    toast(r.message||"API hoạt động","ok");
  }catch(e){
    toast("Test API lỗi: "+e.message,"err");
  }
}
function save(){
  if(!PR||!JID) return;
  _editorRevision++;
  requestPreviewRender();
  clearTimeout(saveTimer);
  // Capture the edited project now: switching queue items before the debounce
  // fires must not save the next project and discard the previous edit.
  const payload=JSON.parse(JSON.stringify({id:JID,regions:PR.regions,logo:PR.logo,
      sub_style:PR.sub_style,segments:PR.segments,options:PR.options}));
  saveTimer=setTimeout(()=>{
    saveTimer=null;
    persistProject(payload).catch(e=>toast("Không lưu được dự án: "+e.message,"err"));
  },400);
}
async function persistProject(payload){
  _projectSaveInFlight++;
  try{return await api("/api/project",payload);}
  finally{_projectSaveInFlight--;}
}
async function saveNow(){
  if(!PR||!JID) return;
  _editorRevision++;
  clearTimeout(saveTimer);
  saveTimer=null;
  await persistProject({id:JID,regions:PR.regions,logo:PR.logo,
      sub_style:PR.sub_style,segments:PR.segments,options:PR.options});
}

/* ======================= app desktop ======================= */
const DESK=()=>!!(window.pywebview&&window.pywebview.api);
function winCmd(c){
  if(!DESK()) return;
  if(c==="min") pywebview.api.win_minimize();
  else if(c==="max") pywebview.api.win_maximize();
  else pywebview.api.win_close();
}
async function openOut(p){
  if(DESK()) await pywebview.api.open_folder(p);
  else toast(p);
}

/* ======================= modal cài đặt ======================= */
function openSettings(tab){
  SETTINGS_TAB=tab||SETTINGS_TAB||"api";
  const modal=document.getElementById("settingsModal");
  if(!modal) return;
  renderSettingsModal();
  modal.classList.add("open");
  modal.setAttribute("aria-hidden","false");
}
function closeSettings(){
  const modal=document.getElementById("settingsModal");
  if(!modal) return;
  modal.classList.remove("open");
  modal.setAttribute("aria-hidden","true");
}
function settingsBackdrop(e){ if(e.target&&e.target.id==="settingsModal") closeSettings(); }
function setSettingsTab(tab){
  SETTINGS_TAB=["api","voice","gpu","youtube","flow","cache"].includes(tab)?tab:"api";
  renderSettingsModal();
}
function settingsSetTr(k,v,redraw){
  CFG.translation=CFG.translation||{};
  CFG.translation[k]=v;
  if(k==="provider") applyProviderSideEffects(v);
  clearTimeout(configTimer);
  configTimer=setTimeout(()=>saveTrCfg(false),250);
  if(redraw) renderSettingsModal();
}
function settingsSetProjectOpt(k,v,redraw){
  if(!PR||!PR.options) return toast("Hãy chọn một video trước khi đổi thiết lập dự án","warn");
  if(k==="max_speed"||k==="natural_max_speed") return settingsSetTtsMaxSpeed(v);
  PR.options[k]=v; save();
  if(redraw) renderSettingsModal();
}
function settingsSetTtsMaxSpeed(value){
  if(!PR||!PR.options) return toast("Hãy chọn một video trước khi đổi trần tốc độ","warn");
  const pending=setTtsMaxSpeed(value);
  renderSettingsModal();
  return pending;
}
function settingsSetYt(k,v,redraw){
  CFG.dang_youtube=CFG.dang_youtube||{};
  CFG.dang_youtube[k]=v;
  if(k==="auto_thumbnail"){
    STORY.auto_youtube_thumb=!!v;
    localStorage.setItem("advn_auto_yt_thumb",v?"1":"0");
  }
  if(k==="auto_description"){
    STORY.auto_youtube_desc=!!v;
    localStorage.setItem("advn_auto_yt_desc",v?"1":"0");
  }
  if(k==="auto_dub_thumbnail"&&PR&&PR.options){
    PR.options.auto_dub_thumbnail=!!v;
    save();
  }
  clearTimeout(configTimer);
  configTimer=setTimeout(()=>saveTrCfg(false),250);
  if(redraw) renderSettingsModal();
}
async function applyHardwareProfile(profile){
  try{
    const r=await api("/api/system/profile",{profile});
    CFG.hardware=r.hardware||CFG.hardware;
    if(r.asr) CFG.asr=r.asr;
    if(r.translation) CFG.translation=r.translation;
    if(PR&&PR.options){
      PR.options.use_gpu=(profile==="balanced_gpu");
      save();
    }
    renderSettingsModal();
    if(MODE==="dub") renderPanel();
    toast(profile==="lite_cpu"
      ?"Đã chuyển sang chế độ Máy nhẹ (CPU/8GB RAM): faster-whisper int8 + x264 nhanh."
      :"Đã chuyển sang chế độ GPU mạnh: Qwen3-ASR + NVENC.","ok");
  }catch(e){ toast("Không đổi được chế độ máy: "+e.message,"err"); }
}
function settingsSetTts(k,v,redraw){
  CFG.tts=CFG.tts||{};
  CFG.tts[k]=v;
  clearTimeout(configTimer);
  configTimer=setTimeout(()=>saveTrCfg(false),250);
  if(redraw) renderSettingsModal();
}
function settingsSetEngine(v){
  if(!PR) return toast("Hãy chọn một video trước khi đổi bộ giọng","warn");
  setEngine(v); renderSettingsModal();
}
function renderSettingsModal(){
  const body=document.getElementById("settingsBody"); if(!body) return;
  document.querySelectorAll("[data-settings-tab]").forEach(b=>
    b.classList.toggle("on",b.dataset.settingsTab===SETTINGS_TAB));
  if(SETTINGS_TAB==="cache") { renderCacheSettings(body); return; }
  if(SETTINGS_TAB==="flow") { renderFlowSettings(body); return; }
  const tr=CFG.translation||{}, op=(PR&&PR.options)||{};
  const disabled=PR?"":"disabled";
  if(SETTINGS_TAB==="api"){
    const provider=tr.provider||"custom_api";
    const providers={
      custom_api:["custom_api_key","custom_api_model","ag/gemini-4-neon-medium","Custom / Local API Key"],
      openrouter:["openrouter_api_key","openrouter_model","google/gemma-4-31b-it:free","OpenRouter API Key"],
      nvidia:["nvidia_api_key","nvidia_model","qwen/qwen4-35b-a3b","NVIDIA API Key"],
      intern:["intern_api_key","intern_model","deepseek-v4.1-flash-1017","Intern Discovery API Key"],
      gemini:["gemini_api_key","gemini_model","gemini-3.6-flash","Google Gemini API Key"],
    };
    const pf=providers[provider];
    const legacyOpt=!["custom_api","openrouter","nvidia","intern","gemini"].includes(provider)
      ? `<option value="${esc(provider)}" selected>${esc(provider)} (cũ)</option>` : "";
    body.innerHTML=`<div class="settings-group">
      ${fld("Dịch vụ dịch & AI (API)",`<select onchange="settingsSetTr('provider',this.value,true)">
        <option value="custom_api" ${provider==="custom_api"?"selected":""}>Custom / Local API · Endpoint OpenAI (Gemini 4 / Tunnel)</option>
        <option value="openrouter" ${provider==="openrouter"?"selected":""}>OpenRouter · Gemma 4 / GLM 5.3 / Muse Ember (free)</option>
        <option value="nvidia" ${provider==="nvidia"?"selected":""}>NVIDIA NIM · Qwen4 35B / Nemotron Ultra (nhanh, miễn phí)</option>
        <option value="intern" ${provider==="intern"?"selected":""}>Intern Discovery · DeepSeek V4.1 / GLM / Kimi</option>
        <option value="gemini" ${provider==="gemini"?"selected":""}>Google Gemini API</option>
        ${legacyOpt}
      </select>`)}
      ${nvidiaReadyPanel("settings")}
      ${provider==="nvidia"?"":pf?`<div class="grid2">
        ${fld(pf[3],`<input type="password" autocomplete="off" value="${esc(tr[pf[0]]||"")}"
          placeholder="Nhập API key…" onchange="settingsSetTr('${pf[0]}',this.value)">`)}
        ${provider==="custom_api"?customApiModelPicker("settings"):provider==="openrouter"?openrouterModelPicker("settings"):provider==="intern"?internModelPicker("settings"):fld("Model",`<input value="${esc(tr[pf[1]]||pf[2])}"
          onchange="settingsSetTr('${pf[1]}',this.value)">`)}</div>`:
        `<div class="ready-line"><span>✓</span><div><b>Sẵn sàng</b><small>Dùng profile Gemini đã đăng nhập, không cần API key. Muốn dùng API, chọn dịch vụ khác ở danh sách phía trên.</small></div></div>`}
      ${provider==="openrouter"?`<div class="grid2">
        ${fld("Base URL",`<input value="${esc(tr.openrouter_base_url||"https://openrouter.ai/api/v1")}" onchange="settingsSetTr('openrouter_base_url',this.value)">`)}
        ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" value="${Number(tr.openrouter_timeout||180)}" onchange="settingsSetTr('openrouter_timeout',Math.max(30,+this.value||180))">`)}
      </div>`:provider==="custom_api"?`<div class="grid2">
        ${fld("Base URL (Local / Tunnel)",`<input value="${esc(tr.custom_api_base_url||"http://localhost:20128/v1")}" onchange="settingsSetTr('custom_api_base_url',this.value)">`)}
        ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" value="${Number(tr.custom_api_timeout||180)}" onchange="settingsSetTr('custom_api_timeout',Math.max(30,+this.value||180))">`)}
      </div>`:provider==="intern"?`<div class="grid2">
        ${fld("Base URL",`<input value="${esc(tr.intern_base_url||"https://discovery-api.intern-ai.org.cn/v1")}" onchange="settingsSetTr('intern_base_url',this.value)">`)}
        ${fld("Timeout mỗi request (giây)",`<input type="number" min="30" value="${Number(tr.intern_timeout||120)}" onchange="settingsSetTr('intern_timeout',Math.max(30,+this.value||120))">`)}
      </div>`:""}
      <div class="ai-note"><span>✣</span><p><b>Tự động tối ưu văn phong lồng tiếng:</b> hệ thống giữ đúng nghĩa gốc, Việt hoá tự nhiên và tối ưu nhịp đọc.</p></div>
      <div class="rowbtns"><button class="btn" onclick="testTrCfg()">Kiểm tra kết nối API</button>
        <label class="chk2"><input type="checkbox" ${tr.api_fallback_on_error!==false?"checked":""}
          onchange="settingsSetTr('api_fallback_on_error',this.checked)"> Tự cứu câu lỗi qua API dự phòng (không mở web)</label>
        <button class="btn" onclick="setTab('tr');closeSettings()">Mở thiết lập dịch nâng cao</button></div>
    </div>`;
  }else if(SETTINGS_TAB==="voice"){
    const origDb=Number(op.keep_original_db??-30), engine=op.engine||CFG.tts.engine||"edge";
    const ttsCfg=CFG.tts||{};
    body.innerHTML=`${PR?"":`<div class="settings-warning">Chưa chọn video — các mục theo dự án đang tạm khoá. Phần API Key giọng Pro bên dưới vẫn cấu hình được ngay.</div>`}
      <div class="settings-group">
      ${fld("Engine Giọng Đọc Mặc Định",`<select ${disabled} onchange="settingsSetEngine(this.value)">
        <option value="capcut" ${engine==="capcut"?"selected":""}>CapCut TTS (Online · 22 giọng đối thủ miễn phí)</option>
        <option value="edge" ${engine==="edge"?"selected":""}>Edge TTS (Online siêu nhanh, miễn phí)</option>
        <option value="fpt" ${engine==="fpt"?"selected":""}>FPT.AI TTS (Ban Mai · Minh Quang · Lê Minh)</option>
        <option value="elevenlabs" ${engine==="elevenlabs"?"selected":""}>ElevenLabs (Multilingual v2 · Giọng Pro / Clone)</option>
        <option value="vieneu" ${engine==="vieneu"?"selected":""}>VieNeu TTS (Offline local)</option>
      </select>`)}
      <div class="settings-range"><label>Mức Giảm Âm Thanh Nền Gốc <b>${origDb} dB</b></label>
        <input ${disabled} type="range" min="-60" max="0" value="${origDb}"
          oninput="if(PR){PR.options.keep_original_db=+this.value;PR.options.keep_original_muted=false;save();this.previousElementSibling.querySelector('b').textContent=this.value+' dB'}">
        <div><span>-60 dB (gần như tắt)</span><span>-30 dB (khuyến nghị)</span><span>0 dB (giữ nguyên)</span></div></div>
      <div class="settings-checks">
        <label><input ${disabled||op.fit_full_text===true?"disabled":""} type="checkbox" ${op.fit_full_text===true||op.lock_av!==false?"checked":""}
          onchange="settingsSetProjectOpt('lock_av',this.checked,true);if(PR&&PR.options){PR.options.sync_mode=this.checked?'strict':'cascade';save();}"> Khóa cứng lời thoại với hình (đồng hồ PTS xuyên suốt + không lệch cộng dồn theo giờ)</label>
        <label><input ${disabled} type="checkbox" ${ttsSpeedLimit(op)>1?"checked":""}
          onchange="settingsSetTtsMaxSpeed(this.checked?${ttsMeasuredPacing(op)?'ttsDefaultSpeed(PR.options)':'TTS_MAX_SPEED'}:1)"> Tự động chống đè âm khi câu dịch dài (tối đa ${ttsSpeedCeiling(op).toFixed(2)}×)</label>
        <label><input ${disabled} type="checkbox" ${Number(op.min_gap??.08)>0?"checked":""}
          onchange="settingsSetProjectOpt('min_gap',this.checked?0.08:0,true)"> Chèn khoảng nghỉ giữa các câu hội thoại</label>
      </div><div class="hint">Trần hiện tại ${ttsSpeedLimit(op).toFixed(2)}× áp dụng cả khi giữ nguyên lời và mốc. ${ttsMeasuredPacing(op)?ttsSpeedPolicyHint(op):''} Cụm vẫn không vừa sẽ được báo để rà lại, không cắt lời.</div></div>
      <div class="settings-group">
        <div class="ai-note"><span>🎙</span><p><b>API Key giọng Pro đối thủ (tuỳ chọn).</b> Mặc định <b>CapCut TTS (22 giọng)</b> và <b>Edge TTS</b> đã dùng ngay miễn phí. Nếu muốn dùng chính xác giọng <b>FPT.AI (Ban Mai / Minh Quang)</b> hoặc <b>ElevenLabs (giọng Clone/Truyện ma Pro)</b>, dán API key bên dưới.</p></div>
        ${fld("FPT.AI TTS API Key (console.fpt.ai · miễn phí 50k–100k ký tự/tháng)",`<input type="password" autocomplete="off" value="${esc(ttsCfg.fpt_api_key||"")}" placeholder="Dán FPT.AI api-key…" onchange="settingsSetTts('fpt_api_key',this.value)">`)}
        <div class="grid2">
          ${fld("ElevenLabs API Key (elevenlabs.io)",`<input type="password" autocomplete="off" value="${esc(ttsCfg.elevenlabs_api_key||"")}" placeholder="sk_..." onchange="settingsSetTts('elevenlabs_api_key',this.value)">`)}
          ${fld("Model ElevenLabs",`<select onchange="settingsSetTts('elevenlabs_model',this.value)">
            <option value="eleven_multilingual_v2" ${(ttsCfg.elevenlabs_model||"eleven_multilingual_v2")==="eleven_multilingual_v2"?"selected":""}>Multilingual v2 (truyền cảm nhất)</option>
            <option value="eleven_flash_v2_5" ${ttsCfg.elevenlabs_model==="eleven_flash_v2_5"?"selected":""}>Flash v2.5 (nhanh &amp; rẻ gấp đôi)</option>
          </select>`)}
        </div>
        ${fld("ElevenLabs Voice ID tuỳ chỉnh (dán Voice ID tiếng Việt hoặc giọng bạn clone)",`<input value="${esc(ttsCfg.elevenlabs_custom_voice_id||"")}" placeholder="Ví dụ: pNInz6obpgDQGcFmaJgB hoặc Voice ID từ thư viện cộng đồng…" onchange="settingsSetTts('elevenlabs_custom_voice_id',this.value)">`)}
      </div>`;
  }else if(SETTINGS_TAB==="youtube"){
    const yt=CFG.dang_youtube||{};
    body.innerHTML=`<div class="settings-group">
      <div class="ai-note"><span>▶</span><p><b>Lồng tiếng / dịch phim.</b> Khi bật, sau khi xuất video app tự chọn cảnh nổi bật ngay trong phim rồi ghép tiêu đề lớn thành thumbnail 16:9 (chạy local, không cần đăng nhập web).</p></div>
      <div class="settings-checks">
        <label><input type="checkbox" ${yt.auto_dub_thumbnail===true?"checked":""}
          onchange="settingsSetYt('auto_dub_thumbnail',this.checked)"> Tự cắt cảnh trong phim làm thumbnail + tiêu đề</label>
      </div>
      <div class="hint">Mặc định tắt; bật khi cần lưu sẵn
        <b>thumbnail.jpg</b>, <b>thumbnails/</b>, <b>scenes/</b> và <b>cau_thumbnail.txt</b>.</div>
    </div>
    <div class="settings-group">
      <div class="ai-note"><span>▶</span><p><b>Video kể chuyện · Xuất kèm YouTube.</b> Cắt khung hình làm thumbnail 16:9 ghép chữ lớn bằng PIL và viết mô tả 6 khối bằng API đang hoạt động (không mở trình duyệt).</p></div>
      <div class="settings-checks">
        <label><input type="checkbox" ${yt.auto_thumbnail!==false?"checked":""}
          onchange="settingsSetYt('auto_thumbnail',this.checked)"> Tự tạo thumbnail YouTube 16:9 sau khi dựng video kể chuyện</label>
        <label><input type="checkbox" ${yt.auto_description!==false?"checked":""}
          onchange="settingsSetYt('auto_description',this.checked)"> Tự viết mô tả 6 khối YouTube qua API</label>
      </div>
      <div class="hint">Lưu <b>thumbnail.jpg</b> và <b>mo_ta_youtube.txt</b> ngay trong thư mục video kể chuyện.</div>
    </div>`;
  }else{
    const crf=Number(op.crf||20);
    const hw=CFG.hardware||{}, activeProf=hw.profile||(ST.nvenc?"balanced_gpu":"lite_cpu");
    const crfHint=crf<=18?"Rất nét (file lớn)":crf<=21?"Cân bằng (khuyên dùng)":crf<=25?"Nhẹ dung lượng":"Rất nhẹ (nén mạnh)";
    body.innerHTML=`<div class="settings-group">
      <div class="ai-note"><span>💻</span><p><b>Chế độ cấu hình máy (1 bấm).</b> ${hw.has_nvenc
        ?`Phát hiện máy có GPU NVIDIA NVENC (${hw.cpu_count||4} luồng CPU).`
        :`Không thấy GPU NVIDIA (${hw.cpu_count||4} luồng CPU) — khuyên dùng <b>Máy nhẹ (Chỉ CPU)</b> để chạy mượt, không ngốn RAM.`}</p></div>
      <div class="hw-grid">
        <button type="button" class="hw-card ${activeProf==="lite_cpu"?"on":""}" onclick="applyHardwareProfile('lite_cpu')">
          <b>💻 Máy nhẹ · Chỉ CPU</b>
          <small>Laptop 8 GB RAM, không cần card rời. Dùng faster-whisper int8, tắt OCR nặng, ghép âm ít RAM &amp; render x264 nhanh.</small>
        </button>
        <button type="button" class="hw-card ${activeProf==="balanced_gpu"?"on":""}" onclick="applyHardwareProfile('balanced_gpu')">
          <b>🚀 Máy mạnh · GPU NVIDIA</b>
          <small>RTX 8–12 GB VRAM. Dùng Qwen3-ASR 1.7B + đối chiếu chữ trên hình (OCR) + tăng tốc NVENC.</small>
        </button>
      </div>
    </div>
    ${PR?"":`<div class="settings-warning">Chưa chọn video — các mục theo dự án bên dưới đang tạm khoá.</div>`}
      <div class="settings-group">
      <label class="gpu-toggle"><input ${disabled} type="checkbox" ${op.use_gpu!==false?"checked":""}
        onchange="settingsSetProjectOpt('use_gpu',this.checked,true)"><span><b>Bật tăng tốc phần cứng GPU NVENC (NVIDIA CUDA)</b>
        <small>Tăng tốc render video nhiều lần so với CPU khi có bộ lọc hình ảnh.</small></span></label>
      <div class="settings-range"><label>Chất lượng video xuất <b>CRF ${crf} · ${crfHint}</b></label>
        <input ${disabled} type="range" min="14" max="30" value="${crf}"
          oninput="if(PR){PR.options.crf=+this.value;save();const v=+this.value;const h=v<=18?'Rất nét (file lớn)':v<=21?'Cân bằng (khuyên dùng)':v<=25?'Nhẹ dung lượng':'Rất nhẹ (nén mạnh)';this.previousElementSibling.querySelector('b').textContent='CRF '+v+' · '+h}">
        <div><span>14 (rất nét)</span><span>20 (cân bằng)</span><span>30 (nhẹ nhất)</span></div></div>
      <div class="export-path"><span>Thư mục xuất video của dự án</span><b>${esc((PR&&PR.output_dir)||"Được tạo cạnh video nguồn")}</b></div>
      <button class="btn" ${disabled} onclick="setTab('export');closeSettings()">Mở toàn bộ tuỳ chọn xuất video</button>
      </div>`;
  }
}
async function saveSettingsModal(){
  try{
    const ok=await saveTrCfg(false);
    if(PR) await saveNow();
    if(ok){ toast("Đã lưu cấu hình","ok"); closeSettings(); }
  }catch(e){ toast("Không lưu được cấu hình: "+e.message,"err"); }
}


/* ======================= CHẾ ĐỘ 2: VIDEO KỂ CHUYỆN ======================= */
let MODE=localStorage.getItem("advn_mode")||"dub";
if(!["dub","story","tools","ideas"].includes(MODE)) MODE="dub";
const VIDEO_TOOLS={
  tab:["download","cut","media","sub","viral","thumb"].includes(localStorage.getItem("advn_video_tools_tab"))
      ?localStorage.getItem("advn_video_tools_tab"):"download",
  links:"",
  search_keyword:"", search_provider:"all", search_count:10,
  search_results:[], search_selected:[],
  quality:localStorage.getItem("advn_vt_quality")||"720",
  workers:Math.max(1,Math.min(3,Number(localStorage.getItem("advn_vt_workers"))||3)),
  audio_only:false,
  download_output:localStorage.getItem("advn_vt_download_output")||"",
  download_files:[],
  cut_mode:localStorage.getItem("advn_vt_cut_mode")||"segment",
  cut_inputs:[],
  cut_output:localStorage.getItem("advn_vt_cut_output")||"",
  min_minutes:Math.max(.1,Number(localStorage.getItem("advn_vt_min_minutes"))||5),
  max_minutes:Math.max(.1,Number(localStorage.getItem("advn_vt_max_minutes"))||10),
  range_start:0, range_end:"", range_accurate:false,
  scene_threshold:0.35, min_scene_seconds:3.0,
  silence_db:-36, min_silence:0.65, silence_margin:0.15,
  cut_files:[],
  media_action:"merge",
  media_inputs:[],
  media_output:localStorage.getItem("advn_vt_media_output")||"",
  media_files:[],
  audio_format:"mp3",
  compress_height:720,
  compress_crf:23,
  sub_action:"auto_sync",
  sub_path:"",
  sub_media:"",
  sub_text:"",
  sub_format:"srt",
  sub_offset:0,
  sub_ratio:1.0,
  sub_max_offset:30,
  sub_result:null,
  sub_busy:false,
  server:{}
};
const DEFAULT_STORY_CTA="Bạn đang nghe chuyện tại gốc mít kể chuyện . Nếu thấy câu chuyện này ý nghĩa, cô chú, anh chị nhớ đăng ký kênh, bật chuông và để lại một lời bình luận để tiếp tục đồng hành cùng Gốc Mít nghen. Mọi nội dung đều hư cấu xin mọi người không làm theo bất cứ dưới hình thức nào hoặc tung tin đồn , chúng tôi không chịu trách nhiệm .";
const STORY_TITLE_PROMPT=`Bạn đặt tiêu đề video cho kênh audio Việt Nam "Gốc Mít Kể Chuyện", chủ đề chuyện gia đình, tuổi già và chuyện tâm linh ông bà kể, khán giả từ 45 tuổi trở lên.

NỘI DUNG TRUYỆN: [DÁN TÓM TẮT]

Hãy tạo 8 tiêu đề theo đúng công thức 3 phần:
[MÓC CẢM XÚC] : [MỆNH ĐỀ VIẾT HOA TOÀN BỘ] | [ĐUÔI TỪ KHÓA]

Móc cảm xúc chọn trong: Nghe Mà Thấm / Nghe THẤM Tận Xương / Nghe Là Khóc / Nghe Mà Nghẹn Lòng / Nghe Mà Rơi Nước Mắt / Nghe Sướng Lỗ Tai / Nghe Mà Sốc / Truyện Ngắn Tuổi Xế Chiều Cực Hay. Riêng chuyện tâm linh có thể dùng: Nghe Mà Lạnh Gáy / Chuyện Ông Bà Kể / Nghe Mà Rùng Mình / Chuyện Làng Quê Kỳ Bí

Mệnh đề viết hoa nêu đúng tình huống sốc nhất, 8 đến 14 từ, có số liệu nếu phù hợp.
Đuôi từ khóa chọn trong: Kể Chuyện Đêm Khuya / Đọc Truyện Đêm Khuya / Kể Chuyện Tuổi Già / Kể Chuyện Làng Quê / Kể Chuyện Tâm Linh

Tổng tiêu đề không quá 100 ký tự; không đưa tên kênh, số tập hoặc kết thúc. Trả về 8 dòng, không giải thích.`;
const STORY={
  imgs:[],                 // đường dẫn ảnh / thư mục, đúng thứ tự cảnh
  pack:localStorage.getItem("advn_story_image_pack")||"",
  packTitle:"",            // tiêu đề sở hữu gói ảnh; chặn mượn ảnh truyện trước
  flow_pack:localStorage.getItem("advn_story_flow_pack")||"",
  flow_packTitle:"",       // tiêu đề sở hữu gói Video AI Flow
  sel:-1,                  // ảnh đang xem trước
  step:Math.max(0,Math.min(7,Number(localStorage.getItem("advn_story_step"))||0)),
  aspect:localStorage.getItem("advn_aspect")||"16:9",
  fps:30, kieu:"chuyen_dong",
  film_look:localStorage.getItem("advn_story_film_look")||"none",
  nhac_enabled:true, sub_enabled:true,
  visual_mode:["flow_video","gemini_image","none"].includes(localStorage.getItem("advn_story_visual_mode"))
    ?localStorage.getItem("advn_story_visual_mode"):"flow_video",
  flow_engine:localStorage.getItem("advn_story_flow_engine")==="flow"?"flow":"aistudio",
  flow_style:localStorage.getItem("advn_story_flow_style")||"canh_ba_2d",
  flow_pacing:["auto_full","full_8s","full_16s","full_24s","full_45s","fixed"].includes(localStorage.getItem("advn_story_flow_pacing"))
    ?localStorage.getItem("advn_story_flow_pacing"):"auto_full",
  flow_scene_count:Math.max(2,Math.min(200,Number(localStorage.getItem("advn_story_flow_scenes"))||24)),
  flow_clip_duration:[5,8,10,12,15].includes(Number(localStorage.getItem("advn_story_flow_clip_dur")))
    ?Number(localStorage.getItem("advn_story_flow_clip_dur")):10,
  flow_resolution:["360p","720p","1080p"].includes(localStorage.getItem("advn_story_flow_res"))
    ?localStorage.getItem("advn_story_flow_res"):"720p",
  auto_images:localStorage.getItem("advn_auto_images")!=="0",
  auto_youtube_thumb:localStorage.getItem("advn_auto_yt_thumb")!=="0",
  auto_youtube_desc:localStorage.getItem("advn_auto_yt_desc")!=="0",
  scene_count:Math.max(6,Math.min(60,Number(localStorage.getItem("advn_story_scene_count"))||14)),
  auto_voice:localStorage.getItem("advn_auto_voice")!=="0",
  multi_voice:localStorage.getItem("advn_multi_voice")!=="0",
  cta_enabled:localStorage.getItem("advn_story_cta_enabled")!=="0",
  cta_text:DEFAULT_STORY_CTA,
  cta_positions:localStorage.getItem("advn_story_cta_positions")||"12,55",
  cta_speed:Math.max(1,Math.min(2,Number(localStorage.getItem("advn_story_cta_speed"))||2)),
  logo_enabled:localStorage.getItem("advn_story_logo_enabled")==="1",
  logo_path:localStorage.getItem("advn_story_logo_path")||"",
  logo_position:localStorage.getItem("advn_story_logo_position")||"top-right",
  logo_width:Math.max(4,Math.min(40,Number(localStorage.getItem("advn_story_logo_width"))||12)),
  logo_opacity:Math.max(5,Math.min(100,Number(localStorage.getItem("advn_story_logo_opacity"))||82)),
  source_keyword:"", source_count:10, source_provider:"all", source_results:[], source_selected:[],
  source_links:"", source_videos:[], source_status:"", source_sel:0,
  source_clips:[], cut_status:"", cut_done:0, cut_total:0,
  source_effect:"tinh", source_cover:"none",
  source_clip_min_minutes:Math.max(.1,Number(localStorage.getItem("advn_source_clip_min"))||5),
  source_clip_max_minutes:Math.max(.1,Number(localStorage.getItem("advn_source_clip_max"))||10),
  source_random:localStorage.getItem("advn_source_random")!=="0",
  source_random_seed:Number(localStorage.getItem("advn_source_seed"))||Date.now(),
  source_zoom:Math.max(40,Math.min(220,Number(localStorage.getItem("advn_source_zoom"))||100)),
  source_x:Math.max(0,Math.min(100,Number(localStorage.getItem("advn_source_x"))||50)),
  source_y:Math.max(0,Math.min(100,Number(localStorage.getItem("advn_source_y"))||50)),
  source_crop_left:0, source_crop_right:0, source_crop_top:0, source_crop_bottom:0,
  character_enabled:localStorage.getItem("advn_story_character_enabled")==="1",
  character_scale:Math.max(.55,Math.min(1.8,Number(localStorage.getItem("advn_story_character_scale"))||1)),
  character_opacity:Math.max(25,Math.min(100,Number(localStorage.getItem("advn_story_character_opacity"))||92)),
  sub:{size:48,color:"#FFFFFF",outline:2,bold:true,
       align:"bottom-center",margin_v:90},
};
function rerenderMode(){
  if(MODE==="story") renderStory();
  else if(MODE==="tools") renderVideoTools();
  else if(MODE==="ideas") renderIdeas();
  else renderPanel();
}
function setMode(m){
  MODE=["dub","story","tools","ideas"].includes(m)?m:"dub";
  localStorage.setItem("advn_mode",MODE);
  document.body.dataset.mode=MODE;
  document.getElementById("storyMain").style.display=MODE==="story"?"grid":"none";
  document.getElementById("videoToolsMain").style.display=MODE==="tools"?"block":"none";
  document.getElementById("ideasMain").style.display=MODE==="ideas"?"block":"none";
  document.getElementById("mDub").classList.toggle("on",MODE==="dub");
  document.getElementById("mStory").classList.toggle("on",MODE==="story");
  document.getElementById("mVideoTools").classList.toggle("on",MODE==="tools");
  document.getElementById("mIdeas").classList.toggle("on",MODE==="ideas");
  if(MODE==="story"){ loadManualVoices(false); loadNhacNen(false); renderStory(); }
  else if(MODE==="tools") renderVideoTools();
  else if(MODE==="ideas"){
    const provider=document.getElementById("ideaProvider");
    if(provider) provider.value=IDEAS.provider||"browser";
    ideasLoadCatalog();
    ideasLoad(false);
  }
  else renderPanel();
}
