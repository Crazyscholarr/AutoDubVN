"""CPU-friendly subtitle utilities: auto-sync (ffsubsync-style FFT), cleanup, shift & convert.

Runs purely on CPU using NumPy + PyAV (no GPU or extra ML dependencies).
Supports SRT, WebVTT, ASS/SSA and plain-text script export.
"""
from __future__ import annotations

import math
import os
import re
from dataclasses import replace
from typing import Dict, List, Sequence, Tuple

from .audio_fast import decode_audio
from .srt_utils import Segment, format_srt, parse_srt, seconds_to_timestamp

_VTT_TIME_RE = re.compile(
    r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
)
_ASS_DIALOGUE_RE = re.compile(
    r"^Dialogue:\s*\d+\s*,\s*(\d+:\d{2}:\d{2}\.\d{1,2})\s*,\s*(\d+:\d{2}:\d{2}\.\d{1,2})\s*,"
    r"[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,[^,]*,(.*)$"
)
_HTML_TAG_RE = re.compile(r"</?(?:i|b|u|font|c|v|ruby|rt|span|div|br)\b[^>]*>", re.IGNORECASE)
_ASS_TAG_RE = re.compile(r"\{[^}]*\}")


def _ts_parts(h, m, s, ms) -> float:
    ms_str = str(ms or "0").ljust(3, "0")[:3]
    return int(h or 0) * 3600.0 + int(m) * 60.0 + int(s) + int(ms_str) / 1000.0


def _ass_ts(ts: str) -> float:
    h, m, rest = ts.split(":")
    s, cs = rest.split(".")
    return int(h) * 3600.0 + int(m) * 60.0 + int(s) + int(cs.ljust(2, "0")[:2]) / 100.0


def parse_vtt(content: str) -> List[Segment]:
    """Parse WebVTT subtitles (YouTube/Bilibili/web standard)."""
    text = (content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text.strip())
    out: List[Segment] = []
    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        match = None
        time_idx = -1
        for i, line in enumerate(lines[:2]):
            match = _VTT_TIME_RE.search(line)
            if match:
                time_idx = i
                break
        if not match:
            continue
        start = _ts_parts(match.group(1), match.group(2), match.group(3), match.group(4))
        end = _ts_parts(match.group(5), match.group(6), match.group(7), match.group(8))
        body = " ".join(lines[time_idx + 1:]).strip()
        if body and end > start:
            out.append(Segment(len(out) + 1, round(start, 3), round(end, 3), body))
    return out


