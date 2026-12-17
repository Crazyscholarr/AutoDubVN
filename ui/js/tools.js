"use strict";
function setVideoToolsTab(tab){
  VIDEO_TOOLS.tab=["download","cut","media","sub","viral","thumb"].includes(tab)?tab:"download";
  localStorage.setItem("advn_video_tools_tab",VIDEO_TOOLS.tab);
  renderVideoTools();
}
function videoToolName(path){
  const value=String(path||"");
  return value.split(/[\\/]/).pop()||value;
}
function videoToolFileRows(paths,removeFn){
  const list=Array.isArray(paths)?paths:[];
  if(!list.length) return `<div class="vt-empty">Chưa có file nào trong danh sách.</div>`;
  return `<div class="vt-files">${list.map((path,index)=>`<div class="vt-file" title="${esc(path)}">
    <span class="vt-file-no">${index+1}</span><span class="vt-file-info">
      <b>${esc(videoToolName(path))}</b><small>${esc(path)}</small></span>
    ${removeFn?`<button class="btn sm danger" onclick="${removeFn}(${index})" title="Bỏ khỏi danh sách">×</button>`:""}
  </div>`).join("")}</div>`;
}
function videoToolStatus(kind){
  const state=VIDEO_TOOLS.server||{};
  const active=state.active===kind&&state.working;
  const status=String(state[kind+"_status"]||"");
  const pct=Math.max(0,Math.min(100,Number(state[kind+"_pct"])||0));
  const done=Number(state[kind+"_done"])||0;
  const total=Number(state[kind+"_total"])||0;
  if(!active&&!status&&!state.error) return "";
  return `<div class="vt-status">
    <div class="vt-status-head"><b>${active?"Đang xử lý":"Trạng thái"}${total?` · ${done}/${total}`:""}</b>
      <strong>${Math.round(pct)}%</strong></div>
    <div class="vt-progress"><i style="width:${pct}%"></i></div>
    <div>${esc(status||(state.error?"Có lỗi xảy ra":"Đang chuẩn bị…"))}</div>
    ${state.error?`<div class="vt-error">${esc(state.error)}</div>`:""}
  </div>`;
}
function renderVideoTools(){
  const body=document.getElementById("videoToolsBody"); if(!body) return;
  for(const [id,t] of [["vtTabDownload","download"],["vtTabCut","cut"],["vtTabMedia","media"],["vtTabSub","sub"],["vtTabViral","viral"],["vtTabThumb","thumb"]]){
    document.getElementById(id)?.classList.toggle("on",VIDEO_TOOLS.tab===t);
  }
  const state=VIDEO_TOOLS.server||{};
  const working=!!state.working;
  const appBusy=!!ST.running&&!working;
  if(VIDEO_TOOLS.tab==="download") renderVtDownload(body,state,working,appBusy);
  else if(VIDEO_TOOLS.tab==="cut") renderVtCut(body,state,working,appBusy);
  else if(VIDEO_TOOLS.tab==="media") renderVtMedia(body,state,working,appBusy);
  else if(VIDEO_TOOLS.tab==="viral"&&typeof renderVtViral==="function") renderVtViral(body,state);
  else if(VIDEO_TOOLS.tab==="thumb"&&typeof renderVtThumb==="function") renderVtThumb(body);
  else renderVtSub(body);
}

