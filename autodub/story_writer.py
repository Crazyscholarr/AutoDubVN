"""Cầu nối tới công cụ ``Tạo kịch bản`` đặt cạnh AutoDubVN.

Công cụ viết truyện vẫn chạy độc lập trong một tiến trình riêng. AutoDub nhận
kết quả qua JSON để luôn lấy đúng ``KICH_BAN_DOC.txt`` thay vì đoán từ log hoặc
vô tình đưa cả bản thiết kế/kiểm tra vào TTS.
"""
from __future__ import annotations

import json
import hashlib
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
import unicodedata
from pathlib import Path
from typing import Callable, Dict, Optional

from .utils import register_running_process, unregister_running_process

from .server.state import HERE


class StoryWriterError(RuntimeError):
    pass


_PROGRESS_RE = re.compile(r"\((\d+)\s*/\s*(\d+)\)\s*$")


def _resolve_path(value: str, base: str) -> str:
    path = os.path.expandvars(os.path.expanduser(str(value or "").strip().strip('"')))
    if not os.path.isabs(path):
        path = os.path.join(base, path)
    return os.path.abspath(path)


def resolve_settings(cfg: Dict) -> Dict:
    section = cfg.get("tao_kich_ban") if isinstance(cfg.get("tao_kich_ban"), dict) else {}
    default_dir = os.path.abspath(os.path.join(HERE, os.pardir, "Tạo kịch bản"))
    tool_dir = _resolve_path(section.get("tool_dir") or default_dir, HERE)
    python_value = str(section.get("python") or "").strip()
    python_exe = _resolve_path(python_value, tool_dir) if python_value else sys.executable
    timeout_minutes = max(10, int(section.get("timeout_minutes", 180) or 180))
    return {
        "tool_dir": tool_dir,
        "python": python_exe,
        "timeout_seconds": timeout_minutes * 60,
    }


def read_writer_status(cfg: Dict) -> Dict:
    """Đọc tóm tắt cấu hình AI đang dùng trong tool Tạo kịch bản (không lộ API key)."""
    settings = resolve_settings(cfg)
    cfg_file = Path(settings["tool_dir"]) / "config.json"
    info = {
        "available": cfg_file.is_file(),
        "provider": "",
        "api_base_url": "",
        "api_model": "",
        "api_model_design": "",
        "api_model_write": "",
        "api_model_review": "",
        "parallel_workers": 1,
        "preferred_model": "",
    }
    if not cfg_file.is_file():
        return info
    try:
        raw = json.loads(cfg_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            info["provider"] = str(raw.get("provider") or "api").strip().lower()
            info["api_base_url"] = str(raw.get("api_base_url") or "").strip()
            info["api_model"] = str(raw.get("api_model") or "").strip()
            info["api_model_design"] = str(raw.get("api_model_design") or info["api_model"]).strip()
            info["api_model_write"] = str(raw.get("api_model_write") or info["api_model"]).strip()
            info["api_model_review"] = str(raw.get("api_model_review") or info["api_model"]).strip()
            info["parallel_workers"] = int(raw.get("parallel_workers") or 1) if raw.get("parallel_chapters", True) else 1
            info["preferred_model"] = str(raw.get("preferred_model") or "").strip()
    except (OSError, ValueError, TypeError):
        pass
    return info


def _validate(settings: Dict) -> str:
    tool_dir = settings["tool_dir"]
    entry = os.path.join(tool_dir, "run.py")
    if not os.path.isfile(entry):
        raise StoryWriterError(
            "Không thấy công cụ Tạo kịch bản tại %s. Kiểm tra tao_kich_ban.tool_dir "
            "trong config.yaml." % tool_dir)
    if not os.path.isfile(settings["python"]):
        raise StoryWriterError("Không thấy Python dùng để tạo kịch bản: %s" % settings["python"])
    return entry


def _append_cta_args(cmd: list, cta: Optional[Dict]) -> None:
    """Chuyển cấu hình lời nhắc kênh của AutoDub sang CLI Tạo kịch bản."""
    if not isinstance(cta, dict):
        return
    if not bool(cta.get("enabled", True)):
        cmd.append("--no-channel-cta")
        return
    positions = cta.get("positions")
    if not isinstance(positions, (list, tuple)):
        positions = [12, 55]
    cleaned = []
    for value in positions:
        try:
            pct = max(5, min(90, int(float(value))))
        except (TypeError, ValueError):
            continue
        if pct not in cleaned:
            cleaned.append(pct)
    for fallback in (12, 55):
        if len(cleaned) >= 2:
            break
        if fallback not in cleaned:
            cleaned.append(fallback)
    cmd.extend(["--cta-positions", ",".join(map(str, cleaned))])
    try:
        speed = max(1.0, min(2.0, float(cta.get("speed", 2.0) or 2.0)))
    except (TypeError, ValueError):
        speed = 2.0
    cmd.extend(["--cta-speed", str(speed)])
    cta_text = str(cta.get("text") or "").strip()
    if cta_text:
        cmd.extend(["--cta-text", cta_text])


def _title_key(title: str) -> str:
    return " ".join(unicodedata.normalize("NFC", title).casefold().split())


def _one_title_typo(left: str, right: str) -> bool:
    """Chỉ dung sai một ký tự ở tiêu đề dài; không ghép theo chủ đề."""
    if min(len(left), len(right)) < 40 or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) == 1
    short, long = sorted((left, right), key=len)
    mismatch = next((i for i, (a, b) in enumerate(zip(short, long)) if a != b), len(short))
    return short[mismatch:] == long[mismatch + 1:]


