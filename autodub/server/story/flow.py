"""Gói Video AI Google Flow cho luồng Kể chuyện: Text->Video (/video) & Ảnh->Video (/animate)."""
from __future__ import annotations

import os
import re
from typing import Dict, List, Tuple

from ..state import STATE, _LOCK, current_cancel_event, _log, _progress
from ..helpers import _doc_file_van_ban
from .common import (
    JsonResult,
    _api,
    _raise_if_cancelled,
    _mark_manual_cancelled,
    _story_title_key,
)


def _load_cfg():
    return _api()._load_cfg()


def submit_job(*args, **kwargs):
    return _api().submit_job(*args, **kwargs)


def _expand_story_images(raw_images) -> List[str]:
    from ... import slideshow as ss

    if isinstance(raw_images, str):
        raw_images = [x for x in re.split(r"[\r\n]+", raw_images) if x.strip()]
    items = list(raw_images) if isinstance(raw_images, list) else []
    if not items:
        return []
    return ss.liet_ke_anh(items)


def _normalize_video_engine(payload: Dict) -> str:
    raw = str(payload.get("flow_engine") or payload.get("video_engine") or payload.get("engine") or "").strip().lower()
    return "aistudio" if raw in ("aistudio", "ai_studio", "omni", "gemini_omni") else "flow"


def _video_engine_label(engine: str) -> str:
    return "Google AI Studio (Gemini Omni)" if engine == "aistudio" else "Google Flow"


def _discover_ready_story_media(
    title: str, payload: Dict, manifest: Dict
) -> Tuple[str, str]:
    """Find an already-generated audio track & matching SRT for *title* so resume skips TTS."""
    from ...utils import ffprobe_duration

    audio_candidates = [
        str(payload.get("audio_path") or "").strip().strip('"'),
        str(manifest.get("audio_path") or "").strip().strip('"'),
    ]
    srt_candidates = [
        str(payload.get("srt_path") or "").strip().strip('"'),
        str(manifest.get("srt_path") or "").strip().strip('"'),
    ]
    with _LOCK:
        manual = STATE.get("manual") or {}
        st_title = str(manual.get("script_title") or manual.get("name") or "").strip()
        if not st_title or _story_title_key(st_title) == _story_title_key(title):
            audio_candidates.append(str(manual.get("audio_path") or "").strip().strip('"'))
            srt_candidates.append(str(manual.get("srt_path") or "").strip().strip('"'))

    # Also scan the story's own output directory (survives app restarts!)
    out_dir = _api()._story_output_dir(title)
    if os.path.isdir(out_dir):
        tmp_root = os.path.join(out_dir, "_tmp")
        if os.path.isdir(tmp_root):
            found_audio = []
            try:
                for entry in os.scandir(tmp_root):
                    if not entry.is_dir():
                        continue
                    for fname, prio in (("giong_co_nhac.m4a", 2), ("giong_doc.mp3", 1)):
                        p = os.path.join(entry.path, fname)
                        if os.path.isfile(p) and os.path.getsize(p) > 4096:
                            found_audio.append((prio, os.path.getmtime(p), p))
            except OSError:
                pass
            if found_audio:
                found_audio.sort(reverse=True)
                audio_candidates.append(found_audio[0][2])
        found_srts = []
        try:
            for entry in os.scandir(out_dir):
                if entry.is_file() and entry.name.lower().endswith(".srt") and entry.stat().st_size > 20:
                    found_srts.append((entry.stat().st_mtime, entry.path))
        except OSError:
            pass
        if found_srts:
            found_srts.sort(reverse=True)
            srt_candidates.append(found_srts[0][1])

    ready_audio = ""
    for cand in audio_candidates:
        if cand and os.path.isfile(cand):
            try:
                if float(ffprobe_duration(cand) or 0.0) > 1.0:
                    ready_audio = os.path.abspath(cand)
                    break
            except Exception:
                continue

    ready_srt = ""
    for cand in srt_candidates:
        if cand and os.path.isfile(cand):
            ready_srt = os.path.abspath(cand)
            break

    return ready_audio, ready_srt