/* ---------- Tab 1: Tải video / MP3 (yt-dlp) ---------- */
function renderVtDownload(body,state,working,appBusy){
  const files=VIDEO_TOOLS.download_files||[];
  const selected=new Set(VIDEO_TOOLS.search_selected||[]);
  const results=VIDEO_TOOLS.search_results||[];
  const searchRows=results.map((row,index)=>{
    const url=String(row.url||"");
    const meta=`${row.duration?fmt(row.duration):"?"} · ${row.channel||row.provider||"Nguồn video"}`;
    return `<label class="story-source-row"><input type="checkbox" ${selected.has(url)?"checked":""}
      onchange="videoToolToggleSearchResult(decodeURIComponent('${encodeURIComponent(url)}'),this.checked)">
      <span><b>${index+1}. ${esc(row.title||url)}</b><small>${esc(meta)}</small></span></label>`;
  }).join("");
  body.innerHTML=`<div class="vt-grid">
    <section class="vt-card"><h3>⇩ Tải video hoặc MP3 (YouTube, Bilibili, Douyin, TikTok…)</h3>
      <p class="vt-desc">Dùng yt-dlp nhẹ máy, chạy thuần CPU. Có thể tìm theo từ khoá hoặc dán trực tiếp nhiều link.</p>
      <div class="vt-options"><div class="vt-field"><label>Nguồn tìm kiếm</label>
        <select id="vtSearchProvider" ${working?"disabled":""}>
          <option value="all" ${VIDEO_TOOLS.search_provider==="all"?"selected":""}>Bilibili + YouTube + Douyin</option>
          <option value="bilibili" ${VIDEO_TOOLS.search_provider==="bilibili"?"selected":""}>Chỉ Bilibili</option>
          <option value="youtube" ${VIDEO_TOOLS.search_provider==="youtube"?"selected":""}>Chỉ YouTube</option>
          <option value="douyin" ${VIDEO_TOOLS.search_provider==="douyin"?"selected":""}>Chỉ Douyin</option>
          <option value="tiktok" ${VIDEO_TOOLS.search_provider==="tiktok"?"selected":""}>Chỉ TikTok</option>
          <option value="kuaishou" ${VIDEO_TOOLS.search_provider==="kuaishou"?"selected":""}>Chỉ Kuaishou</option>
        </select></div><div class="vt-field"><label>Số video muốn tìm</label>
        <input id="vtSearchCount" type="number" min="1" max="50" value="${VIDEO_TOOLS.search_count}" ${working?"disabled":""}></div></div>
      <div class="vt-field"><label>Từ khoá tìm kiếm (Việt / Trung / Anh)</label><div class="vt-folder-row">
        <input id="vtSearchKeyword" value="${esc(VIDEO_TOOLS.search_keyword)}" ${working?"disabled":""}
          placeholder="cảnh làng quê / rural rainy walk / 农村风景"
          onkeydown="if(event.key==='Enter'){event.preventDefault();videoToolSearch()}">
        <button class="btn" ${working||appBusy?"disabled":""} onclick="videoToolSearch()">⌕ Tìm video</button>
      </div></div>
      ${results.length?`<div class="vt-search-head"><span>Kết quả tìm kiếm (${selected.size}/${results.length} đã chọn)</span>
        <div><button class="btn sm" onclick="videoToolSelectAllSearch(true)">Chọn hết</button>
        <button class="btn sm" onclick="videoToolSelectAllSearch(false)">Bỏ chọn</button></div></div>
        <div class="story-source-results">${searchRows}</div>`
        :`<div class="vt-search-status">${esc(state.search_status||"Kết quả tìm kiếm sẽ hiện ngay tại đây.")}</div>`}
      <div class="vt-separator"><span>HOẶC DÁN LINK TRỰC TIẾP</span></div>
      <div class="vt-field"><label>Mỗi dòng một link</label>
        <textarea id="vtDownloadLinks" ${working?"disabled":""}
          placeholder="https://www.youtube.com/watch?v=...\nhttps://www.bilibili.com/video/BV...\nhttps://www.douyin.com/video/...">${esc(VIDEO_TOOLS.links)}</textarea></div>
      <div class="vt-field"><label>Thư mục lưu</label><div class="vt-folder-row">
        <input id="vtDownloadOutput" value="${esc(VIDEO_TOOLS.download_output)}" ${working?"disabled":""}
          placeholder="Để trống: tự lưu vào downloads/audio_background">
        <button class="btn" ${working?"disabled":""} onclick="videoToolPickOutput('download')">📁 Chọn thư mục</button>
      </div></div>
      <div class="vt-options"><div class="vt-field"><label>Chất lượng video</label>
        <select id="vtDownloadQuality" ${working?"disabled":""}>
          <option value="360" ${VIDEO_TOOLS.quality==="360"?"selected":""}>360p · rất nhẹ</option>
          <option value="480" ${VIDEO_TOOLS.quality==="480"?"selected":""}>480p · tiết kiệm ổ đĩa</option>
          <option value="720" ${VIDEO_TOOLS.quality==="720"?"selected":""}>720p · cân bằng (khuyên dùng)</option>
          <option value="1080" ${VIDEO_TOOLS.quality==="1080"?"selected":""}>1080p · Full HD</option>
          <option value="best" ${VIDEO_TOOLS.quality==="best"?"selected":""}>Nét nhất có thể</option>
        </select></div><div class="vt-field"><label>Số luồng tải đồng thời</label>
        <select id="vtDownloadWorkers" ${working?"disabled":""} onchange="VIDEO_TOOLS.workers=+this.value;localStorage.setItem('advn_vt_workers',this.value)">
          <option value="1" ${VIDEO_TOOLS.workers===1?"selected":""}>1 luồng (máy yếu / mạng chậm)</option>
          <option value="2" ${VIDEO_TOOLS.workers===2?"selected":""}>2 luồng (cân bằng)</option>
          <option value="3" ${VIDEO_TOOLS.workers===3?"selected":""}>3 luồng (nhanh nhất)</option>
        </select></div></div>
      <label class="vt-chk"><input type="checkbox" ${VIDEO_TOOLS.audio_only?"checked":""} ${working?"disabled":""}
        onchange="VIDEO_TOOLS.audio_only=this.checked;renderVideoTools()"> Chỉ lấy âm thanh MP3 (192 kbps) — tiện tải nhạc nền / podcast</label>
      <div class="vt-actions">
        ${working&&state.active==="download"?`<button class="btn danger" onclick="cancelRun()">■ Dừng tải</button>`:""}
        <button class="btn pri" ${working||appBusy?"disabled":""} onclick="videoToolRunDownload()">⇩ ${VIDEO_TOOLS.audio_only?"TẢI FILE MP3":"TẢI VIDEO"}</button>
      </div>${appBusy?`<div class="vt-note">Một tác vụ khác của AutoDubVN đang chạy. Hãy chờ hoàn tất.</div>`:""}
      ${videoToolStatus("download")}
    </section>
    <aside class="vt-card"><div class="vt-summary"><span>File đã tải</span><b>${files.length} file</b></div>
      ${videoToolFileRows(files,null)}
      <div class="vt-actions">
        <button class="btn" ${!files.length?"disabled":""} onclick="videoToolOpenFolder('download')">📂 Mở thư mục</button>
        <button class="btn" ${!files.length?"disabled":""} onclick="videoToolUseDownloadsForCut()">✂ Đưa sang cắt</button>
        <button class="btn" ${!files.length?"disabled":""} onclick="videoToolImportToStory('download')">🎬 Dùng cho Video kể chuyện</button>
      </div><div class="vt-note">File tải xong nằm riêng; chỉ khi bấm “Dùng cho Video kể chuyện” mới nạp vào kho video nền.</div>
    </aside></div>`;
}

