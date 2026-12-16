"""Lightweight, CPU-friendly media utilities (no GPU or heavy ML models required).

Inspired by LosslessCut (stream-copy trim/merge/mute), Auto-Editor (in-process
silence cutting via PyAV+NumPy), PySceneDetect (fast FFmpeg scene-cut splitter)
and Vitool (everyday extract/compress helpers).
"""
from __future__ import annotations

import math
import os
import re
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .audio_fast import decode_audio, probe_duration
from .utils import (
    ffprobe_audio_codec,
    ffprobe_duration,
    ffprobe_fps,
    ffprobe_video_codec,
    ffprobe_video_size,
    has_nvenc,
    nvenc_encode_args,
    raise_if_cancelled,
    run,
)
from .video.common import media_temp_path, _discard_partial

_AUDIO_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus"}


def _duration_of(path: str) -> float:
    dur = probe_duration(path)
    if dur is not None and dur > 0:
        return dur
    return float(ffprobe_duration(path) or 0.0)


def _video_encode_args(crf: int = 21, use_gpu: bool = False,
                       fps: Optional[float] = None,
                       width: Optional[int] = None,
                       height: Optional[int] = None) -> List[str]:
    if use_gpu and has_nvenc():
        return nvenc_encode_args(crf, fps=fps, width=width, height=height)
    return ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-crf", str(int(crf))]


def trim_video_lossless(source: str, out_path: str, start: float = 0.0,
                        end: Optional[float] = None,
                        accurate: bool = False,
                        use_gpu: bool = False) -> str:
    """Trim [start, end] from a video/audio file.

    Default ``accurate=False`` uses LosslessCut-style stream copy (instant,
    zero quality loss, negligible CPU). ``accurate=True`` re-encodes at the cut
    points for frame-exact boundaries.
    """
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Không thấy file nguồn: {source}")
    start = max(0.0, float(start or 0.0))
    total = _duration_of(source)
    if end is not None:
        end = float(end)
        if not math.isfinite(end) or end <= start + 0.05:
            raise ValueError("Mốc kết thúc phải lớn hơn mốc bắt đầu.")
        if total > 0:
            end = min(end, total)
    dur = (end - start) if end is not None else None
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = media_temp_path(out_path)
    try:
        raise_if_cancelled()
        cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin"]
        if not accurate:
            if start > 0:
                cmd += ["-ss", f"{start:.3f}"]
            cmd += ["-i", source]
            if dur is not None:
                cmd += ["-t", f"{dur:.3f}"]
            cmd += ["-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
                    "-avoid_negative_ts", "make_zero"]
        else:
            if start > 0:
                cmd += ["-ss", f"{start:.3f}"]
            cmd += ["-i", source]
            if dur is not None:
                cmd += ["-t", f"{dur:.3f}"]
            vw, vh = ffprobe_video_size(source)
            vargs = _video_encode_args(20, use_gpu=use_gpu, fps=ffprobe_fps(source), width=vw, height=vh)
            cmd += ["-map", "0:v:0?", "-map", "0:a:0?", *vargs,
                    "-c:a", "aac", "-aac_coder", "fast", "-b:a", "192k"]
        if str(out_path).lower().endswith(".mp4"):
            cmd += ["-movflags", "+faststart"]
        cmd.append(tmp)
        run(cmd, check=True, quiet=True)
        os.replace(tmp, out_path)
        return out_path
    finally:
        _discard_partial(tmp)


_PTS_TIME_RE = re.compile(r"pts_time:([\d.]+)")


def detect_scene_cuts(source: str, threshold: float = 0.35,
                      min_scene_seconds: float = 2.5) -> List[Tuple[float, float]]:
    """Detect visual scene boundaries using FFmpeg's lightweight scene filter.

    Downscales frames to 320px wide before scoring so CPU-only machines scan
    long videos quickly without any ML weights or GPU.
    """
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Không thấy file video: {source}")
    duration = _duration_of(source)
    if duration <= 0:
        raise RuntimeError("Không đọc được thời lượng video.")
    threshold = max(0.08, min(0.95, float(threshold)))
    min_scene = max(0.5, float(min_scene_seconds))

    raise_if_cancelled()
    vf = f"scale=320:-2,select='gt(scene,{threshold:.3f})',showinfo"
    res = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", source,
               "-an", "-vf", vf, "-fps_mode", "vfr", "-f", "null", "-"],
              check=False, quiet=True, timeout=max(300, int(duration * 2)))
    raw_cuts = []
    for match in _PTS_TIME_RE.finditer(res.stderr or ""):
        try:
            t = float(match.group(1))
            if 0.0 < t < duration:
                raw_cuts.append(t)
        except ValueError:
            continue
    raw_cuts.sort()

    # Merge tiny flicker cuts shorter than min_scene_seconds.
    cuts = [0.0]
    for t in raw_cuts:
        if t - cuts[-1] >= min_scene and duration - t >= min_scene * 0.6:
            cuts.append(round(t, 3))
    cuts.append(round(duration, 3))
    return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1) if cuts[i + 1] - cuts[i] >= 0.5]


