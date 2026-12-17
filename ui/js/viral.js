"use strict";
/* ============ Viral Studio (6 Prompt Triệu View) + Thumbnail & Mô tả YouTube ============ */

const VIRAL_TOOLS_META = [
  { key: "moment_finder", no: "1", icon: "1️⃣", name: "Viral Moment Finder",
    goal: "Bóc 3 đoạn VÀNG 5–7s giữ chân người xem 3 giây đầu (Timestamp · Lý do · Tiêu đề ngắn)" },
  { key: "hook_script", no: "2", icon: "2️⃣", name: "3-Second Hook Script",
    goal: "5 câu hook dưới 8 từ gây sốc / tò mò / FOMO, đời thường dễ đọc to" },
  { key: "cut_plan", no: "3", icon: "3️⃣", name: "Auto Cut & Rhythm Plan",
    goal: "Checklist nhịp cắt theo timeline: cắt mỗi X giây, zoom/jump cut, nhấn chữ & âm thanh" },
  { key: "viral_subtitle", no: "4", icon: "4️⃣", name: "Viral Subtitle Generator",
    goal: "Subtitle TikTok viral ≤ 6–8 từ/dòng, nhấn từ khóa IN HOA theo timeline (xuất được .SRT)" },
  { key: "clip_splitter", no: "5", icon: "5️⃣", name: "Multi-Clip Splitter",
    goal: "Tách 1 video dài → 5 video ngắn độc lập kèm chủ đề, hook 3s, thông điệp & caption" },
  { key: "million_optimizer", no: "6", icon: "6️⃣", name: "Million-View Optimizer",
    goal: "Tối ưu triệu view: tiêu đề, hashtag hành vi, thời lượng lý tưởng & lỗi cần tránh" },
];

const VIRAL_UI = {
  title: "",
  duration: "",
  transcript: "",
  selected_moment: "",
  active_result: "moment_finder",
  // Thumbnail Studio
  thumb_style: "drama",
  thumb_line1: "CON ÉP CHA",
  thumb_line2: "KÝ GIẤY BÁN ĐẤT\nNHẬN NGAY\nBÀI HỌC CAY ĐẮNG",
  thumb_badge: "LỚP CHỈ CÓ 41 NGƯỜI",
  thumb_clock: "11:45",
  thumb_bottom_pill: "TIẾT THỨ SÁU · TRỌN BỘ 10 PHẦN",
  thumb_footer: "PHIM NGẮN HƯ CẤU",
  thumb_duration_badge: "",
  thumb_image_path: "",
  thumb_video_path: "",
  thumb_timestamp: 2.0,
  thumb_preview_path: "",
  thumb_preview_ts: 0,
  thumb_busy: false,
  // YouTube 6-block Description
  desc_channel: "Gốc Mít Kể Chuyện",
  desc_title: "",
  desc_summary: "",
  desc_duration: "1 giờ 45 phút",
  desc_output: "",
  desc_saved_path: "",
  desc_meta: "",
  desc_busy: false,
};

function _viralFmtSrtTime(sec) {
  const ms = Math.max(0, Math.round(Number(sec || 0) * 1000));
  const h = Math.floor(ms / 3600000);
  const m = Math.floor((ms % 3600000) / 60000);
  const s = Math.floor((ms % 60000) / 1000);
  const rem = ms % 1000;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")},${String(rem).padStart(3, "0")}`;
}

function _viralFmtDurationVi(sec) {
  const total = Math.max(0, Math.round(Number(sec || 0)));
  if (!total) return "";
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h && m) return `${h} giờ ${m} phút`;
  if (h) return `${h} giờ`;
  if (m) return `${m} phút${s >= 20 ? ` ${s} giây` : ""}`;
  return `${s} giây`;
}

