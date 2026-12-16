/* Cache management is loaded only when its settings tab is opened. */
let CACHE_INFO=null, CACHE_LOADING=false, CACHE_CLEANING=false, CACHE_ERROR="", CACHE_RESULT="";
const CACHE_SELECTED=new Set(["temp","media"]);
function cacheSize(bytes){
  if(bytes<1024) return `${bytes} B`;
  const units=["KB","MB","GB","TB"];
  let n=bytes/1024, i=0;
  while(n>=1024&&i<units.length-1){n/=1024;i++;}
  return `${n.toFixed(2)} ${units[i]}`;
}
function renderCacheSettings(body){
  if(!CACHE_INFO&&!CACHE_LOADING&&!CACHE_ERROR) { refreshCache(); return; }
  const groups=CACHE_INFO?.groups||[], busy=CACHE_LOADING||CACHE_CLEANING;
  const total=groups.reduce((sum,g)=>sum+g.bytes,0);
  body.innerHTML=`<div class="settings-group">
    <h3>Dọn cache · ${cacheSize(total)}</h3>
    <p>Giữ nguyên video xuất, phụ đề, dự án, model và phiên đăng nhập. File tạm đã xoá sẽ cần xử lý lại khi tiếp tục dự án.</p>
    ${CACHE_INFO?`<p style="overflow-wrap:anywhere">Thư mục ứng dụng: ${esc(CACHE_INFO.root)}</p>`:""}
    <div class="settings-checks">${groups.map(g=>`<label><input type="checkbox"
      ${CACHE_SELECTED.has(g.id)?"checked":""} ${busy?"disabled":""}
      onchange="if(this.checked)CACHE_SELECTED.add('${g.id}');else CACHE_SELECTED.delete('${g.id}');renderSettingsModal()">
      <span><b>${esc(g.label)} — ${cacheSize(g.bytes)} (${g.files} file)</b><br>${esc(g.description)}</span></label>`).join("")}</div>
    ${CACHE_ERROR?`<p role="alert">${esc(CACHE_ERROR)}</p>`:""}
    ${CACHE_INFO?.errors?.length?`<p role="alert">Một số file không đọc được; dung lượng thống kê có thể chưa đầy đủ.</p>`:""}
    <p role="status">${busy?(CACHE_CLEANING?"Đang dọn cache…":"Đang tính dung lượng…"):esc(CACHE_RESULT)}</p>
    <button class="btn" onclick="refreshCache()" ${busy?"disabled":""}>Quét lại</button>
    <button class="btn pri" onclick="cleanSelectedCache()" ${busy||!groups.some(g=>CACHE_SELECTED.has(g.id)&&g.files)?"disabled":""}>Dọn cache đã chọn</button>
  </div>`;
}
async function refreshCache(){
  if(CACHE_LOADING||CACHE_CLEANING) return;
  CACHE_LOADING=true; CACHE_ERROR="";
  if(SETTINGS_TAB==="cache") renderSettingsModal();
  try { CACHE_INFO=await api("/api/cache"); }
  catch(e){ CACHE_ERROR="Không đọc được cache: "+e.message; }
  finally { CACHE_LOADING=false; if(SETTINGS_TAB==="cache") renderSettingsModal(); }
}
async function cleanSelectedCache(){
  if(CACHE_LOADING||CACHE_CLEANING) return;
  const groups=(CACHE_INFO?.groups||[]).filter(g=>CACHE_SELECTED.has(g.id)&&g.files);
  if(!groups.length) return;
  const size=cacheSize(groups.reduce((n,g)=>n+g.bytes,0));
  if(!confirm(`Xoá ${size} cache đã chọn?\n${groups.map(g=>g.label).join(", ")}\nFile tạm và checkpoint sẽ phải tạo lại. Thao tác không thể hoàn tác.`)) return;
  CACHE_CLEANING=true; CACHE_ERROR=""; CACHE_RESULT=""; renderSettingsModal();
  try {
    const r=await api("/api/cache/clean",{groups:groups.map(g=>g.id)});
    CACHE_RESULT=`Đã xoá ${r.files} file, giải phóng ${cacheSize(r.bytes)}.`;
    if(r.failed_count) CACHE_RESULT+=` Có ${r.failed_count} lỗi đọc/xoá; file bị khoá được giữ lại. Hãy đóng ứng dụng đang dùng file rồi thử lại.`;
  } catch(e){ CACHE_ERROR="Không dọn được cache: "+e.message; }
  finally {
    try { CACHE_INFO=await api("/api/cache"); }
    catch(e){ CACHE_ERROR+=" Không cập nhật được dung lượng: "+e.message; }
    CACHE_CLEANING=false;
    if(SETTINGS_TAB==="cache") renderSettingsModal();
  }
}
