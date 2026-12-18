"""HTTP server nội bộ + routing cho giao diện.

Handler chỉ làm việc nhận request / trả JSON; logic thật nằm ở các module
khác (pipeline, render, projects, manual_api...). Endpoint nào chạy lâu đều
được đẩy sang thread nền để giao diện không bị đơ.
"""
from __future__ import annotations

import json
import copy
import math
import mimetypes
import os
import re
import shutil
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional

from .. import detect
from ..xkiro_catalog import get_catalog as get_xkiro_catalog
from ..providers import INTERN_CATALOG, OPENROUTER_CATALOG
from ..utils import log, has_nvenc, cancel_running_processes
from .state import (HERE, UI_DIR, STATE, PROJECTS, REV,
                    _LOCK, _NEXT_ID, _CANCEL_EVENT, _DOWNLOAD_SEM, JOB_MANAGER,
                    submit_job, shutdown_background_jobs,
                    bump_rev, _log, _find)
from .helpers import _cleanup_temp_files
from .config_api import (_load_cfg, _translation_cfg_for_gui,
                         _asr_cfg_for_gui, _save_asr_cfg,
                         _tts_cfg_for_gui, _save_tts_cfg, _save_translation_cfg,
                         _content_pipeline_cfg_for_gui,
                         _save_content_pipeline_cfg,
                         _dang_youtube_cfg_for_gui, _save_dang_youtube_cfg,
    _hardware_profile_for_gui, _apply_hardware_profile,
                         _nvidia_catalog_for_gui,
                         _test_translation_api)
from .projects import get_project, _save_project_state
from .render import render_preview
from .pipeline import (run_pipeline, run_queue_batch, batch_candidates, ack_caption_review,
                       rerecognize_caption_gap, edit_translation_review)