/* ---------- Tab 2: Cắt · Tách cảnh · Bỏ khoảng lặng ---------- */
function renderVtCut(body,state,working,appBusy){
  const inputs=VIDEO_TOOLS.cut_inputs||[], files=VIDEO_TOOLS.cut_files||[];
  const mode=VIDEO_TOOLS.cut_mode||"segment";
  let optsHtml="";
  if(mode==="segment"){
    optsHtml=`<div class="vt-options">
      <div class="vt-field"><label>Đoạn ngắn nhất (phút)</label><input id="vtCutMin" type="number" min="0.1" max="180" step="0.5" value="${VIDEO_TOOLS.min_minutes}" ${working?"disabled":""}></div>
      <div class="vt-field"><label>Đoạn dài nhất (phút)</label><input id="vtCutMax" type="number" min="0.1" max="180" step="0.5" value="${VIDEO_TOOLS.max_minutes}" ${working?"disabled":""}></div>
    </div><div class="vt-note">Cắt sao chép luồng (stream-copy kiểu LosslessCut): nhanh gần như tức thì, giữ 100% độ nét gốc, không tốn CPU/GPU.</div>`;
  }else if(mode==="range"){
    optsHtml=`<div class="vt-options">
      <div class="vt-field"><label>Bắt đầu từ (giây)</label><input id="vtRangeStart" type="number" min="0" step="0.5" value="${VIDEO_TOOLS.range_start}" ${working?"disabled":""}></div>
      <div class="vt-field"><label>Kết thúc tại (giây, bỏ trống = hết video)</label><input id="vtRangeEnd" type="number" min="0" step="0.5" value="${esc(VIDEO_TOOLS.range_end)}" placeholder="Ví dụ: 90" ${working?"disabled":""}></div>
    </div><label class="vt-chk"><input id="vtRangeAccurate" type="checkbox" ${VIDEO_TOOLS.range_accurate?"checked":""} ${working?"disabled":""}
      onchange="VIDEO_TOOLS.range_accurate=this.checked"> Cắt chính xác từng khung hình (mã hoá lại nhẹ thay vì bám keyframe)</label>`;
  }else if(mode==="scenes"){
    optsHtml=`<div class="vt-options">
      <div class="vt-field"><label>Độ nhạy chuyển cảnh (0.15 = nhạy · 0.45 = ít cảnh)</label><input id="vtSceneThresh" type="number" min="0.1" max="0.9" step="0.05" value="${VIDEO_TOOLS.scene_threshold}" ${working?"disabled":""}></div>
      <div class="vt-field"><label>Cảnh ngắn nhất (giây)</label><input id="vtSceneMin" type="number" min="0.5" max="60" step="0.5" value="${VIDEO_TOOLS.min_scene_seconds}" ${working?"disabled":""}></div>
    </div><div class="vt-note">Kiểu PySceneDetect chạy thuần CPU: tự phát hiện điểm chuyển góc máy rồi cắt từng cảnh không giảm nét.</div>`;
  }else{
    optsHtml=`<div class="vt-options">
      <div class="vt-field"><label>Ngưỡng coi là im lặng (dB)</label><input id="vtSilDb" type="number" min="-60" max="-15" step="1" value="${VIDEO_TOOLS.silence_db}" ${working?"disabled":""}></div>
      <div class="vt-field"><label>Bỏ đoạn lặng dài hơn (giây)</label><input id="vtSilMin" type="number" min="0.2" max="5" step="0.1" value="${VIDEO_TOOLS.min_silence}" ${working?"disabled":""}></div>
    </div><div class="vt-field"><label>Giữ đệm quanh lời nói (giây)</label><input id="vtSilMargin" type="number" min="0" max="0.8" step="0.05" value="${VIDEO_TOOLS.silence_margin}" ${working?"disabled":""}></div>
    <div class="vt-note">Kiểu Auto-Editor: tự phát hiện và cắt bỏ khoảng trống/nghỉ dài trong video nói chuyện hoặc file âm thanh (MP3/WAV) để tiết tấu gọn gàng hơn.</div>`;
  }
  body.innerHTML=`<div class="vt-grid">
    <section class="vt-card"><h3>✂ Cắt · Tách cảnh · Bỏ khoảng lặng</h3>
      <div class="vt-mode-pills">
        <button class="btn sm ${mode==="segment"?"pri":""}" onclick="videoToolSetCutMode('segment')">Chia đều theo thời lượng</button>
        <button class="btn sm ${mode==="range"?"pri":""}" onclick="videoToolSetCutMode('range')">Cắt đoạn [Từ → Đến]</button>
        <button class="btn sm ${mode==="scenes"?"pri":""}" onclick="videoToolSetCutMode('scenes')">Tách theo chuyển cảnh</button>
        <button class="btn sm ${mode==="silence"?"pri":""}" onclick="videoToolSetCutMode('silence')">Tự bỏ khoảng lặng</button>
      </div>
      <div class="vt-actions" style="margin-top:8px">
        <button class="btn pri" ${working?"disabled":""} onclick="videoToolPickCutVideos()">▣ Chọn file</button>
        <button class="btn" ${working?"disabled":""} onclick="videoToolPickCutFolder()">📁 Thêm thư mục</button>
        <button class="btn danger" ${working||!inputs.length?"disabled":""} onclick="videoToolClearCutInputs()">Xoá danh sách</button>
      </div>
      <div class="vt-summary" style="margin-top:12px"><span>Danh sách nguồn đã chọn</span><b>${inputs.length} mục</b></div>
      ${videoToolFileRows(inputs,"videoToolRemoveCutInput")}
      <div class="vt-field" style="margin-top:12px"><label>Thư mục lưu kết quả</label><div class="vt-folder-row">
        <input id="vtCutOutput" value="${esc(VIDEO_TOOLS.cut_output)}" ${working?"disabled":""}
          placeholder="Để trống: tự tạo trong downloads/video_segments">
        <button class="btn" ${working?"disabled":""} onclick="videoToolPickOutput('cut')">📁 Chọn thư mục</button>
      </div></div>
      ${optsHtml}
      <div class="vt-actions">
        ${working&&state.active==="cut"?`<button class="btn danger" onclick="cancelRun()">■ Dừng</button>`:""}
        <button class="btn pri" ${working||appBusy||!inputs.length?"disabled":""} onclick="videoToolRunCut()">✂ BẮT ĐẦU XỬ LÝ (${inputs.length})</button>
      </div>${appBusy?`<div class="vt-note">Một tác vụ khác của AutoDubVN đang chạy.</div>`:""}
      ${videoToolStatus("cut")}
    </section>
    <aside class="vt-card"><div class="vt-summary"><span>Kết quả đã tạo</span><b>${files.length} file</b></div>
      ${videoToolFileRows(files,null)}
      <div class="vt-actions"><button class="btn" ${!files.length?"disabled":""} onclick="videoToolOpenFolder('cut')">📂 Mở thư mục</button>
        <button class="btn pri" ${!files.length?"disabled":""} onclick="videoToolImportToStory('cut')">🎬 Dùng cho Video kể chuyện</button></div>
      <div class="vt-note">Các đoạn cắt có thể dùng trực tiếp làm nguồn phát ngẫu nhiên trong Video kể chuyện.</div>
    </aside></div>`;
}

