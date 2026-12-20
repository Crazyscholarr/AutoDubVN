"""Extract hardcoded on-screen subtitles (hardsubs) directly via RapidOCR.

Ideal for fansubbed Bilibili ([个人汉化]), Douyin, anime and drama videos that
already carry human-translated Chinese/English subtitles at the bottom of the
frame: avoids ASR homophone corruption, eliminates cross-speaker cue merging,
and automatically strips static watermarks / credit banners.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .. import speechmap
from ..srt_utils import Segment
from ..utils import ffprobe_duration, log, raise_if_cancelled
from .long_audio import atomic_json, atomic_srt

VERSION = 1

_WATERMARK_RE = re.compile(
    r"(?:编剧|监督|監督|导演|监制|特撮|アクション|翻译|校对|时间轴|压制|后期|美工|字幕组|出品|制作)[：:\s]*"
    r"|(?:关注|点赞|投币|收藏|三连|一键三连|订阅频道)"
    r"|@[A-Za-z0-9_\-\u3040-\u30ff\u4e00-\u9fff]{2,}"
    r"|(?:tv\s*asahi|東映|ADK|个人汉化|搬运|转载)",
    re.IGNORECASE,
)
_REPEAT_NOISE_RE = re.compile(r"^(.)\1{4,}$")
_EDGE_HANDLE_RE = re.compile(r"(?:^|\s)[-@]?[A-Za-z0-9_\u30a0-\u30ffー一]{1,12}酱\s*$")


def _norm_key(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", str(text or "")).lower()


def _text_similarity(a: str, b: str) -> float:
    ka, kb = _norm_key(a), _norm_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    # Fade-in/out or minor trailing punctuation difference
    if len(ka) >= 4 and len(kb) >= 4 and (ka in kb or kb in ka):
        if abs(len(ka) - len(kb)) <= max(2, int(0.2 * max(len(ka), len(kb)))):
            return 0.92
    return SequenceMatcher(None, ka, kb, autojunk=False).ratio()


def _clean_ocr_text(text: str) -> str:
    t = " ".join(str(text or "").split()).strip()
    if not t:
        return ""
    # Normalize OCR ellipsis dots (.. or .... -> …)
    t = re.sub(r"\.{2,}", "…", t)
    # Remove stray spaces between CJK characters introduced by OCR line joins
    t = re.sub(r"(?<=[\u3400-\u9fff\u3040-\u30ff])\s+(?=[\u3400-\u9fff\u3040-\u30ff])", " ", t)
    return t.strip()


def _detect_ocr_language(segments: Sequence[Segment]) -> str:
    blob = "".join(s.text for s in segments[:200])
    kana = sum(1 for c in blob if "\u3040" <= c <= "\u30FF")
    hangul = sum(1 for c in blob if "\uAC00" <= c <= "\uD7AF")
    han = sum(1 for c in blob if "\u4E00" <= c <= "\u9FFF")
    latin = sum(1 for c in blob if c.isascii() and c.isalpha())
    if kana >= 10:
        return "ja"
    if hangul >= 10:
        return "ko"
    if han >= max(10, latin // 2):
        return "zh"
    if latin >= 20:
        return "en"
    return "zh"


def filter_static_watermarks(
    frame_boxes: List[Tuple[float, List[dict]]],
    *,
    min_score: float = 0.65,
    max_presence_ratio: float = 0.15,
    max_presence_seconds: float = 20.0,
) -> List[Tuple[float, str, float]]:
    """Strip static watermarks / credit bars and return clean per-frame subtitle text.

    Each element of *frame_boxes* is ``(timestamp_s, boxes)`` where each box is
    ``{"text": str, "score": float, "y": float, "x": float}``.
    """
    if not frame_boxes:
        return []
    total_frames = len(frame_boxes)
    step = (
        max(0.1, float(frame_boxes[1][0] - frame_boxes[0][0]))
        if total_frames >= 2
        else 0.5
    )

    # First pass: collect normalized key occurrence counts and time spans.
    key_frames: dict[str, int] = {}
    key_first: dict[str, float] = {}
    key_last: dict[str, float] = {}
    key_sample_text: dict[str, str] = {}
    for t, boxes in frame_boxes:
        seen_in_frame = set()
        for box in boxes or ():
            score = float(box.get("score", 0.0) or 0.0)
            raw = _clean_ocr_text(box.get("text", ""))
            key = _norm_key(raw)
            if score < min_score or not key:
                continue
            if key in seen_in_frame:
                continue
            seen_in_frame.add(key)
            key_frames[key] = key_frames.get(key, 0) + 1
            if key not in key_first:
                key_first[key] = t
                key_sample_text[key] = raw
            key_last[key] = t

    # Cluster near-identical keys (e.g. a static credit bar whose last char flickers)
    # so frequency counts reflect total persistence accurately.
    canonical_keys: List[str] = []
    key_to_canon: dict[str, str] = {}
    for key, _cnt in sorted(key_frames.items(), key=lambda kv: (-kv[1], -len(kv[0]))):
        matched = None
        for ck in canonical_keys:
            if len(key) >= 5 and len(ck) >= 5 and (key in ck or ck in key):
                matched = ck
                break
            if len(key) >= 4 and len(ck) >= 4 and SequenceMatcher(None, key, ck, autojunk=False).ratio() >= 0.84:
                matched = ck
                break
        if matched is None:
            canonical_keys.append(key)
            key_to_canon[key] = key
        else:
            key_to_canon[key] = matched

    canon_frames: dict[str, int] = {}
    canon_first: dict[str, float] = {}
    canon_last: dict[str, float] = {}
    canon_texts: dict[str, str] = {}
    for key, cnt in key_frames.items():
        ck = key_to_canon[key]
        canon_frames[ck] = canon_frames.get(ck, 0) + cnt
        canon_first[ck] = min(canon_first.get(ck, key_first[key]), key_first[key])
        canon_last[ck] = max(canon_last.get(ck, key_last[key]), key_last[key])
        if ck not in canon_texts or len(key_sample_text[key]) > len(canon_texts[ck]):
            canon_texts[ck] = key_sample_text[key]

    static_canons = set()
    for ck, cnt in canon_frames.items():
        approx_sec = cnt * step
        span_sec = canon_last[ck] - canon_first[ck]
        sample = canon_texts.get(ck, "")
        if approx_sec >= 12.0 and total_frames >= 20 and (cnt / total_frames) >= max_presence_ratio:
            static_canons.add(ck)
            continue
        if approx_sec >= max_presence_seconds:
            static_canons.add(ck)
            continue
        if _WATERMARK_RE.search(sample):
            static_canons.add(ck)
            continue

    long_static_keys = [ck for ck in static_canons if len(ck) >= 6]

    def _matches_static_watermark(raw: str, key: str) -> bool:
        if not key or _REPEAT_NOISE_RE.match(key):
            return True
        if key_to_canon.get(key, key) in static_canons:
            return True
        if _WATERMARK_RE.search(raw):
            # Only drop the entire box when it is mostly credit/watermark text,
            # not a real subtitle with a small edge watermark attached.
            stripped = _WATERMARK_RE.sub("", raw).strip()
            if len(_norm_key(stripped)) <= 12:
                return True
        # Drop degraded OCR fragments of a long persistent credit banner
        # (e.g. '流川稔监督：叶山康一郎' sharing >=5 chars with '十五话编剧：荒川稔久监督：叶山康一郎').
        for ck in long_static_keys:
            if len(key) >= 4 and (key in ck or (len(key) <= len(ck) + 4 and SequenceMatcher(None, key, ck, autojunk=False).ratio() >= 0.62)):
                return True
            if len(key) >= 6:
                for pos in range(0, len(key) - 4):
                    if key[pos : pos + 5] in ck:
                        # Only treat whole box as credit if >=45% of its chars match the banner
                        m_len = sum(b.size for b in SequenceMatcher(None, key, ck, autojunk=False).get_matching_blocks())
                        if m_len / max(1, len(key)) >= 0.45:
                            return True
                        break
        return False

    cleaned_frames: List[Tuple[float, str, float]] = []
    for t, boxes in frame_boxes:
        kept_boxes = []
        for box in boxes or ():
            score = float(box.get("score", 0.0) or 0.0)
            raw = _clean_ocr_text(box.get("text", ""))
            key = _norm_key(raw)
            if score < min_score or not key:
                continue
            if _matches_static_watermark(raw, key):
                continue
            # Single-character pure ASCII noise in subtitle band
            if len(key) == 1 and key.isascii() and not key.isdigit():
                continue
            kept_boxes.append((float(box.get("y", 0.5)), float(box.get("x", 0.5)), raw, score))
        if not kept_boxes:
            cleaned_frames.append((t, "", 0.0))
            continue
        kept_boxes.sort(key=lambda item: (round(item[0] * 10), item[1]))
        # Deduplicate identical boxes inside the same frame
        lines: List[str] = []
        scores: List[float] = []
        for _y, _x, txt, sc in kept_boxes:
            if lines and _norm_key(lines[-1]) == _norm_key(txt):
                continue
            lines.append(txt)
            scores.append(sc)
        joined = _clean_ocr_text(" ".join(lines))
        avg_score = sum(scores) / len(scores) if scores else 0.0
        cleaned_frames.append((t, joined, avg_score))
    return cleaned_frames


def clean_recurring_edge_watermarks(
    segs: List[Segment],
    *,
    static_banners: Sequence[str] = (),
) -> List[Segment]:
    """Strip semi-transparent logo/channel watermarks bleeding onto the left/right
    edges of short hardsub lines (e.g. 'Kamen Ri明白了面ライダーX酱' -> '明白了'),
    then re-merge newly identical adjacent cues."""
    if not segs:
        return []
    # Determine dominant subtitle script across all cues (ignoring obvious watermark tokens).
    zh_cues = sum(1 for s in segs if sum(1 for c in s.text if "\u4E00" <= c <= "\u9FFF") >= 4 and not re.search(r"[\u3040-\u309F]{2}", s.text))
    dominant_zh = zh_cues >= max(3, int(len(segs) * 0.45))

    # Mine recurring foreign-script / watermark tokens at the left/right edges across >=3 cues.
    left_counts: Counter = Counter()
    right_counts: Counter = Counter()
    banner_chunks: set[str] = set()
    banner_words: set[str] = set()
    for b in static_banners:
        bk = _norm_key(b)
        for n in range(2, min(10, len(bk) + 1)):
            for i in range(0, len(bk) - n + 1):
                banner_chunks.add(bk[i : i + n])
        for tok in re.split(r"[\s：:·\-/@]+", b):
            tk = _norm_key(tok)
            if len(tk) >= 2:
                banner_words.add(tk)

    def _is_banner_fragment(token: str) -> bool:
        tk = _norm_key(token)
        if not tk:
            return False
        if tk in banner_chunks:
            return True
        if len(tk) >= 3:
            for bw in banner_words:
                if len(bw) >= 3 and SequenceMatcher(None, tk, bw, autojunk=False).ratio() >= 0.68:
                    return True
            for b in static_banners:
                bk = _norm_key(b)
                if len(bk) >= 5 and len(tk) <= len(bk) + 4:
                    m_len = sum(m.size for m in SequenceMatcher(None, tk, bk, autojunk=False).get_matching_blocks())
                    if (m_len >= 3 and m_len / len(tk) >= 0.50) or (len(tk) <= 4 and m_len >= 2 and m_len / len(tk) >= 0.65):
                        return True
        return False

    for s in segs:
        txt = s.text.strip()
        m_l = re.match(r"^([A-Za-z][A-Za-z0-9\s\-_@.]{1,18})(?=[\u4E00-\u9FFF“\"《])", txt)
        if m_l:
            left_counts[m_l.group(1).strip().lower()[:4]] += 1
        m_r = re.search(r"([@\-]?[\u30A0-\u30FF\u4E00-\u9FFF]?[\u30A0-\u30FFー一A-Za-z0-9\-_@]{2,14}酱?)$", txt)
        if m_r and re.search(r"[\u30A0-\u30FF@]|酱$", m_r.group(1)):
            right_counts[m_r.group(1).strip()[-2:]] += 1

    recurring_ascii_prefixes = {k for k, v in left_counts.items() if v >= 3}

    cleaned: List[Segment] = []
    for s in segs:
        txt = s.text.strip()
        if not txt or _REPEAT_NOISE_RE.match(_norm_key(txt)):
            continue
        # Strip inline TV/credit watermarks
        if _WATERMARK_RE.search(txt):
            if len(re.findall(r"(?:编剧|监督|監督|特撮|制作|tv\s*asahi|東映|ADK|@)", txt, re.I)) >= 1:
                parts = [p.strip() for p in re.split(r"\s{2,}|\s+(?=@)|(?<=酱)\s+", txt) if p.strip()]
                if len(parts) <= 1 or all(_WATERMARK_RE.search(p) for p in parts):
                    rem = re.sub(r"^.*?[编剧监督監督：:]+[A-Za-z0-9\u4E00-\u9FFF]{1,8}\s+", "", txt)
                    rem = re.sub(r"\s*@[\w\-\u3040-\u30ff\u4e00-\u9fff]+.*$", "", rem).strip()
                    if not rem or _WATERMARK_RE.search(rem) or len(_norm_key(rem)) < 2:
                        continue
                    txt = rem

        if dominant_zh:
            # 1) Strip trailing @handle / Katakana watermark fragments (e.g. '面ライダーX酱', 'ダーX蜜', '仮面ライダー名', '反面ライダーX酱 MEGA')
            txt = re.sub(r"[\s\-]*@?[\u4E00-\u9FFF]{0,2}[\u30A0-\u30FFー一]{2,}[\sA-Za-z0-9\-_\u4E00-\u9FFF]{0,12}\s*$", "", txt)
            txt = re.sub(r"[\s\-]*@?(?:MY-TH)?\s*[-@]?[A-Za-z0-9]*[xX]\s*[酱蜜名客]\s*$", "", txt)
            txt = _EDGE_HANDLE_RE.sub("", txt)
            txt = re.sub(r"\s*@[A-Za-z0-9_\-\u3040-\u30ff\u4e00-\u9fff]+\s*$", "", txt)
            # 2) Strip recurring ASCII logo prefix bleeding onto left side of CJK text (e.g. 'Kamten Rider 多谢~', 'ten Ride小衣！')
            for _ in range(2):
                m_l = re.match(r"^([A-Za-z][A-Za-z0-9\s\-_@]{0,18}?)(?=[“\"《\u4E00-\u9FFF])", txt)
                if not m_l:
                    break
                pref = m_l.group(1).strip()
                if (
                    pref.lower()[:4] in recurring_ascii_prefixes
                    or len(pref) <= 2
                    or re.search(r"(?:kam\w*|rid\w*|my-?th|ten\s+rid)", pref, re.I)
                ):
                    txt = txt[m_l.end():].strip()
                else:
                    break
            # 3) Strip leading/trailing static banner tokens (including fuzzy OCR typos like '十五话纸', '荒川念久', '叶山康一良')
            if banner_chunks:
                if _is_banner_fragment(txt):
                    continue
                tokens = txt.split()
                while len(tokens) >= 2 and _is_banner_fragment(tokens[0]):
                    tokens.pop(0)
                while len(tokens) >= 2 and _is_banner_fragment(tokens[-1]):
                    tokens.pop()
                txt = " ".join(tokens).strip()
                # Re-strip ASCII logo exposed after removing a leading banner token (e.g. '叶山 Kamen Ric 怎么了？')
                m_l2 = re.match(r"^([A-Za-z][A-Za-z0-9\s\-_@]{0,18}?)(?=[“\"《\u4E00-\u9FFF])", txt)
                if m_l2 and (
                    m_l2.group(1).strip().lower()[:4] in recurring_ascii_prefixes
                    or re.search(r"(?:kam\w*|rid\w*|my-?th|ten\s+rid)", m_l2.group(1), re.I)
                ):
                    txt = txt[m_l2.end():].strip()
                if not txt or _is_banner_fragment(txt):
                    continue
            # 4) Drop short pure-ASCII / katakana-only watermark artifacts inside a Chinese hardsub track
            key = _norm_key(txt)
            has_han = any("\u4E00" <= c <= "\u9FFF" for c in txt)
            if not has_han:
                if len(key) <= 10 or re.search(r"kam\w*|rid\w*|my-?th|asahi|adk|[\u30A0-\u30FF]", txt, re.I):
                    continue
            # 5) Drop leftover single-char stray watermark ('面', '酱', '话', '督', '备')
            if key in {"面", "酱", "话", "制作", "监督", "编剧", "督", "备", "警"}:
                continue

        txt = _clean_ocr_text(txt)
        if not _norm_key(txt):
            continue
        # Merge adjacent cues that became identical after watermark stripping
        if (
            cleaned
            and (s.start - cleaned[-1].end) <= 0.85
            and _text_similarity(cleaned[-1].text, txt) >= 0.82
        ):
            best = txt if len(_norm_key(txt)) > len(_norm_key(cleaned[-1].text)) else cleaned[-1].text
            cleaned[-1] = Segment(
                index=cleaned[-1].index,
                start=cleaned[-1].start,
                end=max(cleaned[-1].end, s.end),
                text=best,
            )
        else:
            cleaned.append(Segment(index=len(cleaned) + 1, start=s.start, end=s.end, text=txt))
    return cleaned


def cluster_ocr_frames(
    frames: List[Tuple[float, str, float]],
    *,
    fps: float = 2.0,
    total_duration: Optional[float] = None,
    bridge_gap_s: float = 0.55,
) -> List[Segment]:
    """Merge consecutive similar OCR frames into non-overlapping SRT segments."""
    if not frames:
        return []
    step = 1.0 / max(0.5, float(fps))

    # Bridge single-frame OCR dropouts when the exact same line resumes immediately.
    filled = list(frames)
    for i in range(1, len(filled) - 1):
        t_cur, txt_cur, _ = filled[i]
        if txt_cur:
            continue
        t_prev, txt_prev, sc_prev = filled[i - 1]
        t_next, txt_next, sc_next = filled[i + 1]
        if (
            txt_prev
            and txt_next
            and (t_next - t_prev) <= bridge_gap_s + step + 1e-6
            and _text_similarity(txt_prev, txt_next) >= 0.85
        ):
            filled[i] = (t_cur, txt_prev, min(sc_prev, sc_next))

    clusters: List[dict] = []
    for t, txt, sc in filled:
        if not txt:
            continue
        if (
            clusters
            and (t - clusters[-1]["end"]) <= step * 1.6 + 1e-6
            and _text_similarity(clusters[-1]["anchor"], txt) >= 0.80
        ):
            cl = clusters[-1]
            cl["end"] = t
            cl["variants"].append((txt, sc))
            if len(_norm_key(txt)) > len(_norm_key(cl["anchor"])) and sc >= 0.82:
                cl["anchor"] = txt
        else:
            clusters.append(
                dict(start=t, end=t, anchor=txt, variants=[(txt, sc)])
            )

    segs: List[Segment] = []
    for cl in clusters:
        variants = cl["variants"]
        max_conf = max(sc for _, sc in variants)
        counts = Counter(txt for txt, _ in variants)
        # Prefer the most frequent high-confidence spelling (break ties by cleaner/longer text)
        best_text = max(
            counts.keys(),
            key=lambda txt: (
                counts[txt] + sum(sc for t0, sc in variants if t0 == txt) * 0.5,
                len(_norm_key(txt)),
            ),
        )
        alnum = _norm_key(best_text)
        if not alnum:
            continue
        # Drop brief 1-frame low-confidence flashes
        if len(variants) == 1 and max_conf < 0.80 and len(alnum) <= 2:
            continue
        start = max(0.0, float(cl["start"]))
        end = float(cl["end"]) + step
        if total_duration is not None and total_duration > 0:
            end = min(float(total_duration), end)
        if end <= start + 0.05:
            end = start + min(step, 0.35)
        segs.append(Segment(index=0, start=round(start, 3), end=round(end, 3), text=best_text))

    # Clamp overlaps cleanly while preserving minimum readable duration
    out: List[Segment] = []
    for seg in segs:
        if out and seg.start < out[-1].end:
            out[-1] = Segment(
                index=out[-1].index,
                start=out[-1].start,
                end=max(out[-1].start + 0.05, seg.start),
                text=out[-1].text,
            )
        if seg.end <= seg.start:
            continue
        out.append(Segment(index=len(out) + 1, start=seg.start, end=seg.end, text=seg.text))
    return out


def _probe_video_dims(video_path: str) -> Tuple[int, int, float]:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration",
            "-of", "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    data = json.loads(res.stdout or "{}")
    stream = (data.get("streams") or [{}])[0]
    w = int(stream.get("width") or 1280)
    h = int(stream.get("height") or 720)
    dur = float((data.get("format") or {}).get("duration") or 0.0)
    return w, h, dur


def _run_rapidocr_on_rgb(ocr_engine, rgb_frame) -> List[dict]:
    """Run RapidOCR on a numpy HxWx3 RGB frame and return normalized boxes."""
    h, w = rgb_frame.shape[:2]
    # RapidOCR accepts BGR numpy arrays directly
    bgr = rgb_frame[:, :, ::-1]
    res = ocr_engine(bgr)
    boxes_raw = getattr(res, "boxes", None)
    txts = getattr(res, "txts", None) or ()
    scores = getattr(res, "scores", None) or ()
    out: List[dict] = []
    for idx, (txt, sc) in enumerate(zip(txts, scores)):
        yc, xc = 0.5, 0.5
        if boxes_raw is not None and idx < len(boxes_raw):
            pts = boxes_raw[idx]
            try:
                ys = [float(p[1]) for p in pts]
                xs = [float(p[0]) for p in pts]
                yc = (sum(ys) / len(ys)) / max(1.0, float(h))
                xc = (sum(xs) / len(xs)) / max(1.0, float(w))
            except Exception:
                pass
        out.append(dict(text=str(txt or ""), score=float(sc or 0.0), y=round(yc, 4), x=round(xc, 4)))
    return out


def extract_hardsub_srt(
    video_path: str,
    *,
    audio_path: Optional[str] = None,
    video_offset: float = 0.0,
    duration: Optional[float] = None,
    fps: float = 1.5,
    y_start: float = 0.76,
    y_end: float = 0.99,
    diff_threshold: float = 0.012,
    heartbeat_s: float = 2.0,
    force: bool = False,
) -> Tuple[List[Segment], str]:
    """Extract hardcoded subtitles from the bottom strip of *video_path* via RapidOCR.

    Returns ``(segments, detected_language)`` and caches results in ``_tmp/hardsub_ocr_v1``.
    """
    import numpy as np
    from .ocr_runtime import create_ocr_engine
    try:
        import cv2
        cv2.setNumThreads(2)
    except Exception:
        pass

    if not video_path or not os.path.isfile(video_path):
        raise FileNotFoundError(f"Không tìm thấy file video để đọc phụ đề cứng: {video_path}")

    vpath = Path(video_path).resolve()
    vstat = vpath.stat()
    vid_w, vid_h, vid_dur = _probe_video_dims(str(vpath))
    if duration is None or duration <= 0:
        if audio_path and os.path.isfile(audio_path):
            duration = float(ffprobe_duration(audio_path) or 0.0)
        if not duration or duration <= 0:
            duration = max(0.1, vid_dur - float(video_offset or 0.0))
    duration = float(duration)
    video_offset = max(0.0, float(video_offset or 0.0))

    cache_root = (
        Path(audio_path).resolve().parent / "hardsub_ocr_v1"
        if audio_path
        else vpath.parent / "_tmp" / "hardsub_ocr_v1"
    )
    identity = dict(
        version=VERSION,
        video=str(vpath),
        size=vstat.st_size,
        mtime_ns=vstat.st_mtime_ns,
        offset=round(video_offset, 3),
        duration=round(duration, 3),
        fps=float(fps),
        y_start=float(y_start),
        y_end=float(y_end),
    )
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    cache_dir = cache_root / key
    cache_json = cache_dir / "hardsub.json"
    if cache_json.is_file() and not force:
        try:
            cached = json.loads(cache_json.read_text(encoding="utf-8"))
            if cached.get("identity") == identity and isinstance(cached.get("segments"), list):
                segs = [Segment(**row) for row in cached["segments"]]
                lang = str(cached.get("language") or _detect_ocr_language(segs))
                log(f"Phụ đề cứng (OCR): dùng lại {len(segs)} câu từ cache ({lang}).", "ok")
                speechmap.set_active(speechmap.SpeechMap([(s.start, s.end) for s in segs]))
                return segs, lang
        except Exception:
            pass

    t0 = time.monotonic()
    crop_y = max(0, min(vid_h - 32, int(round(vid_h * float(y_start)))))
    crop_h = max(32, min(vid_h - crop_y, int(round(vid_h * (float(y_end) - float(y_start))))))
    out_w = min(vid_w, 720)
    out_w = max(64, out_w - (out_w % 2))
    out_h = max(32, int(round(crop_h * (out_w / max(1, vid_w)))))
    out_h = max(32, out_h - (out_h % 2))

    log(
        f"Trích phụ đề cứng trên màn hình (Hardsub OCR · {fps:.1f} fps · dải đáy "
        f"{int(y_start*100)}–{int(y_end*100)}% · {duration/60:.1f} phút)…",
        "step",
    )

    vf = f"fps={fps},crop={vid_w}:{crop_h}:0:{crop_y},scale={out_w}:{out_h}"
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    if video_offset > 0:
        cmd += ["-ss", f"{video_offset:.3f}"]
    cmd += [
        "-i", str(vpath),
        "-t", f"{duration:.3f}",
        "-vf", vf,
        "-an", "-sn",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    frame_bytes = out_w * out_h * 3
    step = 1.0 / max(0.5, float(fps))
    workers = min(4, max(1, (os.cpu_count() or 2) // 2))
    tls = threading.local()

    setup_lock = threading.Lock()

    def _ocr_worker(rgb):
        raise_if_cancelled()
        eng = getattr(tls, "ocr", None)
        if eng is None:
            with setup_lock:
                eng = create_ocr_engine({
                    "Global.use_cls": False,
                    "Global.log_level": "error",
                    "Det.limit_side_len": 720,
                    "Det.limit_type": "max",
                    "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                    "EngineConfig.onnxruntime.inter_op_num_threads": 2,
                })
            tls.ocr = eng
        return _run_rapidocr_on_rgb(eng, rgb)

    frame_meta: List[Tuple[float, Optional[int]]] = []
    ocr_futures = []
    last_gray = None
    last_mask = None
    last_ocr_t = -999.0
    total_frames = 0
    ocr_runs = 0
    last_log_t = t0

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            assert proc.stdout is not None
            while True:
                raise_if_cancelled()
                buf = proc.stdout.read(frame_bytes)
                if not buf or len(buf) < frame_bytes:
                    break
                t = total_frames * step
                total_frames += 1
                rgb = np.frombuffer(buf, dtype=np.uint8).reshape((out_h, out_w, 3))
                gray = rgb[::2, ::2].mean(axis=2)
                # Compare bright foreground text mask (white/yellow hardsubs >= 185) so
                # moving dark/mid-tone video backgrounds do not re-trigger redundant OCR.
                mask = gray >= 185.0
                if last_mask is None:
                    changed = True
                else:
                    mask_diff = float(np.mean(mask != last_mask))
                    gray_diff = float(np.mean(np.abs(gray - last_gray)))
                    changed = (
                        mask_diff >= float(diff_threshold)
                        or gray_diff >= 16.0
                        or (t - last_ocr_t) >= float(heartbeat_s)
                    )
                if changed:
                    # Copy buffer before handing off to worker thread
                    fut = pool.submit(_ocr_worker, rgb.copy())
                    ocr_futures.append(fut)
                    frame_meta.append((t, len(ocr_futures) - 1))
                    last_gray = gray
                    last_mask = mask
                    last_ocr_t = t
                    ocr_runs += 1
                else:
                    frame_meta.append((t, None))
                now = time.monotonic()
                if now - last_log_t >= 10.0:
                    log(
                        f"Hardsub OCR: đọc khung {t/60:.1f}/{duration/60:.1f} phút "
                        f"({ocr_runs} khung đổi / {total_frames} khung)…",
                        "info",
                    )
                    last_log_t = now
            # Resolve all OCR results in order
            resolved_boxes = [fut.result() for fut in ocr_futures]
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    frame_boxes: List[Tuple[float, List[dict]]] = []
    last_boxes: List[dict] = []
    for t, ocr_idx in frame_meta:
        if ocr_idx is not None:
            last_boxes = resolved_boxes[ocr_idx]
        frame_boxes.append((t, last_boxes))

    cleaned_frames = filter_static_watermarks(frame_boxes)
    # Collect static banner strings for cross-cue edge-watermark stripping
    raw_counts: Counter = Counter()
    for _t, boxes in frame_boxes:
        for b in boxes or ():
            k = _clean_ocr_text(b.get("text", ""))
            if len(_norm_key(k)) >= 5:
                raw_counts[k] += 1
    static_banners = [k for k, v in raw_counts.items() if v >= max(8, int(len(frame_boxes) * 0.08))]
    segs = cluster_ocr_frames(cleaned_frames, fps=fps, total_duration=duration)
    segs = clean_recurring_edge_watermarks(segs, static_banners=static_banners)
    lang = _detect_ocr_language(segs)
    elapsed = time.monotonic() - t0

    cache_dir.mkdir(parents=True, exist_ok=True)
    atomic_json(
        cache_json,
        dict(
            identity=identity,
            language=lang,
            wall_s=round(elapsed, 2),
            total_frames=total_frames,
            ocr_frames=ocr_runs,
            segments=[dict(index=s.index, start=s.start, end=s.end, text=s.text) for s in segs],
        ),
    )
    atomic_srt(cache_dir / "hardsub.srt", segs)
    speechmap.set_active(speechmap.SpeechMap([(s.start, s.end) for s in segs]))
    if audio_path:
        from .screen_pack import ensure_complete
        ensure_complete(segs, list(segs), Path(audio_path).resolve().parent, review=[])

    log(
        f"Phụ đề cứng (OCR) xong trong {elapsed:.1f}s: {len(segs)} câu ({lang}) "
        f"· quét {ocr_runs}/{total_frames} khung (đã tự lọc watermark/credit cố định).",
        "ok",
    )
    return segs, lang