def split_by_scenes(source: str, out_dir: str, threshold: float = 0.35,
                    min_scene_seconds: float = 3.0, max_clips: int = 80,
                    progress: Optional[Callable[[int, int, str], None]] = None,
                    filename_prefix: str = "") -> List[str]:
    """Split a video cleanly at detected scene transitions using stream copy."""
    scenes = detect_scene_cuts(source, threshold=threshold,
                               min_scene_seconds=min_scene_seconds)
    if max_clips and len(scenes) > int(max_clips):
        # Coalesce adjacent short scenes until within max_clips.
        scenes = _coalesce_spans(scenes, int(max_clips))
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w.-]+", "_", Path(source).stem, flags=re.UNICODE).strip("._") or "video"
    safe_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(filename_prefix or ""))
    out: List[str] = []
    total = len(scenes)
    for idx, (start, end) in enumerate(scenes, 1):
        raise_if_cancelled()
        clip_path = os.path.join(out_dir, f"{safe_prefix}{stem}_scene_{idx:03d}.mp4")
        trim_video_lossless(source, clip_path, start=start, end=end, accurate=False)
        out.append(os.path.abspath(clip_path))
        if progress:
            progress(idx, total, f"Cảnh {idx}/{total} ({start:.1f}s–{end:.1f}s)")
    return out


def _coalesce_spans(spans: Sequence[Tuple[float, float]], limit: int) -> List[Tuple[float, float]]:
    items = [list(s) for s in spans]
    while len(items) > max(1, limit):
        # Merge the shortest span with its shorter neighbor.
        idx = min(range(len(items)), key=lambda i: items[i][1] - items[i][0])
        if idx == 0:
            items[1][0] = items[0][0]
            items.pop(0)
        elif idx == len(items) - 1:
            items[-2][1] = items[-1][1]
            items.pop()
        else:
            left_len = items[idx - 1][1] - items[idx - 1][0]
            right_len = items[idx + 1][1] - items[idx + 1][0]
            if left_len <= right_len:
                items[idx - 1][1] = items[idx][1]
            else:
                items[idx + 1][0] = items[idx][0]
            items.pop(idx)
    return [(round(a, 3), round(b, 3)) for a, b in items]


