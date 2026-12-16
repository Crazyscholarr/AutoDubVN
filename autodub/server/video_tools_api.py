"""API cho hai công cụ phụ trợ độc lập: tải video Audio và cắt hàng loạt.

Module này không sửa ``STATE['manual']`` hay project lồng tiếng. Giao diện chỉ
đưa file kết quả vào AI Story khi người dùng bấm nút nhập rõ ràng.
"""
from __future__ import annotations

import os
import re
import time
from typing import Dict, List, Tuple

from .config_api import _load_cfg
from .state import (HERE, STATE, _LOCK, current_cancel_event, submit_job,
                    _log, _progress)


JsonResult = Tuple[Dict, int]


def _paths(value) -> List[str]:
    if isinstance(value, str):
        value = re.split(r"[\r\n]+", value)
    if not isinstance(value, list):
        return []
    out, seen = [], set()
    for item in value:
        raw = item.get("path") if isinstance(item, dict) else item
        path = str(raw or "").strip().strip('"')
        if path and path not in seen:
            seen.add(path)
            out.append(path)
    return out


def _links(value) -> List[str]:
    if isinstance(value, str):
        value = re.split(r"[\r\n]+", value)
    if not isinstance(value, list):
        return []
    from ..downloader import extract_url
    out, seen = [], set()
    for item in value:
        raw = item.get("url") if isinstance(item, dict) else item
        url = extract_url(str(raw or ""))
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _output_dir(raw, group: str) -> str:
    value = str(raw or "").strip().strip('"')
    if value:
        path = os.path.abspath(os.path.expandvars(value))
    else:
        stamp = time.strftime("%Y%m%d_%H%M%S")
        path = os.path.join(HERE, "downloads", group, stamp)
    os.makedirs(path, exist_ok=True)
    return path


def _update(**values) -> None:
    with _LOCK:
        state = STATE["video_tools"]
        state.update(values)
        state["rev"] = int(state.get("rev", 0)) + 1


def _begin(kind: str, total: int, output_dir: str) -> JsonResult | None:
    with _LOCK:
        tools = STATE["video_tools"]
        if STATE["running"] or STATE["busy"] or tools.get("working"):
            return {"error": "Đang bận: " + (STATE["busy"] or "đang xử lý")}, 409
        STATE["cancel"] = False
        STATE["running"] = True
        labels = {
            "download": "Đang tải video nền…",
            "cut": "Đang cắt / tách video…",
            "media": "Đang xử lý media…",
        }
        STATE["busy"] = labels.get(kind, "Đang xử lý công cụ Video…")
        tools.update({"working": True, "active": kind, "error": ""})
        if kind == "download":
            tools.update({"download_status": "Đang chuẩn bị tải…",
                          "download_pct": 0.0, "download_done": 0,
                          "download_total": total,
                          "download_output_dir": output_dir})
        elif kind == "media":
            tools.update({"media_status": "Đang chuẩn bị xử lý…",
                          "media_pct": 0.0, "media_done": 0,
                          "media_total": total, "media_output_dir": output_dir})
        else:
            tools.update({"cut_status": "Đang chuẩn bị cắt…",
                          "cut_pct": 0.0, "cut_done": 0,
                          "cut_total": total, "cut_output_dir": output_dir})
        tools["rev"] = int(tools.get("rev", 0)) + 1
    return None


def _end() -> None:
    with _LOCK:
        tools = STATE["video_tools"]
        tools.update({"working": False, "active": ""})
        tools["rev"] = int(tools.get("rev", 0)) + 1
        STATE["running"] = False
        STATE["busy"] = ""


