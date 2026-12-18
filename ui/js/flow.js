"use strict";
/* Cài đặt → Video AI: tài khoản Google RIÊNG cho Google AI Studio (Gemini Omni) & Google Flow. */
let FLOW_STATUS=null, FLOW_BUSY="", FLOW_ERROR="";
let AISTUDIO_STATUS=null, AISTUDIO_BUSY="", AISTUDIO_ERROR="";

async function aistudioLoadStatus(){
  try{ AISTUDIO_STATUS=await api("/api/aistudio/status"); AISTUDIO_ERROR=""; }
  catch(e){ AISTUDIO_ERROR="Không đọc được trạng thái AI Studio: "+e.message; }
  if(SETTINGS_TAB==="flow") renderSettingsModal();
  if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
}
async function flowLoadStatus(){
  await Promise.all([
    (async()=>{
      try{ FLOW_STATUS=await api("/api/flow/status"); FLOW_ERROR=""; }
      catch(e){ FLOW_ERROR="Không đọc được trạng thái Flow: "+e.message; }
    })(),
    (async()=>{
      try{ AISTUDIO_STATUS=await api("/api/aistudio/status"); AISTUDIO_ERROR=""; }
      catch(e){ AISTUDIO_ERROR="Không đọc được trạng thái AI Studio: "+e.message; }
    })(),
  ]);
  if(SETTINGS_TAB==="flow") renderSettingsModal();
  if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
}
async function aistudioAction(path, busyText, okText){
  if(AISTUDIO_BUSY) return;
  AISTUDIO_BUSY=busyText; AISTUDIO_ERROR=""; renderSettingsModal();
  try{
    const r=await api(path,{});
    if(path!=="/api/aistudio/login") AISTUDIO_STATUS=r;
    if(okText) toast(typeof okText==="function"?okText(r):okText,"ok");
  }catch(e){ AISTUDIO_ERROR=e.message; toast(e.message,"err"); }
  finally{
    AISTUDIO_BUSY="";
    if(SETTINGS_TAB==="flow") renderSettingsModal();
    if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
  }
}
function aistudioLogin(){
  return aistudioAction("/api/aistudio/login","Đang mở Google AI Studio…",
    "Đã mở Google AI Studio (gemini-omni-1.2-flash). Đăng nhập tài khoản Ultra/Pro, bật Google Drive nếu được hỏi, rồi ĐÓNG HẾT cửa sổ đó và bấm Kiểm tra.");
}
function aistudioCheck(){
  return aistudioAction("/api/aistudio/check","Đang kiểm tra tài khoản AI Studio (khoảng 10–40 giây)…",
    r=>r.logged_in?`AI Studio đã đăng nhập: ${r.email}${r.tier?" ("+r.tier+")":""}`:"AI Studio chưa đăng nhập — bấm Mở cửa sổ đăng nhập AI Studio.");
}
function aistudioLogout(){
  if(!confirm("Đăng xuất Google AI Studio trên AutoDubVN?\nChỉ xoá hồ sơ trình duyệt riêng của AI Studio; tài khoản Google khác trên máy không bị ảnh hưởng.")) return;
  return aistudioAction("/api/aistudio/logout","Đang xoá hồ sơ AI Studio…","Đã đăng xuất Google AI Studio trên AutoDubVN.");
}

async function flowAction(path, busyText, okText){
  if(FLOW_BUSY) return;
  FLOW_BUSY=busyText; FLOW_ERROR=""; renderSettingsModal();
  try{
    const r=await api(path,{});
    if(path!=="/api/flow/login") FLOW_STATUS=r;
    if(okText) toast(typeof okText==="function"?okText(r):okText,"ok");
  }catch(e){ FLOW_ERROR=e.message; toast(e.message,"err"); }
  finally{
    FLOW_BUSY="";
    if(SETTINGS_TAB==="flow") renderSettingsModal();
    if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
  }
}
function flowLogin(){
  return flowAction("/api/flow/login","Đang mở trình duyệt…",
    "Đã mở Google Flow. Đăng nhập tài khoản có gói AI, rồi ĐÓNG HẾT cửa sổ đó và bấm Kiểm tra.");
}
function flowCheck(){
  return flowAction("/api/flow/check","Đang kiểm tra tài khoản Flow (khoảng 10–40 giây)…",
    r=>r.logged_in?`Flow đã đăng nhập: ${r.email}`:"Flow chưa đăng nhập — bấm Mở cửa sổ đăng nhập.");
}
function flowLogout(){
  if(!confirm("Đăng xuất Flow trên AutoDubVN?\nChỉ xoá hồ sơ trình duyệt riêng của Flow; tài khoản Google khác trên máy không bị ảnh hưởng.")) return;
  return flowAction("/api/flow/logout","Đang xoá hồ sơ Flow…","Đã đăng xuất Flow trên AutoDubVN.");
}