function viralLoadFromDub(target) {
  if (!PR || !PR.video) return toast("Chưa chọn video nào bên Lồng tiếng", "warn");
  const name = videoToolName(PR.video).replace(/\.[^.]+$/, "");
  const dur = _viralFmtDurationVi(PR.duration || 0);
  const segs = Array.isArray(PR.segments) ? PR.segments : [];
  const srt = segs.map((s, i) => `${i + 1}\n${_viralFmtSrtTime(s.start)} --> ${_viralFmtSrtTime(s.end)}\n${(s.vi || s.src || "").trim()}`).filter(Boolean).join("\n\n");
  if (target === "thumb") {
    VIRAL_UI.thumb_video_path = PR.video;
    VIRAL_UI.thumb_image_path = "";
    VIRAL_UI.desc_title = VIRAL_UI.desc_title || name;
    if (dur) VIRAL_UI.desc_duration = dur;
    if (!VIRAL_UI.desc_summary && segs.length) {
      VIRAL_UI.desc_summary = segs.slice(0, 14).map(s => (s.vi || s.src || "").trim()).filter(Boolean).join(" ").slice(0, 600);
    }
    toast(`Đã nạp video "${name}" từ Lồng tiếng`, "ok");
  } else {
    VIRAL_UI.title = name;
    if (dur) VIRAL_UI.duration = dur;
    if (srt) VIRAL_UI.transcript = srt;
    toast(`Đã nạp ${segs.length} dòng phụ đề từ Lồng tiếng`, segs.length ? "ok" : "warn");
  }
  renderVideoTools();
}

function viralLoadFromStory(target) {
  const txt = String((typeof STORY !== "undefined" && STORY.text) || "").trim();
  const name = String((typeof STORY !== "undefined" && STORY.name) || "").trim();
  const imgs = (typeof STORY !== "undefined" && Array.isArray(STORY.imgs)) ? STORY.imgs : [];
  if (!txt && !name && !imgs.length) return toast("Chưa có kịch bản hoặc ảnh nào bên Video kể chuyện", "warn");
  if (target === "thumb") {
    if (imgs.length) { VIRAL_UI.thumb_image_path = imgs[0]; VIRAL_UI.thumb_video_path = ""; }
    if (name) VIRAL_UI.desc_title = name;
    if (txt) VIRAL_UI.desc_summary = txt.slice(0, 900);
    toast("Đã nạp tiêu đề, tóm tắt & ảnh nền từ Video kể chuyện", "ok");
  } else {
    if (name) VIRAL_UI.title = name;
    if (txt) VIRAL_UI.transcript = txt;
    toast("Đã nạp kịch bản từ Video kể chuyện", "ok");
  }
  renderVideoTools();
}

async function viralPickTranscriptFile() {
  let path = "";
  if (DESK() && pywebview.api.pick_subtitle) path = await pywebview.api.pick_subtitle();
  else if (DESK() && pywebview.api.pick_text) path = await pywebview.api.pick_text();
  else path = prompt("Nhập đường dẫn file .srt / .txt:") || "";
  if (!path) return;
  try {
    const r = await api("/api/tools/subtitle_tool", { action: "convert", subtitle_path: path, output_format: "srt" });
    if (r.output_text) {
      VIRAL_UI.transcript = r.output_text;
      if (!VIRAL_UI.title) VIRAL_UI.title = videoToolName(path).replace(/\.[^.]+$/, "");
      toast(`Đã nạp phụ đề từ ${videoToolName(path)}`, "ok");
      renderVideoTools();
    }
  } catch (e) { toast(e.message, "err"); }
}

function _syncViralInputsFromDom() {
  const t = document.getElementById("vtViralTitle"); if (t) VIRAL_UI.title = t.value;
  const d = document.getElementById("vtViralDuration"); if (d) VIRAL_UI.duration = d.value;
  const tx = document.getElementById("vtViralTranscript"); if (tx) VIRAL_UI.transcript = tx.value;
  const m = document.getElementById("vtViralMoment"); if (m) VIRAL_UI.selected_moment = m.value;
}

async function viralRunTool(toolKey) {
  _syncViralInputsFromDom();
  if (!VIRAL_UI.transcript.trim()) return toast("Hãy dán lời thoại/SRT hoặc bấm nạp từ Lồng tiếng / Kể chuyện", "warn");
  if (toolKey !== "all") VIRAL_UI.active_result = toolKey;
  try {
    await api("/api/viral/run", {
      tool: toolKey,
      title: VIRAL_UI.title,
      duration: VIRAL_UI.duration,
      transcript: VIRAL_UI.transcript,
      selected_moment: VIRAL_UI.selected_moment,
    });
    VIDEO_TOOLS.server = Object.assign({}, VIDEO_TOOLS.server || {}, {
      viral_working: true,
      viral_pct: 5,
      viral_status: toolKey === "all" ? "Đang chạy trọn bộ 6 bước Triệu View…" : "Đang gửi nội dung tới AI…",
      viral_error: "",
    });
    renderVideoTools();
  } catch (e) { toast(e.message, "err"); }
}

