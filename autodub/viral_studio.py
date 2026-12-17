"""Viral Studio: 6 Prompt Tạo Video Triệu View, Thumbnail 2 phong cách & Mô tả YouTube 6 khối."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .providers import strip_think
from .youtube_pack.const import DESCRIPTION_PROMPT, FIXED_FOOTER
from .youtube_pack.description import (
    ensure_description_finish,
    format_duration_vi,
)
from .youtube_pack.dub_scenes import extract_frame
from .youtube_pack.overlay import (
    draw_thumbnail_overlay,
    make_backdrop_image,
    split_thumbnail_lines,
)

HERE = Path(__file__).resolve().parent.parent

VIRAL_TOOLS: List[Dict[str, str]] = [
    {
        "key": "moment_finder",
        "no": "1",
        "name": "Viral Moment Finder",
        "goal": "Bóc ra 5–7 giây “đoạn VÀNG” giữ người xem 3 giây đầu",
        "prompt": (
            "Phân tích video này và tìm 3 đoạn có khả năng giữ người xem cao nhất trong 3 giây đầu.\n"
            "Giải thích vì sao đoạn đó gây tò mò / bất ngờ / cảm xúc mạnh.\n"
            "Trả về dạng:\n"
            "Timestamp – Lý do viral – Gợi ý tiêu đề ngắn"
        ),
    },
    {
        "key": "hook_script",
        "no": "2",
        "name": "3-Second Hook Script",
        "goal": "Viết 5 câu hook 3 giây đầu dưới 8 từ khiến người xem dừng lướt",
        "prompt": (
            "Dựa trên đoạn viral đã chọn, viết 5 câu hook dưới 8 từ.\n"
            "Giọng gây sốc / tò mò / FOMO.\n"
            "Không dài dòng, ưu tiên câu nói đời thường, dễ đọc to."
        ),
    },
    {
        "key": "cut_plan",
        "no": "3",
        "name": "Auto Cut & Rhythm Plan",
        "goal": "Chia nhịp cắt video như editor chuyên nghiệp dạng checklist",
        "prompt": (
            "Lập kế hoạch cắt video cho đoạn này:\n"
            "– Cắt mỗi X giây\n"
            "– Chỗ nào zoom nhẹ / jump cut\n"
            "– Chỗ nào cần nhấn mạnh bằng chữ hoặc âm thanh\n"
            "Trình bày dạng checklist theo timeline."
        ),
    },
    {
        "key": "viral_subtitle",
        "no": "4",
        "name": "Viral Subtitle Generator",
        "goal": "Subtitle TikTok viral ≤ 6–8 từ/dòng, nhấn IN HOA từ khóa theo timeline",
        "prompt": (
            "Viết subtitle cho video theo phong cách TikTok viral:\n"
            "– Câu ngắn\n"
            "– Có nhịp ngắt\n"
            "– Nhấn từ khóa bằng IN HOA\n"
            "– Mỗi dòng tối đa 6–8 từ\n"
            "Trả về full subtitle theo timeline (ưu tiên định dạng SRT chuẩn có mốc 00:00:00,000 --> 00:00:02,000 để xuất thẳng file .srt)."
        ),
    },
    {
        "key": "clip_splitter",
        "no": "5",
        "name": "Multi-Clip Splitter",
        "goal": "Tách 1 video dài → 5–7 video ngắn độc lập kèm hook & caption",
        "prompt": (
            "Tách video này thành 5 video ngắn độc lập.\n"
            "Với mỗi video:\n"
            "– Mốc thời gian (Start – End)\n"
            "– Chủ đề riêng\n"
            "– Hook 3 giây đầu\n"
            "– Thông điệp chính\n"
            "– Gợi ý caption đăng TikTok / Reels / Shorts."
        ),
    },
    {
        "key": "million_optimizer",
        "no": "6",
        "name": "Million-View Optimizer",
        "goal": "Tối ưu tiêu đề, hashtag hành vi, thời lượng lý tưởng & lỗi cần tránh",
        "prompt": (
            "Tối ưu video này để tăng khả năng đạt triệu view:\n"
            "– Gợi ý tiêu đề\n"
            "– Hashtag theo hành vi người xem\n"
            "– Thời lượng lý tưởng\n"
            "– Lỗi thường gặp cần tránh\n"
            "Trả lời ngắn gọn – thực tế – không lý thuyết."
        ),
    },
]

VIRAL_TOOLS_BY_KEY: Dict[str, Dict[str, str]] = {t["key"]: t for t in VIRAL_TOOLS}


def viral_tools_catalog() -> List[Dict[str, str]]:
    return [dict(item) for item in VIRAL_TOOLS]


def _ask_studio_api(prompt: str, cfg: Optional[Dict] = None,
                    temperature: float = 0.35,
                    timeout_cap: int = 120) -> Tuple[str, str, str]:
    """Gọi API đang hoạt động (ưu tiên 9router/provider chính, tự chuyển dự phòng nếu lỗi)."""
    from . import translate
    from .content_pipeline.analyze import _healthy_api

    tr = (cfg or {}).get("translation") if isinstance((cfg or {}).get("translation"), dict) else {}
    tried: List[str] = []
    last_err = ""
    for _ in range(4):
        provider = _healthy_api(tr, exclude=tried, probe=True)
        if not provider:
            break
        tried.append(provider)
        api_key, model, base_url, timeout = translate.api_params_for_provider(tr, provider)
        if not api_key:
            continue
        try:
            raw = translate._api_call(
                prompt, api_key, model, temperature, provider=provider,
                api_base_url=base_url,
                api_timeout=min(int(timeout or timeout_cap), timeout_cap),
                api_retries=1,
            )
            cleaned = strip_think(str(raw or "")).strip()
            if cleaned:
                return cleaned, provider, model
        except Exception as exc:
            last_err = f"{provider}/{model}: {str(exc)[:180]}"
            continue
    raise RuntimeError(
        "Không có API AI nào phản hồi"
        + (f" ({last_err})" if last_err else ". Hãy kiểm tra 9router hoặc API key trong Cài đặt → API & AI.")
    )


def build_viral_prompt(tool_key: str, transcript: str,
                       title: str = "", duration_text: str = "",
                       selected_moment: str = "") -> str:
    spec = VIRAL_TOOLS_BY_KEY.get(str(tool_key or "").strip())
    if not spec:
        raise ValueError(f"Công cụ Viral không hợp lệ: {tool_key}")
    body = str(transcript or "").strip()
    if not body:
        raise ValueError("Hãy nhập nội dung / phụ đề SRT / kịch bản video trước khi phân tích.")
    # Giữ đầu + giữa + cuối nếu transcript quá dài (> 18.000 ký tự)
    if len(body) > 18000:
        body = body[:7500] + "\n\n[... lược đoạn giữa ...]\n\n" + body[-7500:]
    ctx_lines = ["BỐI CẢNH VIDEO CẦN PHÂN TÍCH:"]
    if str(title or "").strip():
        ctx_lines.append(f"- Tiêu đề / Tên file: {str(title).strip()}")
    if str(duration_text or "").strip():
        ctx_lines.append(f"- Thời lượng: {str(duration_text).strip()}")
    if str(selected_moment or "").strip():
        ctx_lines.append(f"- Đoạn viral đã chọn / trọng tâm:\n{str(selected_moment).strip()[:2000]}")
    ctx_lines.append("- Nội dung / Phụ đề / Kịch bản có timeline:\n" + body)
    return (
        f"Bạn là chuyên gia dựng video ngắn & tối ưu nội dung YouTube/TikTok/Reels/Shorts triệu view.\n"
        f"Trả lời bằng tiếng Việt sắc bén, thực tế, dễ áp dụng ngay.\n\n"
        f"NHIỆM VỤ ({spec['no']}. {spec['name']}):\n"
        f"{spec['prompt']}\n\n"
        + "\n".join(ctx_lines)
    )


def extract_srt_from_reply(text: str) -> str:
    """Trích phần SRT chuẩn từ kết quả của Viral Subtitle Generator nếu có."""
    raw = str(text or "").strip()
    fence = re.search(r"```(?:srt|subtitles?)?\s*([\s\S]*?)```", raw, re.I)
    if fence and "-->" in fence.group(1):
        raw = fence.group(1).strip()
    if "-->" not in raw:
        return ""
    lines = raw.splitlines()
    # Cắt bỏ dòng mở đầu giải thích trước cue 1
    start_idx = 0
    for i, ln in enumerate(lines):
        if "-->" in ln:
            start_idx = max(0, i - 1) if i > 0 and lines[i - 1].strip().isdigit() else i
            break
    return "\n".join(lines[start_idx:]).strip() + "\n"


def run_viral_tool(tool_key: str, transcript: str,
                   title: str = "", duration_text: str = "",
                   selected_moment: str = "",
                   cfg: Optional[Dict] = None) -> Dict[str, Any]:
    t0 = time.monotonic()
    prompt = build_viral_prompt(tool_key, transcript, title=title,
                                duration_text=duration_text,
                                selected_moment=selected_moment)
    content, provider, model = _ask_studio_api(prompt, cfg=cfg, temperature=0.35)
    spec = VIRAL_TOOLS_BY_KEY[tool_key]
    out: Dict[str, Any] = {
        "ok": True,
        "tool": tool_key,
        "no": spec["no"],
        "name": spec["name"],
        "content": content,
        "provider": provider,
        "model": model,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }
    if tool_key == "viral_subtitle":
        out["srt_text"] = extract_srt_from_reply(content)
    return out


def run_viral_all(transcript: str, title: str = "", duration_text: str = "",
                  cfg: Optional[Dict] = None,
                  progress: Optional[Callable[[int, int, str], None]] = None) -> Dict[str, Any]:
    """Chạy lần lượt trọn bộ 6 bước; bước 2–3 tự kế thừa kết quả Viral Moment từ bước 1."""
    results: Dict[str, Dict[str, Any]] = {}
    moment_context = ""
    total = len(VIRAL_TOOLS)
    for idx, spec in enumerate(VIRAL_TOOLS, 1):
        if progress:
            progress(idx - 1, total, f"Đang chạy bước {idx}/{total}: {spec['name']}…")
        key = spec["key"]
        res = run_viral_tool(
            key, transcript, title=title, duration_text=duration_text,
            selected_moment=(moment_context if key in ("hook_script", "cut_plan") else ""),
            cfg=cfg,
        )
        results[key] = res
        if key == "moment_finder":
            moment_context = res.get("content", "")
        if progress:
            progress(idx, total, f"Hoàn tất bước {idx}/{total}: {spec['name']}.")
    return {"ok": True, "results": results}


def build_channel_description_prompt(title: str, summary: str, duration: str,
                                     channel_name: str = "Gốc Mít Kể Chuyện") -> str:
    """Dựng prompt mô tả YouTube 6 khối chuẩn kênh audio (mặc định Gốc Mít Kể Chuyện)."""
    ch = str(channel_name or "Gốc Mít Kể Chuyện").strip() or "Gốc Mít Kể Chuyện"
    prompt = DESCRIPTION_PROMPT.format(
        title=str(title or "").strip() or "[chưa có tiêu đề]",
        summary=str(summary or "").strip() or "Một biến cố gia đình vừa xảy ra ở làng quê.",
        duration=str(duration or "").strip() or "1 giờ 30 phút",
        footer=FIXED_FOOTER,
    )
    if ch != "Gốc Mít Kể Chuyện":
        prompt = prompt.replace('"Gốc Mít Kể Chuyện"', f'"{ch}"', 1)
    return prompt


def generate_youtube_description_standalone(
    title: str,
    summary: str,
    duration: str = "",
    duration_seconds: float = 0.0,
    channel_name: str = "Gốc Mít Kể Chuyện",
    output_dir: str = "",
    cfg: Optional[Dict] = None,
) -> Dict[str, Any]:
    title_clean = str(title or "").strip()
    summary_clean = str(summary or "").strip()
    if not title_clean and not summary_clean:
        raise ValueError("Hãy nhập tiêu đề video hoặc tóm tắt nội dung truyện.")
    dur_text = str(duration or "").strip() or (
        format_duration_vi(duration_seconds) if duration_seconds > 0 else "1 giờ 30 phút"
    )
    t0 = time.monotonic()
    prompt = build_channel_description_prompt(title_clean, summary_clean, dur_text, channel_name)
    raw, provider, model = _ask_studio_api(prompt, cfg=cfg, temperature=0.35)
    description = ensure_description_finish(raw, title_clean)
    word_count = len(re.findall(r"\S+", description))

    saved_path = ""
    out_base = Path(output_dir) if str(output_dir or "").strip() else (HERE / "output" / "youtube_studio")
    out_base.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(title_clean or "mo_ta_youtube")
    dest = out_base / f"{stem}_mo_ta_youtube.txt"
    dest.write_text(description, encoding="utf-8")
    saved_path = str(dest)

    return {
        "ok": True,
        "description": description,
        "word_count": word_count,
        "provider": provider,
        "model": model,
        "elapsed_s": round(time.monotonic() - t0, 2),
        "saved_path": saved_path,
    }


def _extract_json_object(raw: str) -> Dict[str, Any]:
    text = strip_think(str(raw or "")).strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text)
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def suggest_thumbnail_copy(title: str, summary: str = "",
                           style: str = "drama",
                           cfg: Optional[Dict] = None) -> Dict[str, Any]:
    """AI gợi ý bộ chữ giật gân ngắn gọn đúng bố cục Thumbnail đã chọn."""
    style_key = "cartoon" if str(style or "").lower() == "cartoon" else "drama"
    if style_key == "cartoon":
        prompt = (
            "Bạn là chuyên gia thiết kế thumbnail YouTube truyện ma / hoạt hình kịch tính "
            "(phong cách Canh Ba / Tiết Thứ Sáu).\n"
            "Chỉ trả về đúng MỘT JSON object tiếng Việt IN HOA, không giải thích:\n"
            '{"badge_text": "3-5 từ gây tò mò trên badge đỏ", '
            '"line1": "2-3 từ tiêu đề lớn dòng 1", '
            '"line2": "1-3 từ tiêu đề lớn dòng 2 có dấu ?! nếu hợp", '
            '"clock_text": "mốc giờ bí ẩn dạng HH:MM như 00:00 hoặc 11:45", '
            '"bottom_pill": "TÊN SERIES · TRỌN BỘ", '
            '"footer_text": "PHIM NGẮN HƯ CẤU"}\n\n'
            f"Tiêu đề: {title}\nNội dung: {summary[:1200]}"
        )
    else:
        prompt = (
            "Bạn là chuyên gia thiết kế thumbnail YouTube kênh kể chuyện gia đình / tâm linh 45+ "
            "(phong cách Gốc Mít: dòng 1 đỏ cực to 2–4 từ, bên dưới 2–3 dòng vàng cực to mỗi dòng 2–4 từ).\n"
            "Chỉ trả về đúng MỘT JSON object tiếng Việt IN HOA, không giải thích:\n"
            '{"line1": "2-4 từ ĐỎ gây sốc nhất (vd: CON ÉP CHA)", '
            '"line2": "2-3 dòng VÀNG ngăn cách bằng \\n (vd: KÝ GIẤY BÁN ĐẤT\\nNHẬN NGAY\\nBÀI HỌC CAY ĐẮNG)"}\n\n'
            f"Tiêu đề: {title}\nNội dung: {summary[:1200]}"
        )
    raw, provider, model = _ask_studio_api(prompt, cfg=cfg, temperature=0.4)
    data = _extract_json_object(raw)
    if style_key == "cartoon":
        l1, l2 = split_thumbnail_lines(title)
        return {
            "ok": True,
            "style": "cartoon",
            "badge_text": str(data.get("badge_text") or "CHUYỆN CÓ THẬT?").strip().upper(),
            "line1": str(data.get("line1") or l1 or "ĐÊM ĐỊNH MỆNH").strip().upper(),
            "line2": str(data.get("line2") or l2 or "?!").strip().upper(),
            "clock_text": str(data.get("clock_text") or "00:00").strip(),
            "bottom_pill": str(data.get("bottom_pill") or (title[:26].upper() + " · TRỌN BỘ")).strip().upper(),
            "footer_text": str(data.get("footer_text") or "PHIM NGẮN HƯ CẤU").strip().upper(),
            "provider": provider,
            "model": model,
        }
    l1_def, l2_def = split_thumbnail_lines(title)
    return {
        "ok": True,
        "style": "drama",
        "line1": str(data.get("line1") or l1_def).strip().upper(),
        "line2": str(data.get("line2") or l2_def).strip().upper(),
        "provider": provider,
        "model": model,
    }


def _safe_stem(name: str) -> str:
    cleaned = re.sub(r"[^\w\-]+", "_", str(name or "thumbnail").strip(), flags=re.UNICODE).strip("_")
    return (cleaned[:64] or "thumbnail")


def render_studio_thumbnail(
    *,
    style: str = "drama",
    line1: str = "",
    line2: str = "",
    badge_text: str = "",
    clock_text: str = "",
    bottom_pill: str = "",
    footer_text: str = "",
    duration_badge: str = "",
    image_path: str = "",
    video_path: str = "",
    timestamp_sec: float = 2.0,
    output_dir: str = "",
    filename_stem: str = "",
) -> Dict[str, Any]:
    """Dựng ảnh Thumbnail 1280×720 trực tiếp từ ảnh có sẵn, khung hình video, hoặc nền gradient."""
    style_key = "cartoon" if str(style or "").lower() == "cartoon" else "drama"
    out_base = Path(output_dir) if str(output_dir or "").strip() else (HERE / "output" / "thumbnails")
    out_base.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(filename_stem or line1 or "thumbnail")

    src_img = ""
    img_candidate = str(image_path or "").strip().strip('"')
    vid_candidate = str(video_path or "").strip().strip('"')
    if img_candidate and os.path.isfile(img_candidate):
        src_img = img_candidate
    elif vid_candidate and os.path.isfile(vid_candidate):
        raw_frame = out_base / f"{stem}_frame_raw.jpg"
        extract_frame(vid_candidate, max(0.0, float(timestamp_sec or 0.0)), str(raw_frame))
        src_img = str(raw_frame)
    else:
        raw_bg = out_base / f"{stem}_backdrop.jpg"
        make_backdrop_image(raw_bg, style=style_key)
        src_img = str(raw_bg)

    dest = out_base / f"{stem}_{style_key}.jpg"
    final_path = draw_thumbnail_overlay(
        src_img,
        dest,
        line1=line1,
        line2=line2,
        style=style_key,
        badge_text=badge_text,
        clock_text=clock_text,
        bottom_pill=bottom_pill,
        footer_text=footer_text,
        duration_badge=duration_badge,
    )
    return {
        "ok": True,
        "path": str(final_path),
        "style": style_key,
        "width": 1280,
        "height": 720,
        "size_bytes": final_path.stat().st_size,
    }