from .. import __version__
from . import manual_api
from . import video_tools_api
from . import viral_api
from . import content_api
from . import cache_api


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def handle_one_request(self):
        """Ngắt kết nối giữa chừng là chuyện thường với video - đừng nổ traceback."""
        try:
            super().handle_one_request()
        except (ConnectionAbortedError, ConnectionResetError,
                BrokenPipeError, TimeoutError):
            self.close_connection = True

    # ---------------- helpers ----------------
    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _body(self) -> Dict:
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise ValueError("Transfer-Encoding không được hỗ trợ; hãy gửi Content-Length.")
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > 16 * 1024 * 1024:
            self.close_connection = True
            raise ValueError("Kích thước yêu cầu không hợp lệ (tối đa 16 MB).")
        if not n:
            return {}
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise ValueError("Nội dung yêu cầu phải là JSON hợp lệ.") from exc
        if not isinstance(body, dict):
            raise ValueError("Nội dung yêu cầu phải là một đối tượng JSON.")
        return body

    def _file(self, path: str, ctype: Optional[str] = None):
        if not os.path.isfile(path):
            self._json({"error": "not found"}, 404)
            return
        ctype = ctype or (mimetypes.guess_type(path)[0] or "application/octet-stream")
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        # Unsupported/multipart ranges are ignored; a single valid byte range
        # must preserve suffix semantics and report unsatisfiable offsets.
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip()) if rng else None
        if m and any(m.groups()) and self.command != "HEAD":
            if m.group(1):
                start = int(m.group(1))
                end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
            else:
                start = max(0, size - int(m.group(2)))
                end = size - 1
            if size == 0 or start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(length))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                remain = length
                while remain > 0:
                    chunk = f.read(min(262144, remain))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError,
                            ConnectionAbortedError, OSError):
                        return   # trình duyệt huỷ khi tua - chuyện bình thường
                    remain -= len(chunk)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile)
        except (BrokenPipeError, ConnectionResetError,
                ConnectionAbortedError, OSError):
            return

    # ---------------- GET ----------------
    def do_GET(self):
        return self._dispatch(self._get)

    def do_HEAD(self):
        return self.do_GET()

    def _dispatch(self, handler):
        try:
            return handler()
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError,
                TimeoutError):
            self.close_connection = True
        except (ValueError, TypeError) as exc:
            self.close_connection = True
            return self._json({"error": str(exc)}, 400)
        except Exception as exc:
            self.close_connection = True
            _log(f"HTTP {self.command}: {exc}", "err")
            return self._json({"error": str(exc)}, 500)

    def _get(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path

        if p == "/api/cache":
            return self._json(cache_api.inspect_cache())

        if p in ("/", "/index.html"):
            return self._file(os.path.join(UI_DIR, "index.html"), "text/html; charset=utf-8")

        # File tĩnh của giao diện. Chỉ tên an toàn; /js/*.js là các file
        # con theo tính năng. Chặn mọi kiểu ../ lách ra ngoài.
        if re.fullmatch(r"/[A-Za-z0-9_\-.]+\.(css|js|svg|png|woff2?)", p):
            return self._file(os.path.join(UI_DIR, p.lstrip("/")))
        if re.fullmatch(r"/js/[A-Za-z0-9_\-.]+\.js", p):
            rel = p.lstrip("/").replace("/", os.sep)
            return self._file(os.path.join(UI_DIR, rel))

        if p == "/api/local_image":
            # Thumbnail cho kho ảnh chế độ Kể chuyện: webview không đọc được
            # file:// nên phải phát qua server. Chỉ phục vụ đúng file ảnh.
            raw = q.get("path", [""])[0] or ""
            ext = os.path.splitext(raw)[1].lower()
            if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif",
                           ".tif", ".tiff"}:
                return self._json({"error": "chỉ phục vụ file ảnh"}, 400)
            if not os.path.isfile(raw):
                return self._json({"error": "không thấy ảnh"}, 404)
            return self._file(raw)

        if p == "/api/local_video":
            # Xem trước video người dùng vừa chọn trong khung Kể chuyện.
            raw = q.get("path", [""])[0] or ""
            ext = os.path.splitext(raw)[1].lower()
            if ext not in {".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv",
                           ".ts", ".m4v"}:
                return self._json({"error": "chỉ phục vụ file video"}, 400)
            if not os.path.isfile(raw):
                return self._json({"error": "không thấy video"}, 404)
            return self._file(raw)

        if p == "/api/state":
            # Phải THẬT NHẸ: giao diện gọi mỗi 1.2 giây. Không trả nội dung dự án
            # ở đây, chỉ trả số hiệu phiên bản để bên kia biết có cần tải lại không.
            nvenc = STATE["nvenc"]
            if nvenc is None:
                nvenc = has_nvenc()
            with _LOCK:
                STATE["nvenc"] = nvenc
                sel = STATE["selected"]
                pr = PROJECTS.get(sel) if sel else None
                payload = {
                    "queue": copy.deepcopy(STATE["queue"]), "selected": sel,
                    "running": STATE["running"], "busy": STATE["busy"],
                    "batch": copy.deepcopy(STATE.get("batch")), "version": __version__,
                    "progress": dict(STATE["progress"]), "nvenc": STATE["nvenc"],
                    "rev": REV.get(sel, 0) if sel else 0,
                    "seg_count": len(pr.get("segments", [])) if pr else 0,
                    "log": STATE["log"][-8:],
                    "manual": copy.deepcopy(STATE.get("manual") or {}),
                    "video_tools": copy.deepcopy(STATE.get("video_tools") or {}),
                    "content_pipeline": copy.deepcopy(
                        STATE.get("content_pipeline") or {}),
                }
            payload["background_jobs"] = JOB_MANAGER.snapshot(active_only=True)
            # Never keep the state lock while writing to a slow/disconnected UI.
            return self._json(payload)

        if p == "/api/flow/status":
            from ..flow_web import flow_account_status
            return self._json(flow_account_status(_load_cfg()))

        if p == "/api/aistudio/status":
            from ..aistudio_video import aistudio_account_status
            return self._json(aistudio_account_status(_load_cfg()))

        if p == "/api/content/list":
            return self._json(*content_api.api_content_list(q))

        if p == "/api/content/item":
            return self._json(*content_api.api_content_item(q))

        if p == "/api/content/catalog":
            return self._json(*content_api.api_content_catalog(q))

        if p == "/api/viral/catalog":
            return self._json(*viral_api.api_viral_catalog())

        if p == "/api/story/generated_script":
            return self._json(*manual_api.api_story_generated_script())

        if p == "/api/story/image_pack/latest":
            return self._json(*manual_api.api_story_image_pack_latest())

        if p == "/api/story/flow_pack/latest":
            return self._json(*manual_api.api_story_flow_pack_latest())

        if p == "/api/story/flow_styles":
            return self._json(*manual_api.api_story_flow_styles())

        if p == "/api/config":
            try:
                from .. import story_writer as _sw
                return self._json({"translation": _translation_cfg_for_gui(),
                                   "asr": _asr_cfg_for_gui(),
                                   "tts": _tts_cfg_for_gui(),
                                   "content_pipeline": _content_pipeline_cfg_for_gui(),
                                   "dang_youtube": _dang_youtube_cfg_for_gui(),
                                   "story_writer": _sw.read_writer_status(_load_cfg()),
                                   "nvidia_catalog": _nvidia_catalog_for_gui(),
                                   "xkiro_catalog": get_xkiro_catalog(),
                                   "intern_catalog": list(INTERN_CATALOG),
                                   "openrouter_catalog": list(OPENROUTER_CATALOG),
                                   "hardware": _hardware_profile_for_gui()})
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        if p == "/api/caption_review":
            jid = int(q.get("id", [0])[0] or 0)
            job = _find(jid)
            if not job:
                return self._json({"error": "no job"}, 404)
            from .review import review_for_job, review_payload
            state = review_for_job(job, get_project(jid))
            return self._json({
                **review_payload(state), "status": job.get('status') or '',
                "result_status": job.get('result_status') or '',
            })

        if p == "/api/project":
            jid = int(q.get("id", [0])[0] or 0)
            pr = get_project(jid)
            return self._json(pr or {"error": "no project"},
                              200 if pr else 404)

        if p == "/api/video":
            jid = int(q.get("id", [0])[0] or 0)
            j = _find(jid)
            if not j:
                return self._json({"error": "no job"}, 404)
            return self._file(j["path"])

        if p == "/api/preview":
            jid = int(q.get("id", [0])[0] or 0)
            t = float(q.get("t", ["0"])[0] or 0)
            if not math.isfinite(t) or t < 0:
                raise ValueError("Thời điểm xem trước phải là số hữu hạn không âm.")
            try:
                out = os.path.join(HERE, "output", "_preview", f"p{jid}.png")
                os.makedirs(os.path.dirname(out), exist_ok=True)
                render_preview(jid, t, out)
                return self._file(out, "image/png")
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        if p == "/api/voices":
            eng = (q.get("engine", ["edge"])[0] or "edge").lower()
            try:
                from .. import tts as tts_mod
                return self._json({"engine": eng,
                                   "voices": tts_mod.list_voices(eng, cfg=_load_cfg())})
            except Exception as e:
                return self._json({"engine": eng, "voices": [],
                                   "error": str(e)[:200]})

        if p == "/api/voice_presets":
            try:
                from .. import tts as tts_mod
                cat = (q.get("category", [""])[0] or "").strip().lower()
                return self._json({
                    "ok": True,
                    "presets": tts_mod.list_competitor_presets(cat),
                    "voice_eq": tts_mod.voice_eq_catalog(),
                })
            except Exception as e:
                return self._json({"error": str(e)[:200]}, 500)

        if p == "/api/nghe_thu":
            try:
                info = manual_api.tao_ban_nghe_thu(
                    engine=q.get("engine", [""])[0],
                    voice=q.get("voice", [""])[0],
                    pitch=q.get("pitch", [""])[0],
                    rate=q.get("rate", [""])[0],
                    text=q.get("text", [""])[0],
                    voice_eq=q.get("voice_eq", [""])[0])
                return self._file(info["path"], "audio/mpeg")
            except manual_api.DangBan as e:
                return self._json({"error": str(e)}, 409)
            except Exception as e:
                log(f"Nghe thử giọng lỗi: {e}", "warn")
                return self._json({"error": str(e)[:300]}, 500)

        if p == "/api/manual/audio":
            with _LOCK:
                path = str((STATE.get("manual") or {}).get("audio_path") or "")
            if not path or not os.path.isfile(path):
                return self._json({"error": "Chưa có file âm thanh."}, 404)
            return self._file(path)

        if p == "/api/manual/output":
            with _LOCK:
                path = str((STATE.get("manual") or {}).get("output_path") or "")
            if not path or not os.path.isfile(path):
                return self._json({"error": "Chưa có video kết quả."}, 404)
            return self._file(path)

        if p == "/api/nhac_nen":
            try:
                from .. import nhac_nen as nn
                return self._json({"thu_muc": nn.thu_muc_nhac(),
                                   "bai": nn.liet_ke_nhac_co_san()})
            except Exception as e:
                return self._json({"error": str(e)[:200]}, 500)

        if p == "/api/browse":
            # liệt kê video trong thư mục để chọn nhanh
            d = q.get("dir", [""])[0]
            try:
                items = []
                if d and os.path.isdir(d):
                    for name in sorted(os.listdir(d)):
                        fp = os.path.join(d, name)
                        if os.path.isdir(fp):
                            items.append({"name": name, "path": fp, "dir": True})
                        elif name.lower().endswith(
                                (".mp4", ".mkv", ".mov", ".avi", ".ts", ".webm", ".flv")):
                            items.append({"name": name, "path": fp, "dir": False,
                                          "size": os.path.getsize(fp)})
                return self._json({"dir": d, "items": items})
            except Exception as e:
                return self._json({"error": str(e)}, 500)

        return self._json({"error": "unknown endpoint"}, 404)

    # ---------------- POST ----------------
    def do_POST(self):
        return self._dispatch(self._post)

    def _post(self):
        p = urllib.parse.urlparse(self.path).path
        b = self._body()

        if p == "/api/cache/clean":
            with _LOCK:
                if STATE["running"] or STATE["busy"] or STATE.get("download_active"):
                    return self._json({"error": "Hãy chờ tác vụ hoàn tất trước khi dọn cache."}, 409)
                STATE["busy"] = "Đang dọn cache…"
            try:
                with JOB_MANAGER.maintenance():
                    result = cache_api.clean_cache(b.get("groups"))
                _log(f"Đã dọn {result['files']} file cache, giải phóng {result['bytes'] / 1024**3:.2f} GB.", "ok")
                return self._json(result)
            finally:
                with _LOCK:
                    STATE["busy"] = ""

        if p == "/api/test_translation":
            try:
                tr = b.get("translation") if isinstance(b, dict) else {}
                return self._json(_test_translation_api(
                    tr if isinstance(tr, dict) else {}))
            except Exception as e:
                return self._json({"ok": False, "error": str(e)}, 400)

        if p == "/api/content/import":
            return self._json(*content_api.api_content_import(b))

        if p == "/api/content/sample":
            return self._json(*content_api.api_content_sample(b))

        if p == "/api/content/search":
            return self._json(*content_api.api_content_search(b))

        if p == "/api/content/download":
            return self._json(*content_api.api_content_download(b))

        if p == "/api/content/analyze":
            return self._json(*content_api.api_content_analyze(b))

        if p == "/api/content/brainstorm":
            return self._json(*content_api.api_content_brainstorm(b))

        if p == "/api/content/update":
            return self._json(*content_api.api_content_update(b))

        if p == "/api/content/select":
            return self._json(*content_api.api_content_select(b))

        if p == "/api/content/delete":
            return self._json(*content_api.api_content_delete(b))

        if p == "/api/xkiro/models/refresh":
            try:
                return self._json(get_xkiro_catalog(refresh=True))
            except Exception:
                return self._json({"error": "Không tải được catalog Xkiro. Giữ danh sách đã có; thử cập nhật lại sau."}, 502)

        if p == "/api/custom_api/models":
            try:
                import urllib.request as _ur
                tr = _translation_cfg_for_gui()
                base = str((b or {}).get("base_url") or tr.get("custom_api_base_url") or "").strip().rstrip("/")
                key = str((b or {}).get("api_key") or tr.get("custom_api_key") or "").strip()
                if not base:
                    return self._json({"error": "Chưa nhập Base URL cho Custom API."}, 400)
                req = _ur.Request(
                    base + "/models",
                    headers={"Authorization": f"Bearer {key}", "User-Agent": "AutoDubVN/3.1"},
                    method="GET",
                )
                with _ur.urlopen(req, timeout=10) as resp:
                    payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                ids = [str(m.get("id")) for m in (payload.get("data") or []) if isinstance(m, dict) and m.get("id")]
                return self._json({"ok": True, "models": ids})
            except Exception as e:
                return self._json({"error": f"Không tải được danh sách model: {e}"}, 502)

        if p == "/api/content/reload":
            return self._json(*content_api.api_content_reload(b))

        if p == "/api/content/export":
            return self._json(*content_api.api_content_export(b))

        if p == "/api/content/use_story":
            return self._json(*content_api.api_content_use_story(b))

        if p == "/api/config":
            try:
                tr = b.get("translation") if isinstance(b, dict) else {}
                cp = b.get("content_pipeline") if isinstance(b, dict) else None
                yt = b.get("dang_youtube") if isinstance(b, dict) else None
                asr_cfg = b.get("asr") if isinstance(b, dict) else None
                tts_cfg = b.get("tts") if isinstance(b, dict) else None
                if tts_cfg is not None and not isinstance(tts_cfg, dict):
                    return self._json({"error": "tts must be an object"}, 400)
                if asr_cfg is not None and not isinstance(asr_cfg, dict):
                    return self._json({"error": "asr must be an object"}, 400)
                if tr is not None and not isinstance(tr, dict):
                    return self._json({"error": "translation must be an object"}, 400)
                if cp is not None and not isinstance(cp, dict):
                    return self._json({"error": "content_pipeline must be an object"}, 400)
                if yt is not None and not isinstance(yt, dict):
                    return self._json({"error": "dang_youtube must be an object"}, 400)
                saved_tr = _save_translation_cfg(tr or {})
                saved_asr = _save_asr_cfg(asr_cfg) if asr_cfg is not None else _asr_cfg_for_gui()
                saved_tts = _save_tts_cfg(tts_cfg) if tts_cfg is not None else _tts_cfg_for_gui()
                saved_cp = (_save_content_pipeline_cfg(cp)
                            if isinstance(cp, dict) else
                            _content_pipeline_cfg_for_gui())
                saved_yt = (_save_dang_youtube_cfg(yt)
                            if isinstance(yt, dict) else
                            _dang_youtube_cfg_for_gui())
                return self._json({"ok": True, "translation": saved_tr,
                                   "asr": saved_asr,
                                   "tts": saved_tts,
                                   "content_pipeline": saved_cp,
                                   "dang_youtube": saved_yt})
            except Exception as e:
                return self._json({"error": str(e)}, 400)

        if p == "/api/queue/add":
            for key in ("path", "url"):
                if b.get(key) is not None and not isinstance(b[key], str):
                    raise ValueError(f"{key} phải là chuỗi.")
            path = (b.get("path") or "").strip().strip('"')
            raw_url = (b.get("url") or "").strip()
            if raw_url:
                from ..downloader import extract_url
                url = extract_url(raw_url)
                if not url:
                    return self._json({"error": "Không thấy URL hợp lệ. Hãy dán riêng link bắt đầu bằng http:// hoặc https://."}, 400)
            else:
                url = ""
            jid = None
            previous_selected = STATE["selected"]
            try:
                if url:
                    with _LOCK:
                        jid = _NEXT_ID[0]
                        _NEXT_ID[0] += 1
                        job = {"id": jid, "name": url[:60] + "…",
                               "path": "", "status": "chờ tải",
                               "note": "Đang chờ slot tải…",
                               "progress": 0, "source_url": url}
                        STATE["queue"].append(job)
                        STATE["selected"] = jid

                    def _download_worker(job_id=jid, src_url=url):
                        # Cập nhật trạng thái khi bắt đầu chờ semaphore
                        with _LOCK:
                            j = _find(job_id)
                            if j:
                                j.update({"status": "chờ tải",
                                          "note": "Đang chờ slot tải…"})
                        _DOWNLOAD_SEM.acquire()
                        try:
                            with _LOCK:
                                j = _find(job_id)
                                if not j:
                                    return
                                j.update({"status": "đang tải",
                                          "note": "Đang chuẩn bị bộ tải video",
                                          "progress": 5})
                                STATE["download_active"] = STATE.get("download_active", 0) + 1
                            _log(f"Đang tải: {src_url}", "step")
                            from ..downloader import download_video
                            cfg = _load_cfg().get("download", {})

                            def _download_progress(info):
                                pct = info.get("percent")
                                note = str(info.get("text") or "Đang tải video…")
                                with _LOCK:
                                    active_job = _find(job_id)
                                    if not active_job:
                                        return
                                    if pct is not None:
                                        # DASH tải hình rồi tới tiếng nên % của
                                        # luồng sau có thể về 0; giữ thanh tổng
                                        # thể không chạy lùi, chi tiết vẫn ghi
                                        # đúng luồng/%/tốc độ/ETA hiện tại.
                                        active_job["progress"] = max(
                                            float(active_job.get("progress") or 5),
                                            min(99.0, float(pct)))
                                    active_job["note"] = note[:220]

                            downloaded = download_video(
                                src_url, os.path.join(HERE, "downloads"),
                                quality=cfg.get("quality", "best"),
                                cookies_from_browser=cfg.get("cookies_from_browser"),
                                cookies_file=cfg.get("cookies_file"),
                                concurrent_fragments=cfg.get("concurrent_fragments", 8),
                                external_downloader=cfg.get("external_downloader", "auto"),
                                proxy=cfg.get("proxy"),
                                progress_callback=_download_progress)
                            if not downloaded or not os.path.isfile(downloaded):
                                raise RuntimeError(f"Không thấy file sau khi tải: {downloaded}")
                            with _LOCK:
                                j = _find(job_id)
                                if j:
                                    j.update({"name": os.path.basename(downloaded),
                                              "path": downloaded,
                                              "status": "chờ",
                                              "note": "Tải xong, sẵn sàng xử lý",
                                              "progress": 100})
                                    STATE["selected"] = job_id
                            get_project(job_id)
                            bump_rev(job_id)
                            _log(f"Đã tải xong: {os.path.basename(downloaded)}", "ok")
                        except Exception as e:
                            with _LOCK:
                                j = _find(job_id)
                                if j:
                                    j.update({"status": "lỗi", "note": str(e)[:200],
                                              "progress": 100})
                            _log(f"Tải video lỗi: {e}", "err")
                        finally:
                            with _LOCK:
                                STATE["download_active"] = max(0, STATE.get("download_active", 0) - 1)
                            _DOWNLOAD_SEM.release()

                    background_job_id = submit_job(
                        _download_worker, name="Tải video vào hàng đợi",
                        resource="network", metadata={"kind": "queue_download",
                                                        "queue_id": jid})
                    with _LOCK:
                        queued = _find(jid)
                        if queued:
                            queued["background_job_id"] = background_job_id
                    return self._json({"ok": True, "id": jid, "async": True})
                if not path or not os.path.isfile(path):
                    return self._json({"error": f"Không thấy file: {path}"}, 400)
                with _LOCK:
                    jid = _NEXT_ID[0]
                    _NEXT_ID[0] += 1
                    job = {"id": jid, "name": os.path.basename(path),
                           "path": path, "status": "chờ", "note": ""}
                    STATE["queue"].append(job)
                    STATE["selected"] = jid
                get_project(jid)
                return self._json({"ok": True, "id": jid})
            except Exception as e:
                if jid is not None:
                    with _LOCK:
                        STATE["queue"] = [j for j in STATE["queue"] if j["id"] != jid]
                        PROJECTS.pop(jid, None)
                        if STATE["selected"] == jid:
                            STATE["selected"] = previous_selected
                return self._json({"error": str(e)}, 500)

        if p == "/api/queue/add_batch":
            urls = b.get("urls", [])
            if isinstance(urls, str):
                urls = [u.strip() for u in urls.split("\n") if u.strip()]
            if not isinstance(urls, list) or not all(isinstance(u, str) for u in urls):
                raise ValueError("urls phải là danh sách các chuỗi URL.")
            from ..downloader import extract_url
            results = []
            for raw in urls:
                jid = None
                url = extract_url(raw)
                if not url:
                    results.append({"url": raw, "error": "URL không hợp lệ"})
                    continue
                try:
                    with _LOCK:
                        jid = _NEXT_ID[0]
                        _NEXT_ID[0] += 1
                        job = {"id": jid, "name": url[:60] + "…",
                               "path": "", "status": "chờ tải",
                               "note": "Đang chờ slot tải…",
                               "progress": 0, "source_url": url}
                        STATE["queue"].append(job)

                    def _batch_dl(job_id=jid, src_url=url):
                        with _LOCK:
                            j = _find(job_id)
                            if j:
                                j.update({"status": "chờ tải", "note": "Đang chờ slot tải…"})
                        _DOWNLOAD_SEM.acquire()
                        try:
                            with _LOCK:
                                j = _find(job_id)
                                if not j:
                                    return
                                j.update({"status": "đang tải",
                                          "note": "Đang chuẩn bị bộ tải video",
                                          "progress": 5})
                                STATE["download_active"] = STATE.get("download_active", 0) + 1
                            from ..downloader import download_video
                            cfg = _load_cfg().get("download", {})

                            def _download_progress(info):
                                pct = info.get("percent")
                                note = str(info.get("text") or "Đang tải video…")
                                with _LOCK:
                                    active_job = _find(job_id)
                                    if not active_job:
                                        return
                                    if pct is not None:
                                        active_job["progress"] = max(
                                            float(active_job.get("progress") or 5),
                                            min(99.0, float(pct)))
                                    active_job["note"] = note[:220]

                            downloaded = download_video(
                                src_url, os.path.join(HERE, "downloads"),
                                quality=cfg.get("quality", "best"),
                                cookies_from_browser=cfg.get("cookies_from_browser"),
                                cookies_file=cfg.get("cookies_file"),
                                concurrent_fragments=cfg.get("concurrent_fragments", 8),
                                external_downloader=cfg.get("external_downloader", "auto"),
                                proxy=cfg.get("proxy"),
                                progress_callback=_download_progress)
                            if not downloaded or not os.path.isfile(downloaded):
                                raise RuntimeError(f"Không thấy file sau khi tải: {downloaded}")
                            with _LOCK:
                                j = _find(job_id)
                                if j:
                                    j.update({"name": os.path.basename(downloaded),
                                              "path": downloaded, "status": "chờ",
                                              "note": "Tải xong", "progress": 100})
                            get_project(job_id)
                            bump_rev(job_id)
                            _log(f"Đã tải xong: {os.path.basename(downloaded)}", "ok")
                        except Exception as e:
                            with _LOCK:
                                j = _find(job_id)
                                if j:
                                    j.update({"status": "lỗi", "note": str(e)[:200], "progress": 100})
                            _log(f"Tải video lỗi: {e}", "err")
                        finally:
                            with _LOCK:
                                STATE["download_active"] = max(0, STATE.get("download_active", 0) - 1)
                            _DOWNLOAD_SEM.release()

                    background_job_id = submit_job(
                        _batch_dl, name="Tải video hàng loạt",
                        resource="network", metadata={"kind": "queue_download",
                                                        "queue_id": jid})
                    with _LOCK:
                        queued = _find(jid)
                        if queued:
                            queued["background_job_id"] = background_job_id
                    results.append({"url": url, "id": jid, "ok": True})
                except Exception as e:
                    if jid is not None:
                        with _LOCK:
                            STATE["queue"] = [j for j in STATE["queue"] if j["id"] != jid]
                            PROJECTS.pop(jid, None)
                    results.append({"url": raw, "error": str(e)})
            return self._json({"ok": True, "results": results})

        if p == "/api/queue/remove":
            background_job_id = ""
            with _LOCK:
                jid = int(b.get("id", 0))
                existing = _find(jid)
                if existing:
                    background_job_id = str(existing.get("background_job_id") or "")
                STATE["queue"] = [j for j in STATE["queue"] if j["id"] != jid]
                PROJECTS.pop(jid, None)
                if STATE["selected"] == jid:
                    STATE["selected"] = STATE["queue"][0]["id"] if STATE["queue"] else None
            if background_job_id and JOB_MANAGER.cancel(background_job_id):
                event = JOB_MANAGER.get_cancel_event(background_job_id)
                cancel_running_processes(event)
            return self._json({"ok": True})

        if p == "/api/queue/select":
            with _LOCK:
                STATE["selected"] = int(b.get("id", 0)) or None
            return self._json({"ok": True})

        if p == "/api/project":
            jid = int(b.get("id", 0))
            pr = get_project(jid)
            if not pr:
                return self._json({"error": "no project"}, 404)
            for key in ("options", "sub_style", "logo"):
                if key in b and not isinstance(b[key], dict) and not (key == "logo" and b[key] is None):
                    raise ValueError(f"{key} phải là đối tượng JSON.")
            for key in ("regions", "segments"):
                if key in b and (not isinstance(b[key], list) or
                                 not all(isinstance(row, dict) for row in b[key])):
                    raise ValueError(f"{key} phải là danh sách đối tượng JSON.")
            with _LOCK:
                if STATE.get('running') and any(
                        key in b and b[key] != pr.get(key) for key in ('segments', 'options')):
                    return self._json({'error': 'Hãy dừng pipeline trước khi sửa cue hoặc thiết lập dự án.'}, 409)
                for k in ("regions", "logo", "sub_style", "segments", "options"):
                    if k in b:
                        pr[k] = b[k]
                _save_project_state(pr)
            # KHÔNG tăng rev ở đây: thay đổi này do CHÍNH giao diện gửi lên,
            # tăng rev sẽ khiến nó tự tải lại và ghi đè thứ người dùng đang gõ.
            return self._json({"ok": True, "rev": REV.get(jid, 0)})

        if p == "/api/detect_sub":
            # Dò sub cứng chạy ~24 tiến trình ffmpeg, mất 30-60s. Chạy NỀN để
            # cửa sổ không đơ (Windows sẽ báo "not responding" nếu chặn ở đây).
            jid = int(b.get("id", 0))
            j = _find(jid)
            if not j:
                return self._json({"error": "no job"}, 404)
            video_path = str(j.get("path") or "").strip()
            if not video_path or not os.path.isfile(video_path):
                return self._json({"error": "Video chưa tải xong, không dò được phụ đề cứng."}, 400)
            with _LOCK:
                if STATE["busy"]:
                    return self._json({"error": "Đang bận: " + STATE["busy"]}, 409)
                STATE["busy"] = "Đang dò vùng sub cứng…"

            def _work(job_id=jid, path=video_path):
                try:
                    r = detect.detect_hardsub_region(path)
                    pr = get_project(job_id)
                    with _LOCK:
                        pr.setdefault("regions", []).append(r)
                        _save_project_state(pr)
                    bump_rev(job_id)
                    _log(f"Đã dò vùng sub: {r['w']}×{r['h']} tại ({r['x']},{r['y']})", "ok")
                except InterruptedError:
                    _log("Đã dừng dò vùng phụ đề cứng.", "warn")
                except Exception as e:
                    _log(f"Dò sub lỗi: {e}", "err")
                finally:
                    with _LOCK:
                        STATE["busy"] = ""

            submit_job(_work, name="Dò vùng phụ đề cứng", resource="ffmpeg",
                       metadata={"kind": "detect_hardsub"})
            return self._json({"ok": True, "async": True})

        if p == "/api/manual/use_audio":
            return self._json(*manual_api.api_manual_use_audio(b))

        if p == "/api/manual/tts":
            return self._json(*manual_api.api_manual_tts(b))

        if p == "/api/nhac_nen/tai":
            return self._json(*manual_api.api_nhac_nen_tai(b))

        if p == "/api/manual/nhac_nen":
            return self._json(*manual_api.api_manual_nhac_nen(b))

        if p == "/api/manual/slideshow":
            return self._json(*manual_api.api_manual_slideshow(b))

        if p == "/api/manual/run_all":
            return self._json(*manual_api.api_manual_run_all(b))

        if p == "/api/story/generate_and_run":
            return self._json(*manual_api.api_story_generate_and_run(b))

        if p in ("/api/flow/login", "/api/flow/check", "/api/flow/logout"):
            from .. import flow_web
            cfg = _load_cfg()
            try:
                if p == "/api/flow/login":
                    result = flow_web.launch_flow_login(cfg)
                    if not result.get("ok"):
                        return self._json({"error": result.get("error") or "Không mở được trình duyệt."}, 500)
                    return self._json(result)
                if p == "/api/flow/check":
                    flow_web.check_flow_account(cfg)
                else:
                    flow_web.reset_flow_profile(cfg)
                return self._json(flow_web.flow_account_status(cfg))
            except flow_web.FlowProfileBusy as exc:
                return self._json({"error": str(exc)}, 409)

        if p in ("/api/aistudio/login", "/api/aistudio/check", "/api/aistudio/logout",
                 "/api/aistudio/api_key", "/api/aistudio/test_key"):
            from .. import aistudio_video
            from .config_api import _save_aistudio_cfg
            cfg = _load_cfg()
            try:
                if p == "/api/aistudio/api_key":
                    api_key = str(b.get("api_key") or "").strip()
                    saved = _save_aistudio_cfg({"api_key": api_key})
                    return self._json(saved)
                if p == "/api/aistudio/test_key":
                    key_to_test = str(b.get("api_key") or "").strip() or aistudio_video.resolve_aistudio_api_key(cfg)
                    model = str(b.get("model") or aistudio_video.aistudio_settings(cfg)["model"]).strip()
                    res = aistudio_video.test_aistudio_api_key(key_to_test, model=model)
                    if b.get("save") and str(b.get("api_key") or "").strip():
                        _save_aistudio_cfg({"api_key": str(b.get("api_key") or "").strip()})
                    res["status"] = aistudio_video.aistudio_account_status(_load_cfg())
                    return self._json(res)
                if p == "/api/aistudio/login":
                    result = aistudio_video.launch_aistudio_login(cfg)
                    if not result.get("ok"):
                        return self._json({"error": result.get("error") or "Không mở được trình duyệt."}, 500)
                    return self._json(result)
                if p == "/api/aistudio/check":
                    aistudio_video.check_aistudio_account(cfg)
                else:
                    aistudio_video.reset_aistudio_profile(cfg)
                return self._json(aistudio_video.aistudio_account_status(cfg))
            except aistudio_video.AistudioProfileBusy as exc:
                return self._json({"error": str(exc)}, 409)
            except Exception as exc:
                return self._json({"error": str(exc)}, 400)

        if p == "/api/story/resume_images":
            return self._json(*manual_api.api_story_resume_images(b))

        if p == "/api/story/image_pack":
            return self._json(*manual_api.api_story_image_pack(b))

        if p == "/api/story/flow_pack":
            return self._json(*manual_api.api_story_flow_pack(b))

        if p == "/api/story/flow_generate":
            return self._json(*manual_api.api_story_flow_generate(b))

        if p == "/api/story/flow_resume":
            return self._json(*manual_api.api_story_flow_resume(b))

        if p == "/api/story/voice_recommendations":
            return self._json(*manual_api.api_story_voice_recommendations(b))

        if p == "/api/story/search_sources":
            return self._json(*manual_api.api_story_search_sources(b))

        if p == "/api/story/reference_catalog":
            return self._json(*manual_api.api_story_reference_catalog(b))

        if p == "/api/story/search_references":
            return self._json(*manual_api.api_story_search_references(b))

        if p == "/api/story/cut_sources":
            return self._json(*manual_api.api_story_cut_sources(b))

        if p == "/api/story/download_sources":
            return self._json(*manual_api.api_story_download_sources(b))

        if p == "/api/story/video_info":
            return self._json(*manual_api.api_story_video_info(b))

        if p == "/api/tools/search_videos":
            return self._json(*video_tools_api.api_search_videos(b))

        if p == "/api/tools/download_videos":
            return self._json(*video_tools_api.api_download_videos(b))

        if p == "/api/tools/cut_videos":
            return self._json(*video_tools_api.api_cut_videos(b))

        if p == "/api/tools/media_action":
            return self._json(*video_tools_api.api_media_action(b))

        if p == "/api/tools/subtitle_tool":
            return self._json(*video_tools_api.api_subtitle_tool(b))

        if p == "/api/viral/run":
            return self._json(*viral_api.api_viral_run(b))

        if p == "/api/viral/thumbnail":
            return self._json(*viral_api.api_viral_thumbnail(b))

        if p == "/api/viral/thumbnail_suggest":
            return self._json(*viral_api.api_viral_thumbnail_suggest(b))

        if p == "/api/viral/description":
            return self._json(*viral_api.api_viral_description(b))

        if p == "/api/viral/save_text":
            return self._json(*viral_api.api_viral_save_text(b))

        if p == "/api/system/profile":
            try:
                hw = _apply_hardware_profile(b.get("profile") or "")
                return self._json({"ok": True, "hardware": hw,
                                   "asr": _asr_cfg_for_gui(),
                                   "translation": _translation_cfg_for_gui()})
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)

        if p == "/api/manual/mux":
            return self._json(*manual_api.api_manual_mux(b))

        if p == "/api/caption_review/ack":
            jid = int(b.get("id") or 0)
            ranges = b.get("ranges") if isinstance(b.get("ranges"), list) else []
            resume = bool(b.get("continue_pipeline") or b.get("continue"))
            with _LOCK:
                if STATE["running"] or STATE.get("busy"):
                    return self._json({"error": "Đang xử lý; chờ tác vụ dừng trước khi xác nhận."}, 409)
                result = ack_caption_review(jid, ranges, continue_pipeline=resume)
            code = int(result.pop("code", 200) or 200)
            if not result.get("ok"):
                return self._json(result, code if code >= 400 else 400)
            if resume and result.get("continue_pipeline"):
                with _LOCK:
                    if STATE["running"]:
                        return self._json({"error": "Đang chạy việc khác"}, 409)
                    queued = _find(jid)
                    if not queued:
                        return self._json({"error": "no job"}, 404)
                    video_path = str(queued.get("path") or "").strip()
                    if not video_path or not os.path.isfile(video_path):
                        return self._json(
                            {"error": "Video chưa tải xong, không chạy được lồng tiếng."},
                            400)
                    STATE["running"] = True
                try:
                    background_job_id = submit_job(
                        run_pipeline, name="Pipeline lồng tiếng", resource="ffmpeg",
                        metadata={"kind": "dub_pipeline", "queue_id": jid},
                        args=(jid, ["translate", "tts", "render"]))
                except Exception:
                    with _LOCK:
                        STATE["running"] = False
                    raise
                with _LOCK:
                    queued = _find(jid)
                    if queued:
                        queued["background_job_id"] = background_job_id
                result["started"] = True
                result["steps"] = ["translate", "tts", "render"]
            return self._json(result)

        if p == "/api/caption_review/rerecognize":
            jid = int(b.get("id") or 0)
            try:
                start = float(b.get("start"))
                end = float(b.get("end"))
            except (TypeError, ValueError):
                return self._json({"error": "Thiếu mốc start/end."}, 400)
            if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
                return self._json({"error": "Khoảng thời gian không hợp lệ."}, 400)
            with _LOCK:
                if STATE["running"] or STATE.get("busy"):
                    return self._json({"error": "Đang chạy việc khác"}, 409)
                queued = _find(jid)
                if not queued:
                    return self._json({"error": "no job"}, 404)
                video_path = str(queued.get("path") or "").strip()
                if not video_path or not os.path.isfile(video_path):
                    return self._json(
                        {"error": "Video chưa tải xong, không nhận dạng lại được."},
                        400)
                STATE["running"] = True
            try:
                background_job_id = submit_job(
                    rerecognize_caption_gap, name="Nhận dạng lại đoạn",
                    resource="ffmpeg",
                    metadata={"kind": "asr_rerecognize", "queue_id": jid},
                    args=(jid, start, end))
            except Exception:
                with _LOCK:
                    STATE["running"] = False
                raise
            with _LOCK:
                queued = _find(jid)
                if queued:
                    queued["background_job_id"] = background_job_id
            return self._json({"ok": True, "started": True})

        if p == '/api/translation_review/edit':
            return self._json(edit_translation_review(
                int(b.get('id', 0)), int(b.get('cue_id', 0)),
                float(b.get('start', 0)), float(b.get('end', 0)),
                str(b.get('source') or ''), str(b.get('text_vi') or '')))

        if p == "/api/run":
            jid = int(b.get("id", 0))
            steps = b.get("steps") or ["asr", "translate", "tts", "render"]
            reset_translation = b.get('reset_translation', False)
            retry_cue_id = b.get('retry_translation_cue_id')
            repair_tts_pacing = b.get('repair_tts_pacing', False)
            if type(reset_translation) is not bool:
                raise ValueError('reset_translation phải là boolean.')
            if type(repair_tts_pacing) is not bool:
                raise ValueError('repair_tts_pacing phải là boolean.')
            if (not isinstance(steps, list) or
                    any(step not in ("asr", "translate", "tts", "sync_check", "render")
                        for step in steps)):
                raise ValueError("steps chỉ nhận asr, translate, tts, sync_check, render.")
            if repair_tts_pacing and (steps != ['tts'] or reset_translation or retry_cue_id is not None):
                raise ValueError('Tự rút gọn lời chỉ chạy bước tts, không xóa bản dịch hoặc thử lại một cue.')
            if reset_translation and 'translate' not in steps:
                raise ValueError('Dịch lại từ đầu cần có bước translate.')
            if retry_cue_id is not None:
                if type(retry_cue_id) is not int or retry_cue_id < 1:
                    raise ValueError('retry_translation_cue_id phải là ID cue nguyên dương.')
                if steps != ['translate'] or reset_translation:
                    raise ValueError('Thử lại một cue chỉ chạy dịch và không xóa cache.')
            with _LOCK:
                if STATE["running"]:
                    return self._json({"error": "Đang chạy việc khác"}, 409)
                queued = _find(jid)
                if not queued:
                    return self._json({"error": "no job"}, 404)
                video_path = str(queued.get("path") or "").strip()
                if not video_path or not os.path.isfile(video_path):
                    return self._json(
                        {"error": "Video chưa tải xong, không chạy được lồng tiếng."},
                        400)
                STATE["running"] = True
            try:
                run_options = {'reset_translation': reset_translation}
                if retry_cue_id is not None:
                    run_options['retry_translation_cue_id'] = retry_cue_id
                if repair_tts_pacing:
                    run_options['repair_tts_pacing'] = True
                background_job_id = submit_job(
                    run_pipeline, name="Pipeline lồng tiếng", resource="ffmpeg",
                    metadata={"kind": "dub_pipeline", "queue_id": jid},
                    args=(jid, steps), kwargs=run_options)
            except Exception:
                with _LOCK:
                    STATE["running"] = False
                raise
            with _LOCK:
                queued = _find(jid)
                if queued:
                    queued["background_job_id"] = background_job_id
            return self._json({"ok": True})

        if p == "/api/run_batch":
            ids = b.get("ids")
            if ids is not None and (not isinstance(ids, list)
                                    or any(type(i) is not int for i in ids)):
                raise ValueError("ids phải là danh sách số nguyên.")
            steps = ["asr", "translate", "tts", "render"]
            with _LOCK:
                if STATE["running"]:
                    return self._json({"error": "Đang chạy việc khác"}, 409)
            todo = batch_candidates(ids)
            if not todo:
                return self._json({"error": "Không có video nào cần chạy (đã xong hoặc chưa tải xong)."}, 400)
            with _LOCK:
                if STATE["running"]:
                    return self._json({"error": "Đang chạy việc khác"}, 409)
                STATE["running"] = True
                STATE["batch"] = dict(index=0, total=len(todo), id=todo[0], name="", done=[])
            try:
                submit_job(run_queue_batch, name="Hàng đợi lồng tiếng", resource="ffmpeg",
                           metadata={"kind": "dub_batch"}, args=(todo, steps))
            except Exception:
                with _LOCK:
                    STATE["running"] = False
                    STATE["batch"] = None
                raise
            return self._json({"ok": True, "count": len(todo), "ids": todo})

        if p == "/api/prefetch":
            with _LOCK:
                if STATE["busy"]:
                    return self._json({"error": "Đang bận: " + STATE["busy"]}, 409)
                STATE["busy"] = "Đang tải model về máy…"

            def _dl():
                try:
                    from .. import tts as tts_mod
                    def _p(msg):
                        with _LOCK:
                            STATE["busy"] = "Tải model: " + str(msg)[:70]
                    r = tts_mod.prefetch_models(progress=_p)
                    if r.get("loi"):
                        _log(f"Tải model còn thiếu: {r['loi']}", "warn")
                    else:
                        _log("Đã tải đủ model giọng nói.", "ok")
                except Exception as e:
                    _log(f"Tải model lỗi: {e}", "err")
                finally:
                    with _LOCK:
                        STATE["busy"] = ""

            submit_job(_dl, name="Tải model giọng nói", resource="ai",
                       metadata={"kind": "model_prefetch"})
            return self._json({"ok": True, "async": True})

        if p == "/api/cleanup_temp":
            with _LOCK:
                if STATE["running"]:
                    return self._json({"error": "Dang chay pipeline, hay huy/cho xong roi don file tam."}, 409)
                if STATE["busy"]:
                    return self._json({"error": "Dang ban: " + STATE["busy"]}, 409)
                STATE["busy"] = "Dang don file tam..."
            try:
                result = _cleanup_temp_files()
                gb = result.get("bytes", 0) / (1024 ** 3)
                free_gb = result.get("free", 0) / (1024 ** 3)
                _log(
                    f"Da don {result.get('files', 0)} file tam, giai phong {gb:.2f} GB. "
                    f"Con trong o dia: {free_gb:.2f} GB.",
                    "ok",
                )
                if result.get("failed"):
                    _log(f"Khong xoa duoc {len(result['failed'])} file tam dang bi khoa.", "warn")
                return self._json({"ok": True, **result})
            except Exception as e:
                return self._json({"error": str(e)}, 500)
            finally:
                with _LOCK:
                    STATE["busy"] = ""

        if p == "/api/cancel":
            requested_job_id = str(b.get("job_id") or "")
            if requested_job_id:
                # A stale per-job button must never fall back to global cancel.
                cancelled = JOB_MANAGER.cancel(requested_job_id)
                if cancelled:
                    cancel_running_processes(JOB_MANAGER.get_cancel_event(requested_job_id))
                return self._json({"ok": True, "active": cancelled,
                                   "cancelled_jobs": [requested_job_id] if cancelled else []})
            selected_id = 0
            with _LOCK:
                was_running = bool(STATE["running"] or STATE["busy"] or
                                   (STATE.get("manual") or {}).get("working"))
                STATE["cancel"] = True
                selected_id = int(STATE.get("selected") or 0)
                manual = STATE.get("manual") or {}
                if manual.get("working"):
                    manual.update({
                        "status": "Đang dừng tác vụ…",
                        "error": "",
                        "rev": int(manual.get("rev", 0)) + 1,
                    })
            cancelled = []
            if requested_job_id:
                if JOB_MANAGER.cancel(requested_job_id):
                    event = JOB_MANAGER.get_cancel_event(requested_job_id)
                    cancelled = [(requested_job_id, event)]
            else:
                cancelled = JOB_MANAGER.cancel_foreground(
                    "queue_id", selected_id) if selected_id else []
                if not cancelled:
                    cancelled = JOB_MANAGER.cancel_foreground()
            if cancelled:
                for _job_id, event in cancelled:
                    cancel_running_processes(event)
            else:
                # Compatibility for work started outside JobManager.
                _CANCEL_EVENT.set()
                cancel_running_processes()
            return self._json({"ok": True, "active": was_running or bool(cancelled),
                               "cancelled_jobs": [item[0] for item in cancelled]})

        return self._json({"error": "unknown endpoint"}, 404)


class QuietServer(ThreadingHTTPServer):
    """Máy chủ không spam traceback khi trình duyệt tự ngắt kết nối.

    WebView2 mở/đóng liên tục các kết nối khi tua video, mỗi lần như vậy
    socketserver in ra một traceback dài (WinError 10053 / 10054). Chúng vô
    hại nhưng làm ngập cửa sổ log và che mất lỗi thật.
    """
    daemon_threads = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        import sys as _sys
        exc = _sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError,
                            BrokenPipeError, TimeoutError)):
            return                      # bỏ qua, không in gì
        super().handle_error(request, client_address)


def serve(port: int = 8760, open_browser: bool = True):
    os.makedirs(UI_DIR, exist_ok=True)
    httpd = QuietServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print()
    log(f"Giao diện AutoDubVN: {url}", "ok")
    print("   (Đóng cửa sổ này để tắt chương trình)\n")
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng.")
    finally:
        httpd.server_close()
        shutdown_background_jobs(wait=True, timeout=12.0)