def _prepare_generated_flow_videos(
    result: Dict, payload: Dict, cfg: Dict
) -> Tuple[List[str], str]:
    """Từ kịch bản (hoặc bộ ảnh minh hoạ): lập prompt và tạo clip Video AI trên AI Studio / Google Flow."""
    from ... import flow_video

    wanted_title = str(result.get("title") or payload.get("story_title") or payload.get("name") or "Truyện").strip()
    engine = _normalize_video_engine(payload)
    engine_label = "Google AI Studio (Gemini Omni)" if engine == "aistudio" else "Google Flow"
    mode = "image_to_video" if str(payload.get("flow_mode") or "").strip().lower() == "image_to_video" else "text_to_video"
    style = str(payload.get("flow_style") or flow_video.DEFAULT_FLOW_STYLE).strip().lower()
    aspect = "9:16" if str(payload.get("aspect") or "") == "9:16" else "16:9"
    raw_res = str(payload.get("flow_resolution") or "720p").strip().lower()
    if engine == "aistudio":
        resolution = raw_res if raw_res in ("360p", "720p", "1080p") else "720p"
    else:
        resolution = "360p" if raw_res == "360p" else "720p"
    try:
        clip_duration = max(3, min(15, int(payload.get("flow_clip_duration") or (10 if engine == "aistudio" else 8))))
    except (TypeError, ValueError):
        clip_duration = 10 if engine == "aistudio" else 8

    manifest = None
    existing_pack = str(payload.get("flow_pack") or "").strip().strip('"')
    if not existing_pack and result.get("script_path"):
        script_key = os.path.normcase(os.path.abspath(str(result["script_path"])))
        matches = []
        if flow_video.DEFAULT_FLOW_PACK_ROOT.is_dir():
            for pack_file in flow_video.DEFAULT_FLOW_PACK_ROOT.glob("*/manifest.json"):
                try:
                    saved = flow_video.load_flow_pack(str(pack_file))
                    saved_script = str(saved.get("script_path") or "")
                    if (
                        saved_script
                        and os.path.normcase(os.path.abspath(saved_script)) == script_key
                        and _story_title_key(saved.get("title")) == _story_title_key(wanted_title)
                        and str(saved.get("mode") or "text_to_video") == mode
                        and str(saved.get("engine") or "flow") == engine
                    ):
                        matches.append((int(saved.get("ready_count") or 0), pack_file.stat().st_mtime, str(pack_file)))
                except (OSError, ValueError, TypeError):
                    continue
        if matches:
            existing_pack = max(matches)[2]

    if existing_pack:
        try:
            candidate = flow_video.load_flow_pack(existing_pack)
            same_title = _story_title_key(candidate.get("title")) == _story_title_key(wanted_title)
            if same_title and list(candidate.get("scenes") or []):
                manifest = candidate
                if str(candidate.get("engine") or "").strip().lower() in ("aistudio", "flow"):
                    engine = str(candidate.get("engine")).strip().lower()
                    engine_label = _video_engine_label(engine)
                _log(
                    "Tiếp tục gói Video AI %s đang dở: %d/%d clip đã có; chỉ tạo cảnh còn thiếu."
                    % (engine_label, int(candidate.get("ready_count") or 0), len(candidate.get("scenes") or [])),
                    "ok",
                )
        except Exception as exc:
            _log("Không mở được gói Video AI cũ; sẽ tạo gói mới: %s" % str(exc)[:160], "warn")

    if manifest is None:
        from ... import srt_utils, story_timeline

        image_paths: List[str] = []
        pacing_mode = str(payload.get("flow_pacing") or "auto_full").strip().lower()
        if pacing_mode not in story_timeline.FLOW_PACING_MODES:
            pacing_mode = "auto_full"

        # Ưu tiên toàn văn lời đọc (KICH_BAN_DOC / text) để prompt bám đúng từng đoạn giọng đọc!
        source_text = str(payload.get("text") or "").strip()
        if not source_text:
            for p_key in ("script_path", "design_path"):
                p_val = str(result.get(p_key) or "").strip()
                if p_val and os.path.isfile(p_val):
                    source_text = _doc_file_van_ban(p_val)
                    if source_text:
                        break
        design_text = ""
        dp = str(result.get("design_path") or "").strip()
        if dp and os.path.isfile(dp):
            try:
                design_text = _doc_file_van_ban(dp)
            except Exception:
                design_text = ""

        # Đọc mốc SRT & thời lượng audio thật (nếu TTS đã chạy xong trước đó).
        srt_segments = []
        srt_path = str(payload.get("srt_path") or "").strip().strip('"')
        if not srt_path:
            with _LOCK:
                srt_path = str((STATE.get("manual") or {}).get("srt_path") or "")
        if srt_path and os.path.isfile(srt_path):
            try:
                srt_segments = srt_utils.load_srt_file(srt_path)
            except Exception:
                srt_segments = []
        try:
            audio_dur = float(payload.get("audio_duration") or 0.0)
        except (TypeError, ValueError):
            audio_dur = 0.0
        if audio_dur <= 0.0:
            with _LOCK:
                audio_dur = float((STATE.get("manual") or {}).get("audio_duration") or 0.0)

        if mode == "image_to_video":
            image_paths = _expand_story_images(payload.get("anh") or payload.get("images") or [])
            if not image_paths:
                raise ValueError(f"Chưa có ảnh minh hoạ nào để chuyển sang Video AI ({engine_label}).")
            count = len(image_paths)
            scene_timeline = story_timeline.plan_narration_scenes(
                source_text,
                audio_duration=audio_dur,
                srt_segments=srt_segments,
                pacing_mode="fixed",
                fixed_count=count,
                max_scenes=count,
            )
        else:
            try:
                fixed_n = max(1, min(300, int(payload.get("flow_scene_count", payload.get("scene_count", 0)) or 0)))
            except (TypeError, ValueError):
                fixed_n = 0
            try:
                sec_per = float(payload.get("flow_seconds_per_scene") or 0.0)
            except (TypeError, ValueError):
                sec_per = 0.0
            scene_timeline = story_timeline.plan_narration_scenes(
                source_text,
                audio_duration=audio_dur,
                srt_segments=srt_segments,
                pacing_mode=pacing_mode,
                seconds_per_scene=sec_per,
                fixed_count=fixed_n,
                max_scenes=300,
            )
            count = len(scene_timeline)

        est_dur = float(scene_timeline[-1]["end_sec"]) if scene_timeline else 0.0
        avg_s = est_dur / max(1, count) if est_dur > 0 else 8.0
        _log(
            "%s bám FULL lời đọc: %s từ (~%s%s) · nhịp %s (~%.0fs/cảnh) → %d cảnh phủ 100%% truyện (00:00 → %s)."
            % (
                engine_label,
                format(story_timeline.count_words(source_text), ","),
                story_timeline.format_mmss(est_dur),
                " theo SRT thật" if srt_segments else " ước tính",
                pacing_mode,
                avg_s,
                count,
                story_timeline.format_mmss(est_dur),
            ),
            "step",
        )

        def _prompt_progress(done_p: int, total_p: int, msg: str):
            _progress(
                pct=36 + 2.0 * float(done_p) / max(1, int(total_p)),
                step=f"Lập prompt bám lời ({engine_label})",
                detail=msg,
            )

        _progress(
            pct=36,
            step=f"Chuẩn bị Video AI ({engine_label})",
            detail="Đang lập %d prompt bám sát toàn bộ lời đọc cho %s…" % (count, engine_label),
        )
        prompts = flow_video.generate_narration_synced_prompts(
            scene_timeline,
            wanted_title,
            full_script=(design_text + "\n\n" + source_text) if design_text else source_text,
            style=style,
            aspect=aspect,
            mode=mode,
            cfg=cfg,
            logger=_log,
            progress=_prompt_progress,
            cancel_event=current_cancel_event(),
        )
        manifest = flow_video.create_flow_pack(
            title=wanted_title,
            prompts=prompts,
            style=style,
            aspect=aspect,
            resolution=resolution,
            mode=mode,
            engine=engine,
            clip_duration=clip_duration,
            image_paths=image_paths,
            scene_timeline=scene_timeline,
            pacing_mode=pacing_mode,
            estimated_duration=est_dur,
            script_path=str(result.get("script_path") or ""),
            design_path=str(result.get("design_path") or ""),
            audio_path=str(payload.get("audio_path") or ""),
            srt_path=srt_path,
        )
    else:
        count = len(manifest.get("scenes") or [])

    pack_path = str(manifest.get("manifest_path") or "")
    ready_at_start = int(manifest.get("ready_count") or 0)
    with _LOCK:
        manual = STATE["manual"]
        manual.update(
            {
                "flow_pack_path": pack_path,
                "flow_scene_count": count,
                "flow_ready_count": ready_at_start,
                "flow_mode": str(manifest.get("mode") or mode),
                "flow_project_url": str(manifest.get("project_url") or ""),
                "flow_generation_status": (
                    "Tiếp tục từ %d/%d Video AI (%s)…" % (ready_at_start, count, engine_label)
                    if ready_at_start
                    else "Đã lập %d prompt; đang kết nối %s…" % (count, engine_label)
                ),
                "status": f"Đang tạo Video AI trên {engine_label}…",
                "rev": int(manual.get("rev", 0)) + 1,
            }
        )

    automation_error = ""

    def _flow_progress(done: int, total: int, message: str = ""):
        pct = 38 + 10 * float(done) / max(1, int(total))
        _progress(pct=pct, step=f"Tạo Video AI ({engine_label})", detail=message)
        current_vids = flow_video.resolve_flow_videos(pack_path) if os.path.isfile(pack_path) else []
        with _LOCK:
            manual = STATE["manual"]
            manual.update(
                {
                    "flow_ready_count": int(done),
                    "flow_scene_count": int(total),
                    "flow_generation_status": message,
                    "source_videos": current_vids or manual.get("source_videos") or [],
                    "status": f"{engine_label}: %d/%d cảnh…" % (done, total),
                    "rev": int(manual.get("rev", 0)) + 1,
                }
            )

    if engine == "aistudio":
        from ... import aistudio_video

        ai_cfg = cfg.get("aistudio") if isinstance(cfg.get("aistudio"), dict) else {}
        timeout = float(ai_cfg.get("timeout_seconds", 210) or 210)
        request_gap = float(ai_cfg.get("request_gap_seconds", 2.0) or 2.0)
        try:
            manifest = aistudio_video.generate_videos_aistudio(
                pack_path,
                cfg,
                timeout=timeout,
                request_gap=request_gap,
                logger=_log,
                progress=_flow_progress,
                cancel_event=current_cancel_event(),
            )
        except InterruptedError:
            raise
        except Exception as exc:
            automation_error = str(exc)
            _log("%s tạm dừng: %s" % (engine_label, automation_error[:240]), "warn")
            manifest = flow_video.load_flow_pack(pack_path)
    else:
        flow_cfg = cfg.get("flow") if isinstance(cfg.get("flow"), dict) else {}
        timeout = float(flow_cfg.get("timeout_seconds", 210) or 210)
        request_gap = float(flow_cfg.get("request_gap_seconds", 2.0) or 2.0)
        try:
            manifest = flow_video.generate_videos_google_flow(
                pack_path,
                cfg,
                timeout=timeout,
                request_gap=request_gap,
                logger=_log,
                progress=_flow_progress,
                cancel_event=current_cancel_event(),
            )
        except InterruptedError:
            raise
        except Exception as exc:
            automation_error = str(exc)
            _log("Google Flow AI Video tạm dừng: %s" % automation_error[:220], "warn")
            manifest = flow_video.load_flow_pack(pack_path)

    videos = flow_video.resolve_flow_videos(pack_path)
    complete = bool(videos) and len(videos) >= count
    with _LOCK:
        manual = STATE["manual"]
        manual.update(
            {
                "flow_pack_path": pack_path,
                "flow_ready_count": len(videos),
                "flow_scene_count": count,
                "flow_project_url": str(manifest.get("project_url") or ""),
                "source_videos": videos if videos else (manual.get("source_videos") or []),
                "flow_generation_status": (
                    "Đã tạo đủ %d/%d Video AI (%s)" % (len(videos), count, engine_label)
                    if complete
                    else (
                        "%s dừng ở %d/%d: %s" % (engine_label, len(videos), count, automation_error[:200])
                        if automation_error
                        else "Đang có %d/%d Video AI (%s)" % (len(videos), count, engine_label)
                    )
                ),
                "rev": int(manual.get("rev", 0)) + 1,
            }
        )
    return (videos if complete else []), pack_path