def api_search_videos(b: Dict) -> JsonResult:
    """Tìm video nền trong khu phụ trợ, không ghi kết quả sang AI Story."""
    keyword = str(b.get("keyword") or "").strip()
    if not keyword:
        return {"error": "Hãy nhập từ khóa tìm video nền."}, 400
    try:
        limit = max(1, min(50, int(b.get("limit", 10) or 10)))
    except (TypeError, ValueError):
        limit = 10
    provider = str(b.get("provider") or "all").strip().lower()
    from ..download_site import VIDEO_SEARCH_PROVIDERS, normalise_search_provider
    provider = normalise_search_provider(provider, default="all")
    if provider not in VIDEO_SEARCH_PROVIDERS:
        provider = "all"
    with _LOCK:
        if STATE["video_tools"].get("working"):
            return {"error": "Công cụ Video đang xử lý tác vụ khác."}, 409
    _update(search_keyword=keyword, search_provider=provider, error="",
            search_status="Đang tìm video nền…", search_results=[])
    try:
        from .. import story_sources
        cfg = _load_cfg().get("download", {}) or {}
        rows = story_sources.search(
            keyword, limit=limit, provider=provider,
            cookies_from_browser=cfg.get("cookies_from_browser"),
            cookies_file=cfg.get("cookies_file"))
        _update(search_results=rows,
                search_status="Tìm thấy %d video" % len(rows))
        return {"ok": True, "keyword": keyword, "provider": provider,
                "results": rows}, 200
    except Exception as exc:
        message = "Tìm video nền thất bại: %s" % exc
        _update(search_status=message, error=str(exc)[:300])
        return {"error": message}, 500


def api_download_videos(b: Dict) -> JsonResult:
    """Tải nhiều link vào kho video nền Audio, không chạm AI Story."""
    links = _links(b.get("links", b.get("urls", [])))
    if not links:
        return {"error": "Hãy dán ít nhất một link video hợp lệ."}, 400
    out_dir = _output_dir(b.get("output_dir"), "audio_background")
    blocked = _begin("download", len(links), out_dir)
    if blocked:
        return blocked
    _update(download_files=[], download_status="Đang kết nối nguồn video…")

    def _work(urls=list(links), target=out_dir, payload=dict(b)):
        try:
            from .. import story_sources
            cfg = _load_cfg().get("download", {}) or {}
            quality = str(payload.get("quality") or cfg.get("quality") or "best")

            def progress(done, total, message):
                pct = done * 100.0 / max(1, total)
                _update(download_done=done, download_total=total,
                        download_pct=pct,
                        download_status=f"{done}/{total}: {message}")
                _progress(pct=pct, step="Tải video nền Audio", detail=message)

            def live_progress(pct, detail):
                _update(download_pct=float(pct),
                        download_status=str(detail)[:280])
                _progress(pct=float(pct), step="Tải video nền Audio",
                          detail=str(detail)[:180])

            rows = story_sources.download_many(
                urls, target, quality=quality,
                cookies_from_browser=cfg.get("cookies_from_browser"),
                cookies_file=cfg.get("cookies_file"),
                concurrent_fragments=int(cfg.get("concurrent_fragments", 8) or 8),
                external_downloader=cfg.get("external_downloader", "auto"),
                progress=progress, live_progress=live_progress,
                max_workers=max(1, min(3, int(payload.get("workers", 3) or 3))),
                proxy=cfg.get("proxy"))
            files = [os.path.abspath(row["path"]) for row in rows
                     if row.get("path") and os.path.isfile(row["path"])]
            if not files:
                raise RuntimeError(
                    "Không tải được video nào; xem log thời gian để biết lỗi từng link.")
            if payload.get("audio_only"):
                from .. import media_tools
                audio_files: List[str] = []
                for idx, vid in enumerate(files, 1):
                    mp3 = os.path.splitext(vid)[0] + ".mp3"
                    _update(download_status=f"Đang tách MP3 ({idx}/{len(files)})…")
                    media_tools.extract_audio(vid, mp3, fmt="mp3", bitrate="192k")
                    audio_files.append(os.path.abspath(mp3))
                    try:
                        if os.path.abspath(mp3) != os.path.abspath(vid):
                            os.remove(vid)
                    except OSError:
                        pass
                files = audio_files
            label = "file MP3" if payload.get("audio_only") else "video"
            _update(download_files=files, download_done=len(files),
                    download_total=len(urls), download_pct=100.0,
                    download_status=f"Đã tải {len(files)}/{len(urls)} {label}")
            _progress(pct=100, step="Tải video nền Audio xong",
                      detail=f"{len(files)} file sẵn sàng")
            _log(f"Công cụ tải video Audio hoàn tất: {len(files)} {label}.", "ok")
        except Exception as exc:
            cancelled = current_cancel_event().is_set()
            message = ("Đã dừng tải; file hoàn tất vẫn được giữ lại."
                       if cancelled else f"Tải video Audio lỗi: {exc}")
            _update(download_status=message, error="" if cancelled else str(exc)[:300])
            _log(message, "warn" if cancelled else "err")
        finally:
            _end()

    submit_job(_work, name="Tải video cho công cụ Audio", resource="network",
               metadata={"kind": "video_tools_download"})
    return {"ok": True, "async": True, "total": len(links),
            "output_dir": out_dir}, 200


