"""Readable Vietnamese exports with lossless internal cue recovery.

Display clauses may contain several source cues. The hashed sidecar retains
those original rows so translation reuse never guesses which source owns the
merged words. Text edits with unchanged display clocks can be recovered into
the original source IDs when the file is reloaded.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from .srt_utils import Segment, format_srt, parse_srt
from .vi_clauses import clause_spans, display_clauses


def _digest(text):
    return hashlib.sha256(text.replace("\r\n", "\n").lstrip("\ufeff").encode("utf-8")).hexdigest()


class SubtitleMappingChanged(RuntimeError):
    """An edited derived subtitle no longer maps losslessly to source rows."""


def save_vi_srt_file(path, segments, cfg=None, use_placed=False):
    path = Path(path)
    visible = display_clauses(segments, cfg, use_placed=use_placed)
    text = format_srt(visible, use_placed=use_placed)
    data = {
        "version": 2,
        "display_sha256": _digest(text),
        "cues": [asdict(cue) for cue in segments],
        "display": [{"clock": [s.index, round(s.start, 3), round(s.end, 3)],
                     "sources": list(range(lo, hi))}
                    for s, (lo, hi) in zip(visible, clause_spans(segments, cfg, use_placed))],
    }
    sidecar = Path(str(path) + ".cues.json")
    tmp = Path(str(sidecar) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    srt_tmp = Path(str(path) + ".tmp")
    srt_tmp.write_text(text, encoding="utf-8")
    srt_tmp.replace(path)
    tmp.replace(sidecar)


def load_vi_srt_file(path):
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    try:
        data = json.loads(Path(str(path) + ".cues.json").read_text(encoding="utf-8"))
        if data.get("version") in (1, 2):
            cues = [Segment(**row) for row in data["cues"]]
            for cue in cues:
                cue.allowed_source_names = tuple(cue.allowed_source_names or ())
            # Reject malformed or empty recovery data for a nonempty export.
            if data.get("display_sha256") == _digest(text) and (cues or not text.strip()):
                return cues
            # A text-only edit with identical display clocks has unambiguous
            # source ownership. Redistribute the edited words over those same
            # source IDs; never put the whole sentence into only the first
            # source row and then translate its tail again on resume.
            visible = parse_srt(text)
            mapping = data.get("display") or []
            if (len(mapping) == len(visible)
                    and [i for row in mapping for i in row["sources"]] == list(range(len(cues)))
                    and all(row["clock"] == [s.index, round(s.start, 3), round(s.end, 3)]
                            for row, s in zip(mapping, visible))):
                from .vi_reflow import split_tokens_for_durations
                for row, edited in zip(mapping, visible):
                    members = [cues[i] for i in row["sources"]]
                    words = edited.text.split()
                    if len(words) < len(members):
                        break  # can't retain nonempty source rows without duplication
                    parts = split_tokens_for_durations(words, [s.duration for s in members])
                    if " ".join(parts).split() != words:
                        break
                    for cue, part in zip(members, parts):
                        cue.text, cue.speech_group = part, None
                        cue.audio_path = cue.placed_start = cue.voice_duration = None
                        cue.speed = 1.0
                else:
                    return cues
                raise SubtitleMappingChanged(
                    f"Lời SRT đã sửa không thể phân phối nguyên văn về từng cue gốc mà không lặp lời: {path}. "
                    "Hãy sửa qua bảng Sửa từng dòng để giữ ánh xạ nguồn.")
            if mapping and [i for row in mapping for i in row["sources"]] == list(range(len(cues))):
                raise SubtitleMappingChanged(
                    f"Số dòng hoặc mốc trong SRT đã sửa không còn khớp ánh xạ nguồn: {path}. "
                    "Hãy khôi phục mốc SRT hoặc sửa qua bảng Sửa từng dòng trước khi chạy lại.")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        pass
    return parse_srt(text)