def api_story_flow_styles() -> JsonResult:
    from ... import flow_video

    return {"ok": True, "styles": flow_video.flow_style_catalog()}, 200


def api_story_flow_pack(b: Dict) -> JsonResult:
    try:
        from ... import flow_video

        manifest_path = str(b.get("manifest_path") or b.get("flow_pack") or "").strip().strip('"')
        if not manifest_path:
            return {"error": "Thiếu đường dẫn manifest gói Video AI."}, 400
        manifest = flow_video.load_flow_pack(manifest_path)
        return flow_video.public_flow_summary(manifest), 200
    except Exception as exc:
        return {"error": "Không đọc được gói Video AI: %s" % exc}, 400


def api_story_flow_pack_latest() -> JsonResult:
    try:
        from ... import flow_video

        manifest = flow_video.latest_flow_pack()
        if not manifest:
            return {"ok": True, "manifest_path": "", "videos": []}, 200
        return flow_video.public_flow_summary(manifest), 200
    except Exception as exc:
        return {"error": "Không đọc được gói Video AI gần nhất: %s" % exc}, 500


def api_story_flow_generate(b: Dict) -> JsonResult:
    """Tạo Video AI từ kịch bản hoặc chuyển đổi ảnh minh hoạ -> Video AI (AI Studio / Google Flow)."""
    engine = _normalize_video_engine(b)
    engine_label = "Google AI Studio" if engine == "aistudio" else "Google Flow"
    mode = "image_to_video" if str(b.get("mode") or b.get("flow_mode") or "").strip().lower() == "image_to_video" else "text_to_video"
    title = str(b.get("story_title") or b.get("title") or b.get("name") or "").strip()
    text = str(b.get("text") or "").strip()
    script_path = str(b.get("txt_path") or "").strip().strip('"')
    images = _expand_story_images(b.get("anh") or b.get("images") or [])

    if mode == "image_to_video" and not images:
        return {"error": "Chưa có ảnh minh hoạ nào để chuyển đổi sang Video AI. Hãy thêm hoặc tạo ảnh trước."}, 400
    if mode == "text_to_video" and not title and not text and not (script_path and os.path.isfile(script_path)):
        return {"error": f"Hãy nhập tiêu đề hoặc nội dung truyện trước khi tạo Video AI trên {engine_label}."}, 400

    title = title or (text.splitlines()[0][:70].strip() if text else f"Video AI {engine_label}")

    with _LOCK:
        if STATE["running"] or STATE["busy"]:
            return {"error": "Đang bận: " + (STATE["busy"] or "đang xử lý")}, 409
        STATE["cancel"] = False
        STATE["running"] = True
        STATE["busy"] = (
            f"Đang chuyển ảnh minh hoạ thành Video AI ({engine_label})…"
            if mode == "image_to_video"
            else f"Đang tạo Video AI từ kịch bản ({engine_label})…"
        )
        manual = STATE["manual"]
        manual.update(
            {
                "working": True,
                "status": STATE["busy"],
                "error": "",
                "output_path": "",
                "flow_mode": mode,
                "flow_generation_status": f"Đang chuẩn bị prompt cho {engine_label}…",
                "rev": int(manual.get("rev", 0)) + 1,
            }
        )

    _progress(pct=5, step=f"{engine_label} AI Video", detail=STATE["busy"])

    def _work(payload=dict(b), run_title=title, run_mode=mode, run_imgs=list(images)):
        handed_off = False
        try:
            cfg = _load_cfg()
            payload["flow_mode"] = run_mode
            payload["anh"] = run_imgs
            payload["flow_pack"] = ""  # Fresh conversion / generation batch
            result = {
                "title": run_title,
                "script_path": script_path if (script_path and os.path.isfile(script_path)) else "",
                "design_path": str(payload.get("character_context_path") or ""),
            }
            videos, pack_path = _api()._prepare_generated_flow_videos(result, payload, cfg)
            _raise_if_cancelled()

            from ... import flow_video

            all_ready = flow_video.resolve_flow_videos(pack_path) if pack_path else videos
            total = int((STATE.get("manual") or {}).get("flow_scene_count") or len(all_ready))
            auto_render = bool(payload.get("auto_render", False))

            if auto_render and videos and (text or (script_path and os.path.isfile(script_path))):
                with _LOCK:
                    STATE["running"] = False
                    STATE["busy"] = ""
                video_payload = dict(payload)
                video_payload["name"] = run_title
                video_payload["video_sources"] = videos
                video_payload["source_random"] = False
                video_payload["flow_pack"] = pack_path
                video_payload["_progress_start"] = 48
                video_payload["_handoff"] = True
                response, code = _api().api_manual_run_all(video_payload)
                if code != 200:
                    raise RuntimeError(response.get("error") or "Không khởi động được bước dựng video.")
                handed_off = True
                return

            done_msg = (
                f"Đã chuyển xong {len(all_ready)}/{total} ảnh thành Video AI ({engine_label})! Bấm Xuất MP4 để ghép giọng đọc."
                if run_mode == "image_to_video" and len(all_ready) >= total and total > 0
                else (
                    f"Đã tạo xong {len(all_ready)}/{total} Video AI trên {engine_label}! Bấm Xuất MP4 để ghép giọng đọc."
                    if len(all_ready) >= total and total > 0
                    else f"{engine_label} tạm dừng ở {len(all_ready)}/{total} clip (đã lưu các clip xong)."
                )
            )
            with _LOCK:
                manual = STATE["manual"]
                manual.update(
                    {
                        "working": False,
                        "status": done_msg,
                        "source_videos": all_ready if all_ready else (manual.get("source_videos") or []),
                        "error": "" if all_ready else str(manual.get("flow_generation_status") or ""),
                        "rev": int(manual.get("rev", 0)) + 1,
                    }
                )
            _progress(pct=100, step=f"{engine_label} hoàn tất", detail=done_msg[:160])
            _log(f"[{engine_label}] " + done_msg, "ok" if all_ready else "warn")
        except InterruptedError:
            _mark_manual_cancelled("Đã dừng tạo Video AI; các clip đã tải xong vẫn được giữ nguyên.")
        except Exception as exc:
            _log(f"Tạo Video AI ({engine_label}) lỗi: %s" % exc, "err")
            with _LOCK:
                manual = STATE["manual"]
                manual.update(
                    {
                        "working": False,
                        "status": f"Tạo Video AI ({engine_label}) lỗi",
                        "error": str(exc)[:300],
                        "rev": int(manual.get("rev", 0)) + 1,
                    }
                )
            _progress(pct=100, step=f"{engine_label} lỗi", detail=str(exc)[:160])
        finally:
            if not handed_off:
                with _LOCK:
                    STATE["running"] = False
                    STATE["busy"] = ""

    submit_job(
        _work,
        name=f"Tạo Video AI ({engine_label})",
        resource="ai",
        metadata={"kind": "story_flow_generate"},
    )
    return {"ok": True, "async": True, "mode": mode, "engine": engine}, 200


