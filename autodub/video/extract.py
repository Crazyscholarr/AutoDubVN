"""Tách audio từ video cho ASR."""
from __future__ import annotations

import os
import json
import time
import tempfile
from typing import Any, Dict, Optional, Tuple

from ..audio_source import retained_audio_source
from ..media_clock import probe_media_clocks
from ..utils import ffprobe_duration, log, run
from .common import (_audio_encode_args, _discard_partial, _pcm_mib,
                     audio_muxer_args, discard_stale_media_temps,
                     media_temp_path, preferred_asr_audio_path)

_EXTRACT_MIN_BYTES = 1024


def _probe_extracted_audio(path: str, sr: int) -> Tuple[float, bool]:
    """Read duration and mono format together; never decode the full audio."""
    try:
        probe = run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                     "-show_entries", "format=duration:stream=sample_rate,channels",
                     "-of", "json", path], check=False, timeout=60)
        data = json.loads(probe.stdout or "{}")
        streams = data.get("streams") or []
        duration_value = (data.get("format") or {}).get("duration")
        # Some older containers omit format duration in a selected-stream
        # query. Preserve the existing duration fallback for those inputs.
        duration = (ffprobe_duration(path) if duration_value in (None, "", "N/A")
                    else float(duration_value))
        valid_format = bool(streams
                            and int(streams[0].get("sample_rate") or 0) == int(sr)
                            and int(streams[0].get("channels") or 0) == 1)
        return duration, valid_format
    except InterruptedError:
        raise
    except Exception:
        return 0.0, False


def _extract_temp_is_valid(path: str, sr: int) -> bool:
    if not os.path.exists(path) or os.path.getsize(path) <= _EXTRACT_MIN_BYTES:
        return False
    try:
        duration, valid_format = _probe_extracted_audio(path, sr)
        return duration > 0 and valid_format
    except InterruptedError:
        raise
    except Exception:
        return False


def _commit_extracted_audio(temp_path: str, final_path: str, sr: int) -> None:
    if not _extract_temp_is_valid(temp_path, sr):
        _discard_partial(temp_path)
        raise RuntimeError(f"ASR extract temp invalid: {temp_path}")
    os.replace(temp_path, final_path)


def _run_extract_command(cmd_prefix, out_wav: str, sr: int):
    discard_stale_media_temps(out_wav)
    temp_path = media_temp_path(out_wav)
    if os.path.splitext(temp_path)[1].lower() != os.path.splitext(out_wav)[1].lower():
        raise RuntimeError(
            f"ASR extract temp lost media suffix: {temp_path} vs {out_wav}")
    _discard_partial(temp_path)
    # Muxer comes from the requested final type, not the temp name, so a
    # leftover .flac.partial-style bug cannot hide behind FFmpeg's guesser.
    cmd = list(cmd_prefix) + [*_audio_encode_args(out_wav), *audio_muxer_args(out_wav), temp_path]
    try:
        started = time.perf_counter()
        result = run(cmd, heartbeat_callback=lambda elapsed: log(
            f"Đang tách audio: FFmpeg đã chạy {elapsed:.0f}s "
            f"(tạo mono {sr} Hz).", "info"))
        encoded = time.perf_counter()
        _commit_extracted_audio(temp_path, out_wav, sr)
        log(f"Tách audio: xử lý FFmpeg {encoded-started:.2f}s · "
            f"xác thực định dạng {time.perf_counter()-encoded:.2f}s.", "info")
        return result
    except InterruptedError:
        _discard_partial(temp_path)
        raise
    except Exception:
        _discard_partial(temp_path)
        if os.path.exists(out_wav) and os.path.getsize(out_wav) <= _EXTRACT_MIN_BYTES:
            _discard_partial(out_wav)
        raise