def find_saved_story(title: str, cfg: Dict, rewrite_brief: str = "") -> Optional[Dict]:
    """Khôi phục bản hoàn tất theo tiêu đề thật, chất liệu và checksum."""
    settings = resolve_settings(cfg)
    tool_cfg = {}
    try:
        tool_cfg = json.loads((Path(settings["tool_dir"]) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    root = Path(_resolve_path(tool_cfg.get("output_dir") or "output", settings["tool_dir"]))
    brief_hash = hashlib.sha256(rewrite_brief.strip().encode("utf-8")).hexdigest() if rewrite_brief.strip() else ""
    candidates = []
    wanted = _title_key(title)
    writer_cfg = cfg.get("tao_kich_ban") or {}
    minimum = int(writer_cfg.get("quality_target_min_words", 12000)) * max(.8, min(1., float(writer_cfg.get("quality_min_word_ratio", .95))))
    maximum = int(writer_cfg.get("quality_target_max_words", 16000))
    for path in root.glob("*/thong_tin.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            saved_title = _title_key(str(meta.get("tieu_de") or ""))
            if saved_title != wanted and not _one_title_typo(saved_title, wanted):
                continue
            if brief_hash and meta.get("source_brief_sha256") != brief_hash:
                continue
            script = path.parent / "KICH_BAN_DOC.txt"
            text = script.read_text(encoding="utf-8")
            if hashlib.sha256(text.encode("utf-8")).hexdigest() != meta.get("script_sha256"):
                continue
            measured = meta.get("kiem_tra_tu_dong") or {}
            words = len(text.split())
            if not (minimum <= words <= maximum and measured.get("dialogue_target") and not measured.get("banned_terms")):
                continue
            candidates.append({"title": meta["tieu_de"], "folder": str(path.parent),
                               "script_path": str(script), "words": words, "meta": meta,
                               "design_path": str(path.parent / "00_ban_thiet_ke.txt"),
                               "result_json": ""})
        except (OSError, ValueError, TypeError):
            continue
    exact = [x for x in candidates if _title_key(x["title"]) == wanted]
    candidates = exact or candidates
    if len({(_title_key(x["title"]), x["meta"].get("source_brief_sha256", "")) for x in candidates}) > 1:
        raise StoryWriterError("Có nhiều bản cùng tiêu đề nhưng khác chất liệu. Hãy chọn đúng ý tưởng trong danh sách để tiếp tục.")
    return max(candidates, key=lambda x: os.path.getmtime(x["script_path"])) if candidates else None


def generate(title: str, cfg: Dict, log: Optional[Callable] = None,
             progress: Optional[Callable] = None, cancel_event=None,
             cta: Optional[Dict] = None, rewrite_brief: str = "") -> Dict:
    """Chạy công cụ viết truyện và trả đường dẫn bản chỉ dành cho giọng đọc."""
    title = str(title or "").strip()
    if not title:
        raise StoryWriterError("Hãy nhập tiêu đề truyện.")
    settings = resolve_settings(cfg)
    entry = _validate(settings)
    log = log or (lambda _msg, _kind="info": None)
    progress = progress or (lambda _done, _total, _msg="": None)

    # Lưu chất liệu trước khi mở tiến trình: đóng app giữa chừng vẫn resume đúng thư mục.
    checkpoint_dir = Path(settings["tool_dir"]) / ".autodub_resume"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    checkpoint = checkpoint_dir / (hashlib.sha256(_title_key(title).encode("utf-8")).hexdigest() + ".json")
    if not str(rewrite_brief or "").strip():
        try:
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            if _title_key(saved["title"]) == _title_key(title):
                rewrite_brief = str(saved.get("rewrite_brief") or "")
        except (OSError, ValueError, KeyError):
            pass
    previous = find_saved_story(title, cfg, rewrite_brief)
    if previous:
        if _title_key(previous["title"]) != _title_key(title):
            log("Tiêu đề lệch một ký tự; khôi phục bản đã lưu: %s" % previous["title"], "warn")
        log("Dùng lại kịch bản đã lưu: %s (%d từ); tiếp tục bước còn thiếu."
            % (previous["script_path"], previous["words"]), "ok")
        progress(1, 1, "Đã khôi phục kịch bản")
        return previous
    temp_checkpoint = checkpoint.with_suffix(".tmp")
    temp_checkpoint.write_text(json.dumps({"title": title, "rewrite_brief": rewrite_brief}, ensure_ascii=False), encoding="utf-8")
    os.replace(temp_checkpoint, checkpoint)

    result_dir = os.path.join(HERE, "output", "_tmp", "tao_kich_ban")
    os.makedirs(result_dir, exist_ok=True)
    result_json = os.path.join(result_dir, "result_%s.json" % uuid.uuid4().hex)
    cmd = [settings["python"], "-u", entry, "-t", title,
           "--result-json", result_json]
    brief_path = ""
    brief = str(rewrite_brief or "").strip()
    if brief:
        brief_path = os.path.join(result_dir, "brief_%s.txt" % uuid.uuid4().hex)
        with open(brief_path, "w", encoding="utf-8") as handle:
            # Hồ sơ này do bước phân tích tạo, không chứa toàn văn nguồn. Giới hạn
            # thêm để không vô tình biến CLI thành đường truyền cả truyện gốc.
            handle.write(brief[:16000])
        cmd.extend(["--source-brief-file", brief_path])
    _append_cta_args(cmd, cta)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            cmd, cwd=settings["tool_dir"], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=creationflags)
    except OSError as exc:
        if brief_path and os.path.exists(brief_path):
            os.remove(brief_path)
        raise StoryWriterError("Không khởi động được công cụ tạo kịch bản: %s" % exc) from exc
    register_running_process(proc, cancel_event=cancel_event, resource="ai")

    lines = queue.Queue()

    def _read_stdout():
        try:
            for line in proc.stdout or ():
                lines.put(line.rstrip())
        finally:
            lines.put(None)

    threading.Thread(target=_read_stdout, daemon=True).start()
    deadline = time.monotonic() + settings["timeout_seconds"]
    reader_done = False
    try:
        while proc.poll() is None or not reader_done:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                raise StoryWriterError("Đã huỷ tạo kịch bản.")
            if time.monotonic() >= deadline:
                proc.terminate()
                raise StoryWriterError("Tạo kịch bản quá thời gian cho phép.")
            try:
                line = lines.get(timeout=0.25)
            except queue.Empty:
                continue
            if line is None:
                reader_done = True
                continue
            if line:
                kind = "error" if line.startswith("[LOI]") else (
                    "warn" if line.startswith("[!]") else "info")
                log("[Tạo kịch bản] " + line, kind)
                match = _PROGRESS_RE.search(line)
                if match:
                    progress(int(match.group(1)), int(match.group(2)), line)
        code = proc.wait()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout is not None:
            proc.stdout.close()
        if brief_path and os.path.exists(brief_path):
            os.remove(brief_path)
        unregister_running_process(proc)

    if code != 0:
        raise StoryWriterError("Công cụ tạo kịch bản kết thúc với mã lỗi %d." % code)
    if not os.path.isfile(result_json):
        raise StoryWriterError("Công cụ đã chạy xong nhưng không trả file kết quả JSON.")
    try:
        try:
            with open(result_json, "r", encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, ValueError) as exc:
            raise StoryWriterError("Không đọc được kết quả tạo kịch bản: %s" % exc) from exc
    
        results = payload.get("results") if isinstance(payload, dict) else None
        item = results[0] if isinstance(results, list) and results else None
        if not isinstance(item, dict):
            raise StoryWriterError("Kết quả tạo kịch bản không đúng định dạng.")
        if item.get("error"):
            raise StoryWriterError(str(item["error"]))
        folder = os.path.abspath(str(item.get("folder") or ""))
        script_path = os.path.join(folder, "KICH_BAN_DOC.txt")
        if not os.path.isfile(script_path):
            raise StoryWriterError("Không thấy bản dành cho giọng đọc: %s" % script_path)
        return {
            "title": str(item.get("title") or title),
            "folder": folder,
            "script_path": script_path,
            "design_path": (os.path.join(folder, "00_ban_thiet_ke.txt")
                            if os.path.isfile(os.path.join(folder, "00_ban_thiet_ke.txt")) else ""),
            "words": int(item.get("words") or 0),
            "meta": item.get("meta") if isinstance(item.get("meta"), dict) else {},
            "result_json": result_json,
        }
    finally:
        if os.path.exists(result_json):
            os.remove(result_json)