function renderFlowSettings(body){
  if(!FLOW_STATUS&&!FLOW_ERROR&&!AISTUDIO_STATUS&&!AISTUDIO_ERROR){
    body.innerHTML=`<div class="settings-group"><p>Đang đọc trạng thái Video AI…</p></div>`;
    flowLoadStatus();
    return;
  }
  const ai=AISTUDIO_STATUS||{}, aiBusy=!!AISTUDIO_BUSY;
  const aiState=ai.logged_in===true
    ?`<div class="ready-line"><span>✓</span><div><b>Đã đăng nhập: ${esc(ai.name||"")} · ${esc(ai.email||"")}${ai.tier?` [${esc(ai.tier)}]`:""}</b>
       <small>Model ${esc(ai.model||"gemini-omni-1.2-flash")} · kiểm tra lúc ${esc(ai.checked_at||"")}</small></div></div>`
    :ai.logged_in===false
    ?`<div class="settings-warning">Chưa đăng nhập hoặc phiên đã hết hạn${ai.checked_at?` (kiểm tra lúc ${esc(ai.checked_at)})`:""}. Bấm <b>Mở cửa sổ đăng nhập AI Studio</b>.</div>`
    :`<div class="settings-warning">${ai.profile_exists
        ?"Đã có hồ sơ AI Studio nhưng chưa kiểm tra. Bấm <b>Kiểm tra đăng nhập</b>."
        :ai.using_flow_fallback
        ?"Chưa tạo hồ sơ AI Studio riêng (nếu chạy ngay sẽ mượn tạm hồ sơ Flow bên dưới — nếu tài khoản đó chưa bật Google Drive sẽ bị tạm dừng). Hãy bấm <b>Mở cửa sổ đăng nhập AI Studio</b> để đăng nhập đúng tài khoản <b>Google AI Ultra</b> của bạn."
        :"Chưa có tài khoản AI Studio. Bấm <b>Mở cửa sổ đăng nhập AI Studio</b> để đăng nhập tài khoản Ultra/Pro."}</div>`;

  const s=FLOW_STATUS||{}, busy=!!FLOW_BUSY;
  const state=s.logged_in===true
    ?`<div class="ready-line"><span>✓</span><div><b>Đã đăng nhập: ${esc(s.name||"")} · ${esc(s.email||"")}</b>
       <small>${s.credits?`Còn ${esc(s.credits)} tín dụng Flow · `:""}kiểm tra lúc ${esc(s.checked_at||"")}</small></div></div>`
    :s.logged_in===false
    ?`<div class="settings-warning">Chưa đăng nhập hoặc phiên đã hết hạn${s.checked_at?` (kiểm tra lúc ${esc(s.checked_at)})`:""}. Bấm <b>Mở cửa sổ đăng nhập Flow</b>.</div>`
    :`<div class="settings-warning">${s.profile_exists?"Đã có hồ sơ Flow nhưng chưa kiểm tra. Bấm <b>Kiểm tra đăng nhập</b>.":"Chưa có tài khoản Flow. Bấm <b>Mở cửa sổ đăng nhập Flow</b> để bắt đầu."}</div>`;

  body.innerHTML=`
  <div class="settings-group">
    <div class="ai-note"><span>⚡</span><p><b>Google AI Studio Video · Gemini Omni 1.2 Flash (Khuyên dùng).</b>
      Tạo clip AI dài <b>3–15 giây</b> (360p / 720p / 1080p) từ kịch bản hoặc ảnh minh hoạ bằng tài khoản Google <b>AI Ultra/Pro</b>, không tốn tín dụng Google Flow.</p></div>
    ${aiState}
    ${ai.drive_warning?`<p role="alert">${esc(ai.drive_warning)}</p>`:""}
    <div class="export-path"><span>Hồ sơ trình duyệt AI Studio</span><b>${esc(ai.profile_name||"browser_profile_aistudio")}</b></div>
    ${AISTUDIO_ERROR?`<p role="alert">${esc(AISTUDIO_ERROR)}</p>`:""}
    ${aiBusy?`<p role="status">${esc(AISTUDIO_BUSY)}</p>`:""}
    <div class="rowbtns">
      <button class="btn pri" ${aiBusy?"disabled":""} onclick="aistudioLogin()">Mở cửa sổ đăng nhập AI Studio</button>
      <button class="btn" ${aiBusy?"disabled":""} onclick="aistudioCheck()">Kiểm tra đăng nhập</button>
      <button class="btn" ${aiBusy||!ai.profile_exists?"disabled":""} onclick="aistudioLogout()">Đăng xuất / đổi tài khoản</button>
    </div>
    <div class="hint">Mẹo: Đăng nhập đúng tài khoản <b>Google AI Ultra</b> (hoặc Pro đã bật lưu Google Drive), thử chạy 1 câu ngắn nếu AI Studio hỏi bật Google Drive, rồi <b>đóng hết cửa sổ đó</b> và bấm <b>Kiểm tra đăng nhập</b>.</div>
  </div>
  <div class="settings-group" style="margin-top:14px">
    <div class="ai-note"><span>🎬</span><p><b>Google Flow · tài khoản riêng (dự phòng).</b> Dùng để biến từng cảnh truyện thành clip 8s trên <code>flow.google.com</code>
      ở chế độ tiết kiệm tín dụng <b>x1</b>.</p></div>
    ${state}
    <div class="export-path"><span>Hồ sơ trình duyệt Flow</span><b>${esc(s.profile_name||"browser_profile_flow")}</b></div>
    ${FLOW_ERROR?`<p role="alert">${esc(FLOW_ERROR)}</p>`:""}
    ${busy?`<p role="status">${esc(FLOW_BUSY)}</p>`:""}
    <div class="rowbtns">
      <button class="btn" ${busy?"disabled":""} onclick="flowLogin()">Mở cửa sổ đăng nhập Flow</button>
      <button class="btn" ${busy?"disabled":""} onclick="flowCheck()">Kiểm tra đăng nhập</button>
      <button class="btn" ${busy||!s.profile_exists?"disabled":""} onclick="flowLogout()">Đăng xuất / đổi tài khoản</button>
    </div>
  </div>`;
}
