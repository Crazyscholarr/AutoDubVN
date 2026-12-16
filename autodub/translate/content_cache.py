"""Checkpoint theo nội dung; mảnh cần ngữ cảnh và lời sửa có khóa riêng từng cue."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..srt_utils import Segment


class CheckpointWriteError(OSError):
    """Dừng dịch khi không thể lưu đĩa, tránh gọi model lại để sửa lỗi đĩa."""

    fatal_checkpoint = True


def normalize_source(source: str) -> str:
    """Chuẩn hóa NFKC, bỏ khoảng trắng đầu/cuối và gộp khoảng trắng liên tiếp."""
    return " ".join(unicodedata.normalize("NFKC", source or "").split())


def cue_cache_key(source: str, index: int | None = None) -> str:
    """Hash SHA1 chỉ chứa nguồn; nhận index để tương thích các điểm gọi cũ."""
    return hashlib.sha1(normalize_source(source).encode("utf-8")).hexdigest()


_SHORT_STANDALONE = frozenset({
    "你好", "您好", "再见", "谢谢", "多谢", "不客气", "对不起", "抱歉", "没关系",
    "好的", "好吧", "是的", "没错", "嗯", "哦", "啊", "哎", "喂", "嘿", "哟",
    "哈哈", "嘿嘿", "呵呵", "哈哈哈", "嘿嘿嘿", "呵呵呵",
})


def source_requires_context(source: str) -> bool:
    """Tiny Han fragments can finish different words/sentences at each cue.

    A source-only key cannot distinguish 痛/快 from a standalone 快, or
    实/力 from other 力 endings. Keep common complete greetings/replies
    reusable; conservatively scope other one-to-three-Han spans by cue.
    """
    text = "".join(char for char in normalize_source(source)
                   if not char.isspace() and not unicodedata.category(char).startswith("P"))
    return (1 <= len(text) <= 3 and text not in _SHORT_STANDALONE
            and all("\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff"
                    or "\uf900" <= char <= "\ufaff" for char in text))


def _attempt_count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def is_cue_local(record: dict) -> bool:
    """Scoped fragments and review edits belong to one source occurrence."""
    return bool(record.get("cue_local") or record.get("human") or record.get("translation_edited")
                or record.get("edited_by") in {"human", "codex"})


def cue_local_key(source: str, index: int, start: float, end: float) -> str:
    """Scope an answer to its source, ID and original SRT clocks."""
    if (type(index) is not int or index < 1 or not math.isfinite(start)
            or not math.isfinite(end) or not 0 <= start < end):
        raise ValueError("cue-local override requires valid ID and clocks")
    return f"{cue_cache_key(source)}:cue:{index}:{round(start * 1000)}:{round(end * 1000)}"


def _status(value: Any) -> str:
    """Đọc cả trạng thái snapshot cũ và trạng thái journal mới."""
    return {"accepted": "ok", "error": "failed", "ok": "ok",
            "warning": "warning", "failed": "failed"}.get(str(value), "failed")


class CueCheckpoint:
    """Ghi JSONL nối thêm và fsync theo lô; đuôi bị ngắt không mất lô trước."""

    def __init__(self, path: Path | None, identity: dict) -> None:
        self.path = Path(path) if path is not None else None
        self.identity = copy.deepcopy(identity)
        self.entries: dict[str, dict] = {}
        self.prepass_done = False
        self.lock = threading.RLock()
        # Model/prompt/build không được vô hiệu hóa câu đã lưu theo nội dung.
        self.identity_changed = False
        self.imported_legacy_count = 0
        self.imported_keys: set[str] = set()
        if self.path and self.path.exists():
            self._load_journal()
        self._import_legacy()

    def _normalize_record(self, record: dict, source: str, *,
                          index: Any = None, start: Any = None,
                          end: Any = None, timestamp: bool = False) -> dict:
        row = copy.deepcopy(record)
        row["source_text"] = source
        row["status"] = _status(row.get("status"))
        text_vi = row.get("text_vi", row.get("vi", ""))
        row["text_vi"] = row["vi"] = str(text_vi or "")
        row["attempts"] = _attempt_count(row.get("attempts"))
        row["human"] = bool(row.get("human") or row.get("translation_edited"))
        row.setdefault("model", self.identity.get("model", ""))
        for field, value in (("index", index), ("start", start), ("end", end)):
            if value is not None:
                row[field] = value
        if timestamp and source_requires_context(source):
            # New provider answers have an exact occurrence. Old source-only
            # records are kept for diagnostics but are never promoted here.
            row["cue_local"] = True
        if is_cue_local(row):
            row["cue_local"] = True
            try:
                row["key"] = cue_local_key(source, row.get("index"), float(row.get("start")), float(row.get("end")))
            except (TypeError, ValueError, OverflowError):
                # Malformed old review rows must never become source defaults.
                row["key"] = cue_cache_key(source) + ":cue:invalid"
        else:
            row["key"] = cue_cache_key(source)
        if timestamp or not row.get("timestamp"):
            row["timestamp"] = datetime.now(timezone.utc).isoformat()
        return row

    @staticmethod
    def _merge(old: dict | None, new: dict) -> dict:
        """Giữ sửa tay và bản tốt; số lần thử không được giảm qua lần lưu."""
        if not old:
            return new
        attempts = max(_attempt_count(old.get("attempts")),
                       _attempt_count(new.get("attempts")))
        browser_attempts = max(_attempt_count(old.get("browser_fallback_attempts")),
                               _attempt_count(new.get("browser_fallback_attempts")))
        if ((old.get("human") and not new.get("human")) or
                (old.get("status") in {"ok", "warning"} and new.get("status") == "failed")):
            kept = copy.deepcopy(old)
            kept["attempts"] = attempts
            if browser_attempts:
                kept["browser_fallback_attempts"] = browser_attempts
            # Một lần thử tay có thể thất bại. Giữ bản dịch tốt nhưng lưu
            # nguyên nhân và số lần thử để nút resume không lặp vô hạn.
            if new.get("status") == "failed":
                for field in ("error", "last_error", "last_bad_answer", "last_response",
                              "last_attempt_at", "retry_exhausted"):
                    if field in new:
                        kept[field] = copy.deepcopy(new[field])
                if new.get("error") and "last_error" not in new:
                    kept["last_error"] = new["error"]
                kept["timestamp"] = new.get("timestamp", kept.get("timestamp"))
            return kept
        merged = new
        merged["attempts"] = attempts
        if browser_attempts:
            merged["browser_fallback_attempts"] = browser_attempts
        if new.get("status") == "warning":
            # Keep the model's answer when a local fallback replaces it. A
            # later parser fix can recover the answer without another request.
            for field in ("last_error", "last_bad_answer", "last_response", "response_cue_id"):
                if field not in merged and field in old:
                    merged[field] = copy.deepcopy(old[field])
        return merged

    def _load_journal(self) -> None:
        assert self.path is not None
        try:
            with self.path.open("r", encoding="utf-8-sig", errors="replace") as handle:
                for line in handle:
                    try:
                        record = json.loads(line)
                    except (ValueError, TypeError):
                        # Có thể tắt máy trong lúc ghi dòng cuối. Cũng bỏ qua
                        # dòng hỏng cũ đã được ngăn bằng newline ở lần nối sau.
                        continue
                    if not isinstance(record, dict):
                        continue
                    if record.get("_type") == "meta":
                        self.prepass_done = bool(record.get("prepass_done"))
                        continue
                    source = record.get("source_text")
                    if not isinstance(source, str):
                        continue
                    row = self._normalize_record(record, source)
                    key = row["key"]
                    self.entries[key] = self._merge(self.entries.get(key), row)
        except OSError:
            # Đọc không được phải báo lỗi thay vì coi mọi cue là chưa dịch.
            raise

    def _import_legacy(self) -> None:
        """Nhập snapshot .json bên cạnh một lần, đổi khóa sang hash nguồn."""
        if self.path is None or self.path.suffix.lower() != ".jsonl":
            return
        legacy = self.path.with_suffix(".json")
        if not legacy.exists():
            return
        try:
            data = json.loads(legacy.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
            return
        self.prepass_done = self.prepass_done or bool(data.get("prepass_done"))
        legacy_identity = data.get("identity", {})
        if not isinstance(legacy_identity, dict):
            legacy_identity = {}
        records: list[tuple[Segment, dict]] = []
        staged: dict[str, dict] = dict(self.entries)
        for record in data["entries"].values():
            if not isinstance(record, dict) or not isinstance(record.get("source_text"), str):
                continue
            source = record["source_text"]
            if source_requires_context(source) and not is_cue_local(record):
                # This result may already have been fanned out from another
                # context. Preserve the legacy file, but do not re-scope it
                # as a freshly verified answer merely because it has clocks.
                continue
            row = copy.deepcopy(record)
            row.setdefault("seed_source", legacy.name)
            row.setdefault("model", legacy_identity.get("model", ""))
            normalized = self._normalize_record(row, source)
            key = normalized["key"]
            old = staged.get(key)
            # Không chèn lại bản cũ mỗi lần khởi động. Cho phép bản ok cũ
            # khôi phục một bản failed khi journal chưa có bản dịch tốt.
            if old is not None and (old.get("human") or
                    (old.get("status") in {"ok", "warning"} and not normalized["human"]) or
                    normalized["status"] == "failed"):
                continue
            try:
                cue = Segment(int(row.get("index", 0)), float(row.get("start", 0)),
                              float(row.get("end", 0)), source)
            except (TypeError, ValueError, OverflowError):
                cue = Segment(0, 0.0, 0.0, source)
            records.append((cue, row))
            staged[key] = self._merge(old, normalized)
        if records:
            self.save(records)
            self.imported_keys = {cue_cache_key(cue.text) for cue, _ in records}
            self.imported_legacy_count = len(self.imported_keys)

    def get(self, cue: Segment) -> dict | None:
        """Nạp bản riêng để người gọi không sửa trực tiếp dữ liệu checkpoint."""
        with self.lock:
            row = self.entries.get(cue_local_key(cue.text, cue.index, cue.start, cue.end))
            if row is None:
                row = self._near_clock_row(cue)
            if row is None and not source_requires_context(cue.text):
                row = self.entries.get(cue_cache_key(cue.text))
            return copy.deepcopy(row) if isinstance(row, dict) else None

    def _near_clock_row(self, cue: Segment) -> dict | None:
        """Same source text and ID whose clocks moved only by the A/V clock
        correction (<=0.2% or 50 ms). Without this, short context-dependent
        cues were re-translated on every resume after clock alignment."""
        prefix = f"{cue_cache_key(cue.text)}:cue:{cue.index}:"
        tolerance = max(0.05, 0.002 * float(cue.end))
        best, best_gap = None, None
        for key, row in self.entries.items():
            if not key.startswith(prefix):
                continue
            try:
                start_ms, end_ms = (int(part) for part in key[len(prefix):].split(":"))
            except ValueError:
                continue
            gap = max(abs(start_ms / 1000 - cue.start), abs(end_ms / 1000 - cue.end))
            if gap <= tolerance and (best_gap is None or gap < best_gap):
                best, best_gap = row, gap
        return best

    def _metadata(self) -> dict:
        return {"_type": "meta", "format": "source-content-jsonl-v1",
                "identity": copy.deepcopy(self.identity),
                "prepass_done": self.prepass_done,
                "timestamp": datetime.now(timezone.utc).isoformat()}

    @staticmethod
    def _encode(records: list[dict]) -> bytes:
        return ("".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                        for row in records)).encode("utf-8")

    def save(self, records: list[tuple[Segment, dict]]) -> None:
        """Nối cả lô rồi flush/fsync; chỉ cập nhật RAM sau khi lưu thành công."""
        with self.lock:
            changed: list[dict] = []
            staged: dict[str, dict] = dict(self.entries)
            for cue, record in records:
                row = self._normalize_record(record, cue.text, index=cue.index,
                                             start=cue.start, end=cue.end, timestamp=True)
                key = row["key"]
                old = staged.get(key)
                chosen = self._merge(old, row)
                if chosen == old:
                    continue
                changed.append(chosen)
                staged[key] = chosen
            # save([]) lưu cờ glossary prepass; mỗi lô có metadata để lần
            # khởi động sau vẫn biết prepass đã hoàn tất.
            if self.path is not None and (changed or not records):
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with self.path.open("a+b") as handle:
                        handle.seek(0, os.SEEK_END)
                        size = handle.tell()
                        prefix = b""
                        if size:
                            handle.seek(-1, os.SEEK_END)
                            if handle.read(1) != b"\n":
                                prefix = b"\n"
                            handle.seek(0, os.SEEK_END)
                        handle.write(prefix + self._encode([self._metadata(), *changed]))
                        handle.flush()
                        os.fsync(handle.fileno())
                except OSError as exc:
                    raise CheckpointWriteError(f"Không lưu được checkpoint: {exc}") from exc
            self.entries = staged

    def compact(self) -> None:
        """Thu gọn bằng file tạm fsync + replace; lỗi replace giữ file cũ."""
        if self.path is None:
            return
        with self.lock:
            temporary: Path | None = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="wb", dir=self.path.parent,
                        prefix=self.path.name + ".", suffix=".tmp", delete=False) as handle:
                    temporary = Path(handle.name)
                    handle.write(self._encode([self._metadata(), *self.entries.values()]))
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            except OSError as exc:
                raise CheckpointWriteError(f"Không thu gọn được checkpoint: {exc}") from exc
            finally:
                if temporary is not None and temporary.exists():
                    temporary.unlink()