def extract_audio(video: str, out_wav: str, sr: int = 16000,
                  loudnorm: bool = True, trim_start: float = 0.0,
                  trim_duration: Optional[float] = None) -> str:
    """Tách audio về mono 16kHz - chuẩn đầu vào cho ASR.

    loudnorm=True: chuẩn hoá âm lượng. Rất quan trọng vì audio quá nhỏ khiến VAD
    nằm sát ngưỡng quyết định và bỏ sót cả đoạn có tiếng nói.
    Nếu bản mono bị triệt tiêu (2 kênh ngược pha), tự lấy riêng kênh trái.
    """
    af = "loudnorm=I=-16:TP=-1.5:LRA=11" if loudnorm else None
    started = time.perf_counter()
    trim_start = max(0.0, float(trim_start or 0.0))
    trim_duration = (None if trim_duration is None
                     else max(0.01, float(trim_duration)))
    cmd = ["ffmpeg", "-y"]
    if trim_start > 0:
        cmd += ["-ss", f"{trim_start:.3f}"]
    if trim_duration is not None:
        cmd += ["-t", f"{trim_duration:.3f}"]
    cmd += ["-i", video, "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(sr)]
    # Measure the actual mono signal during extraction, avoiding another full
    # audio decode just to detect phase cancellation on long recordings.
    meter = f"aformat=sample_rates={int(sr)}:channel_layouts=mono,volumedetect"
    cmd += ["-af", f"{af},{meter}" if af else meter]
    parent = os.path.dirname(os.path.abspath(out_wav)) or "."
    os.makedirs(parent, exist_ok=True)
    extraction = _run_extract_command(cmd, out_wav, sr)

    # Kiểm tra bản mono có bị "câm" bất thường không
    try:
        import re as _re
        m = _re.search(r"mean_volume:\s*(-?[\d.]+) dB", extraction.stderr or "")
        if m and float(m.group(1)) < -60:
            log("Bản mono gần như im lặng (2 kênh có thể ngược pha) - "
                "thử lấy riêng kênh trái...", "warn")
            cmd2 = ["ffmpeg", "-y"]
            if trim_start > 0:
                cmd2 += ["-ss", f"{trim_start:.3f}"]
            if trim_duration is not None:
                cmd2 += ["-t", f"{trim_duration:.3f}"]
            cmd2 += ["-i", video, "-vn", "-ar", str(sr),
                     "-af", "pan=mono|c0=c0" + (f",{af}" if af else "")]
            _run_extract_command(cmd2, out_wav, sr)
    except InterruptedError:
        raise
    except Exception:
        if not os.path.exists(out_wav) or os.path.getsize(out_wav) <= _EXTRACT_MIN_BYTES:
            raise
        pass
    log(f"Audio extraction including mono validation: {time.perf_counter()-started:.2f}s "
        f"({os.path.splitext(out_wav)[1]}, {sr} Hz)", "info")
    return out_wav


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('true', '1', 'yes', 'on'):
        return True
    if text in ('false', '0', 'no', 'off', ''):
        return False
    return bool(value)


def _identity_value(key, value):
    if key == 'source':
        return os.path.normcase(os.path.abspath(str(value)))
    if key in ('size', 'sr', 'mtime_ns'):
        return int(value)
    if key == 'loudnorm':
        return _as_bool(value)
    if key == 'trim_start':
        return float(value or 0.0)
    if key == 'trim_duration':
        return None if value in (None, '') else float(value)
    return value


def _source_identity_matches(stored, identity, ignore=('mtime_ns', 'extracted_duration')):
    """Sidecar may grow extra keys. mtime is ignored: copy/AV scanners bump it."""
    if not isinstance(stored, dict):
        return False
    skipped = set(ignore or ())
    for key, value in identity.items():
        if key in skipped:
            continue
        try:
            left = _identity_value(key, stored.get(key))
            right = _identity_value(key, value)
        except (TypeError, ValueError, OSError):
            return False
        if left != right:
            return False
    return True


def _duration_reusable(audio_dur, video_dur, loudnorm, recorded=None):
    if not audio_dur or audio_dur <= 0:
        return False
    if recorded not in (None, ''):
        try:
            return abs(float(audio_dur) - float(recorded)) <= 0.5
        except (TypeError, ValueError):
            return False
    if video_dur is None or video_dur <= 0:
        return True
    lo = float(video_dur) - 0.5
    hi = float(video_dur) + (5.0 if loudnorm else 0.5)
    return lo <= float(audio_dur) <= hi


def _write_audio_sidecar(path: str, identity: Dict[str, Any],
                         extracted_duration: Optional[float] = None) -> None:
    """Lưu dấu nguồn atomic để tắt app giữa chừng vẫn có thể tách lại."""
    payload = dict(identity)
    if extracted_duration is not None:
        try:
            payload['extracted_duration'] = float(extracted_duration)
        except (TypeError, ValueError):
            pass
    descriptor, temporary = tempfile.mkstemp(
        prefix=os.path.basename(path) + '.', suffix='.tmp',
        dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(payload, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def _reuse_skip_detail(skip_reason: str, out_wav: str, metadata: str) -> str:
    """Phân biệt file chưa tồn tại với audio rỗng/hỏng cần phục hồi."""
    if skip_reason == 'missing_file':
        return f"chưa có audio: {out_wav}"
    if skip_reason not in ('empty_file', 'incomplete_audio', 'corrupt_audio', 'format'):
        return skip_reason
    exists = os.path.exists(out_wav)
    size = os.path.getsize(out_wav) if exists else 0
    sidecar = 'có sidecar' if os.path.exists(metadata) else 'không sidecar'
    return f"{skip_reason}: {out_wav} size={size} {sidecar}"


def ensure_audio(video: str, out_wav: str, sr: int = 16000,
                 loudnorm: bool = True, reuse_existing: bool = True,
                 trim_start: float = 0.0,
                 trim_duration: Optional[float] = None) -> str:
    """Tách audio nếu cần; dùng lại file đã tách khi cùng nguồn và cùng bộ lọc."""
    target_duration = None
    if trim_duration is not None:
        target_duration = max(0.01, float(trim_duration))
    else:
        try:
            clocks = probe_media_clocks(video)
            # So WAV với đồng hồ TIẾNG (ASR), không phải PTS hình — lệch 1%
            # hình/tiếng là bình thường và không phải lý do tách lại.
            target_duration = (
                float(clocks.get("audio_duration") or 0.0)
                or float(clocks.get("format_duration") or 0.0)
                or ffprobe_duration(video)
            )
        except InterruptedError:
            raise
        except Exception:
            target_duration = None
            try:
                target_duration = ffprobe_duration(video)
            except InterruptedError:
                raise
            except Exception:
                target_duration = None
    if target_duration:
        if trim_duration is None:
            target_duration = max(0.0, target_duration - max(0.0, float(trim_start or 0)))
        preferred = preferred_asr_audio_path(out_wav, target_duration, sr)
        if preferred != out_wav:
            log(
                f"Audio ASR dai (~{_pcm_mib(target_duration, sr):.0f} MiB neu WAV) "
                f"- luu {os.path.basename(preferred)} de tiet kiem o dia.",
                "info",
            )
            out_wav = preferred
    # Jobs created by a previous WAV/FLAC policy can already have valid audio.
    if reuse_existing and not os.path.exists(out_wav):
        stem, ext = os.path.splitext(out_wav)
        alternate = stem + ('.flac' if ext.lower() == '.wav' else '.wav')
        if ext.lower() in ('.wav', '.flac') and os.path.exists(alternate):
            out_wav = alternate
    stat = os.stat(video)
    identity = dict(source=os.path.normcase(os.path.abspath(video)), size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns, sr=sr, loudnorm=loudnorm,
                    trim_start=trim_start, trim_duration=trim_duration)
    metadata = out_wav + '.source.json'
    stored = None
    if os.path.exists(metadata):
        try:
            with open(metadata, encoding='utf-8') as stream:
                stored = json.load(stream)
        except (OSError, ValueError):
            stored = None
    skip_reason = None
    if not reuse_existing:
        skip_reason = 'reuse_disabled'
    elif not os.path.exists(out_wav):
        skip_reason = 'missing_file'
    elif os.path.getsize(out_wav) == 0:
        skip_reason = 'empty_file'
    elif os.path.getsize(out_wav) <= _EXTRACT_MIN_BYTES:
        skip_reason = 'incomplete_audio'
    elif stored is not None and not _source_identity_matches(stored, identity):
        skip_reason = 'source_identity'
    if skip_reason is None and reuse_existing:
        try:
            audio_dur, valid_format = _probe_extracted_audio(out_wav, sr)
        except InterruptedError:
            raise
        except Exception:
            audio_dur, valid_format = 0, False
        if audio_dur <= 0:
            skip_reason = 'corrupt_audio'
        elif not valid_format:
            skip_reason = 'format'
        else:
            # loudnorm + 16 kHz can finish a couple of seconds longer than the
            # container clock. Comparing that extract to the video then
            # re-extracts the same file and busts the ASR chunk ledger.
            recorded = stored.get('extracted_duration') if isinstance(stored, dict) else None
            video_dur = target_duration
            if not _duration_reusable(audio_dur, video_dur, loudnorm, recorded):
                skip_reason = 'duration'
            else:
                if stored is None or stored.get('extracted_duration') in (None, ''):
                    _write_audio_sidecar(metadata, identity, audio_dur)
                elif stored.get('mtime_ns') != identity.get('mtime_ns'):
                    _write_audio_sidecar(metadata, identity,
                                         stored.get('extracted_duration', audio_dur))
                log(f"Dùng lại audio đã tách: {out_wav}", "ok")
                return out_wav
    if skip_reason:
        kind = 'warn' if skip_reason in ('duration', 'source_identity', 'format',
                                         'empty_file', 'incomplete_audio', 'corrupt_audio') else 'info'
        log(f"Không dùng lại audio ({_reuse_skip_detail(skip_reason, out_wav, metadata)}) "
            f"- tách lại từ đầu.", kind)
        if skip_reason in ('empty_file', 'incomplete_audio', 'corrupt_audio', 'format'):
            _discard_partial(out_wav)
            _discard_partial(metadata)
    source = retained_audio_source(video) or video
    if source != video:
        source_duration = ffprobe_duration(source)
        if (source_duration <= 0 or (target_duration and trim_duration is None
                and abs(source_duration - (target_duration + max(0., float(trim_start or 0)))) > .5)):
            log("Luồng tiếng DASH đã giữ không khớp độ dài nguồn; tách từ video.", "warn")
            source = video
        else:
            log(f"Tách audio trực tiếp từ luồng DASH đã tải: {source}", "ok")
    result = extract_audio(source, out_wav, sr=sr, loudnorm=loudnorm,
                           trim_start=trim_start, trim_duration=trim_duration)
    extracted = None
    try:
        extracted = ffprobe_duration(result)
    except InterruptedError:
        raise
    except Exception:
        extracted = None
    _write_audio_sidecar(metadata, identity, extracted)
    return result