/* ---------- Tab 3: Nối · Nén · Tách âm · Xoá tiếng ---------- */
function renderVtMedia(body,state,working,appBusy){
  const inputs=VIDEO_TOOLS.media_inputs||[], files=VIDEO_TOOLS.media_files||[];
  const act=VIDEO_TOOLS.media_action||"merge";
  let opts="";
  if(act==="merge"){
    opts=`<div class="vt-note">Nối nhiều video theo đúng thứ tự danh sách. Cùng định dạng sẽ nối trực tiếp không nén lại (chỉ vài giây); khác định dạng tự chuẩn hoá an toàn.</div>`;
  }else if(act==="extract_audio"){
    opts=`<div class="vt-field"><label>Định dạng âm thanh xuất</label>
      <select id="vtAudioFmt" onchange="VIDEO_TOOLS.audio_format=this.value">
        <option value="mp3" ${VIDEO_TOOLS.audio_format==="mp3"?"selected":""}>MP3 (192 kbps · phổ biến, nhẹ)</option>
        <option value="m4a" ${VIDEO_TOOLS.audio_format==="m4a"?"selected":""}>M4A (copy trực tiếp nếu video là AAC)</option>
        <option value="wav" ${VIDEO_TOOLS.audio_format==="wav"?"selected":""}>WAV (48 kHz · không nén)</option>
        <option value="flac" ${VIDEO_TOOLS.audio_format==="flac"?"selected":""}>FLAC (nén không mất chất lượng)</option>
      </select></div>`;
  }else if(act==="mute"){
    opts=`<div class="vt-note">Xoá sạch tiếng gốc bằng sao chép luồng hình (stream-copy): siêu nhanh, không giảm chất lượng, dùng làm video nền cho Video kể chuyện.</div>`;
  }else{
    opts=`<div class="vt-options">
      <div class="vt-field"><label>Độ phân giải tối đa</label>
        <select id="vtCompHeight" onchange="VIDEO_TOOLS.compress_height=+this.value">
          <option value="720" ${VIDEO_TOOLS.compress_height===720?"selected":""}>720p HD (nhẹ, nhanh)</option>
          <option value="1080" ${VIDEO_TOOLS.compress_height===1080?"selected":""}>1080p Full HD</option>
          <option value="0" ${VIDEO_TOOLS.compress_height===0?"selected":""}>Giữ nguyên độ phân giải gốc</option>
        </select></div>
      <div class="vt-field"><label>Mức nén CRF (18 nét · 23 cân bằng · 28 rất nhẹ)</label>
        <input id="vtCompCrf" type="number" min="16" max="32" value="${VIDEO_TOOLS.compress_crf}" onchange="VIDEO_TOOLS.compress_crf=+this.value||23"></div>
    </div><div class="vt-note">Chuyển mọi định dạng (HEVC, AV1, MKV, WEBM…) về MP4 H.264 8-bit tương thích mọi máy tính, điện thoại và CapCut.</div>`;
  }
  const labels={merge:"⚡ NỐI VIDEO",extract_audio:"♪ TÁCH ÂM THANH",mute:"🔇 XOÁ TIẾNG GỐC",compress:"📦 NÉN / CHUẨN HOÁ MP4"};
  const cantRun=working||appBusy||!inputs.length||(act==="merge"&&inputs.length<2);
  body.innerHTML=`<div class="vt-grid">
    <section class="vt-card"><h3>⚡ Nối · Nén · Tách âm · Xoá tiếng (kiểu LosslessCut / Vitool)</h3>
      <div class="vt-mode-pills">
        <button class="btn sm ${act==="merge"?"pri":""}" onclick="VIDEO_TOOLS.media_action='merge';renderVideoTools()">Nối nhiều video</button>
        <button class="btn sm ${act==="extract_audio"?"pri":""}" onclick="VIDEO_TOOLS.media_action='extract_audio';renderVideoTools()">Tách âm thanh</button>
        <button class="btn sm ${act==="mute"?"pri":""}" onclick="VIDEO_TOOLS.media_action='mute';renderVideoTools()">Xoá tiếng gốc</button>
        <button class="btn sm ${act==="compress"?"pri":""}" onclick="VIDEO_TOOLS.media_action='compress';renderVideoTools()">Nén nhẹ MP4</button>
      </div>
      <div class="vt-actions" style="margin-top:8px">
        <button class="btn pri" ${working?"disabled":""} onclick="videoToolPickMedia()">▣ Chọn file</button>
        <button class="btn danger" ${working||!inputs.length?"disabled":""} onclick="VIDEO_TOOLS.media_inputs=[];renderVideoTools()">Xoá danh sách</button>
      </div>
      <div class="vt-summary" style="margin-top:12px"><span>Danh sách file đầu vào</span><b>${inputs.length} file</b></div>
      ${videoToolFileRows(inputs,"videoToolRemoveMediaInput")}
      <div class="vt-field" style="margin-top:12px"><label>Thư mục lưu</label><div class="vt-folder-row">
        <input id="vtMediaOutput" value="${esc(VIDEO_TOOLS.media_output)}" ${working?"disabled":""}
          placeholder="Để trống: tự tạo trong downloads/media_tools">
        <button class="btn" ${working?"disabled":""} onclick="videoToolPickOutput('media')">📁 Chọn thư mục</button>
      </div></div>
      ${opts}
      <div class="vt-actions">
        ${working&&state.active==="media"?`<button class="btn danger" onclick="cancelRun()">■ Dừng</button>`:""}
        <button class="btn pri" ${cantRun?"disabled":""} onclick="videoToolRunMedia()">${labels[act]}</button>
      </div>
      ${videoToolStatus("media")}
    </section>
    <aside class="vt-card"><div class="vt-summary"><span>File kết quả</span><b>${files.length} file</b></div>
      ${videoToolFileRows(files,null)}
      <div class="vt-actions">
        <button class="btn" ${!files.length?"disabled":""} onclick="videoToolOpenFolder('media')">📂 Mở thư mục</button>
        <button class="btn" ${!files.length||act==="extract_audio"?"disabled":""} onclick="videoToolImportToStory('media')">🎬 Dùng cho Video kể chuyện</button>
      </div>
    </aside></div>`;
}