def parse_ass(content: str) -> List[Segment]:
    """Parse Dialogue events from ASS/SSA subtitle scripts."""
    text = (content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    out: List[Segment] = []
    for line in text.splitlines():
        m = _ASS_DIALOGUE_RE.match(line.strip())
        if not m:
            continue
        start = _ass_ts(m.group(1))
        end = _ass_ts(m.group(2))
        body = m.group(3).replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
        body = _ASS_TAG_RE.sub("", body)
        body = " ".join(body.split())
        if body and end > start:
            out.append(Segment(len(out) + 1, round(start, 3), round(end, 3), body))
    out.sort(key=lambda s: (s.start, s.end))
    for idx, seg in enumerate(out, 1):
        seg.index = idx
    return out


def parse_subtitles(content: str, fmt: str = "auto") -> List[Segment]:
    """Auto-detect and parse SRT, WebVTT or ASS/SSA subtitle text."""
    raw = (content or "").lstrip("\ufeff")
    kind = (fmt or "auto").strip().lower().lstrip(".")
    if kind == "auto":
        head = raw.lstrip()[:200].upper()
        if head.startswith("WEBVTT"):
            kind = "vtt"
        elif "[EVENTS]" in raw.upper() or "\nDIALOGUE:" in raw.upper() or head.startswith("[SCRIPT INFO]"):
            kind = "ass"
        elif "-->" in raw and re.search(r"\d{2}:\d{2}:\d{2}\.\d{3}\s*-->", raw):
            kind = "vtt"
        else:
            kind = "srt"
    if kind == "vtt":
        return parse_vtt(raw)
    if kind in ("ass", "ssa"):
        return parse_ass(raw)
    return parse_srt(raw)


def format_vtt(segments: Sequence[Segment]) -> str:
    lines = ["WEBVTT", ""]
    for seg in segments:
        start = seconds_to_timestamp(seg.start).replace(",", ".")
        end = seconds_to_timestamp(seg.end).replace(",", ".")
        lines.append(f"{start} --> {end}")
        lines.append(seg.text.strip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def format_txt(segments: Sequence[Segment]) -> str:
    """Export plain narration script (great for dropping into Video kể chuyện)."""
    return "\n".join(seg.text.strip() for seg in segments if (seg.text or "").strip()) + "\n"


def export_subtitles(segments: Sequence[Segment], fmt: str = "srt") -> str:
    kind = (fmt or "srt").strip().lower().lstrip(".")
    if kind == "vtt":
        return format_vtt(segments)
    if kind == "txt":
        return format_txt(segments)
    if kind == "ass":
        from . import overlays
        return overlays.build_ass(list(segments), 1920, 1080)
    return format_srt(list(segments))


def clean_subtitles(
    segments: Sequence[Segment],
    *,
    strip_tags: bool = True,
    fix_overlaps: bool = True,
    dedupe: bool = True,
    min_duration: float = 0.25,
    max_duration: float = 12.0,
) -> Tuple[List[Segment], Dict]:
    """SubtitleEdit-style cleanup: strip markup, fix overlaps & duplicates."""
    stats = dict(before=len(segments), after=0, tags_stripped=0,
                 overlaps_fixed=0, duplicates_removed=0, empty_removed=0)
    cleaned: List[Segment] = []
    for seg in segments:
        text = str(seg.text or "")
        if strip_tags:
            new_text = _ASS_TAG_RE.sub("", _HTML_TAG_RE.sub(" ", text))
            new_text = new_text.replace("\\N", " ").replace("\\n", " ")
            if new_text != text:
                stats["tags_stripped"] += 1
            text = new_text
        text = " ".join(text.split())
        if not text:
            stats["empty_removed"] += 1
            continue
        start = max(0.0, float(seg.start))
        end = max(start + min_duration, float(seg.end))
        if max_duration and end - start > max_duration:
            end = start + max_duration
        if dedupe and cleaned and cleaned[-1].text.casefold() == text.casefold() and start - cleaned[-1].end <= 0.5:
            cleaned[-1].end = round(max(cleaned[-1].end, end), 3)
            stats["duplicates_removed"] += 1
            continue
        cleaned.append(replace(seg, start=round(start, 3), end=round(end, 3), text=text))

    cleaned.sort(key=lambda s: (s.start, s.end))
    if fix_overlaps and len(cleaned) > 1:
        for i in range(len(cleaned) - 1):
            cur, nxt = cleaned[i], cleaned[i + 1]
            if cur.end > nxt.start - 0.02:
                new_end = max(cur.start + 0.08, nxt.start - 0.02)
                if new_end < cur.end:
                    cur.end = round(new_end, 3)
                    stats["overlaps_fixed"] += 1
                if cur.end > nxt.start:
                    nxt.start = round(cur.end + 0.01, 3)
                    nxt.end = round(max(nxt.end, nxt.start + min_duration), 3)
    for idx, seg in enumerate(cleaned, 1):
        seg.index = idx
    stats["after"] = len(cleaned)
    return cleaned, stats


def shift_scale_subtitles(segments: Sequence[Segment],
                          offset_seconds: float = 0.0,
                          speed_ratio: float = 1.0) -> List[Segment]:
    """Shift all cues by ``offset_seconds`` and optionally scale by ``speed_ratio``."""
    offset = float(offset_seconds or 0.0)
    ratio = float(speed_ratio or 1.0)
    if not math.isfinite(offset) or not math.isfinite(ratio) or ratio <= 0.1 or ratio > 10.0:
        raise ValueError("Độ lệch hoặc tỉ lệ tốc độ phụ đề không hợp lệ.")
    out: List[Segment] = []
    for seg in segments:
        start = max(0.0, seg.start * ratio + offset)
        end = max(start + 0.05, seg.end * ratio + offset)
        out.append(replace(seg, start=round(start, 3), end=round(end, 3),
                           placed_start=None, voice_duration=None))
    for idx, seg in enumerate(out, 1):
        seg.index = idx
    return out


def auto_sync_subtitles(
    segments: Sequence[Segment],
    media_path: str,
    *,
    max_offset_seconds: float = 30.0,
) -> Tuple[List[Segment], Dict]:
    """ffsubsync-inspired automatic subtitle synchronization via FFT cross-correlation.

    Extracts the audio speech-activity envelope in-process (PyAV + NumPy at
    8 kHz, 10 ms bins — pure CPU, <2 s for long videos) and correlates it
    against the subtitle timeline to find the exact global offset.
    """
    import numpy as np

    if not segments:
        raise ValueError("Phụ đề đang trống.")
    if not os.path.isfile(media_path):
        raise FileNotFoundError(f"Không thấy file video/audio: {media_path}")
    decoded = decode_audio(media_path, sample_rate=8000, mono=True)
    if decoded is None:
        raise RuntimeError("Không giải mã được âm thanh để đồng bộ phụ đề.")
    samples, rate = decoded
    hop = max(1, int(round(rate * 0.01)))  # 10 ms bins (100 Hz)
    n_audio = max(1, samples.size // hop)
    frames = samples[: n_audio * hop].reshape(n_audio, hop)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms)
    loud = db[db > -55.0]
    if loud.size == 0:
        raise RuntimeError("Âm thanh quá nhỏ hoặc im lặng hoàn toàn, không thể tự đồng bộ.")
    thresh = max(-48.0, float(np.percentile(loud, 90)) - 25.0)
    audio_act = (db > thresh).astype(np.float64)

    sub_end = max(seg.end for seg in segments)
    n_sub = max(1, int(math.ceil(sub_end * 100.0)) + 10)
    n_grid = max(n_audio, n_sub)
    sub_act = np.zeros(n_grid, dtype=np.float64)
    for seg in segments:
        a = max(0, int(round(seg.start * 100.0)))
        b = min(n_grid, int(round(seg.end * 100.0)))
        if b > a:
            sub_act[a:b] = 1.0
    if n_audio < n_grid:
        audio_act = np.pad(audio_act, (0, n_grid - n_audio))

    # Zero-mean linear cross-correlation via FFT: peak at lag k means
    # audio_act[t + k] aligns with sub_act[t], so subtitle should shift by +k*0.01 s.
    a_z = audio_act - audio_act.mean()
    s_z = sub_act - sub_act.mean()
    n_fft = 1 << (2 * n_grid - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(a_z, n_fft) * np.conj(np.fft.rfft(s_z, n_fft)), n_fft)

    max_lag = min(n_grid - 1, max(1, int(round(float(max_offset_seconds) * 100.0))))
    pos = corr[: max_lag + 1]
    neg = corr[n_fft - max_lag:]  # lags -max_lag .. -1
    window = np.concatenate([neg, pos])
    best_idx = int(np.argmax(window))
    best_lag = best_idx - max_lag
    offset = round(best_lag * 0.01, 3)

    std = float(np.std(window))
    confidence = float((window[best_idx] - float(np.mean(window))) / std) if std > 1e-9 else 0.0
    synced = shift_scale_subtitles(segments, offset_seconds=offset)

    # Measure speech overlap before vs after to report a clear sanity metric.
    before_overlap = float(np.mean(audio_act[sub_act > 0.5])) if np.any(sub_act > 0.5) else 0.0
    shifted_sub = np.zeros(n_grid, dtype=np.float64)
    for seg in synced:
        a = max(0, int(round(seg.start * 100.0)))
        b = min(n_grid, int(round(seg.end * 100.0)))
        if b > a:
            shifted_sub[a:b] = 1.0
    after_overlap = float(np.mean(audio_act[shifted_sub > 0.5])) if np.any(shifted_sub > 0.5) else 0.0

    return synced, {
        "offset_seconds": offset,
        "confidence": round(confidence, 2),
        "overlap_before": round(before_overlap * 100.0, 1),
        "overlap_after": round(after_overlap * 100.0, 1),
        "audio_duration": round(n_audio * 0.01, 2),
    }
