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


def _is_link(entry):
    """Symlink or Windows junction (reparse point); unreadable entries count as unsafe."""
    try:
        if entry.is_symlink():
            return True
        info = entry.stat(follow_symlinks=False)
        return bool(getattr(info, "st_file_attributes", 0) & 0x400)
    except OSError:
        return True


def _scan(base, errors, only_tmp):
    """Yield ``(path, size)`` with one directory listing per folder.

    Links/junctions are never followed. With ``only_tmp`` a file is reported
    only below a folder named ``_tmp`` (output/<project>/_tmp/...). DirEntry
    metadata comes from the directory listing itself on Windows, so a tree of
    100k TTS clips is measured in a couple of seconds instead of re-checking
    every ancestor of every file.
    """
    stack = [(base, not only_tmp)]
    while stack:
        folder, counted = stack.pop()
        try:
            listing = os.scandir(folder)
        except OSError as exc:
            errors.append(str(exc))
            continue
        with listing:
            for entry in listing:
                if _is_link(entry):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((entry.path, counted or entry.name == "_tmp"))
                    elif counted and entry.is_file(follow_symlinks=False):
                        yield entry.path, entry.stat(follow_symlinks=False).st_size
                except OSError as exc:
                    errors.append(str(exc))


def _candidates(root, errors):
    for relative in ("_tmp", "output", os.path.join("cache", "media")):
        base = os.path.join(root, relative)
        if not os.path.isdir(base) or not _safe(root, base):
            continue
        group = "media" if relative == os.path.join("cache", "media") else "temp"
        for path, size in _scan(base, errors, only_tmp=relative == "output"):
            yield group, path, size


def inspect_cache(root=None):
    root = os.path.abspath(root or HERE)
    groups = {key: {"id": key, "label": val[0], "description": val[1], "files": 0, "bytes": 0}
              for key, val in GROUPS.items()}
    errors = []
    for group, _path, size in _candidates(root, errors):
        groups[group]["files"] += 1
        groups[group]["bytes"] += size
    return {"root": root, "groups": list(groups.values()), "errors": errors[:20]}


def clean_cache(groups, root=None):
    if not isinstance(groups, list) or not groups or any(not isinstance(g, str) or g not in GROUPS for g in groups):
        raise ValueError("Hãy chọn loại cache hợp lệ.")
    root = os.path.abspath(root or HERE)
    removed = total = 0
    errors = []
    for group, path, size in list(_candidates(root, errors)):
        if group not in groups:
            continue
        try:
            if not _safe(root, path):
                continue
            os.remove(path)
            removed += 1
            total += size
        except OSError as exc:
            errors.append(str(exc))
    return {"files": removed, "bytes": total, "failed_count": len(errors), "failed": errors[:20]}