async function viralCopyText(text, label) {
  const val = String(text || "").trim();
  if (!val) return toast("Chưa có nội dung để copy", "warn");
  try {
    await navigator.clipboard.writeText(val);
    toast(`Đã copy ${label || "nội dung"}`, "ok");
  } catch (_) {
    const ta = document.createElement("textarea");
    ta.value = val; document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); ta.remove();
    toast(`Đã copy ${label || "nội dung"}`, "ok");
  }
}

async function viralSaveText(text, filename, kind) {
  const val = String(text || "").trim();
  if (!val) return toast("Chưa có nội dung để lưu", "warn");
  try {
    const r = await api("/api/viral/save_text", { text: val, filename: filename || "viral_output", kind: kind || "txt" });
    toast(`Đã lưu: ${videoToolName(r.path)}`, "ok");
    return r.path;
  } catch (e) { toast(e.message, "err"); return ""; }
}

function viralSendSrtToSubTool(srtText) {
  const val = String(srtText || "").trim();
  if (!val) return toast("Chưa có nội dung SRT", "warn");
  VIDEO_TOOLS.sub_text = val;
  VIDEO_TOOLS.sub_path = "";
  VIDEO_TOOLS.sub_action = "clean";
  setVideoToolsTab("sub");
  toast("Đã đưa Viral Subtitle sang thẻ Phụ đề & Tự đồng bộ", "ok");
}