def _safe_stem(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"[^\w.-]+", "_", stem, flags=re.UNICODE).strip("._") or "media"


def api_cut_videos(b: Dict) -> JsonResult:
    """Cắt / tách video theo nhiều chế độ nhẹ máy (stream-copy, cảnh, bỏ lặng)."""
    raw_paths = _paths(b.get("paths", b.get("video_sources", [])))
    if not raw_paths:
        return {"error": "Hãy chọn một hoặc nhiều video cần cắt."}, 400
    from .. import story_sources
    mode = str(b.get("mode") or "segment").strip().lower()
    if mode not in ("segment", "range", "scenes", "silence"):
        return {"error": f"Chế độ cắt không hợp lệ: {mode}"}, 400
    if mode == "silence":
        # Auto-Editor mode accepts audio files too.
        sources = [p for p in raw_paths if os.path.isfile(p)] or story_sources._video_files(raw_paths)
    else:
        sources = story_sources._video_files(raw_paths)
    if not sources:
        return {"error": "Danh sách không có file video hợp lệ."}, 400
    try:
        lo = max(2.0, float(b.get("min_seconds", 300) or 300))
        hi = max(lo, float(b.get("max_seconds", 600) or 600))
        start_s = max(0.0, float(b.get("start_seconds", 0) or 0))
        end_raw = b.get("end_seconds")
        end_s = float(end_raw) if end_raw not in (None, "") else None
        scene_thresh = max(0.08, min(0.95, float(b.get("scene_threshold", 0.35) or 0.35)))
        min_scene = max(0.5, float(b.get("min_scene_seconds", 3.0) or 3.0))
        silence_db = float(b.get("silence_db", -36.0) if b.get("silence_db") not in (None, "") else -36.0)
        min_silence = max(0.15, float(b.get("min_silence", 0.65) or 0.65))
        margin = max(0.0, min(1.0, float(b.get("silence_margin", 0.15) if b.get("silence_margin") not in (None, "") else 0.15)))
    except (TypeError, ValueError):
        return {"error": "Tham số cắt không hợp lệ."}, 400
    if mode == "range" and end_s is not None and end_s <= start_s + 0.05:
        return {"error": "Mốc kết thúc phải lớn hơn mốc bắt đầu."}, 400
    accurate = bool(b.get("accurate", False))
    out_dir = _output_dir(b.get("output_dir"), "video_segments")
    blocked = _begin("cut", len(sources), out_dir)
    if blocked:
        return blocked
    _update(cut_sources=sources, cut_files=[],
            cut_status=f"Đã nhận {len(sources)} file; đang chuẩn bị xử lý…")

    def _work(source_paths=list(sources), target=out_dir):
        try:
            from .. import media_tools
            cfg_video = (_load_cfg().get("video") or {})
            use_gpu = bool(cfg_video.get("use_gpu", False))
            prefix = time.strftime("%Y%m%d_%H%M%S_")

            def progress(done, total, message):
                pct = done * 100.0 / max(1, total)
                _update(cut_done=done, cut_total=total, cut_pct=pct,
                        cut_status=f"{done}/{total}: {message}")
                _progress(pct=pct, step="Cắt / tách video", detail=message)

            clips: List[str] = []
            extra_note = ""
            if mode == "segment":
                clips = story_sources.cut_video_segments(
                    source_paths, target, min_seconds=lo, max_seconds=hi,
                    progress=progress, filename_prefix=prefix)
            elif mode == "range":
                for idx, src in enumerate(source_paths, 1):
                    out = os.path.join(target, f"{prefix}{idx:03d}_{_safe_stem(src)}_trim.mp4")
                    media_tools.trim_video_lossless(src, out, start=start_s, end=end_s,
                                                    accurate=accurate, use_gpu=use_gpu)
                    clips.append(os.path.abspath(out))
                    progress(idx, len(source_paths), os.path.basename(src))
            elif mode == "scenes":
                for idx, src in enumerate(source_paths, 1):
                    made = media_tools.split_by_scenes(
                        src, target, threshold=scene_thresh, min_scene_seconds=min_scene,
                        filename_prefix=f"{prefix}{idx:03d}_")
                    clips.extend(made)
                    progress(idx, len(source_paths), f"{os.path.basename(src)} ({len(made)} cảnh)")
            else:  # silence (Auto-Editor style)
                saved_total = 0.0
                for idx, src in enumerate(source_paths, 1):
                    ext = os.path.splitext(src)[1].lower()
                    out_ext = ext if ext in (".mp3", ".wav", ".m4a") else ".mp4"
                    out = os.path.join(target, f"{prefix}{idx:03d}_{_safe_stem(src)}_tight{out_ext}")
                    info = media_tools.remove_silence_video(
                        src, out, threshold_db=silence_db, min_silence=min_silence,
                        margin=margin, use_gpu=use_gpu)
                    saved_total += float(info.get("saved_seconds") or 0.0)
                    clips.append(info["path"])
                    progress(idx, len(source_paths),
                             f"{os.path.basename(src)} (bỏ {info['saved_seconds']:.1f}s lặng)")
                extra_note = f" · bỏ tổng {saved_total:.1f}s khoảng lặng"

            clips = [os.path.abspath(path) for path in clips if os.path.isfile(path)]
            status_msg = f"Đã xong {len(clips)} file từ {len(source_paths)} nguồn{extra_note}"
            _update(cut_files=clips, cut_done=len(source_paths),
                    cut_total=len(source_paths), cut_pct=100.0, cut_status=status_msg)
            _progress(pct=100, step="Cắt / tách video xong", detail=f"{len(clips)} file sẵn sàng")
            _log(f"Công cụ cắt ({mode}) hoàn tất: {status_msg}.", "ok")
        except Exception as exc:
            cancelled = current_cancel_event().is_set()
            partial = story_sources._video_files([target])
            message = (f"Đã dừng cắt; giữ lại {len(partial)} clip đã tạo."
                       if cancelled else f"Cắt / tách video lỗi: {exc}")
            _update(cut_files=partial, cut_status=message,
                    error="" if cancelled else str(exc)[:300])
            _log(message, "warn" if cancelled else "err")
        finally:
            _end()

    submit_job(_work, name=f"Cắt video ({mode})", resource="ffmpeg",
               metadata={"kind": "video_tools_cut"})
    return {"ok": True, "async": True, "total": len(sources), "mode": mode,
            "output_dir": out_dir}, 200