def detect_speech_segments(source: str, threshold_db: float = -36.0,
                           min_silence: float = 0.65,
                           margin: float = 0.15) -> List[Tuple[float, float]]:
    """Auto-Editor-style speech/activity detector (pure CPU, PyAV + NumPy).

    Returns merged ``(start, end)`` intervals to keep, padded by ``margin`` on
    both sides so spoken words are never clipped.
    """
    import numpy as np

    decoded = decode_audio(source, sample_rate=16000, mono=True)
    if decoded is None:
        raise RuntimeError(f"Không giải mã được âm thanh của file: {source}")
    samples, rate = decoded
    total_dur = samples.size / float(rate)
    if total_dur <= 0.05:
        return []

    hop = max(1, int(round(rate * 0.02)))  # 20 ms frames
    n_frames = max(1, samples.size // hop)
    trimmed = samples[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(trimmed.astype(np.float64) ** 2, axis=1) + 1e-12)
    db = 20.0 * np.log10(rms)
    active = db > float(threshold_db)

    raw: List[List[float]] = []
    idx = 0
    while idx < n_frames:
        if not active[idx]:
            idx += 1
            continue
        stop = idx
        while stop < n_frames and active[stop]:
            stop += 1
        a = max(0.0, idx * hop / float(rate) - margin)
        b = min(total_dur, stop * hop / float(rate) + margin)
        if raw and a - raw[-1][1] <= max(0.0, float(min_silence)):
            raw[-1][1] = max(raw[-1][1], b)
        else:
            raw.append([a, b])
        idx = stop
    return [(round(a, 3), round(b, 3)) for a, b in raw if b - a >= 0.08]


def remove_silence_video(source: str, out_path: str,
                         threshold_db: float = -36.0,
                         min_silence: float = 0.65,
                         margin: float = 0.15,
                         use_gpu: bool = False) -> Dict:
    """Cut silent dead-air gaps from a video or audio file (Auto-Editor style)."""
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Không thấy file nguồn: {source}")
    orig_dur = _duration_of(source)
    kept = detect_speech_segments(source, threshold_db=threshold_db,
                                  min_silence=min_silence, margin=margin)
    if not kept:
        raise RuntimeError("Không tìm thấy đoạn có tiếng nào vượt ngưỡng (thử hạ ngưỡng dB xuống -42 hoặc -48 dB).")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    audio_only = os.path.splitext(source)[1].lower() in _AUDIO_EXTS or not ffprobe_video_codec(source)[0]

    # Cap huge filtergraphs by splitting into chunks if a long video has >80 cuts.
    tmp = media_temp_path(out_path)
    try:
        raise_if_cancelled()
        if len(kept) <= 70:
            _render_kept_spans(source, tmp, kept, audio_only=audio_only, use_gpu=use_gpu)
        else:
            with tempfile.TemporaryDirectory(prefix="_nosil_", dir=os.path.dirname(os.path.abspath(out_path)) or ".") as td:
                parts = []
                ext = os.path.splitext(out_path)[1] or (".mp3" if audio_only else ".mp4")
                for bi in range(0, len(kept), 60):
                    raise_if_cancelled()
                    part = os.path.join(td, f"part_{bi // 60:03d}{ext}")
                    _render_kept_spans(source, part, kept[bi:bi + 60], audio_only=audio_only, use_gpu=use_gpu)
                    parts.append(part)
                merge_videos(parts, tmp, use_gpu=use_gpu)
        os.replace(tmp, out_path)
    finally:
        _discard_partial(tmp)
    new_dur = _duration_of(out_path)
    return {
        "path": os.path.abspath(out_path),
        "original_duration": round(orig_dur, 2),
        "new_duration": round(new_dur, 2),
        "saved_seconds": round(max(0.0, orig_dur - new_dur), 2),
        "segments_kept": len(kept),
    }


def _render_kept_spans(source: str, out_path: str, spans: Sequence[Tuple[float, float]],
                       audio_only: bool, use_gpu: bool) -> None:
    chains, concat_in = [], []
    for i, (a, b) in enumerate(spans):
        if not audio_only:
            chains.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
            concat_in.append(f"[v{i}]")
        chains.append(f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
        concat_in.append(f"[a{i}]")
    if audio_only:
        chains.append(f"{''.join(concat_in)}concat=n={len(spans)}:v=0:a=1[aout]")
        cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-i", source,
               "-filter_complex", ";".join(chains), "-map", "[aout]"]
        if str(out_path).lower().endswith(".mp3"):
            cmd += ["-c:a", "libmp3lame", "-b:a", "192k"]
        elif str(out_path).lower().endswith(".wav"):
            cmd += ["-c:a", "pcm_s16le"]
        else:
            cmd += ["-c:a", "aac", "-aac_coder", "fast", "-b:a", "192k"]
        cmd.append(out_path)
    else:
        chains.append(f"{''.join(concat_in)}concat=n={len(spans)}:v=1:a=1[vout][aout]")
        vw, vh = ffprobe_video_size(source)
        vargs = _video_encode_args(21, use_gpu=use_gpu, fps=ffprobe_fps(source), width=vw, height=vh)
        cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-i", source,
               "-filter_complex", ";".join(chains), "-map", "[vout]", "-map", "[aout]",
               *vargs, "-c:a", "aac", "-aac_coder", "fast", "-b:a", "192k",
               "-movflags", "+faststart", out_path]
    run(cmd, check=True, quiet=True)


def _streams_compatible_for_copy(paths: Sequence[str]) -> bool:
    sigs = set()
    for p in paths:
        vcodec, pix = ffprobe_video_codec(p)
        vw, vh = ffprobe_video_size(p)
        acodec = ffprobe_audio_codec(p)
        sigs.add((vcodec, pix, vw, vh, acodec))
    return len(sigs) == 1