function renderVtViral(body, state) {
  const working = !!state.viral_working;
  const results = state.viral_results || {};
  const pct = Math.max(0, Math.min(100, Number(state.viral_pct) || 0));
  const activeKey = VIRAL_UI.active_result || "moment_finder";
  const activeRes = results[activeKey] || null;
  const activeMeta = VIRAL_TOOLS_META.find(x => x.key === activeKey) || VIRAL_TOOLS_META[0];
  const doneCount = VIRAL_TOOLS_META.filter(m => results[m.key] && results[m.key].content).length;

  body.innerHTML = `<div class="vt-grid viral-grid">
    <section class="vt-card">
      <h3>🔥 Bộ 6 Prompt AI Tạo Video TRIỆU VIEW</h3>
      <p class="vt-desc">Chạy trực tiếp bằng API đang cấu hình (9router / NVIDIA / OpenRouter). Tự nạp lời thoại từ Lồng tiếng, Kể chuyện hoặc file SRT.</p>
      <div class="vt-actions" style="margin:0 0 12px">
        <button class="btn sm" onclick="viralLoadFromDub('viral')">▦ Nạp từ Lồng tiếng</button>
        <button class="btn sm" onclick="viralLoadFromStory('viral')">▤ Nạp từ Kể chuyện</button>
        <button class="btn sm" onclick="viralPickTranscriptFile()">📄 Mở file SRT</button>
      </div>
      <div class="vt-options">
        <div class="vt-field"><label>Tiêu đề / Chủ đề video</label>
          <input id="vtViralTitle" value="${esc(VIRAL_UI.title)}" oninput="VIRAL_UI.title=this.value"
            placeholder="VD: Đuổi oan con dâu sau 10 năm…"></div>
        <div class="vt-field"><label>Thời lượng</label>
          <input id="vtViralDuration" value="${esc(VIRAL_UI.duration)}" oninput="VIRAL_UI.duration=this.value"
            placeholder="VD: 12 phút / 1 giờ 45 phút"></div>
      </div>
      <div class="vt-field"><label>Nội dung video / Phụ đề SRT có mốc thời gian / Kịch bản</label>
        <textarea id="vtViralTranscript" style="min-height:130px" oninput="VIRAL_UI.transcript=this.value"
          placeholder="Dán nội dung SRT có timestamp (00:00:01,000 --> ...) hoặc kịch bản video vào đây…">${esc(VIRAL_UI.transcript)}</textarea>
      </div>
      <div class="vt-field"><label>Đoạn viral đã chọn (tùy chọn — dùng riêng cho bước 2 &amp; 3)</label>
        <input id="vtViralMoment" value="${esc(VIRAL_UI.selected_moment)}" oninput="VIRAL_UI.selected_moment=this.value"
          placeholder="Để trống: bước 2 & 3 tự lấy theo đoạn mạnh nhất (hoặc tự kế thừa từ bước 1 khi chạy trọn bộ)"></div>

      <div class="viral-tool-grid">
        ${VIRAL_TOOLS_META.map(m => {
          const done = !!(results[m.key] && results[m.key].content);
          return `<div class="viral-tool-card ${activeKey === m.key ? "on" : ""} ${done ? "done" : ""}"
            onclick="VIRAL_UI.active_result='${m.key}';renderVideoTools()">
            <div class="viral-tool-head"><b>${m.icon} ${esc(m.name)}</b>${done ? `<span class="viral-done-tag">✓ Xong</span>` : ""}</div>
            <small>${esc(m.goal)}</small>
            <button class="btn sm ${done ? "" : "pri"}" ${working ? "disabled" : ""}
              onclick="event.stopPropagation();viralRunTool('${m.key}')">▶ ${done ? "Chạy lại" : "Chạy bước " + m.no}</button>
          </div>`;
        }).join("")}
      </div>

      <div class="vt-actions">
        <button class="btn pri" style="flex:1" ${working ? "disabled" : ""} onclick="viralRunTool('all')">
          🚀 ${working ? "ĐANG PHÂN TÍCH AI…" : "CHẠY TRỌN BỘ 6 BƯỚC TRIỆU VIEW (1 CHẠM)"}
        </button>
      </div>
      ${(working || state.viral_status || state.viral_error) ? `<div class="vt-status">
        <div class="vt-status-head"><b>${working ? "Đang gọi AI" : "Kết quả Viral Studio"} · ${doneCount}/6 bước</b><strong>${Math.round(pct)}%</strong></div>
        <div class="vt-progress"><i style="width:${pct}%"></i></div>
        <div>${esc(state.viral_status || "")}</div>
        ${state.viral_error ? `<div class="vt-error">${esc(state.viral_error)}</div>` : ""}
      </div>` : ""}
    </section>

    <aside class="vt-card">
      <div class="vt-summary"><span>Kết quả AI (${doneCount}/6)</span><b>${activeMeta.icon} ${esc(activeMeta.name)}</b></div>
      <div class="viral-res-tabs">
        ${VIRAL_TOOLS_META.map(m => `<button class="btn sm ${activeKey === m.key ? "on" : ""}"
          onclick="VIRAL_UI.active_result='${m.key}';renderVideoTools()">${m.icon}${results[m.key] ? " ✓" : ""}</button>`).join("")}
      </div>
      ${activeRes ? `<div class="vt-note" style="margin:6px 0 8px">AI: <b>${esc(activeRes.provider || "")}/${esc(activeRes.model || "")}</b> · ${activeRes.elapsed_s || 0}s</div>` : ""}
      <div class="vt-field" style="margin-bottom:8px">
        <textarea id="vtViralResultBox" style="min-height:360px" placeholder="Bấm chạy một bước bên trái để xem kết quả tại đây…">${esc(activeRes ? (activeRes.content || "") : "")}</textarea>
      </div>
      <div class="vt-actions">
        <button class="btn sm" ${!activeRes ? "disabled" : ""} onclick="viralCopyText(document.getElementById('vtViralResultBox')?.value,'kết quả')">📋 Copy</button>
        <button class="btn sm" ${!activeRes ? "disabled" : ""} onclick="viralSaveText(document.getElementById('vtViralResultBox')?.value,'${esc(VIRAL_UI.title || activeKey)}_${activeKey}','txt')">💾 Lưu .TXT</button>
        ${activeKey === "viral_subtitle" && activeRes && activeRes.srt_text ? `
          <button class="btn sm pri" onclick="viralSaveText(${JSON.stringify(activeRes.srt_text)},'${esc(VIRAL_UI.title || "viral_sub")}','srt')">💾 Xuất .SRT</button>
          <button class="btn sm" onclick="viralSendSrtToSubTool(${JSON.stringify(activeRes.srt_text)})">♪ Sang Công cụ Sub</button>` : ""}
        ${state.viral_saved_path ? `<button class="btn sm" onclick="viralOpenPathFolder(${JSON.stringify(state.viral_saved_path)})">📂 Mở thư mục</button>` : ""}
      </div>
    </aside>
  </div>`;
}

async function viralOpenPathFolder(filePath) {
  const p = String(filePath || "");
  const dir = p.replace(/[\\/][^\\/]+$/, "");
  if (DESK() && pywebview.api.open_folder) await pywebview.api.open_folder(dir || p);
  else toast(p || "Chưa có file", "ok");
}

/* ============ Tab 6: Thumbnail 2 phong cách + Mô tả YouTube 6 khối ============ */