def api_media_action(b: Dict) -> JsonResult:
    """Nối video, tách âm thanh, xoá tiếng (video câm) hoặc nén H.264 nhẹ máy."""
    action = str(b.get("action") or "").strip().lower()
    if action not in ("merge", "extract_audio", "mute", "compress"):
        return {"error": "Thao tác không hợp lệ (chọn: merge | extract_audio | mute | compress)."}, 400
    raw_paths = _paths(b.get("paths", []))
    if not raw_paths:
        return {"error": "Hãy chọn ít nhất một file video/âm thanh."}, 400
    from .. import story_sources
    sources = story_sources._video_files(raw_paths) if action != "extract_audio" else [
        p for p in raw_paths if os.path.isfile(p)]
    if not sources:
        return {"error": "Không tìm thấy file hợp lệ trong danh sách đã chọn."}, 400
    if action == "merge" and len(sources) < 2:
        return {"error": "Cần chọn ít nhất 2 video để nối lại."}, 400

    audio_fmt = str(b.get("audio_format") or "mp3").strip().lower()
    if audio_fmt not in ("mp3", "m4a", "wav", "flac"):
        audio_fmt = "mp3"
    try:
        max_height = int(b.get("max_height") or 720)
        crf = max(16, min(32, int(b.get("crf") or 23)))
    except (TypeError, ValueError):
        max_height, crf = 720, 23
    out_dir = _output_dir(b.get("output_dir"), "media_tools")
    blocked = _begin("media", len(sources), out_dir)
    if blocked:
        return blocked
    _update(media_files=[], media_status=f"Đang xử lý {len(sources)} file…")

    def _work(source_paths=list(sources), target=out_dir):
        try:
            from .. import media_tools
            cfg_video = (_load_cfg().get("video") or {})
            use_gpu = bool(cfg_video.get("use_gpu", False))
            prefix = time.strftime("%Y%m%d_%H%M%S_")
            outputs: List[str] = []

            if action == "merge":
                out = os.path.join(target, f"{prefix}merged_{len(source_paths)}_clips.mp4")
                _update(media_status=f"Đang nối {len(source_paths)} video…", media_pct=20.0)
                media_tools.merge_videos(source_paths, out, use_gpu=use_gpu)
                outputs.append(os.path.abspath(out))
            else:
                for idx, src in enumerate(source_paths, 1):
                    stem = _safe_stem(src)
                    if action == "extract_audio":
                        out = os.path.join(target, f"{prefix}{idx:03d}_{stem}.{audio_fmt}")
                        media_tools.extract_audio(src, out, fmt=audio_fmt)
                    elif action == "mute":
                        out = os.path.join(target, f"{prefix}{idx:03d}_{stem}_mute.mp4")
                        media_tools.mute_video_lossless(src, out)
                    else:
                        label = f"{max_height}p" if max_height else "h264"
                        out = os.path.join(target, f"{prefix}{idx:03d}_{stem}_{label}.mp4")
                        media_tools.compress_video(src, out, max_height=max_height, crf=crf, use_gpu=use_gpu)
                    outputs.append(os.path.abspath(out))
                    pct = idx * 100.0 / len(source_paths)
                    _update(media_done=idx, media_total=len(source_paths), media_pct=pct,
                            media_status=f"{idx}/{len(source_paths)}: {os.path.basename(out)}")
                    _progress(pct=pct, step="Công cụ Media", detail=os.path.basename(out))

            _update(media_files=outputs, media_done=len(source_paths),
                    media_total=len(source_paths), media_pct=100.0,
                    media_status=f"Hoàn tất {len(outputs)} file kết quả")
            _progress(pct=100, step="Công cụ Media xong", detail=f"{len(outputs)} file")
            _log(f"Công cụ Media ({action}) hoàn tất: {len(outputs)} file.", "ok")
        except Exception as exc:
            cancelled = current_cancel_event().is_set()
            msg = "Đã dừng xử lý." if cancelled else f"Xử lý media lỗi: {exc}"
            _update(media_status=msg, error="" if cancelled else str(exc)[:300])
            _log(msg, "warn" if cancelled else "err")
        finally:
            _end()

    submit_job(_work, name=f"Công cụ Media ({action})", resource="ffmpeg",
               metadata={"kind": "video_tools_media"})
    return {"ok": True, "async": True, "total": len(sources), "output_dir": out_dir}, 200


