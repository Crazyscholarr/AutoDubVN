"""Fast in-process audio utilities (PyAV + NumPy) for CPU-friendly execution.

Spawning thousands of ``ffmpeg``/``ffprobe`` processes on Windows is one of the
largest bottlenecks on CPU-only machines (90-170 s per long movie just to trim
and measure TTS clips). Using PyAV (in-process libavformat/libavcodec) + NumPy
eliminates process startup overhead while staying light on RAM and requiring no
GPU. Every function returns ``None`` when PyAV is unavailable or cannot decode
an input so callers fall back cleanly to the FFmpeg CLI.
"""
from __future__ import annotations

import math
import os
import wave
from typing import Optional, Tuple


def probe_duration(path: str) -> Optional[float]:
    """Read media duration (seconds) in-process, or None if unreadable."""
    if not path or not os.path.isfile(path):
        return None
    if str(path).lower().endswith(".wav"):
        try:
            with wave.open(path, "rb") as stream:
                rate = stream.getframerate()
                if rate > 0:
                    dur = stream.getnframes() / float(rate)
                    if math.isfinite(dur) and dur > 0:
                        return dur
        except (OSError, ValueError, wave.Error, EOFError):
            pass
    try:
        import av
    except ImportError:
        return None
    try:
        with av.open(path) as container:
            if container.duration and container.duration > 0:
                dur = float(container.duration) / float(av.time_base)
                if math.isfinite(dur) and dur > 0:
                    return dur
            for stream in container.streams:
                if stream.duration and stream.time_base:
                    dur = float(stream.duration * stream.time_base)
                    if math.isfinite(dur) and dur > 0:
                        return dur
    except Exception:
        return None
    return None


def decode_audio(path: str, sample_rate: Optional[int] = None,
                 mono: bool = True) -> Optional[Tuple["object", int]]:
    """Decode an audio/video file to float32 NumPy samples in-process.

    Returns ``(samples, rate)`` where ``samples`` has shape ``(N,)`` when
    ``mono=True`` or ``(C, N)`` when ``mono=False`` (values in ``[-1, 1]``).
    Returns ``None`` on any decode failure.
    """
    if not path or not os.path.isfile(path):
        return None
    try:
        import av
        import numpy as np
    except ImportError:
        return None
    try:
        with av.open(path) as container:
            audio_streams = [s for s in container.streams if s.type == "audio"]
            if not audio_streams:
                return None
            stream = audio_streams[0]
            target_rate = int(sample_rate) if sample_rate else (int(stream.rate) or 24000)
            target_layout = "mono" if mono else (stream.layout.name if stream.layout else "mono")
            resampler = av.audio.resampler.AudioResampler(
                format="fltp", layout=target_layout, rate=target_rate)
            chunks = []
            for frame in container.decode(stream):
                for resampled in resampler.resample(frame):
                    arr = resampled.to_ndarray()
                    if arr.size:
                        chunks.append(arr)
            # Flush resampler tail so short clips keep their final milliseconds.
            for resampled in resampler.resample(None):
                arr = resampled.to_ndarray()
                if arr.size:
                    chunks.append(arr)
            if not chunks:
                return None
            pcm = np.concatenate(chunks, axis=1).astype(np.float32, copy=False)
            if mono:
                return pcm[0], target_rate
            return pcm, target_rate
    except Exception:
        return None


def trim_silence_fast(in_path: str, out_path: str,
                      threshold_db: float = -45.0,
                      keep_pad: float = 0.06) -> Optional[str]:
    """In-process peak silence trim matching FFmpeg silenceremove semantics.

    Decodes ``in_path``, trims leading/trailing samples below ``threshold_db``
    while keeping ``keep_pad`` seconds of breath on each edge, and writes 16-bit
    PCM WAV atomically to ``out_path``. Returns ``None`` if PyAV cannot decode
    the input or if no audible samples exceed the threshold (caller falls back
    to FFmpeg or keeps the original clip).
    """
    if not out_path or not str(out_path).lower().endswith(".wav"):
        return None
    decoded = decode_audio(in_path, sample_rate=None, mono=False)
    if decoded is None:
        return None
    import numpy as np

    pcm, rate = decoded
    if pcm.ndim != 2 or pcm.shape[1] == 0 or rate <= 0:
        return None
    threshold = 10.0 ** (float(threshold_db) / 20.0)
    peak = np.max(np.abs(pcm), axis=0)
    active = np.flatnonzero(peak > threshold)
    if active.size == 0:
        return None
    pad = max(0, int(round(max(0.0, float(keep_pad)) * rate)))
    lo = max(0, int(active[0]) - pad)
    hi = min(pcm.shape[1], int(active[-1]) + 1 + pad)
    if hi - lo < max(1, int(rate * 0.01)):
        return None
    trimmed = pcm[:, lo:hi]
    channels = trimmed.shape[0]
    interleaved = np.clip(trimmed.T, -1.0, 1.0)
    pcm16 = (interleaved * 32767.0).astype("<i2")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = f"{out_path}.tmp.{os.getpid()}.wav"
    try:
        with wave.open(tmp, "wb") as handle:
            handle.setnchannels(channels)
            handle.setsampwidth(2)
            handle.setframerate(rate)
            handle.writeframes(pcm16.tobytes())
        if os.path.getsize(tmp) <= 512:
            os.remove(tmp)
            return None
        os.replace(tmp, out_path)
        return out_path
    except OSError:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return None