function viralSetThumbStyle(style) {
  VIRAL_UI.thumb_style = style === "cartoon" ? "cartoon" : "drama";
  if (VIRAL_UI.thumb_style === "cartoon" && VIRAL_UI.thumb_line1 === "CON ÉP CHA") {
    VIRAL_UI.thumb_line1 = "TIẾT THỨ";
    VIRAL_UI.thumb_line2 = "SÁU?!";
  } else if (VIRAL_UI.thumb_style === "drama" && VIRAL_UI.thumb_line1 === "TIẾT THỨ") {
    VIRAL_UI.thumb_line1 = "CON ÉP CHA";
    VIRAL_UI.thumb_line2 = "KÝ GIẤY BÁN ĐẤT\nNHẬN NGAY\nBÀI HỌC CAY ĐẮNG";
  }
  renderVideoTools();
}

async function viralPickThumbImage() {
  let path = "";
  if (DESK() && pywebview.api.pick_image) path = await pywebview.api.pick_image();
  else path = prompt("Nhập đường dẫn file ảnh nền (.jpg/.png):") || "";
  if (!path) return;
  VIRAL_UI.thumb_image_path = path;
  VIRAL_UI.thumb_video_path = "";
  renderVideoTools();
}

async function viralPickThumbVideo() {
  let path = "";
  if (DESK() && pywebview.api.pick_video) path = await pywebview.api.pick_video();
  else path = prompt("Nhập đường dẫn file video (.mp4/.mkv):") || "";
  if (!path) return;
  VIRAL_UI.thumb_video_path = path;
  VIRAL_UI.thumb_image_path = "";
  renderVideoTools();
}

function _syncThumbInputs() {
  const map = [
    ["vtThLine1", "thumb_line1"], ["vtThLine2", "thumb_line2"],
    ["vtThBadge", "thumb_badge"], ["vtThClock", "thumb_clock"],
    ["vtThPill", "thumb_bottom_pill"], ["vtThFooter", "thumb_footer"],
    ["vtThDur", "thumb_duration_badge"], ["vtThImg", "thumb_image_path"],
    ["vtThVid", "thumb_video_path"], ["vtThSec", "thumb_timestamp"],
    ["vtDescChannel", "desc_channel"], ["vtDescTitle", "desc_title"],
    ["vtDescDur", "desc_duration"], ["vtDescSummary", "desc_summary"],
    ["vtDescOut", "desc_output"],
  ];
  for (const [id, key] of map) {
    const el = document.getElementById(id);
    if (el) VIRAL_UI[key] = key === "thumb_timestamp" ? (Number(el.value) || 0) : el.value;
  }
}

async function viralRenderThumbnail() {
  _syncThumbInputs();
  VIRAL_UI.thumb_busy = true; renderVideoTools();
  try {
    const r = await api("/api/viral/thumbnail", {
      style: VIRAL_UI.thumb_style,
      line1: VIRAL_UI.thumb_line1,
      line2: VIRAL_UI.thumb_line2,
      badge_text: VIRAL_UI.thumb_badge,
      clock_text: VIRAL_UI.thumb_clock,
      bottom_pill: VIRAL_UI.thumb_bottom_pill,
      footer_text: VIRAL_UI.thumb_footer,
      duration_badge: VIRAL_UI.thumb_duration_badge,
      image_path: VIRAL_UI.thumb_image_path,
      video_path: VIRAL_UI.thumb_video_path,
      timestamp_sec: Number(VIRAL_UI.thumb_timestamp || 2),
      filename_stem: VIRAL_UI.desc_title || VIRAL_UI.thumb_line1 || "thumbnail",
    });
    VIRAL_UI.thumb_preview_path = r.path || "";
    VIRAL_UI.thumb_preview_ts = Date.now();
    toast(`Đã xuất Thumbnail 1280×720 (${r.style})`, "ok");
  } catch (e) { toast(e.message, "err"); }
  finally { VIRAL_UI.thumb_busy = false; renderVideoTools(); }
}