def api_subtitle_tool(b: Dict) -> JsonResult:
    """Công cụ phụ đề nhẹ máy: tự đồng bộ ffsubsync, dịch mốc, dọn lỗi, đổi định dạng."""
    from .. import sub_tools

    action = str(b.get("action") or "clean").strip().lower()
    if action not in ("clean", "shift", "auto_sync", "convert"):
        return {"error": "Thao tác phụ đề không hợp lệ (clean | shift | auto_sync | convert)."}, 400
    sub_path = str(b.get("subtitle_path") or "").strip().strip('"')
    raw_text = str(b.get("subtitle_text") or "")
    if sub_path:
        if not os.path.isfile(sub_path):
            return {"error": f"Không thấy file phụ đề: {sub_path}"}, 400
        with open(sub_path, "r", encoding="utf-8-sig", errors="replace") as fh:
            raw_text = fh.read()
    if not raw_text.strip():
        return {"error": "Hãy chọn file phụ đề (.srt/.vtt/.ass) hoặc dán nội dung phụ đề."}, 400

    segs = sub_tools.parse_subtitles(raw_text)
    if not segs:
        return {"error": "Không đọc được dòng phụ đề hợp lệ nào từ nội dung đã nhập."}, 400

    out_fmt = str(b.get("output_format") or "srt").strip().lower().lstrip(".")
    if out_fmt not in ("srt", "vtt", "txt", "ass"):
        out_fmt = "srt"

    stats: Dict = {"cues_before": len(segs)}
    if action == "clean":
        segs, clean_stats = sub_tools.clean_subtitles(segs)
        stats.update(clean_stats)
    elif action == "shift":
        try:
            offset = float(b.get("offset_seconds", 0.0) or 0.0)
            ratio = float(b.get("speed_ratio", 1.0) or 1.0)
        except (TypeError, ValueError):
            return {"error": "Độ lệch hoặc tỉ lệ tốc độ phải là số hợp lệ."}, 400
        segs = sub_tools.shift_scale_subtitles(segs, offset_seconds=offset, speed_ratio=ratio)
        stats.update({"offset_seconds": offset, "speed_ratio": ratio})
    elif action == "auto_sync":
        media_path = str(b.get("media_path") or "").strip().strip('"')
        if not media_path or not os.path.isfile(media_path):
            return {"error": "Hãy chọn file video/âm thanh để tự động đồng bộ phụ đề."}, 400
        try:
            max_off = max(2.0, min(180.0, float(b.get("max_offset_seconds", 30.0) or 30.0)))
        except (TypeError, ValueError):
            max_off = 30.0
        segs, sync_stats = sub_tools.auto_sync_subtitles(segs, media_path, max_offset_seconds=max_off)
        stats.update(sync_stats)

    rendered = sub_tools.export_subtitles(segs, fmt=out_fmt)
    stats["cues_after"] = len(segs)

    saved_path = ""
    if b.get("save_file", True):
        out_dir_raw = str(b.get("output_dir") or "").strip().strip('"')
        if out_dir_raw:
            target_dir = os.path.abspath(out_dir_raw)
        elif sub_path:
            target_dir = os.path.dirname(os.path.abspath(sub_path))
        else:
            target_dir = _output_dir("", "subtitles")
        os.makedirs(target_dir, exist_ok=True)
        base = _safe_stem(sub_path) if sub_path else f"subtitle_{time.strftime('%Y%m%d_%H%M%S')}"
        suffix = {"clean": "_clean", "shift": "_shifted", "auto_sync": "_synced", "convert": ""}[action]
        saved_path = os.path.join(target_dir, f"{base}{suffix}.{out_fmt}")
        with open(saved_path, "w", encoding="utf-8") as fh:
            fh.write(rendered)

    return {
        "ok": True,
        "action": action,
        "format": out_fmt,
        "saved_path": saved_path,
        "stats": stats,
        "preview": rendered[:12000],
    }, 200