/* ---------- Tab 4: Phụ đề & Tự đồng bộ (ffsubsync / SubtitleEdit) ---------- */
function renderVtSub(body){
  const act=VIDEO_TOOLS.sub_action||"auto_sync";
  const busy=!!VIDEO_TOOLS.sub_busy;
  const res=VIDEO_TOOLS.sub_result;
  let extra="";
  if(act==="auto_sync"){
    extra=`<div class="vt-field"><label>Video / Âm thanh mẫu để khớp mốc tự động</label><div class="vt-folder-row">
        <input id="vtSubMedia" value="${esc(VIDEO_TOOLS.sub_media)}" placeholder="Chọn file video hoặc MP3/WAV…" onchange="VIDEO_TOOLS.sub_media=this.value">
        <button class="btn" ${busy?"disabled":""} onclick="videoToolPickSubMedia()">▣ Chọn video/audio</button>
      </div></div>
      <div class="vt-field"><label>Phạm vi dò lệch tối đa (± giây)</label>
        <input id="vtSubMaxOff" type="number" min="2" max="180" value="${VIDEO_TOOLS.sub_max_offset}" onchange="VIDEO_TOOLS.sub_max_offset=+this.value||30"></div>
      <div class="vt-note">Thuật toán tương quan phổ FFT kiểu <b>ffsubsync</b> (thuần CPU, ~1–2 giây): tự đo độ lệch giữa tiếng nói thật và phụ đề rồi dịch khớp chính xác tới 10 ms.</div>`;
  }else if(act==="shift"){
    extra=`<div class="vt-options">
        <div class="vt-field"><label>Dịch mốc thời gian (± giây, âm = sớm hơn)</label>
          <input id="vtSubOffset" type="number" step="0.05" value="${VIDEO_TOOLS.sub_offset}" onchange="VIDEO_TOOLS.sub_offset=+this.value||0"></div>
        <div class="vt-field"><label>Tỉ lệ tốc độ (1.0 = giữ nguyên; 25/23.976 ≈ 1.0427)</label>
          <input id="vtSubRatio" type="number" step="0.001" min="0.5" max="2.0" value="${VIDEO_TOOLS.sub_ratio}" onchange="VIDEO_TOOLS.sub_ratio=+this.value||1"></div>
      </div>`;
  }else if(act==="clean"){
    extra=`<div class="vt-note">Kiểu <b>SubtitleEdit</b>: tự gỡ thẻ HTML/ASS rác, sửa các dòng bị chồng đè thời gian, gộp dòng trùng liên tiếp và đánh số lại sạch sẽ.</div>`;
  }else{
    extra=`<div class="vt-note">Chuyển đổi nhanh giữa <b>SRT ↔ VTT (YouTube) ↔ ASS ↔ TXT kịch bản</b> (file TXT có thể đưa thẳng sang Video kể chuyện).</div>`;
  }
  const st=res?.stats||{};
  const summaryHtml=res?`<div class="vt-status">
    <div class="vt-status-head"><b>Đã xử lý xong · ${st.cues_after||0} dòng</b>
      <strong>${res.format.toUpperCase()}</strong></div>
    ${st.offset_seconds!==undefined?`<div>Độ lệch phát hiện: <b>${st.offset_seconds>=0?"+":""}${st.offset_seconds}s</b> · độ tin cậy ${st.confidence} · khớp giọng ${st.overlap_before}% → <b>${st.overlap_after}%</b></div>`:""}
    ${st.overlaps_fixed!==undefined?`<div>Sửa đè mốc: <b>${st.overlaps_fixed}</b> · bỏ trùng: <b>${st.duplicates_removed}</b> · gỡ thẻ rác: <b>${st.tags_stripped}</b></div>`:""}
    ${res.saved_path?`<div class="vt-note" style="margin-top:4px">Đã lưu: <b>${esc(res.saved_path)}</b></div>`:""}
  </div>`:"";
  body.innerHTML=`<div class="vt-grid">
    <section class="vt-card"><h3>♪ Phụ đề &amp; Tự động đồng bộ (kiểu ffsubsync / SubtitleEdit)</h3>
      <div class="vt-mode-pills">
        <button class="btn sm ${act==="auto_sync"?"pri":""}" onclick="VIDEO_TOOLS.sub_action='auto_sync';renderVideoTools()">Tự đồng bộ vào video</button>
        <button class="btn sm ${act==="shift"?"pri":""}" onclick="VIDEO_TOOLS.sub_action='shift';renderVideoTools()">Dịch mốc ± giây</button>
        <button class="btn sm ${act==="clean"?"pri":""}" onclick="VIDEO_TOOLS.sub_action='clean';renderVideoTools()">Dọn lỗi phụ đề</button>
        <button class="btn sm ${act==="convert"?"pri":""}" onclick="VIDEO_TOOLS.sub_action='convert';renderVideoTools()">Đổi SRT / VTT / TXT</button>
      </div>
      <div class="vt-field" style="margin-top:10px"><label>File phụ đề (.srt / .vtt / .ass)</label><div class="vt-folder-row">
        <input id="vtSubPath" value="${esc(VIDEO_TOOLS.sub_path)}" placeholder="Chọn file phụ đề hoặc dán nội dung bên dưới…" onchange="VIDEO_TOOLS.sub_path=this.value">
        <button class="btn" ${busy?"disabled":""} onclick="videoToolPickSubFile()">📂 Chọn file</button>
      </div></div>
      <div class="vt-field"><label>Hoặc dán trực tiếp nội dung SRT / VTT / ASS</label>
        <textarea id="vtSubText" rows="5" placeholder="1&#10;00:00:01,000 --> 00:00:03,500&#10;Xin chào..." oninput="VIDEO_TOOLS.sub_text=this.value">${esc(VIDEO_TOOLS.sub_text)}</textarea></div>
      ${extra}
      <div class="vt-field"><label>Định dạng lưu ra</label>
        <select id="vtSubFmt" onchange="VIDEO_TOOLS.sub_format=this.value">
          <option value="srt" ${VIDEO_TOOLS.sub_format==="srt"?"selected":""}>SRT (chuẩn phổ biến)</option>
          <option value="vtt" ${VIDEO_TOOLS.sub_format==="vtt"?"selected":""}>WebVTT (.vtt cho YouTube / web)</option>
          <option value="ass" ${VIDEO_TOOLS.sub_format==="ass"?"selected":""}>ASS (phụ đề định dạng nâng cao)</option>
          <option value="txt" ${VIDEO_TOOLS.sub_format==="txt"?"selected":""}>TXT (kịch bản chữ thuần, bỏ mốc thời gian)</option>
        </select></div>
      <div class="vt-actions">
        <button class="btn pri" ${busy?"disabled":""} onclick="videoToolRunSub()">${busy?"Đang xử lý…":"▶ CHẠY CÔNG CỤ PHỤ ĐỀ"}</button>
      </div>
    </section>
    <aside class="vt-card"><div class="vt-summary"><span>Xem trước kết quả</span><b>${res?(res.stats?.cues_after||0)+" dòng":"Chưa chạy"}</b></div>
      ${summaryHtml}
      <textarea class="vt-sub-preview" readonly placeholder="Kết quả phụ đề sau khi đồng bộ / dọn lỗi / chuyển đổi sẽ hiện tại đây…">${esc(res?.preview||"")}</textarea>
      <div class="vt-actions">
        <button class="btn" ${!res?.saved_path?"disabled":""} onclick="openOut(VIDEO_TOOLS.sub_result.saved_path)">📂 Mở thư mục</button>
        <button class="btn" ${!res?.preview?"disabled":""} onclick="videoToolCopySub()">📋 Chép kết quả</button>
        <button class="btn" ${!res?.preview?"disabled":""} onclick="videoToolSubToStory()">🎬 Đưa lời sang Video kể chuyện</button>
      </div>
    </aside></div>`;
}

