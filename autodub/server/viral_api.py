"""HTTP handlers cho Viral Studio (6 Prompt Triệu View), Thumbnail 2 phong cách & Mô tả YouTube 6 khối."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Dict, Tuple

from .. import viral_studio
from .config_api import _load_cfg
from .state import HERE, STATE, _LOCK, _log, submit_job

JsonResult = Tuple[Dict, int]


def _vt_update(**fields) -> None:
    with _LOCK:
        vt = STATE.setdefault("video_tools", {})
        vt.update(fields)
        vt["rev"] = int(vt.get("rev", 0)) + 1


def _load_transcript_from_request(b: Dict) -> str:
    text = str(b.get("transcript") or "").strip()
    if text:
        return text
    sub_path = str(b.get("subtitle_path") or "").strip().strip('"')
    if sub_path and os.path.isfile(sub_path):
        return Path(sub_path).read_text(encoding="utf-8-sig", errors="replace").strip()
    return ""


def api_viral_catalog() -> JsonResult:
    return {"ok": True, "tools": viral_studio.viral_tools_catalog()}, 200


def api_viral_run(b: Dict) -> JsonResult:
    tool = str(b.get("tool") or "all").strip().lower()
    if tool != "all" and tool not in viral_studio.VIRAL_TOOLS_BY_KEY:
        return {"error": f"Công cụ Viral không hợp lệ: {tool}"}, 400
    transcript = _load_transcript_from_request(b)
    if not transcript:
        return {"error": "Hãy dán nội dung / phụ đề SRT / kịch bản, hoặc bấm nạp từ Lồng tiếng / Kể chuyện."}, 400
    title = str(b.get("title") or "").strip()
    duration_text = str(b.get("duration") or "").strip()
    selected_moment = str(b.get("selected_moment") or "").strip()

    with _LOCK:
        vt = STATE.setdefault("video_tools", {})
        if vt.get("viral_working"):
            return {"error": "Viral Studio đang phân tích AI; hãy chờ lượt hiện tại xong."}, 409
        vt["viral_working"] = True
        vt["viral_error"] = ""
        vt["viral_pct"] = 5.0
        vt["viral_status"] = "Đang gửi nội dung tới AI…"
        vt["rev"] = int(vt.get("rev", 0)) + 1

    def _work():
        try:
            cfg = _load_cfg()
            with _LOCK:
                existing = dict((STATE.get("video_tools") or {}).get("viral_results") or {})

            if tool == "all":
                def _prog(done: int, total: int, msg: str):
                    pct = round(5.0 + (done / max(1, total)) * 90.0, 1)
                    _vt_update(viral_pct=pct, viral_status=msg)

                out = viral_studio.run_viral_all(
                    transcript, title=title, duration_text=duration_text,
                    cfg=cfg, progress=_prog,
                )
                existing.update(out["results"])
                saved_path = _save_viral_bundle(title, existing)
                _vt_update(
                    viral_working=False, viral_pct=100.0,
                    viral_status="Đã hoàn tất trọn bộ 6 công cụ Viral Triệu View!",
                    viral_results=existing, viral_saved_path=saved_path, viral_error="",
                )
                _log("Viral Studio: hoàn tất trọn bộ 6 bước Triệu View.", "ok")
            else:
                spec = viral_studio.VIRAL_TOOLS_BY_KEY[tool]
                _vt_update(viral_pct=25.0, viral_status=f"Đang chạy {spec['no']}. {spec['name']}…")
                res = viral_studio.run_viral_tool(
                    tool, transcript, title=title, duration_text=duration_text,
                    selected_moment=selected_moment, cfg=cfg,
                )
                existing[tool] = res
                saved_path = _save_viral_bundle(title, existing)
                _vt_update(
                    viral_working=False, viral_pct=100.0,
                    viral_status=f"Xong {spec['name']} ({res['provider']}/{res['model']} · {res['elapsed_s']}s).",
                    viral_results=existing, viral_saved_path=saved_path, viral_error="",
                )
                _log(f"Viral Studio: xong {spec['name']} ({res['elapsed_s']}s).", "ok")
        except Exception as exc:
            msg = str(exc)[:300]
            _vt_update(viral_working=False, viral_pct=0.0, viral_status="Phân tích AI lỗi.", viral_error=msg)
            _log(f"Viral Studio lỗi: {msg}", "err")

    submit_job(_work, name=f"Viral Studio ({tool})", resource="ai", foreground=False,
               metadata={"kind": "viral_studio", "tool": tool})
    return {"ok": True, "async": True, "tool": tool}, 200


def _save_viral_bundle(title: str, results: Dict) -> str:
    out_dir = Path(HERE) / "output" / "viral_studio"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\-]+", "_", str(title or "viral_plan").strip(), flags=re.UNICODE).strip("_")[:56] or "viral_plan"
    blocks = []
    for spec in viral_studio.VIRAL_TOOLS:
        res = results.get(spec["key"])
        if not res or not res.get("content"):
            continue
        blocks.append(f"=== {spec['no']}. {spec['name']} ===\n{res['content'].strip()}\n")
    dest = out_dir / f"{stem}_viral_plan.txt"
    dest.write_text("\n\n".join(blocks).strip() + "\n", encoding="utf-8")
    return str(dest)


def api_viral_thumbnail(b: Dict) -> JsonResult:
    try:
        res = viral_studio.render_studio_thumbnail(
            style=str(b.get("style") or "drama"),
            line1=str(b.get("line1") or ""),
            line2=str(b.get("line2") or ""),
            badge_text=str(b.get("badge_text") or ""),
            clock_text=str(b.get("clock_text") or ""),
            bottom_pill=str(b.get("bottom_pill") or ""),
            footer_text=str(b.get("footer_text") or ""),
            duration_badge=str(b.get("duration_badge") or ""),
            image_path=str(b.get("image_path") or ""),
            video_path=str(b.get("video_path") or ""),
            timestamp_sec=float(b.get("timestamp_sec") or 2.0),
            output_dir=str(b.get("output_dir") or ""),
            filename_stem=str(b.get("filename_stem") or b.get("title") or ""),
        )
        _log(f"Đã tạo Thumbnail ({res['style']}): {res['path']}", "ok")
        return res, 200
    except Exception as exc:
        return {"error": f"Tạo thumbnail lỗi: {exc}"}, 400


def api_viral_thumbnail_suggest(b: Dict) -> JsonResult:
    title = str(b.get("title") or "").strip()
    summary = str(b.get("summary") or "").strip()
    style = str(b.get("style") or "drama").strip().lower()
    if not title and not summary:
        return {"error": "Hãy nhập tiêu đề hoặc tóm tắt nội dung để AI gợi ý chữ thumbnail."}, 400
    try:
        res = viral_studio.suggest_thumbnail_copy(title, summary, style=style, cfg=_load_cfg())
        return res, 200
    except Exception as exc:
        return {"error": str(exc)[:300]}, 502


def api_viral_description(b: Dict) -> JsonResult:
    title = str(b.get("title") or "").strip()
    summary = str(b.get("summary") or "").strip()
    duration = str(b.get("duration") or "").strip()
    channel_name = str(b.get("channel_name") or "Gốc Mít Kể Chuyện").strip()
    output_dir = str(b.get("output_dir") or "").strip()
    try:
        duration_seconds = float(b.get("duration_seconds") or 0.0)
    except (TypeError, ValueError):
        duration_seconds = 0.0
    if not title and not summary:
        return {"error": "Hãy nhập tiêu đề video hoặc tóm tắt nội dung truyện."}, 400
    try:
        res = viral_studio.generate_youtube_description_standalone(
            title=title, summary=summary, duration=duration,
            duration_seconds=duration_seconds, channel_name=channel_name,
            output_dir=output_dir, cfg=_load_cfg(),
        )
        _log(f"Đã viết mô tả YouTube 6 khối ({res['word_count']} từ · {res['provider']}/{res['model']}).", "ok")
        return res, 200
    except Exception as exc:
        return {"error": str(exc)[:300]}, 502


def api_viral_save_text(b: Dict) -> JsonResult:
    text = str(b.get("text") or "").strip()
    if not text:
        return {"error": "Nội dung trống, chưa có gì để lưu."}, 400
    kind = str(b.get("kind") or "txt").strip().lower()
    ext = ".srt" if kind == "srt" else ".txt"
    out_dir = Path(str(b.get("output_dir") or "").strip() or (Path(HERE) / "output" / "viral_studio"))
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\-]+", "_", str(b.get("filename") or "autodub_export").strip(), flags=re.UNICODE).strip("_")[:60] or "autodub_export"
    ts = time.strftime("%Y%m%d_%H%M%S")
    dest = out_dir / f"{stem}_{ts}{ext}"
    dest.write_text(text + "\n", encoding="utf-8")
    _log(f"Đã lưu file: {dest}", "ok")
    return {"ok": True, "path": str(dest)}, 200