async function viralSuggestThumbCopy() {
  _syncThumbInputs();
  const title = VIRAL_UI.desc_title || VIRAL_UI.title || VIRAL_UI.thumb_line1;
  const summary = VIRAL_UI.desc_summary || VIRAL_UI.transcript.slice(0, 800);
  if (!title && !summary) return toast("Hãy nhập Tiêu đề hoặc Tóm tắt truyện trước khi bấm AI gợi ý", "warn");
  VIRAL_UI.thumb_busy = true; renderVideoTools();
  try {
    const r = await api("/api/viral/thumbnail_suggest", {
      title, summary, style: VIRAL_UI.thumb_style,
    });
    if (r.line1) VIRAL_UI.thumb_line1 = r.line1;
    if (r.line2 !== undefined) VIRAL_UI.thumb_line2 = r.line2;
    if (r.style === "cartoon") {
      if (r.badge_text) VIRAL_UI.thumb_badge = r.badge_text;
      if (r.clock_text) VIRAL_UI.thumb_clock = r.clock_text;
      if (r.bottom_pill) VIRAL_UI.thumb_bottom_pill = r.bottom_pill;
      if (r.footer_text) VIRAL_UI.thumb_footer = r.footer_text;
    }
    toast(`AI (${r.provider}/${r.model}) đã gợi ý chữ Thumbnail!`, "ok");
  } catch (e) { toast(e.message, "err"); }
  finally { VIRAL_UI.thumb_busy = false; renderVideoTools(); }
}

async function viralGenerateDescription() {
  _syncThumbInputs();
  if (!VIRAL_UI.desc_title.trim() && !VIRAL_UI.desc_summary.trim()) {
    return toast("Hãy nhập Tiêu đề video hoặc Tóm tắt truyện", "warn");
  }
  VIRAL_UI.desc_busy = true; renderVideoTools();
  try {
    const r = await api("/api/viral/description", {
      channel_name: VIRAL_UI.desc_channel || "Gốc Mít Kể Chuyện",
      title: VIRAL_UI.desc_title,
      summary: VIRAL_UI.desc_summary,
      duration: VIRAL_UI.desc_duration || "1 giờ 45 phút",
    });
    VIRAL_UI.desc_output = r.description || "";
    VIRAL_UI.desc_saved_path = r.saved_path || "";
    VIRAL_UI.desc_meta = `${r.word_count || 0} từ · ${r.provider}/${r.model} · ${r.elapsed_s || 0}s`;
    toast(`Đã viết xong mô tả YouTube 6 khối (${r.word_count} từ)!`, "ok");
  } catch (e) { toast(e.message, "err"); }
  finally { VIRAL_UI.desc_busy = false; renderVideoTools(); }
}