/* ---------- Actions ---------- */
function videoToolSetCutMode(m){
  VIDEO_TOOLS.cut_mode=m;
  localStorage.setItem("advn_vt_cut_mode",m);
  renderVideoTools();
}
function videoToolToggleSearchResult(url,on){
  const selected=new Set(VIDEO_TOOLS.search_selected||[]);
  if(on) selected.add(url); else selected.delete(url);
  VIDEO_TOOLS.search_selected=[...selected];
  renderVideoTools();
}
function videoToolSelectAllSearch(on){
  VIDEO_TOOLS.search_selected=on?(VIDEO_TOOLS.search_results||[]).map(r=>String(r.url||"")).filter(Boolean):[];
  renderVideoTools();
}
async function videoToolSearch(){
  const keyword=(document.getElementById("vtSearchKeyword")?.value||VIDEO_TOOLS.search_keyword||"").trim();
  if(!keyword) return toast("Hãy nhập từ khoá tìm video","warn");
  const provider=document.getElementById("vtSearchProvider")?.value||"all";
  const limit=Math.max(1,Math.min(50,Number(document.getElementById("vtSearchCount")?.value)||10));
  VIDEO_TOOLS.search_keyword=keyword; VIDEO_TOOLS.search_provider=provider; VIDEO_TOOLS.search_count=limit;
  VIDEO_TOOLS.server={...(VIDEO_TOOLS.server||{}),search_status:"Đang tìm video…",error:""};
  renderVideoTools();
  try{
    const r=await api("/api/tools/search_videos",{keyword,provider,limit});
    VIDEO_TOOLS.search_results=r.results||[]; VIDEO_TOOLS.search_selected=[];
    VIDEO_TOOLS.server={...(VIDEO_TOOLS.server||{}),search_status:`Tìm thấy ${VIDEO_TOOLS.search_results.length} video`,error:""};
    renderVideoTools(); toast(`Tìm thấy ${VIDEO_TOOLS.search_results.length} video`,"ok");
  }catch(e){
    VIDEO_TOOLS.server={...(VIDEO_TOOLS.server||{}),search_status:"Tìm video thất bại",error:e.message||String(e)};
    renderVideoTools(); toast(e.message||String(e),"err");
  }
}
async function videoToolPickOutput(kind){
  let folder="";
  if(DESK()){
    try{ folder=await pywebview.api.pick_folder(); }
    catch(e){ return toast(e.message||String(e),"err"); }
  }else folder=prompt("Dán đường dẫn thư mục lưu:")||"";
  if(!folder) return;
  if(kind==="cut"){ VIDEO_TOOLS.cut_output=String(folder); localStorage.setItem("advn_vt_cut_output",VIDEO_TOOLS.cut_output); }
  else if(kind==="media"){ VIDEO_TOOLS.media_output=String(folder); localStorage.setItem("advn_vt_media_output",VIDEO_TOOLS.media_output); }
  else{ VIDEO_TOOLS.download_output=String(folder); localStorage.setItem("advn_vt_download_output",VIDEO_TOOLS.download_output); }
  renderVideoTools();
}
async function _pickMultiFiles(allowAudio){
  let files=[];
  if(DESK()){
    try{
      files=allowAudio&&pywebview.api.pick_media
        ?await pywebview.api.pick_media()
        :await pywebview.api.pick_video();
    }catch(e){ toast(e.message||String(e),"err"); return []; }
    if(files&&files.error){ toast(files.error,"err"); return []; }
  }else{
    const raw=prompt("Dán đường dẫn file, mỗi dòng một file:")||"";
    files=raw.split(/[\r\n]+/).map(x=>x.trim()).filter(Boolean);
  }
  return Array.isArray(files)?files:(files?[files]:[]);
}
async function videoToolPickCutVideos(){
  const files=await _pickMultiFiles(VIDEO_TOOLS.cut_mode==="silence");
  VIDEO_TOOLS.cut_inputs=[...new Set([...(VIDEO_TOOLS.cut_inputs||[]),...files.map(String)])];
  if(files.length) toast(`Đã thêm ${files.length} file vào danh sách`,"ok");
  renderVideoTools();
}
async function videoToolPickCutFolder(){
  let folder="";
  if(DESK()){ try{ folder=await pywebview.api.pick_folder(); }catch(e){ return toast(e.message||String(e),"err"); } }
  else folder=prompt("Dán đường dẫn thư mục video:")||"";
  if(!folder) return;
  VIDEO_TOOLS.cut_inputs=[...new Set([...(VIDEO_TOOLS.cut_inputs||[]),String(folder)])];
  renderVideoTools();
}
function videoToolRemoveCutInput(index){ VIDEO_TOOLS.cut_inputs.splice(index,1); renderVideoTools(); }
function videoToolClearCutInputs(){ VIDEO_TOOLS.cut_inputs=[]; renderVideoTools(); }

