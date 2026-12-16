"""Giữ và kiểm tra luồng DASH tiếng để tránh đọc lại video lớn."""
from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict


def _file_identity(path: str) -> Dict[str, Any]:
    """Lấy dấu nguồn nhỏ gọn, không cần băm toàn bộ file media."""
    stat = os.stat(path)
    return {"path": os.path.normcase(os.path.abspath(path)),
            "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def save_audio_source(video: str, audio: str) -> str:
    """Ghi manifest atomic sau khi đã ghép thành công hình và tiếng."""
    path = video + ".audio_source.json"
    payload = {"schema": 1, "video": _file_identity(video),
               "audio": _file_identity(audio)}
    descriptor, temporary = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", suffix=".tmp",
        dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return path


def retained_audio_source(video: str) -> str:
    """Chỉ dùng luồng tiếng khi cả hai file còn đúng dấu nguồn đã lưu."""
    try:
        with open(video + ".audio_source.json", encoding="utf-8") as handle:
            payload = json.load(handle)
        if payload.get("schema") != 1 or payload.get("video") != _file_identity(video):
            return ""
        audio = payload.get("audio") or {}
        path = str(audio.get("path") or "")
        if os.path.normcase(os.path.dirname(os.path.abspath(path))) != os.path.normcase(
                os.path.dirname(os.path.abspath(video))):
            return ""
        if audio != _file_identity(path) or int(audio.get("size") or 0) <= 0:
            return ""
        return path
    except (OSError, ValueError, TypeError, AttributeError):
        return ""
