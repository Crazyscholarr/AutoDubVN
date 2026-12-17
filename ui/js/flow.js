"use strict";
/* Cài đặt → Google Flow: tài khoản Google RIÊNG cho tạo video bằng Flow. */
let FLOW_STATUS=null, FLOW_BUSY="", FLOW_ERROR="";

async function flowLoadStatus(){
  try{ FLOW_STATUS=await api("/api/flow/status"); FLOW_ERROR=""; }
  catch(e){ FLOW_ERROR="Không đọc được trạng thái Flow: "+e.message; }
  if(SETTINGS_TAB==="flow") renderSettingsModal();
  if(MODE==="story"&&typeof renderStoryPanel==="function") renderStoryPanel();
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
  if(!FLOW_STATUS&&!FLOW_ERROR){ body.innerHTML=`<div class="settings-group"><p>Đang đọc trạng thái Flow…</p></div>`; flowLoadStatus(); return; }
  const s=FLOW_STATUS||{}, busy=!!FLOW_BUSY;
  const state=s.logged_in===true
    ?`<div class="ready-line"><span>✓</span><div><b>Đã đăng nhập: ${esc(s.name||"")} · ${esc(s.email||"")}</b>
       <small>${s.credits?`Còn ${esc(s.credits)} tín dụng Flow · `:""}kiểm tra lúc ${esc(s.checked_at||"")}</small></div></div>`
    :s.logged_in===false
    ?`<div class="settings-warning">Chưa đăng nhập hoặc phiên đã hết hạn${s.checked_at?` (kiểm tra lúc ${esc(s.checked_at)})`:""}. Bấm <b>Mở cửa sổ đăng nhập Flow</b>.</div>`
    :`<div class="settings-warning">${s.profile_exists?"Đã có hồ sơ Flow nhưng chưa kiểm tra. Bấm <b>Kiểm tra đăng nhập</b>.":"Chưa có tài khoản Flow. Bấm <b>Mở cửa sổ đăng nhập Flow</b> để bắt đầu."}</div>`;
  body.innerHTML=`<div class="settings-group">
    <div class="ai-note"><span>🎬</span><p><b>Google Flow · tài khoản riêng.</b> Dùng để biến từng cảnh truyện thành clip hoạt hình.
      Tách hẳn với hồ sơ trình duyệt khác, nên bạn có thể dùng tài khoản Google có gói <b>AI Ultra/Pro</b> chỉ cho Flow.</p></div>
    ${state}
    <div class="export-path"><span>Hồ sơ trình duyệt Flow</span><b>${esc(s.profile_name||"browser_profile_flow")}</b></div>
    ${FLOW_ERROR?`<p role="alert">${esc(FLOW_ERROR)}</p>`:""}
    ${busy?`<p role="status">${esc(FLOW_BUSY)}</p>`:""}
    <div class="rowbtns">
      <button class="btn pri" ${busy?"disabled":""} onclick="flowLogin()">Mở cửa sổ đăng nhập Flow</button>
      <button class="btn" ${busy?"disabled":""} onclick="flowCheck()">Kiểm tra đăng nhập</button>
      <button class="btn" ${busy||!s.profile_exists?"disabled":""} onclick="flowLogout()">Đăng xuất / đổi tài khoản</button>
    </div>
    <div class="hint">Sau khi đăng nhập 1 lần tại đây, đóng trình duyệt rồi vào <b>Video kể chuyện</b>:
      app sẽ tự dùng tài khoản Flow này để <b>tạo Video AI từ kịch bản (/video)</b> hoặc <b>chuyển ảnh minh hoạ thành Video AI (/animate)</b>
      ở chế độ tiết kiệm tín dụng <b>x1</b> rồi tự ghép giọng đọc, nhạc nền và phụ đề.</div>
  </div>`;
}