async function videoToolPickMedia(){
  const files=await _pickMultiFiles(false);
  VIDEO_TOOLS.media_inputs=[...new Set([...(VIDEO_TOOLS.media_inputs||[]),...files.map(String)])];
  if(files.length) toast(`Đã thêm ${files.length} file`,"ok");
  renderVideoTools();
}
function videoToolRemoveMediaInput(index){ VIDEO_TOOLS.media_inputs.splice(index,1); renderVideoTools(); }

async function videoToolRunDownload(){
  const pasted=document.getElementById("vtDownloadLinks")?.value||VIDEO_TOOLS.links||"";
  const links=[...new Set([...(VIDEO_TOOLS.search_selected||[]),
    ...String(pasted).split(/[\r\n]+/).map(x=>x.trim()).filter(Boolean)])].join("\n");
  const output=document.getElementById("vtDownloadOutput")?.value.trim()||"";
  const quality=document.getElementById("vtDownloadQuality")?.value||VIDEO_TOOLS.quality;
  const workers=Math.max(1,Math.min(3,Number(document.getElementById("vtDownloadWorkers")?.value)||VIDEO_TOOLS.workers||3));
  if(!String(links).trim()) return toast("Hãy chọn kết quả tìm kiếm hoặc dán ít nhất một link","warn");
  VIDEO_TOOLS.links=String(pasted); VIDEO_TOOLS.download_output=output; VIDEO_TOOLS.quality=quality; VIDEO_TOOLS.workers=workers;
  localStorage.setItem("advn_vt_download_output",output); localStorage.setItem("advn_vt_quality",quality);
  try{
    const r=await api("/api/tools/download_videos",{links,output_dir:output,quality,workers,audio_only:!!VIDEO_TOOLS.audio_only});
    VIDEO_TOOLS.download_output=r.output_dir||output;
    VIDEO_TOOLS.server={...(VIDEO_TOOLS.server||{}),working:true,active:"download",error:"",
      download_status:`Đang tải ${r.total||1} mục…`,download_pct:0};
    renderVideoTools(); toast("Đã bắt đầu tải","ok");
  }catch(e){ toast(e.message||String(e),"err"); }
}
async function videoToolRunCut(){
  const inputs=VIDEO_TOOLS.cut_inputs||[];
  if(!inputs.length) return toast("Hãy chọn ít nhất một file","warn");
  const mode=VIDEO_TOOLS.cut_mode||"segment";
  const output=document.getElementById("vtCutOutput")?.value.trim()||"";
  VIDEO_TOOLS.cut_output=output; localStorage.setItem("advn_vt_cut_output",output);
  const payload={paths:inputs,output_dir:output,mode};
  if(mode==="segment"){
    const min=Math.max(.1,Number(document.getElementById("vtCutMin")?.value)||5);
    const max=Math.max(min,Number(document.getElementById("vtCutMax")?.value)||10);
    VIDEO_TOOLS.min_minutes=min; VIDEO_TOOLS.max_minutes=max;
    localStorage.setItem("advn_vt_min_minutes",String(min)); localStorage.setItem("advn_vt_max_minutes",String(max));
    payload.min_seconds=min*60; payload.max_seconds=max*60;
  }else if(mode==="range"){
    VIDEO_TOOLS.range_start=Math.max(0,Number(document.getElementById("vtRangeStart")?.value)||0);
    VIDEO_TOOLS.range_end=String(document.getElementById("vtRangeEnd")?.value||"").trim();
    payload.start_seconds=VIDEO_TOOLS.range_start;
    if(VIDEO_TOOLS.range_end!=="") payload.end_seconds=Number(VIDEO_TOOLS.range_end);
    payload.accurate=!!VIDEO_TOOLS.range_accurate;
  }else if(mode==="scenes"){
    VIDEO_TOOLS.scene_threshold=Number(document.getElementById("vtSceneThresh")?.value)||0.35;
    VIDEO_TOOLS.min_scene_seconds=Number(document.getElementById("vtSceneMin")?.value)||3.0;
    payload.scene_threshold=VIDEO_TOOLS.scene_threshold; payload.min_scene_seconds=VIDEO_TOOLS.min_scene_seconds;
  }else{
    VIDEO_TOOLS.silence_db=Number(document.getElementById("vtSilDb")?.value)||-36;
    VIDEO_TOOLS.min_silence=Number(document.getElementById("vtSilMin")?.value)||0.65;
    VIDEO_TOOLS.silence_margin=Number(document.getElementById("vtSilMargin")?.value)||0.15;
    payload.silence_db=VIDEO_TOOLS.silence_db; payload.min_silence=VIDEO_TOOLS.min_silence; payload.silence_margin=VIDEO_TOOLS.silence_margin;
  }
  try{
    const r=await api("/api/tools/cut_videos",payload);
    VIDEO_TOOLS.cut_output=r.output_dir||output;
    VIDEO_TOOLS.server={...(VIDEO_TOOLS.server||{}),working:true,active:"cut",error:"",
      cut_status:`Đang xử lý ${r.total||inputs.length} file…`,cut_pct:0};
    renderVideoTools(); toast(`Đã bắt đầu xử lý ${r.total||inputs.length} file`,"ok");
  }catch(e){ toast(e.message||String(e),"err"); }
}
async function videoToolRunMedia(){
  const inputs=VIDEO_TOOLS.media_inputs||[];
  const action=VIDEO_TOOLS.media_action||"merge";
  if(!inputs.length) return toast("Hãy chọn ít nhất một file","warn");
  if(action==="merge"&&inputs.length<2) return toast("Cần ít nhất 2 video để nối","warn");
  const output=document.getElementById("vtMediaOutput")?.value.trim()||"";
  VIDEO_TOOLS.media_output=output; localStorage.setItem("advn_vt_media_output",output);
  try{
    const r=await api("/api/tools/media_action",{
      action,paths:inputs,output_dir:output,
      audio_format:VIDEO_TOOLS.audio_format,
      max_height:VIDEO_TOOLS.compress_height,
      crf:VIDEO_TOOLS.compress_crf,
    });
    VIDEO_TOOLS.media_output=r.output_dir||output;
    VIDEO_TOOLS.server={...(VIDEO_TOOLS.server||{}),working:true,active:"media",error:"",
      media_status:`Đang xử lý ${r.total||inputs.length} file…`,media_pct:0};
    renderVideoTools(); toast("Đã bắt đầu xử lý media","ok");
  }catch(e){ toast(e.message||String(e),"err"); }
}
async function videoToolPickSubFile(){
  let p="";
  if(DESK()&&pywebview.api.pick_subtitle){ p=await pywebview.api.pick_subtitle(); }
  else p=prompt("Dán đường dẫn file phụ đề (.srt / .vtt / .ass):")||"";
  if(!p||p.error) return;
  VIDEO_TOOLS.sub_path=String(p); renderVideoTools();
}
async function videoToolPickSubMedia(){
  let p="";
  if(DESK()&&pywebview.api.pick_media){ p=await pywebview.api.pick_media(); }
  else if(DESK()){ const r=await pywebview.api.pick_video(); p=Array.isArray(r)?r[0]:r; }
  else p=prompt("Dán đường dẫn file video hoặc âm thanh:")||"";
  if(!p||p.error) return;
  VIDEO_TOOLS.sub_media=String(p); renderVideoTools();
}
async function videoToolRunSub(){
  if(VIDEO_TOOLS.sub_busy) return;
  VIDEO_TOOLS.sub_path=(document.getElementById("vtSubPath")?.value??VIDEO_TOOLS.sub_path).trim();
  VIDEO_TOOLS.sub_text=document.getElementById("vtSubText")?.value??VIDEO_TOOLS.sub_text;
  VIDEO_TOOLS.sub_format=document.getElementById("vtSubFmt")?.value||VIDEO_TOOLS.sub_format||"srt";
  const payload={
    action:VIDEO_TOOLS.sub_action||"auto_sync",
    subtitle_path:VIDEO_TOOLS.sub_path,
    subtitle_text:VIDEO_TOOLS.sub_text,
    output_format:VIDEO_TOOLS.sub_format,
    media_path:(document.getElementById("vtSubMedia")?.value??VIDEO_TOOLS.sub_media).trim(),
    offset_seconds:Number(document.getElementById("vtSubOffset")?.value??VIDEO_TOOLS.sub_offset)||0,
    speed_ratio:Number(document.getElementById("vtSubRatio")?.value??VIDEO_TOOLS.sub_ratio)||1.0,
    max_offset_seconds:Number(document.getElementById("vtSubMaxOff")?.value??VIDEO_TOOLS.sub_max_offset)||30,
  };
  VIDEO_TOOLS.sub_busy=true; renderVideoTools();
  try{
    const r=await api("/api/tools/subtitle_tool",payload);
    VIDEO_TOOLS.sub_result=r;
    toast("Xử lý phụ đề xong!","ok");
  }catch(e){ toast(e.message||String(e),"err"); }
  finally{ VIDEO_TOOLS.sub_busy=false; renderVideoTools(); }
}
async function videoToolCopySub(){
  const txt=VIDEO_TOOLS.sub_result?.preview||"";
  if(!txt) return;
  try{
    if(DESK()&&pywebview.api.copy_text) await pywebview.api.copy_text(txt);
    else await navigator.clipboard.writeText(txt);
    toast("Đã sao chép kết quả phụ đề","ok");
  }catch(e){ toast("Không sao chép được: "+e.message,"err"); }
}
function videoToolSubToStory(){
  const txt=VIDEO_TOOLS.sub_result?.preview||"";
  if(!txt) return;
  const plain=txt.replace(/^\d+\s*$/gm,"").replace(/^\d{2}:\d{2}:\d{2}[.,]\d{3}.*$/gm,"").replace(/^WEBVTT.*$/gm,"").replace(/\n{3,}/g,"\n\n").trim();
  MANUAL.text=plain; STORY.step=1; setMode("story"); renderStory();
  toast("Đã đưa lời phụ đề sang Video kể chuyện","ok");
}
function videoToolUseDownloadsForCut(){
  VIDEO_TOOLS.cut_inputs=[...new Set([...(VIDEO_TOOLS.cut_inputs||[]),...(VIDEO_TOOLS.download_files||[])])];
  setVideoToolsTab("cut"); toast(`Đã đưa ${VIDEO_TOOLS.download_files.length} file sang tab cắt`,"ok");
}
async function videoToolOpenFolder(kind){
  const path=kind==="cut"?VIDEO_TOOLS.cut_output:kind==="media"?VIDEO_TOOLS.media_output:VIDEO_TOOLS.download_output;
  if(path) await openOut(path); else toast("Chưa có thư mục kết quả","warn");
}
function videoToolImportToStory(kind){
  const files=kind==="cut"?(VIDEO_TOOLS.cut_files||[]):kind==="media"?(VIDEO_TOOLS.media_files||[]):(VIDEO_TOOLS.download_files||[]);
  if(!files.length) return toast("Chưa có file để nhập","warn");
  STORY.source_videos=[...new Set([...(STORY.source_videos||[]),...files])];
  STORY.source_sel=0; STORY_MEDIA_MODE="video"; STORY.step=6;
  localStorage.setItem("advn_story_media_mode","video"); localStorage.setItem("advn_story_step","6");
  setMode("story"); renderStoryMedia(); storyUpdateVideoInfo(); renderStory();
  toast(`Đã nhập ${files.length} video vào Video kể chuyện`,"ok");
}
