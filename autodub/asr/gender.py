"""Gán nhãn giọng nam/nữ cho từng câu thoại bằng cao độ (F0) — nhẹ, không cần model.

Dùng để lồng tiếng nhiều giọng: câu của nhân vật nam đọc bằng giọng nam, nhân
vật nữ đọc bằng giọng nữ. Không cần pyannote/HuggingFace token; chạy CPU vài
giây cho cả bộ phim.

Thuật toán:
1. Mỗi câu: chia khung 32 ms (bước 16 ms), bỏ khung im lặng, tự tương quan
   (FFT) tìm chu kỳ 70–400 Hz; giữ khung có độ tuần hoàn rõ.
2. F0 trung vị của câu -> nam (< ngưỡng) / nữ (>= ngưỡng).
3. Làm mượt: các mảnh nối cùng một câu nói (khoảng nghỉ ngắn, câu trước chưa
   kết thúc) dùng chung nhãn theo đa số thời lượng.
4. Câu không đo được cao độ lấy nhãn câu gần nhất.
5. Nếu một giới chiếm >= ``narrator_share`` thời lượng lời (phim review /
   một người kể) -> dùng một nhãn cho cả video, tránh đổi giọng lung tung.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np

MALE, FEMALE = "male", "female"
_SENTENCE_END = re.compile(r"[.!?。！？…]\s*[\"”’'）)」』]*\s*$")


def _frame_pitches(samples: np.ndarray, sr: int, fmin: float = 70.0, fmax: float = 400.0) -> np.ndarray:
    """F0 (Hz) của các khung tuần hoàn rõ trong một đoạn audio mono."""
    frame, hop = int(0.032 * sr), int(0.016 * sr)
    if samples.size < frame:
        return np.empty(0)
    count = 1 + (samples.size - frame) // hop
    idx = np.arange(frame)[None, :] + hop * np.arange(count)[:, None]
    frames = samples[idx].astype(np.float32)
    frames -= frames.mean(axis=1, keepdims=True)
    energy = np.sqrt((frames ** 2).mean(axis=1))
    loud = energy > max(1e-4, 0.25 * float(np.percentile(energy, 90)))
    frames = frames[loud]
    if not len(frames):
        return np.empty(0)
    frames *= np.hanning(frame)[None, :].astype(np.float32)
    n = 1 << int(np.ceil(np.log2(2 * frame)))
    spec = np.fft.rfft(frames, n=n, axis=1)
    ac = np.fft.irfft(spec * np.conj(spec), n=n, axis=1)[:, :frame]
    zero = ac[:, :1]
    zero[zero <= 0] = 1e-9
    ac = ac / zero
    lo, hi = int(sr / fmax), min(frame - 1, int(sr / fmin))
    band = ac[:, lo:hi]
    lag = band.argmax(axis=1) + lo
    peak = band.max(axis=1)
    # Octave guard: autocorrelation often peaks at twice the true period,
    # which turns a female voice into a fake "male" one. Prefer the half
    # period whenever it is almost as periodic.
    rows = np.arange(len(lag))
    for divisor in (2, 3):
        cand = np.round(lag / divisor).astype(int)
        ok = cand >= lo
        if not ok.any():
            continue
        cand_val = np.where(ok, ac[rows, np.clip(cand, 0, frame - 1)], -1.0)
        better = ok & (cand_val >= 0.85 * peak)
        lag = np.where(better, cand, lag)
        peak = np.where(better, cand_val, peak)
    voiced = peak >= 0.45
    return (sr / lag[voiced]).astype(np.float32)


def cue_pitch(samples: np.ndarray, sr: int, start: float, end: float) -> Optional[float]:
    a, b = max(0, int(start * sr)), min(samples.size, int(end * sr))
    if b - a < int(0.12 * sr):
        return None
    f0 = _frame_pitches(samples[a:b], sr)
    if f0.size < 4:
        return None
    return float(np.median(f0))


def tag_segments_gender(segments: Sequence, samples: np.ndarray, sr: int, *,
                        threshold_hz: float = 165.0, narrator_share: float = 0.88,
                        join_gap: float = 0.6, write: bool = True) -> Dict:
    """Nhãn 'male' | 'female' cho mọi câu (stats['labels']); write=True ghi seg.speaker."""
    segs = list(segments)
    if not segs:
        return dict(labeled=0, male=0, female=0, mode="empty")
    pitches = [cue_pitch(samples, sr, float(s.start), float(s.end)) for s in segs]
    raw = [None if p is None else (MALE if p < threshold_hz else FEMALE) for p in pitches]

    # Gom mảnh nối cùng một lượt nói và bầu theo thời lượng.
    groups: List[List[int]] = []
    for i, s in enumerate(segs):
        if groups:
            prev = segs[groups[-1][-1]]
            text = str(getattr(prev, "source_text", "") or getattr(prev, "text", "") or "")
            if float(s.start) - float(prev.end) <= join_gap and not _SENTENCE_END.search(text):
                groups[-1].append(i)
                continue
        groups.append([i])
    labels: List[Optional[str]] = [None] * len(segs)
    for group in groups:
        votes = {MALE: 0.0, FEMALE: 0.0}
        for i in group:
            if raw[i]:
                votes[raw[i]] += max(0.05, float(segs[i].end) - float(segs[i].start))
        if votes[MALE] or votes[FEMALE]:
            winner = MALE if votes[MALE] > votes[FEMALE] else FEMALE
            for i in group:
                labels[i] = winner

    # Câu không đo được: lấy nhãn câu gần nhất theo thời gian.
    known = [i for i, v in enumerate(labels) if v]
    if not known:
        if write:
            for s in segs:
                s.speaker = None
        return dict(labeled=0, male=0, female=0, mode="unknown", labels=[None] * len(segs))
    for i, v in enumerate(labels):
        if v is None:
            nearest = min(known, key=lambda k: abs(float(segs[k].start) - float(segs[i].start)))
            labels[i] = labels[nearest]

    # A lone short cue whose close neighbours on both sides agree is far more
    # likely a pitch misreading than a one-line cameo; avoid voice flicker.
    for i in range(1, len(segs) - 1):
        a, b = labels[i - 1], labels[i + 1]
        if (a == b and labels[i] != a
                and float(segs[i].end) - float(segs[i].start) < 1.2
                and float(segs[i].start) - float(segs[i - 1].end) < 1.5
                and float(segs[i + 1].start) - float(segs[i].end) < 1.5):
            labels[i] = a

    dur = {MALE: 0.0, FEMALE: 0.0}
    for s, v in zip(segs, labels):
        dur[v] += max(0.0, float(s.end) - float(s.start))
    total = dur[MALE] + dur[FEMALE]
    dominant = MALE if dur[MALE] >= dur[FEMALE] else FEMALE
    mode = "multi"
    if total > 0 and dur[dominant] / total >= narrator_share:
        labels = [dominant] * len(segs)
        mode = "single"
    if write:
        for s, v in zip(segs, labels):
            s.speaker = v
    measured = [p for p in pitches if p is not None]
    return dict(labeled=len(segs), male=labels.count(MALE), female=labels.count(FEMALE),
                mode=mode, dominant=dominant, labels=labels,
                male_share=round(dur[MALE] / total, 3) if total else 0.0,
                measured=len(measured),
                median_hz=round(float(np.median(measured)), 1) if measured else None)


def _prefer_clean_vocals(audio_path: Optional[str]) -> Optional[str]:
    """Use sibling Demucs vocals_16k.flac when present for cleaner F0 pitch measurement."""
    if not audio_path:
        return None
    try:
        p = Path(audio_path)
        if p.name.lower() == "vocals_16k.flac":
            return str(p)
        vocals = p.resolve().parent / "vocals_16k.flac"
        if vocals.is_file() and vocals.stat().st_size > 1024:
            return str(vocals)
    except OSError:
        pass
    return str(audio_path)


def mark_speaker_turns_samples(
    tokens: Sequence,
    samples: np.ndarray,
    sr: int,
    *,
    min_pause_s: float = 0.16,
    min_turn_s: float = 0.22,
    min_hz_delta: float = 45.0,
    min_ratio: float = 1.35,
    threshold_hz: float = 165.0,
) -> int:
    """Detect acoustic speaker changes across token pauses and set hard_boundary=True.

    Prevents screen_pack.pack() from merging back-and-forth utterances from two
    different speakers (e.g. male question followed quickly by female reply) into
    a single subtitle cue.
    """
    items = list(tokens or [])
    if len(items) < 2 or samples.size == 0 or sr <= 0:
        return 0

    runs: List[List[int]] = [[0]]
    boundary_meta: List[tuple] = []  # (gap_s, punctuated) between runs[k-1] and runs[k]
    for i in range(1, len(items)):
        prev = items[i - 1]
        cur = items[i]
        gap = float(cur.start) - float(prev.end)
        prev_txt = str(getattr(prev, "text", "") or "")
        punct = bool(_SENTENCE_END.search(prev_txt))
        if gap >= min_pause_s or punct or getattr(cur, "hard_boundary", False):
            boundary_meta.append((gap, punct))
            runs.append([i])
        else:
            runs[-1].append(i)

    if len(runs) < 2:
        return 0

    run_pitches: List[Optional[float]] = []
    for run in runs:
        t0 = float(items[run[0]].start)
        t1 = float(items[run[-1]].end)
        if t1 - t0 < min_turn_s:
            run_pitches.append(None)
        else:
            run_pitches.append(cue_pitch(samples, sr, t0, t1))

    marked = 0
    for k in range(1, len(runs)):
        p_prev = run_pitches[k - 1]
        p_cur = run_pitches[k]
        if p_prev is None or p_cur is None:
            continue
        lo, hi = min(p_prev, p_cur), max(p_prev, p_cur)
        delta = hi - lo
        ratio = hi / max(1.0, lo)
        opposite_gender = (p_prev < threshold_hz) != (p_cur < threshold_hz)
        gap, punct = boundary_meta[k - 1]
        if punct or gap >= 0.25:
            switched = (opposite_gender and delta >= min_hz_delta) or (
                ratio >= min_ratio and delta >= 60.0
            )
        else:
            # Tight unpunctuated micro-pause: require a stronger acoustic jump so
            # single-speaker expressive pitch inflection is never over-split.
            switched = (opposite_gender and delta >= max(55.0, min_hz_delta + 10.0)) or (
                ratio >= max(1.45, min_ratio + 0.10) and delta >= 75.0
            )
        if switched:
            head = items[runs[k][0]]
            if not getattr(head, "hard_boundary", False):
                head.hard_boundary = True
                marked += 1
    return marked


def mark_speaker_turns(tokens: Sequence, audio_path: str, **kwargs) -> int:
    """File-backed wrapper for mark_speaker_turns_samples() (prefers clean vocals)."""
    resolved = _prefer_clean_vocals(audio_path)
    if not resolved or not os.path.exists(resolved):
        return 0
    samples, sr = _read_mono(resolved)
    return mark_speaker_turns_samples(tokens, samples, sr, **kwargs)


def _read_mono(audio_path: str):
    import soundfile as sf
    samples, sr = sf.read(audio_path, dtype="float32", always_2d=False)
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    return samples, int(sr)


def tag_audio_file(segments: Sequence, audio_path: str, **kwargs) -> Dict:
    resolved = _prefer_clean_vocals(audio_path) or audio_path
    samples, sr = _read_mono(resolved)
    return tag_segments_gender(segments, samples, sr, **kwargs)


# The TTS step only needs the source-language audio to choose voices. Keeping
# it as process state (like the speech map) means labels never enter the
# translation/pacing data or their cache signatures.
_ACTIVE = {"path": None, "cache": None, "labels": {}}


def set_active_audio(path: Optional[str]) -> None:
    _ACTIVE["path"] = path if path else None
    _ACTIVE["cache"] = None
    _ACTIVE["labels"] = {}


def labels_for(segments: Sequence) -> Optional[Dict]:
    """Gender labels for the given clocks from the active audio, or None.

    The full timeline decides each unit's voice once. Later single-unit calls
    (rewrite measurements, repairs) reuse that decision so a candidate is
    measured with exactly the voice the final build will use.
    """
    raw_path = _ACTIVE.get("path")
    path = _prefer_clean_vocals(raw_path) if raw_path else None
    if not path or not os.path.exists(path):
        return None
    if _ACTIVE.get("cache") is None or _ACTIVE["cache"][0] != path:
        _ACTIVE["cache"] = (path, _read_mono(path))
        _ACTIVE["labels"] = {}
    samples, sr = _ACTIVE["cache"][1]
    memory = _ACTIVE.setdefault("labels", {})
    segs = list(segments)

    def key(s):
        return (round(float(s.start), 2), round(float(s.end), 2))

    if len(segs) >= 5 or not memory:
        stats = tag_segments_gender(segs, samples, sr, write=False)
        if len(segs) >= 5:
            memory.update({key(s): v for s, v in zip(segs, stats["labels"]) if v})
        return stats
    labels = []
    for s in segs:
        v = memory.get(key(s))
        if v is None:
            mid = (float(s.start) + float(s.end)) / 2
            nearest = min(memory, key=lambda k: abs((k[0] + k[1]) / 2 - mid))
            v = memory[nearest]
        labels.append(v)
    return dict(labels=labels, mode="memory", male=labels.count(MALE), female=labels.count(FEMALE))