def api_story_flow_resume(b: Dict) -> JsonResult:
    """Tiếp tục tạo đúng các cảnh Video AI còn thiếu (AI Studio / Google Flow), rồi tuỳ chọn dựng video."""
    pack_path = str(b.get("flow_pack") or b.get("manifest_path") or "").strip().strip('"')
    if not pack_path:
        return {"error": "Chưa có gói Video AI để tiếp tục."}, 400
    try:
        from ... import flow_video

        manifest = flow_video.load_flow_pack(pack_path)
    except Exception as exc:
        return {"error": "Không đọc được gói Video AI: %s" % exc}, 400

    scenes = list(manifest.get("scenes") or [])
    if not scenes:
        return {"error": "Gói Video AI không có danh sách cảnh."}, 400

    resumed_engine = str(manifest.get("engine") or b.get("flow_engine") or "flow").strip().lower()
    if resumed_engine not in ("aistudio", "flow"):
        resumed_engine = "aistudio" if resumed_engine in ("ai_studio", "omni", "gemini_omni") else "flow"
    engine_label = _video_engine_label(resumed_engine)

    with _LOCK:
        if STATE["running"] or STATE["busy"]:
            return {"error": "Đang bận: " + (STATE["busy"] or "đang xử lý")}, 409
        STATE["cancel"] = False
        STATE["running"] = True
        STATE["busy"] = f"Đang tiếp tục tạo Video AI còn thiếu ({engine_label})…"
        manual = STATE["manual"]
        manual.update(
            {
                "working": True,
                "status": STATE["busy"],
                "error": "",
                "output_path": "",
                "flow_pack_path": str(manifest.get("manifest_path") or pack_path),
                "flow_scene_count": len(scenes),
                "flow_ready_count": int(manifest.get("ready_count") or 0),
                "flow_mode": str(manifest.get("mode") or "text_to_video"),
                "rev": int(manual.get("rev", 0)) + 1,
            }
        )

    _progress(pct=36, step=f"Tiếp tục Video AI ({engine_label})", detail="Giữ clip đã xong, tạo tiếp cảnh thiếu")

    def _work(payload=dict(b), current=manifest, run_engine=resumed_engine, run_label=engine_label):
        handed_off = False
        try:
            cfg = _load_cfg()
            payload["flow_pack"] = str(current.get("manifest_path") or pack_path)
            payload["flow_mode"] = str(current.get("mode") or "text_to_video")
            payload["flow_engine"] = run_engine
            script_path = str(payload.get("txt_path") or current.get("script_path") or "").strip()
            result = {
                "title": str(current.get("title") or payload.get("name") or "Truyện"),
                "script_path": script_path,
                "design_path": str(current.get("design_path") or ""),
            }
            videos, resumed_pack = _api()._prepare_generated_flow_videos(result, payload, cfg)
            _raise_if_cancelled()

            from ... import flow_video

            ready_vids = flow_video.resolve_flow_videos(resumed_pack)
            total = len(scenes)
            if not videos:
                with _LOCK:
                    manual = STATE["manual"]
                    manual.update(
                        {
                            "working": False,
                            "source_videos": ready_vids if ready_vids else (manual.get("source_videos") or []),
                            "status": f"{run_label} tạm dừng ở {len(ready_vids)}/{total}; bấm Tiếp tục để thử lại",
                            "error": "",
                            "rev": int(manual.get("rev", 0)) + 1,
                        }
                    )
                _progress(pct=100, step=f"{run_label} tạm dừng", detail="Clip đã tạo được giữ nguyên")
                return

            auto_render = bool(payload.get("auto_render", True))
            ready_audio, ready_srt = _discover_ready_story_media(result["title"], payload, current)
            has_script = (script_path and os.path.isfile(script_path)) or bool(str(payload.get("text") or "").strip())
            if auto_render and ready_audio:
                with _LOCK:
                    STATE["running"] = False
                    STATE["busy"] = ""
                    if ready_srt:
                        STATE["manual"]["srt_path"] = ready_srt
                    STATE["manual"]["audio_path"] = ready_audio
                video_payload = dict(payload)
                video_payload["name"] = str(payload.get("name") or result["title"])
                video_payload["audio_path"] = ready_audio
                if ready_srt:
                    video_payload["srt_path"] = ready_srt
                video_payload["video_sources"] = videos
                video_payload["source_random"] = False
                video_payload["flow_pack"] = resumed_pack
                response, code = _api().api_manual_slideshow(video_payload)
                if code != 200:
                    raise RuntimeError(response.get("error") or "Không khởi động được bước dựng video.")
                handed_off = True
                _log(f"Đã tạo đủ {len(videos)}/{total} Video AI trên {run_label}; dùng lại audio & SRT đã lưu để dựng phim ngay (không phải đọc lại giọng).", "ok")
                return

            if auto_render and has_script:
                with _LOCK:
                    STATE["running"] = False
                    STATE["busy"] = ""
                video_payload = dict(payload)
                if script_path and os.path.isfile(script_path):
                    video_payload.pop("text", None)
                    video_payload["txt_path"] = script_path
                video_payload["name"] = str(payload.get("name") or result["title"])
                video_payload["video_sources"] = videos
                video_payload["source_random"] = False
                video_payload["flow_pack"] = resumed_pack
                video_payload["character_context_path"] = result.get("design_path") or ""
                video_payload["_progress_start"] = 48
                video_payload["_handoff"] = True
                response, code = _api().api_manual_run_all(video_payload)
                if code != 200:
                    raise RuntimeError(response.get("error") or "Không khởi động được bước dựng video.")
                handed_off = True
                _log(f"Đã tạo đủ Video AI còn thiếu trên {run_label}; đang dựng phim hoàn chỉnh.", "ok")
                return

            with _LOCK:
                manual = STATE["manual"]
                manual.update(
                    {
                        "working": False,
                        "source_videos": videos,
                        "status": f"Đã hoàn thành đủ {len(videos)}/{total} Video AI ({run_label})!",
                        "error": "",
                        "rev": int(manual.get("rev", 0)) + 1,
                    }
                )
            _progress(pct=100, step=f"{run_label} hoàn tất", detail=f"Đủ {len(videos)}/{total} clip")
        except InterruptedError:
            _mark_manual_cancelled("Các Video AI đã tạo vẫn được giữ nguyên để tiếp tục sau.")
        except Exception as exc:
            _log(f"Tiếp tục Video AI ({run_label}) lỗi: %s" % exc, "err")
            with _LOCK:
                manual = STATE["manual"]
                manual.update(
                    {
                        "working": False,
                        "status": f"Tiếp tục Video AI ({run_label}) lỗi",
                        "error": str(exc)[:300],
                        "rev": int(manual.get("rev", 0)) + 1,
                    }
                )
            _progress(pct=100, step=f"Tiếp tục {run_label} lỗi", detail=str(exc)[:160])
        finally:
            if not handed_off:
                with _LOCK:
                    STATE["running"] = False
                    STATE["busy"] = ""

    submit_job(
        _work,
        name=f"Tiếp tục Video AI ({engine_label})",
        resource="ai",
        metadata={"kind": "story_flow_resume"},
    )
    return {
        "ok": True,
        "async": True,
        "engine": resumed_engine,
        "ready_count": int(manifest.get("ready_count") or 0),
        "scene_count": len(scenes),
    }, 200
