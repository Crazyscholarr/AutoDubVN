"""Nhập bản Việt cũ theo nội dung hoặc đồng hồ, không gọi dịch vụ AI."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..srt_utils import Segment, load_srt_file
from ..vi_export import load_vi_srt_file


def video_base(cache_path: str) -> Path:
    """Lấy tiền tố video từ các tên cache đã hỗ trợ."""
    name = str(cache_path)
    for suffix in (".translate_cache.json", ".dich_cache.jsonl", ".dich_cache.json"):
        if name.endswith(suffix):
            return Path(name.removesuffix(suffix))
    return Path(name)


def _json(path: Path) -> Any:
    """Bỏ qua file cũ thiếu hoặc chưa ghi xong."""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


class ClockIndex:
    """Tra mốc trong 50 ms, không phụ thuộc ID hoặc vị trí dòng."""
    def __init__(self, rows: list[dict]) -> None:
        self.rows: dict[int, list[dict]] = defaultdict(list)
        for row in rows:
            try:
                start, end = float(row["start"]), float(row["end"])
                if math.isfinite(start) and math.isfinite(end) and end > start:
                    self.rows[math.floor(start / .05)].append(row)
            except (ValueError, TypeError, KeyError):
                continue

    def find(self, start: float, end: float) -> list[dict]:
        """Chỉ trả hàng có cả mốc đầu và cuối gần nhau."""
        bucket = math.floor(start / .05)
        return [row for key in (bucket - 1, bucket, bucket + 1) for row in self.rows.get(key, [])
                if abs(float(row["start"]) - start) <= .050001
                and abs(float(row["end"]) - end) <= .050001]


def seed_candidates(cache_path: str, checkpoint_records: list[dict] | None = None) -> list[dict]:
    """Đọc SRT/JSON cũ; dùng hệ số đã lưu chỉ để so mốc, không đổi nguồn."""
    base = video_base(cache_path)
    candidates: list[dict] = []
    sources: list[dict] = []
    source_clocks: set[tuple[int, int]] = set()
    def add_source(row: dict) -> None:
        """File nguồn hiện tại thắng ASR/record cũ tại cùng cặp mốc."""
        try:
            key = (round(float(row["start"])*1000), round(float(row["end"])*1000))
        except (ValueError, TypeError, KeyError):
            return
        if row.get("source_text") and key not in source_clocks:
            source_clocks.add(key)
            sources.append(row)
    for suffix in (".src.srt", ".asr.srt", ".asr.working.srt"):
        path = Path(str(base) + suffix)
        if not path.exists():
            continue
        try:
            for cue in load_srt_file(str(path)):
                add_source(dict(start=cue.start, end=cue.end, source_text=cue.text))
        except (OSError, ValueError):
            continue
    for row in checkpoint_records or []:
        add_source(dict(row))
    raw_index = ClockIndex(sources)
    clock = _json(Path(str(base) + ".av_clock.json")) or {}
    try:
        scale = float(clock.get("applied_scale", clock.get("time_scale", 1)))
        if not math.isfinite(scale) or not .8 <= scale <= 1.2:
            scale = 1.0
    except (ValueError, TypeError, AttributeError):
        scale = 1.0
    scaled_index = ClockIndex([dict(row, start=row["start"] * scale, end=row["end"] * scale)
                              for row in sources]) if scale != 1 else raw_index

    vi_path = Path(str(base) + ".vi.srt")
    if vi_path.exists():
        try:
            translated = load_vi_srt_file(vi_path)
        except (OSError, ValueError, RuntimeError):
            translated = []
        for cue in translated:
            # Hai hệ đồng hồ có thể gặp nhau ở đầu phim; chỉ nhận một nguồn
            # duy nhất qua cả hai, thay vì đoán theo số thứ tự.
            matches = raw_index.find(cue.start, cue.end) + scaled_index.find(cue.start, cue.end)
            texts = {row["source_text"] for row in matches}
            if len(texts) > 1:
                # Đã biết có nhiều nguồn cạnh tranh: không cho fallback mốc
                # sau đó ghép nhầm lời Việt sang một nguồn trong số này.
                continue
            source = next(iter(texts)) if len(texts) == 1 else ""
            candidate = dict(start=cue.start, end=cue.end, source_text=source,
                             text_vi=cue.text, seed_source=str(vi_path), warning=cue.translation_warning,
                             allowed_source_names=list(cue.allowed_source_names), semantic_group=cue.semantic_group)
            # Khi biết hệ số, đưa mốc seed về hệ nguồn để hỗ trợ nguồn sửa chữ.
            scaled = scaled_index.find(cue.start, cue.end)
            if source and scaled and not raw_index.find(cue.start, cue.end):
                candidate.update(start=cue.start / scale, end=cue.end / scale,
                                 seed_clock_scale=scale)
            candidates.append(candidate)

    legacy = _json(Path(str(base) + ".translate_cache.json.semantic.json"))
    if isinstance(legacy, dict):
        for entry in legacy.values():
            if not isinstance(entry, dict):
                continue
            for row in (entry.get("aligned") or {}).get("cues", []):
                try:
                    from ..srt_utils import timestamp_to_seconds
                    start, end = timestamp_to_seconds(row["start"]), timestamp_to_seconds(row["end"])
                except (ValueError, TypeError, KeyError):
                    continue
                matches = raw_index.find(start, end) + scaled_index.find(start, end)
                texts = {item["source_text"] for item in matches}
                if len(texts) > 1:
                    continue
                source = next(iter(texts)) if len(texts) == 1 else ""
                if source:
                    candidates.append(dict(source_text=source, text_vi=row.get("text", ""),
                        start=start, end=end, seed_source=str(base) + ".translate_cache.json.semantic.json"))

    # JSON project có nguồn và lời Việt trong cùng hàng; ưu tiên sửa tay.
    project_path = Path(str(base) + ".project.json")
    project = _json(project_path)
    if isinstance(project, dict):
        for position, row in enumerate(project.get("segments", []), 1):
            if isinstance(row, dict) and row.get("src") and row.get("vi"):
                candidates.append(dict(source_text=row["src"], text_vi=row["vi"],
                    start=row.get("start"), end=row.get("end"), seed_source=str(project_path),
                    index=row.get("index", position),
                    human=bool(row.get("translation_edited") or row.get("translation_author") == "human"),
                    edited_by=row.get("translation_author", ""), cue_local=bool(row.get("cue_local")),
                    warning=row.get("translation_warning", ""),
                    allowed_source_names=row.get("allowed_source_names", []), semantic_group=row.get("semantic_group")))
    # Sidecar/JSON xuất khác vẫn hữu ích khi SRT đã bị dời hoặc bị xóa.
    for suffix in (".vi.srt.cues.json", ".translate_cache.json.semantic-cues.json"):
        path = Path(str(base) + suffix)
        obj = _json(path)
        rows = obj.get("cues", []) if isinstance(obj, dict) else obj if isinstance(obj, list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            packed = row.get("cue")
            if isinstance(packed, list) and len(packed) >= 4:
                row = dict(row, start=packed[1], end=packed[2], text=packed[3])
            text = row.get("text_vi", row.get("text", ""))
            try:
                start, end = float(row["start"]), float(row["end"])
            except (TypeError, ValueError, KeyError):
                continue
            matches = raw_index.find(start, end) + scaled_index.find(start, end)
            texts = {item["source_text"] for item in matches}
            if len(texts) > 1:
                continue
            source = next(iter(texts)) if texts else ""
            candidate = dict(source_text=source, text_vi=text, start=start, end=end,
                             seed_source=str(path), warning=row.get("translation_warning", ""))
            if source and scaled_index.find(start, end) and not raw_index.find(start, end):
                candidate.update(start=start / scale, end=end / scale, seed_clock_scale=scale)
            candidates.append(candidate)
    # Chỉ nhập log có bản dịch cùng nguồn/mốc rõ ràng; ID đứng riêng không
    # chứng minh được chủ sở hữu nếu người dùng đã chia/gộp SRT.
    for path in sorted(base.parent.glob(base.name + ".quy_trinh*.log")):
        try:
            raw = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        if not any(marker in raw for marker in ('"text_vi"', '"vi"', '"translation"')):
            continue
        decoder, position = json.JSONDecoder(), 0
        while (position := raw.find("{", position)) >= 0:
            try:
                obj, consumed = decoder.raw_decode(raw[position:])
                position += consumed
            except ValueError:
                position += 1
                continue
            for row in _structured_rows(obj):
                text = next((row.get(key) for key in ("text_vi", "vi", "translation")
                             if isinstance(row.get(key), str)), "")
                source = next((row.get(key) for key in ("source_text", "src", "source")
                               if isinstance(row.get(key), str)), "")
                if text and (source or (row.get("start") is not None and row.get("end") is not None)):
                    candidates.append(dict(row, source_text=source, text_vi=text, seed_source=str(path)))
    return candidates


def _structured_rows(obj: Any) -> list[dict]:
    """Lấy hàng JSON có dữ liệu nguồn/Việt; không suy diễn lời dịch từ log."""
    if isinstance(obj, list):
        return [row for item in obj for row in _structured_rows(item)]
    if not isinstance(obj, dict):
        return []
    rows = [obj] if any(key in obj for key in ("text_vi", "vi", "translation")) else []
    for key in ("cues", "segments", "entries", "translated_sentences"):
        value = obj.get(key)
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            rows.extend(_structured_rows(value))
    return rows


def seed_lookup(cues: list[Segment], candidates: list[dict]) -> dict[int, dict]:
    """Ưu tiên nội dung; chỉ dùng mốc khi khớp duy nhất trong 50 ms."""
    from .content_cache import cue_cache_key, is_cue_local, source_requires_context
    by_source: dict[str, dict] = {}
    scoped = [row for row in candidates if is_cue_local(row)
              or source_requires_context(row.get("source_text", ""))]
    source_texts: dict[str, set[str]] = defaultdict(set)
    for row in candidates:
        if row.get("source_text") and isinstance(row.get("text_vi"), str):
            source_texts[cue_cache_key(row["source_text"])].add(" ".join(row["text_vi"].split()))
    ambiguous_sources = {key for key, texts in source_texts.items() if len(texts) > 1}
    for row in candidates:
        text = row.get("source_text")
        if (text and not is_cue_local(row) and not source_requires_context(text)
                and cue_cache_key(text) not in ambiguous_sources):
            prior = by_source.get(cue_cache_key(text))
            if prior is None or row.get("human") or (not prior.get("human") and not prior.get("warning") and row.get("warning")):
                by_source[cue_cache_key(text)] = row
    clocks = ClockIndex(candidates)
    current_sources = {cue_cache_key(cue.text) for cue in cues}
    matched: dict[int, dict] = {}
    for cue in cues:
        local = [row for row in scoped if row.get("index", cue.index) == cue.index
                 and cue_cache_key(row.get("source_text", "")) == cue_cache_key(cue.text)
                 and isinstance(row.get("start"), (int, float)) and isinstance(row.get("end"), (int, float))
                 and round(row["start"] * 1000) == round(cue.start * 1000)
                 and round(row["end"] * 1000) == round(cue.end * 1000)]
        # Plain fragment SRT/sidecar seeds now share this exact-clock path.
        # They must not mask an explicit review author at the same occurrence.
        local.sort(key=lambda row: (bool(row.get("human") or row.get("edited_by") == "human"),
                                   row.get("edited_by") == "codex", is_cue_local(row)))
        record = local[-1] if local else by_source.get(cue_cache_key(cue.text))
        if record is None and not source_requires_context(cue.text):
            rows = [row for row in clocks.find(cue.start, cue.end)
                    if not is_cue_local(row) and not source_requires_context(row.get("source_text", ""))
                    and (not row.get("source_text")
                    or cue_cache_key(row["source_text"]) not in current_sources
                    or cue_cache_key(row["source_text"]) == cue_cache_key(cue.text))]
            texts = {row.get("text_vi") for row in rows if isinstance(row.get("text_vi"), str)}
            if len(texts) == 1:
                record = rows[-1]
        if record is not None:
            matched[cue.index] = dict(record)
            if source_requires_context(cue.text) or cue_cache_key(cue.text) in ambiguous_sources:
                # SRT sidecars may have lost author metadata. Conflicting
                # translations of the same fragment can only seed by clock.
                matched[cue.index]["cue_local"] = True
    return matched
