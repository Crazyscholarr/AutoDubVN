"""Acoustic subtitle timing: pin every caption to the voice that speaks it.

Semantic TTS reads several display cues as one continuous clip. The earlier
mapper spread those cues over the clip by character count, which drifts by
hundreds of milliseconds whenever the voice pauses at a comma, reads a number
or slows down on long words. This module measures the clip itself instead:

1. ``voiced_intervals`` decodes the final (trimmed, tempo-adjusted) clip and
   returns the spans that actually contain speech.
2. ``align_cues_to_voice`` distributes the cues by spoken syllables over the
   *voiced* time only (pauses are excluded), then snaps every cue boundary to
   the real pause the voice makes between the two phrases.
3. ``anchor_time`` maps a character position inside a merged display clause
   back to the measured clock, so on-screen sentence splits (ASS hardsub) use
   the same acoustic boundaries rather than a second proportional guess.

Every function degrades gracefully: unreadable audio returns ``None`` and the
caller keeps its previous proportional timing.
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import threading
import wave
from collections import OrderedDict
from typing import List, Optional, Sequence, Tuple

Interval = Tuple[float, float]

# Analysis parameters. 10 ms hop / 20 ms window resolves syllable gaps while
# remaining cheap (a 10 s clip is ~1000 frames).
_HOP = 0.010
_WIN = 0.020
_SAMPLE_RATE = 16000
# Speech is "voiced" above max(absolute floor, robust peak + relative drop).
# -35 dB relative keeps soft Vietnamese fricatives (s, x, ph) inside words.
_FLOOR_DB = -50.0
_REL_DB = -35.0
_MIN_VOICED = 0.030       # drop clicks shorter than this
_BRIDGE_GAP = 0.080       # stop closures inside words are not pauses
_MIN_SNAP_PAUSE = 0.100   # a pause the ear perceives between phrases
_CHAIN_GAP = 0.300        # keep a caption up across shorter breaths
_MIN_CUE = 0.040

_CACHE_LIMIT = 512
_cache: "OrderedDict[tuple, Optional[List[Interval]]]" = OrderedDict()
_cache_lock = threading.Lock()


# --------------------------------------------------------------------------
# Audio decoding
# --------------------------------------------------------------------------

def _read_wav(path: str):
    import numpy as np

    with wave.open(path, "rb") as handle:
        width = handle.getsampwidth()
        channels = handle.getnchannels()
        rate = handle.getframerate()
        frames = handle.readframes(handle.getnframes())
    if width == 2:
        data = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 4:
        data = np.frombuffer(frames, dtype="<i4").astype(np.float32) / 2147483648.0
    elif width == 1:
        data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported WAV sample width {width}")
    if channels > 1:
        data = data[: len(data) - len(data) % channels].reshape(-1, channels).mean(axis=1)
    return data, rate


def _read_ffmpeg(path: str):
    import numpy as np

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
         "-ac", "1", "-ar", str(_SAMPLE_RATE), "-f", "s16le", "-"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=120, check=True, creationflags=flags)
    return np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768.0, _SAMPLE_RATE


def load_mono(path: str):
    """Return ``(samples, sample_rate)`` as mono float32, or raise."""
    if str(path).lower().endswith(".wav"):
        try:
            return _read_wav(path)
        except (wave.Error, ValueError, EOFError):
            pass  # float/extensible WAV: let PyAV / ffmpeg decode it
    from .audio_fast import decode_audio
    fast = decode_audio(path, sample_rate=_SAMPLE_RATE, mono=True)
    if fast is not None:
        return fast
    return _read_ffmpeg(path)


# --------------------------------------------------------------------------
# Voice activity
# --------------------------------------------------------------------------

def detect_voiced(samples, rate: int, *, floor_db: float = _FLOOR_DB,
                  rel_db: float = _REL_DB, min_voiced: float = _MIN_VOICED,
                  bridge_gap: float = _BRIDGE_GAP) -> List[Interval]:
    """Energy-based voiced spans (seconds) of an in-memory mono signal."""
    import numpy as np

    samples = np.asarray(samples, dtype=np.float32)
    if rate <= 0 or samples.size == 0:
        return []
    hop = max(1, int(round(rate * _HOP)))
    win = max(hop, int(round(rate * _WIN)))
    if samples.size < win:
        samples = np.pad(samples, (0, win - samples.size))
    count = 1 + (samples.size - win) // hop
    # Strided RMS without copying the whole frame matrix for long clips.
    squares = np.concatenate(([0.0], np.cumsum(samples.astype(np.float64) ** 2)))
    starts = np.arange(count) * hop
    energy = (squares[starts + win] - squares[starts]) / win
    db = 10.0 * np.log10(np.maximum(energy, 1e-12))
    loud = db[db > floor_db]
    if loud.size == 0:
        return []
    reference = float(np.percentile(loud, 95))
    threshold = max(floor_db, reference + rel_db)
    active = db > threshold

    spans: List[List[float]] = []
    index = 0
    while index < count:
        if not active[index]:
            index += 1
            continue
        stop = index
        while stop < count and active[stop]:
            stop += 1
        # Frame k covers [k*hop, k*hop+win); report the hop-centred extent.
        begin = index * hop / rate
        end = min(samples.size / rate, (stop - 1) * hop / rate + win / rate)
        if spans and begin - spans[-1][1] < bridge_gap:
            spans[-1][1] = end
        else:
            spans.append([begin, end])
        index = stop
    return [(round(a, 4), round(b, 4)) for a, b in spans if b - a >= min_voiced]


def voiced_intervals(path: Optional[str]) -> Optional[List[Interval]]:
    """Voiced spans of an audio file, cached by path/size/mtime.

    Returns ``None`` when the file is missing or cannot be decoded so callers
    can keep their previous timing instead of failing a long TTS run.
    """
    if not path:
        return None
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (os.path.abspath(path), stat.st_size, stat.st_mtime_ns)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        samples, rate = load_mono(path)
        result: Optional[List[Interval]] = detect_voiced(samples, rate)
    except Exception:  # decoding problems must never break dubbing
        result = None
    with _cache_lock:
        _cache[key] = result
        while len(_cache) > _CACHE_LIMIT:
            _cache.popitem(last=False)
    return result


# --------------------------------------------------------------------------
# Spoken weight
# --------------------------------------------------------------------------

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def speech_weight(text: str) -> float:
    """Relative spoken length of a caption (Vietnamese syllables, numbers read out)."""
    text = str(text or "")
    cjk = len(_CJK.findall(text))
    try:
        from pacing.budget import syllables
        count = syllables(_CJK.sub(" ", text))
    except Exception:
        count = len(re.findall(r"[^\W_]+", _CJK.sub(" ", text)))
    return float(max(1, count + cjk))


# --------------------------------------------------------------------------
# Cue alignment
# --------------------------------------------------------------------------

_PAUSE_END = re.compile(r"[,;:.!?…，、；：。！？]['\"”’)\]」』]*\s*$")


def _clip_intervals(voiced: Sequence[Interval], duration: float) -> List[Interval]:
    out = []
    for a, b in voiced:
        a, b = max(0.0, float(a)), min(duration, float(b))
        if b - a > 1e-4:
            out.append((a, b))
    return out


def _voiced_position(spans: Sequence[Interval], offset: float) -> float:
    """Clock time reached after ``offset`` seconds of voiced (non-pause) time."""
    for a, b in spans:
        length = b - a
        if offset <= length + 1e-9:
            return a + max(0.0, offset)
        offset -= length
    return spans[-1][1]


def _assign_pauses(targets: Sequence[float], tolerances: Sequence[float],
                   punctuated: Sequence[bool], pauses: Sequence[Interval],
                   min_pause: float = _MIN_SNAP_PAUSE) -> List[Optional[int]]:
    """Monotonic edge→pause assignment by dynamic programming.

    Each internal cue boundary may claim at most one pause, pauses are used
    once and in order. A boundary that matches nothing keeps its proportional
    target (cost 1). Punctuated boundaries and longer pauses are preferred
    because TTS engines reliably pause there; only punctuated boundaries may
    claim a pause shorter than ``min_pause``.
    """
    k, m = len(targets), len(pauses)
    if not k or not m:
        return [None] * k

    def cost(edge: int, pause: int) -> Optional[float]:
        a, b = pauses[pause]
        if b - a < min_pause and not punctuated[edge]:
            return None
        target = targets[edge]
        distance = 0.0 if a <= target <= b else min(abs(target - a), abs(target - b))
        ratio = distance / max(1e-3, tolerances[edge])
        if ratio > 1.0:
            return None
        value = ratio - 0.15 * min(1.0, (b - a) / 0.4)
        if punctuated[edge]:
            value -= 0.35
        return value

    inf = float("inf")
    # best[i][j]: minimal cost for the first i edges using only the first j pauses.
    best = [[inf] * (m + 1) for _ in range(k + 1)]
    move = [[0] * (m + 1) for _ in range(k + 1)]  # 0 skip pause, 1 skip edge, 2 match
    for j in range(m + 1):
        best[0][j] = 0.0
    for i in range(1, k + 1):
        best[i][0] = best[i - 1][0] + 1.0
        move[i][0] = 1
        for j in range(1, m + 1):
            choice, kind = best[i][j - 1], 0
            unmatched = best[i - 1][j] + 1.0
            if unmatched < choice:
                choice, kind = unmatched, 1
            c = cost(i - 1, j - 1)
            if c is not None and best[i - 1][j - 1] + c < choice:
                choice, kind = best[i - 1][j - 1] + c, 2
            best[i][j], move[i][j] = choice, kind
    result: List[Optional[int]] = [None] * k
    i, j = k, m
    while i > 0:
        kind = move[i][j]
        if kind == 2:
            result[i - 1] = j - 1
            i, j = i - 1, j - 1
        elif kind == 1 or j == 0:
            i -= 1
        else:
            j -= 1
    return result


def align_cues_to_voice(texts: Sequence[str], duration: float,
                        voiced: Optional[Sequence[Interval]], *,
                        chain_gap: float = _CHAIN_GAP,
                        min_pause: float = _MIN_SNAP_PAUSE) -> Optional[List[Interval]]:
    """Clip-relative ``(start, end)`` for each cue spoken inside one clip.

    ``duration`` is the measured clip length; ``voiced`` its voiced spans.
    Returns ``None`` when no usable speech was detected.
    """
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        return None
    if not texts or not math.isfinite(duration) or duration <= 0.01 or voiced is None:
        return None
    spans = _clip_intervals(voiced, duration)
    if not spans:
        return None
    onset, offset = spans[0][0], spans[-1][1]
    n = len(texts)
    if n == 1:
        return [(onset, max(onset + _MIN_CUE, offset))]

    weights = [speech_weight(text) for text in texts]
    total_weight = sum(weights)
    voiced_total = sum(b - a for a, b in spans)
    if voiced_total <= 1e-3:
        return None

    # Proportional targets measured along voiced time only.
    punctuated = [bool(_PAUSE_END.search(str(text or ""))) for text in texts[:-1]]
    targets, tolerances = [], []
    cumulative = 0.0
    for i in range(n - 1):
        cumulative += weights[i]
        targets.append(_voiced_position(spans, voiced_total * cumulative / total_weight))
        left = voiced_total * weights[i] / total_weight
        right = voiced_total * weights[i + 1] / total_weight
        if punctuated[i]:
            # TTS reliably pauses at punctuation; short interjections ("Ừ,")
            # are spoken slower than their syllable share, so search wider.
            tolerances.append(min(1.5, max(0.5, min(left, right) + 0.25)))
        else:
            tolerances.append(min(1.2, max(0.25, 0.6 * min(left, right))))
    pauses = [(a[1], b[0]) for a, b in zip(spans, spans[1:]) if b[0] - a[1] > 1e-3]
    assignment = _assign_pauses(targets, tolerances, punctuated, pauses, min_pause)

    ends: List[float] = []
    starts: List[float] = [onset]
    for target, pause in zip(targets, assignment):
        if pause is None:
            ends.append(target)
            starts.append(target)
        else:
            a, b = pauses[pause]
            ends.append(a)
            starts.append(b)
    ends.append(offset)

    # Enforce order and a minimum readable slice for every cue.
    for i in range(n):
        lower = starts[i - 1] + _MIN_CUE if i else 0.0
        starts[i] = max(starts[i], lower, ends[i - 1] if i else 0.0)
        ends[i] = max(ends[i], starts[i] + _MIN_CUE)
    # Minimum slices may push trailing cues past the voice: pull them back so
    # the last caption never outlives the clip.
    ceiling = min(duration, max(offset, onset + n * _MIN_CUE))
    upper = ceiling
    for i in range(n - 1, -1, -1):
        ends[i] = min(ends[i], upper)
        starts[i] = max(0.0, min(starts[i], ends[i] - _MIN_CUE))
        upper = starts[i]

    # Hold captions over short breaths so text does not flicker.
    for i in range(n - 1):
        if 0.0 <= starts[i + 1] - ends[i] < chain_gap:
            ends[i] = starts[i + 1]
    return [(round(s, 3), round(max(s + _MIN_CUE, e), 3)) for s, e in zip(starts, ends)]


# --------------------------------------------------------------------------
# Merged display clauses
# --------------------------------------------------------------------------

def build_anchors(members) -> List[Tuple[int, int, float, float]]:
    """Character spans of each member in the whitespace-normalised joined text.

    ``members`` yields ``(start, end, text)``. Positions match
    ``" ".join(" ".join(text.split()) for each member)``, the same
    normalisation the on-screen sentence splitter applies.
    """
    anchors = []
    position = 0
    for start, end, text in members:
        text = " ".join(str(text or "").split())
        anchors.append((position, position + len(text), float(start), float(end)))
        position += len(text) + 1
    return anchors


def anchor_time(anchors: Sequence[Tuple[int, int, float, float]], position: float,
                *, snap_chars: int = 3) -> Tuple[float, float]:
    """``(end_of_left, start_of_right)`` clock at a character boundary.

    Boundaries within ``snap_chars`` of a member edge resolve to that member's
    measured edges, so a sentence split between two cues uses the real pause.
    Inside a member the clock is interpolated linearly.
    """
    if not anchors:
        raise ValueError("anchors required")
    for index in range(len(anchors) - 1):
        _, left_end, _, left_clock = anchors[index]
        right_start, _, right_clock, _ = anchors[index + 1]
        if left_end - snap_chars <= position <= right_start + snap_chars:
            return left_clock, right_clock
    for c0, c1, t0, t1 in anchors:
        if c0 <= position <= c1:
            span = max(1, c1 - c0)
            clock = t0 + (t1 - t0) * (position - c0) / span
            return clock, clock
    if position < anchors[0][0]:
        return anchors[0][2], anchors[0][2]
    return anchors[-1][3], anchors[-1][3]
