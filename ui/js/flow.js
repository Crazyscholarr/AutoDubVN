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
async function aistudioSaveAndTestKey(){
  if(AISTUDIO_BUSY) return;
  const inp=document.getElementById("aistudioApiKeyInput");
  const key=String((inp&&inp.value)||"").trim();
  if(!key&&!(AISTUDIO_STATUS&&AISTUDIO_STATUS.api_key_configured)){
    return toast("Hãy dán Gemini API Key (bắt đầu bằng AIza…) lấy từ aistudio.google.com/api-keys","warn");
  }
  AISTUDIO_BUSY="Đang kiểm tra & lưu Gemini API Key…"; AISTUDIO_ERROR=""; renderSettingsModal();
  try{
    const r=await api("/api/aistudio/test_key",{api_key:key,save:!!key});
    if(r&&r.status) AISTUDIO_STATUS=r.status;
    toast((r&&r.message)||"Gemini API Key hợp lệ và đã lưu!","ok");
  }catch(e){ AISTUDIO_ERROR=e.message; toast(e.message,"err"); }
  finally{
    AISTUDIO_BUSY="";
    if(SETTINGS_TAB==="flow") renderSettingsModal();
    if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
  }
}
async function aistudioClearKey(){
  if(AISTUDIO_BUSY) return;
  AISTUDIO_BUSY="Đang xoá Gemini API Key…"; AISTUDIO_ERROR=""; renderSettingsModal();
  try{
    AISTUDIO_STATUS=await api("/api/aistudio/api_key",{api_key:""});
    toast("Đã xoá Gemini API Key khỏi mục Video AI.","ok");
  }catch(e){ AISTUDIO_ERROR=e.message; toast(e.message,"err"); }
  finally{
    AISTUDIO_BUSY="";
    if(SETTINGS_TAB==="flow") renderSettingsModal();
    if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
  }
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
  const aiKeyState=ai.api_key_configured
    ?`<div class="ready-line"><span>✓</span><div><b>Đã kết nối Gemini Interactions API (${esc(ai.api_key_masked||"AIza…")})</b>
       <small>Model ${esc(ai.model||"gemini-omni-1.2-flash")} · chạy thẳng qua API chính thức, không mở trình duyệt &amp; không bị lỗi 403.</small></div></div>`
    :`<div class="settings-warning">Chưa cấu hình <b>Gemini API Key</b>. Google AI Studio Web hiện chặn trình duyệt tự động (403 Permission denied) — hãy dán <b>Gemini API Key</b> chính chủ bên dưới để tạo Video AI trực tiếp bằng <code>gemini-omni-1.2-flash</code>.</div>`;
  const aiState=ai.logged_in===true
    ?`<div class="ready-line"><span>✓</span><div><b>Hồ sơ web AI Studio: ${esc(ai.name||"")} · ${esc(ai.email||"")}${ai.tier?` [${esc(ai.tier)}]`:""}</b>
       <small>Kiểm tra lúc ${esc(ai.checked_at||"")}</small></div></div>`
    :ai.logged_in===false
    ?`<div class="hint">Hồ sơ web AI Studio chưa đăng nhập${ai.checked_at?` (kiểm tra lúc ${esc(ai.checked_at)})`:""}.</div>`
    :`<div class="hint">${ai.profile_exists
        ?"Đã có hồ sơ web AI Studio (dùng khi mở thủ công)."
        :"Chưa tạo hồ sơ web AI Studio (không bắt buộc nếu đã dán Gemini API Key ở trên)."}</div>`;

  const s=FLOW_STATUS||{}, busy=!!FLOW_BUSY;
  const state=s.logged_in===true
    ?`<div class="ready-line"><span>✓</span><div><b>Đã đăng nhập: ${esc(s.name||"")} · ${esc(s.email||"")}</b>
       <small>${s.credits?`Còn ${esc(s.credits)} tín dụng Flow · `:""}kiểm tra lúc ${esc(s.checked_at||"")}</small></div></div>`
    :s.logged_in===false
    ?`<div class="settings-warning">Chưa đăng nhập hoặc phiên đã hết hạn${s.checked_at?` (kiểm tra lúc ${esc(s.checked_at)})`:""}. Bấm <b>Mở cửa sổ đăng nhập Flow</b>.</div>`
    :`<div class="settings-warning">${s.profile_exists?"Đã có hồ sơ Flow nhưng chưa kiểm tra. Bấm <b>Kiểm tra đăng nhập</b>.":"Chưa có tài khoản Flow. Bấm <b>Mở cửa sổ đăng nhập Flow</b> để bắt đầu."}</div>`;

  body.innerHTML=`
  <div class="settings-group">
    <div class="ai-note"><span>⚡</span><p><b>Google AI Studio Video · Gemini Omni 1.2 Flash (Interactions API chính thức).</b>
      Tạo clip AI dài <b>3–15 giây</b> (360p / 720p / 1080p) trực tiếp qua REST API chính thức bằng <b>Gemini API Key</b> (dùng được gói <b>$100/tháng Google Developer Program</b> trên tài khoản Ultra).</p></div>
    ${aiKeyState}
    <div style="margin:8px 0">
      <input id="aistudioApiKeyInput" type="password" autocomplete="off"
        placeholder="${ai.api_key_configured?"Đã lưu ("+esc(ai.api_key_masked||"AIza…")+") — dán key mới để đổi":"Dán Gemini API Key (AIza…) từ aistudio.google.com/api-keys"}"
        style="width:100%">
    </div>
    <div class="rowbtns">
      <button class="btn pri" ${aiBusy?"disabled":""} onclick="aistudioSaveAndTestKey()">✓ Lưu &amp; Kiểm tra API Key</button>
      ${ai.api_key_configured?`<button class="btn" ${aiBusy?"disabled":""} onclick="aistudioClearKey()">Xoá API Key</button>`:""}
    </div>
    <div class="hint" style="margin-top:6px">Mẹo: Mở <code>aistudio.google.com/api-keys</code> trên Chrome thường của bạn → bấm <b>Create API key</b> → dán vào ô trên. Tự động dùng thay vì điều khiển web (tránh lỗi 403 chặn tự động hoá).</div>
    ${AISTUDIO_ERROR?`<p role="alert">${esc(AISTUDIO_ERROR)}</p>`:""}
    ${aiBusy?`<p role="status">${esc(AISTUDIO_BUSY)}</p>`:""}
    <details style="margin-top:10px">
      <summary style="cursor:pointer;color:var(--muted);font-size:12px">Hồ sơ trình duyệt AI Studio (dự phòng / mở thủ công)</summary>
      <div style="margin-top:8px">
        ${aiState}
        ${ai.drive_warning?`<p role="alert">${esc(ai.drive_warning)}</p>`:""}
        <div class="export-path"><span>Hồ sơ trình duyệt AI Studio</span><b>${esc(ai.profile_name||"browser_profile_aistudio")}</b></div>
        <div class="rowbtns">
          <button class="btn" ${aiBusy?"disabled":""} onclick="aistudioLogin()">Mở cửa sổ AI Studio</button>
          <button class="btn" ${aiBusy?"disabled":""} onclick="aistudioCheck()">Kiểm tra hồ sơ</button>
          <button class="btn" ${aiBusy||!ai.profile_exists?"disabled":""} onclick="aistudioLogout()">Xoá hồ sơ</button>
        </div>
      </div>
    </details>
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