function renderVtThumb(body) {
  const isCartoon = VIRAL_UI.thumb_style === "cartoon";
  const previewUrl = VIRAL_UI.thumb_preview_path
    ? `/api/local_image?path=${encodeURIComponent(VIRAL_UI.thumb_preview_path)}&v=${VIRAL_UI.thumb_preview_ts}`
    : "";
  const wordCount = (VIRAL_UI.desc_output.trim().match(/\S+/g) || []).length;

  body.innerHTML = `<div class="vt-grid thumb-studio-grid">
    <section class="vt-card">
      <h3>🎨 Tạo Thumbnail YouTube 16:9 (1280×720)</h3>
      <p class="vt-desc">Hỗ trợ đúng 2 mẫu chữ nổi CTR cao (Kịch tính Đỏ–Vàng &amp; Hoạt hình Sticker Vàng–Cam). Chạy cục bộ tức thì &lt;0.3 giây.</p>
      <div class="vt-actions" style="margin:0 0 10px">
        <button class="btn sm" onclick="viralLoadFromDub('thumb')">▦ Lấy từ Lồng tiếng</button>
        <button class="btn sm" onclick="viralLoadFromStory('thumb')">▤ Lấy từ Kể chuyện</button>
        <button class="btn sm pri" ${VIRAL_UI.thumb_busy ? "disabled" : ""} onclick="viralSuggestThumbCopy()">✨ AI gợi ý chữ</button>
      </div>

      <div class="thumb-style-switch">
        <button class="thumb-style-btn ${!isCartoon ? "on" : ""}" onclick="viralSetThumbStyle('drama')">
          <b>🎬 Kịch tính Đỏ–Vàng</b><small>Mẫu Gốc Mít · Dòng 1 đỏ rực, 2–4 vàng chói</small>
        </button>
        <button class="thumb-style-btn ${isCartoon ? "on" : ""}" onclick="viralSetThumbStyle('cartoon')">
          <b>👻 Hoạt hình Sticker</b><small>Mẫu Tiết Thứ Sáu · Badge đỏ, chữ gradient nghiêng</small>
        </button>
      </div>

      <div class="vt-options">
        <div class="vt-field"><label>Ảnh nền (.jpg / .png)</label><div class="vt-folder-row">
          <input id="vtThImg" value="${esc(VIRAL_UI.thumb_image_path)}" oninput="VIRAL_UI.thumb_image_path=this.value" placeholder="Để trống nếu trích từ video hoặc dùng nền tối">
          <button class="btn sm" onclick="viralPickThumbImage()">🖼 Chọn</button></div></div>
        <div class="vt-field"><label>Hoặc trích khung từ video (giây)</label><div class="vt-folder-row">
          <input id="vtThVid" value="${esc(VIRAL_UI.thumb_video_path)}" oninput="VIRAL_UI.thumb_video_path=this.value" placeholder="Đường dẫn .mp4">
          <input id="vtThSec" type="number" min="0" step="0.5" style="width:72px;flex:none" value="${VIRAL_UI.thumb_timestamp}" oninput="VIRAL_UI.thumb_timestamp=Number(this.value)||0" title="Mốc giây">
          <button class="btn sm" onclick="viralPickThumbVideo()">🎬 Video</button></div></div>
      </div>

      ${isCartoon ? `
        <div class="vt-options">
          <div class="vt-field"><label>Badge đỏ trên trái</label>
            <input id="vtThBadge" value="${esc(VIRAL_UI.thumb_badge)}" oninput="VIRAL_UI.thumb_badge=this.value" placeholder="VD: LỚP CHỈ CÓ 41 NGƯỜI"></div>
          <div class="vt-field"><label>Đồng hồ trên phải (để trống = tắt)</label>
            <input id="vtThClock" value="${esc(VIRAL_UI.thumb_clock)}" oninput="VIRAL_UI.thumb_clock=this.value" placeholder="VD: 11:45"></div>
        </div>
        <div class="vt-options">
          <div class="vt-field"><label>Chữ lớn dòng 1 (Vàng–Cam sticker)</label>
            <input id="vtThLine1" value="${esc(VIRAL_UI.thumb_line1)}" oninput="VIRAL_UI.thumb_line1=this.value" placeholder="VD: TIẾT THỨ"></div>
          <div class="vt-field"><label>Chữ lớn dòng 2</label>
            <input id="vtThLine2" value="${esc(VIRAL_UI.thumb_line2)}" oninput="VIRAL_UI.thumb_line2=this.value" placeholder="VD: SÁU?!"></div>
        </div>
        <div class="vt-options">
          <div class="vt-field"><label>Thanh pill vàng đáy trái</label>
            <input id="vtThPill" value="${esc(VIRAL_UI.thumb_bottom_pill)}" oninput="VIRAL_UI.thumb_bottom_pill=this.value" placeholder="VD: TIẾT THỨ SÁU · TRỌN BỘ 10 PHẦN"></div>
          <div class="vt-field"><label>Chú thích nhỏ dưới cùng</label>
            <input id="vtThFooter" value="${esc(VIRAL_UI.thumb_footer)}" oninput="VIRAL_UI.thumb_footer=this.value" placeholder="VD: PHIM NGẮN HƯ CẤU"></div>
        </div>` : `
        <div class="vt-options">
          <div class="vt-field"><label>Dòng 1 — CHỮ ĐỎ CỰC TO (2–4 từ sốc nhất)</label>
            <input id="vtThLine1" value="${esc(VIRAL_UI.thumb_line1)}" oninput="VIRAL_UI.thumb_line1=this.value" placeholder="VD: CON ÉP CHA"></div>
          <div class="vt-field"><label>Badge thời lượng góc dưới phải (tùy chọn)</label>
            <input id="vtThDur" value="${esc(VIRAL_UI.thumb_duration_badge)}" oninput="VIRAL_UI.thumb_duration_badge=this.value" placeholder="Để trống (YouTube tự hiện) hoặc vd: 54:52"></div>
        </div>
        <div class="vt-field"><label>Dòng 2–4 — CHỮ VÀNG CHÓI (mỗi dòng 1 câu ngắn, bấm Enter xuống dòng)</label>
          <textarea id="vtThLine2" style="min-height:76px" oninput="VIRAL_UI.thumb_line2=this.value" placeholder="KÝ GIẤY BÁN ĐẤT&#10;NHẬN NGAY&#10;BÀI HỌC CAY ĐẮNG">${esc(VIRAL_UI.thumb_line2)}</textarea>
        </div>`}

      <div class="thumb-preview-box">
        ${previewUrl ? `<img src="${previewUrl}" alt="Thumbnail 16:9">` : `<div class="vt-empty">Bấm <b>🎨 Tạo Thumbnail 1280×720</b> để xem trước ngay tại đây.</div>`}
      </div>
      <div class="vt-actions">
        <button class="btn pri" style="flex:1" ${VIRAL_UI.thumb_busy ? "disabled" : ""} onclick="viralRenderThumbnail()">
          🎨 ${VIRAL_UI.thumb_busy ? "ĐANG VẼ…" : "TẠO / CẬP NHẬT THUMBNAIL 1280×720"}
        </button>
        <button class="btn" ${!VIRAL_UI.thumb_preview_path ? "disabled" : ""} onclick="viralOpenPathFolder(${JSON.stringify(VIRAL_UI.thumb_preview_path)})">📂 Mở thư mục ảnh</button>
      </div>
    </section>

    <section class="vt-card">
      <h3>📝 Viết Mô tả Video YouTube Chuẩn 6 Khối</h3>
      <p class="vt-desc">Đúng cấu trúc 6 khối cho khán giả 45+ (3 dòng đầu kéo bấm “xem thêm”, 4–6 câu không lộ kết, mốc chương, câu hỏi kéo bình luận, từ khóa tự nhiên, khối cố định + 2 hashtag mới, 250–400 từ).</p>
      <div class="vt-options">
        <div class="vt-field"><label>Tên kênh YouTube</label>
          <input id="vtDescChannel" value="${esc(VIRAL_UI.desc_channel)}" oninput="VIRAL_UI.desc_channel=this.value"></div>
        <div class="vt-field"><label>Thời lượng tập</label>
          <input id="vtDescDur" value="${esc(VIRAL_UI.desc_duration)}" oninput="VIRAL_UI.desc_duration=this.value" placeholder="VD: 1 giờ 45 phút"></div>
      </div>
      <div class="vt-field"><label>Tiêu đề video</label>
        <input id="vtDescTitle" value="${esc(VIRAL_UI.desc_title)}" oninput="VIRAL_UI.desc_title=this.value"
          placeholder="VD: Đuổi oan con dâu sau 10 năm mẹ chồng mới biết mình sai"></div>
      <div class="vt-field"><label>Nội dung truyện (3–6 câu tình huống mở đầu &amp; mâu thuẫn chính)</label>
        <textarea id="vtDescSummary" style="min-height:92px" oninput="VIRAL_UI.desc_summary=this.value"
          placeholder="Dán tóm tắt truyện tại đây hoặc bấm Lấy từ Kể chuyện / Lồng tiếng…">${esc(VIRAL_UI.desc_summary)}</textarea>
      </div>
      <div class="vt-actions" style="margin-bottom:10px">
        <button class="btn pri" style="flex:1" ${VIRAL_UI.desc_busy ? "disabled" : ""} onclick="viralGenerateDescription()">
          ✨ ${VIRAL_UI.desc_busy ? "ĐANG VIẾT MÔ TẢ BẰNG AI…" : "VIẾT MÔ TẢ YOUTUBE 6 KHỐI (AI)"}
        </button>
      </div>
      <div class="vt-summary" style="margin-bottom:6px">
        <span>${VIRAL_UI.desc_meta ? esc(VIRAL_UI.desc_meta) : "Kết quả mô tả YouTube"}</span>
        <b style="color:${wordCount >= 240 && wordCount <= 430 ? "#24e3b4" : "#f5c451"}">${wordCount} từ</b>
      </div>
      <div class="vt-field" style="margin-bottom:8px">
        <textarea id="vtDescOut" style="min-height:260px" oninput="VIRAL_UI.desc_output=this.value"
          placeholder="Mô tả chuẩn 6 khối sẽ xuất hiện tại đây…">${esc(VIRAL_UI.desc_output)}</textarea>
      </div>
      <div class="vt-actions">
        <button class="btn sm" ${!VIRAL_UI.desc_output.trim() ? "disabled" : ""} onclick="viralCopyText(document.getElementById('vtDescOut')?.value,'mô tả YouTube')">📋 Copy mô tả</button>
        <button class="btn sm" ${!VIRAL_UI.desc_output.trim() ? "disabled" : ""} onclick="viralSaveText(document.getElementById('vtDescOut')?.value,'${esc(VIRAL_UI.desc_title || "mo_ta_youtube")}','txt')">💾 Lưu .TXT</button>
        ${VIRAL_UI.desc_saved_path ? `<button class="btn sm" onclick="viralOpenPathFolder(${JSON.stringify(VIRAL_UI.desc_saved_path)})">📂 Mở thư mục</button>` : ""}
      </div>
    </section>
  </div>`;
}