def merge_videos(paths: Sequence[str], out_path: str,
                 use_gpu: bool = False) -> str:
    """Concatenate multiple videos/audio files cleanly.

    Uses instant lossless stream-copy when all inputs share codec & resolution;
    otherwise normalizes automatically to the first input's dimensions so mixed
    clips merge reliably without broken timestamps.
    """
    files = [os.path.abspath(p) for p in paths if p and os.path.isfile(p)]
    if len(files) < 2:
        raise ValueError("Cần ít nhất 2 file để nối.")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = media_temp_path(out_path)
    list_path = tmp + ".concat.txt"
    try:
        raise_if_cancelled()
        with open(list_path, "w", encoding="utf-8") as fh:
            for p in files:
                safe = p.replace("\\", "/").replace("'", "'\\''")
                fh.write(f"file '{safe}'\n")
        if _streams_compatible_for_copy(files):
            try:
                cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin",
                       "-f", "concat", "-safe", "0", "-i", list_path, "-c", "copy"]
                if str(out_path).lower().endswith(".mp4"):
                    cmd += ["-movflags", "+faststart"]
                cmd.append(tmp)
                run(cmd, check=True, quiet=True)
                os.replace(tmp, out_path)
                return out_path
            except InterruptedError:
                raise
            except Exception:
                _discard_partial(tmp)

        # Fallback: safe normalized concat for mixed codecs / resolutions.
        target_w, target_h = ffprobe_video_size(files[0])
        target_w = target_w or 1920
        target_h = target_h or 1080
        has_any_audio = any(bool(ffprobe_audio_codec(p)) for p in files)
        inputs, chains, labels = [], [], []
        for i, p in enumerate(files):
            inputs += ["-i", p]
            chains.append(
                f"[{i}:v]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p[v{i}]"
            )
            labels.append(f"[v{i}]")
            if has_any_audio:
                if ffprobe_audio_codec(p):
                    chains.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]")
                else:
                    dur = max(0.1, _duration_of(p))
                    chains.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={dur:.3f}[a{i}]")
                labels.append(f"[a{i}]")
        if has_any_audio:
            chains.append(f"{''.join(labels)}concat=n={len(files)}:v=1:a=1[vout][aout]")
            maps = ["-map", "[vout]", "-map", "[aout]", "-c:a", "aac", "-aac_coder", "fast", "-b:a", "192k"]
        else:
            chains.append(f"{''.join(labels)}concat=n={len(files)}:v=1:a=0[vout]")
            maps = ["-map", "[vout]"]
        vargs = _video_encode_args(21, use_gpu=use_gpu, fps=30.0, width=target_w, height=target_h)
        run(["ffmpeg", "-y", "-hide_banner", "-nostdin", *inputs,
             "-filter_complex", ";".join(chains), *maps, *vargs,
             "-movflags", "+faststart", tmp], check=True, quiet=True)
        os.replace(tmp, out_path)
        return out_path
    finally:
        _discard_partial(tmp)
        try:
            if os.path.exists(list_path):
                os.remove(list_path)
        except OSError:
            pass


def extract_audio(source: str, out_path: str, fmt: str = "mp3",
                  bitrate: str = "192k") -> str:
    """Extract the audio track cleanly to mp3 / m4a / wav / flac."""
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Không thấy file nguồn: {source}")
    fmt = (fmt or "mp3").strip().lower().lstrip(".")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = media_temp_path(out_path)
    try:
        raise_if_cancelled()
        cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-i", source, "-vn"]
        if fmt == "mp3":
            cmd += ["-c:a", "libmp3lame", "-b:a", bitrate]
        elif fmt == "wav":
            cmd += ["-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
        elif fmt == "flac":
            cmd += ["-c:a", "flac"]
        elif fmt == "m4a":
            if ffprobe_audio_codec(source) == "aac":
                cmd += ["-c:a", "copy"]
            else:
                cmd += ["-c:a", "aac", "-aac_coder", "fast", "-b:a", bitrate]
        else:
            raise ValueError(f"Định dạng âm thanh không hỗ trợ: {fmt}")
        cmd.append(tmp)
        run(cmd, check=True, quiet=True)
        os.replace(tmp, out_path)
        return out_path
    finally:
        _discard_partial(tmp)


def mute_video_lossless(source: str, out_path: str) -> str:
    """Strip audio track without re-encoding video (instant silent B-roll)."""
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Không thấy file nguồn: {source}")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = media_temp_path(out_path)
    try:
        raise_if_cancelled()
        cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-i", source,
               "-c:v", "copy", "-an"]
        if str(out_path).lower().endswith(".mp4"):
            cmd += ["-movflags", "+faststart"]
        cmd.append(tmp)
        run(cmd, check=True, quiet=True)
        os.replace(tmp, out_path)
        return out_path
    finally:
        _discard_partial(tmp)


def compress_video(source: str, out_path: str, max_height: int = 720,
                   crf: int = 23, use_gpu: bool = False) -> str:
    """Normalize/compress any video to universally playable H.264 MP4."""
    if not os.path.isfile(source):
        raise FileNotFoundError(f"Không thấy file nguồn: {source}")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    vw, vh = ffprobe_video_size(source)
    vf = []
    if max_height and vh and vh > int(max_height):
        vf.append(f"scale=-2:{int(max_height)}")
    elif (vw and vw % 2) or (vh and vh % 2):
        vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    vargs = _video_encode_args(int(crf), use_gpu=use_gpu, fps=ffprobe_fps(source), width=vw, height=vh)
    tmp = media_temp_path(out_path)
    try:
        raise_if_cancelled()
        cmd = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-i", source]
        if vf:
            cmd += ["-vf", ",".join(vf)]
        cmd += [*vargs, "-c:a", "aac", "-aac_coder", "fast", "-b:a", "128k",
                "-movflags", "+faststart", tmp]
        run(cmd, check=True, quiet=True)
        os.replace(tmp, out_path)
        return out_path
    finally:
        _discard_partial(tmp)
