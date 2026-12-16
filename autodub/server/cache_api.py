"""Inspect and remove only regeneratable data inside this application."""
import os
import stat

from .state import HERE


GROUPS = {
    "temp": ("File tạm xử lý video", "output/**/_tmp và _tmp; gồm audio ASR, TTS và checkpoint. Chạy lại sẽ tạo lại các file này."),
    "media": ("Cache media", "cache/media; audio/video trung gian được lưu để dùng lại."),
}


def _safe(root, path):
    """Reject symlinks and Windows junctions, including ancestor directories."""
    root, path = os.path.abspath(root), os.path.abspath(path)
    try:
        if os.path.commonpath([root, path]) != root:
            return False
        while path != root:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                return False
            path = os.path.dirname(path)
        return True
    except (OSError, ValueError):
        return False


def _candidates(root, errors):
    for relative in ("_tmp", "output", os.path.join("cache", "media")):
        base = os.path.join(root, relative)
        if not _safe(root, base):
            continue
        for folder, dirs, files in os.walk(base, followlinks=False,
                                           onerror=lambda exc: errors.append(str(exc))):
            dirs[:] = [d for d in dirs if _safe(root, os.path.join(folder, d))]
            parts = os.path.relpath(folder, base).split(os.sep)
            if relative == "output" and "_tmp" not in parts:
                continue
            group = "media" if relative == os.path.join("cache", "media") else "temp"
            for name in files:
                path = os.path.join(folder, name)
                if _safe(root, path) and os.path.isfile(path):
                    yield group, path


def inspect_cache(root=None):
    root = os.path.abspath(root or HERE)
    groups = {key: {"id": key, "label": val[0], "description": val[1], "files": 0, "bytes": 0}
              for key, val in GROUPS.items()}
    errors = []
    for group, path in _candidates(root, errors):
        try:
            size = os.path.getsize(path)
            groups[group]["files"] += 1
            groups[group]["bytes"] += size
        except OSError as exc:
            errors.append(str(exc))
    return {"root": root, "groups": list(groups.values()), "errors": errors[:20]}


def clean_cache(groups, root=None):
    if not isinstance(groups, list) or not groups or any(not isinstance(g, str) or g not in GROUPS for g in groups):
        raise ValueError("Hãy chọn loại cache hợp lệ.")
    root = os.path.abspath(root or HERE)
    removed = total = 0
    errors = []
    for group, path in _candidates(root, errors):
        if group not in groups:
            continue
        try:
            if not _safe(root, path):
                continue
            size = os.path.getsize(path)
            os.remove(path)
            removed += 1
            total += size
        except OSError as exc:
            errors.append(str(exc))
    return {"files": removed, "bytes": total, "failed_count": len(errors), "failed": errors[:20]}
