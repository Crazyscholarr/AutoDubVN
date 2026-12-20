"""Tách giọng gốc khỏi nhạc nền bằng Hybrid Demucs có sẵn trong torchaudio.

Kết quả là track "nền" (nhạc + tiếng động, không còn lời thoại gốc) để trộn
dưới giọng Việt — không còn nghe lẫn tiếng Trung/Anh/Nhật phía dưới.

- Không cần cài thêm thư viện: dùng ``torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS``
  (trọng số tải một lần vào cache torch).
- Chạy GPU nếu có (RTX 3060: nhanh hơn thời gian thực hàng chục lần); máy không
  có GPU vẫn chạy CPU nhưng chậm hơn, nên mặc định chỉ bật khi có CUDA.
- Cache theo dấu vân tay file nguồn: chạy lại không tách lại.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from typing import Optional

from .utils import log, raise_if_cancelled

_SR = 44100
_LOCK = threading.Lock()


def _fingerprint(path: str) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|hdemucs-v1"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def background_path_for(tmp_dir: str) -> str:
    return os.path.join(tmp_dir, "background_novocals.flac")


def vocals_path_for(tmp_dir: str) -> str:
    return os.path.join(tmp_dir, "vocals_16k.flac")


def cached_background(source: str, tmp_dir: str) -> Optional[str]:
    out = background_path_for(tmp_dir)
    meta = out + ".json"
    try:
        if (os.path.getsize(out) > 1024 and
                json.load(open(meta, encoding="utf-8")).get("fingerprint") == _fingerprint(source)):
            return out
    except (OSError, ValueError):
        pass
    return None


def cached_vocals(source: str, tmp_dir: str) -> Optional[str]:
    out = vocals_path_for(tmp_dir)
    meta = out + ".json"
    try:
        if (os.path.getsize(out) > 1024 and
                json.load(open(meta, encoding="utf-8")).get("fingerprint") == _fingerprint(source)):
            return out
    except (OSError, ValueError):
        pass
    return None


def _decode(source: str):
    import numpy as np
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", source, "-vn", "-ac", "2", "-ar", str(_SR),
           "-f", "f32le", "pipe:1"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T.copy()


def separate_background(source: str, tmp_dir: str, device: Optional[str] = None,
                        segment_s: float = 10.0, overlap_s: float = 0.1,
                        save_vocals: bool = True,
                        save_background: bool = True) -> Optional[str]:
    """Trả đường dẫn track nền không lời (FLAC 44.1 kHz stereo) hoặc None nếu lỗi.

    Khi ``save_vocals=True`` (mặc định), đồng thời lưu luôn ``vocals_16k.flac``
    (16 kHz mono giọng nói sạch) từ cùng một lượt Demucs để ASR và phân biệt
    người nói dùng lại mà không tốn thêm lần tách nào.
    """
    hit = cached_background(source, tmp_dir) if save_background else None
    vhit = cached_vocals(source, tmp_dir) if save_vocals else None
    if (not save_background or hit) and (not save_vocals or vhit):
        log("Dùng lại nhạc nền & giọng sạch đã tách (cache).", "ok")
        return hit or vhit
    with _LOCK:
        hit = cached_background(source, tmp_dir) if save_background else None
        vhit = cached_vocals(source, tmp_dir) if save_vocals else None
        if (not save_background or hit) and (not save_vocals or vhit):
            return hit or vhit
        import numpy as np
        import soundfile as sf
        import torch
        import torchaudio
        started = time.monotonic()
        dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        bundle = torchaudio.pipelines.HDEMUCS_HIGH_MUSDB_PLUS
        model = bundle.get_model().to(dev).eval()
        sources = list(model.sources)
        vocal_idx = sources.index("vocals")
        mix = _decode(source)
        total = mix.shape[1]
        ref = mix.mean(0)
        mean, std = float(ref.mean()), float(ref.std()) or 1.0
        wav = torch.from_numpy((mix - mean) / std)
        seg = int(segment_s * _SR)
        ov = int(overlap_s * _SR)
        out = np.zeros_like(mix)
        voc_out = np.zeros(total, dtype=np.float32) if save_vocals else None
        fade_in = torch.linspace(0, 1, ov) if ov else None
        start = 0
        dtype = torch.float32  # fp16 measured slower on RTX 3060 and no quality gain
        with torch.inference_mode():
            while start < total:
                raise_if_cancelled()
                end = min(total, start + seg + ov)
                chunk = wav[:, start:end]
                pad = 0
                if chunk.shape[1] < seg + ov:
                    pad = seg + ov - chunk.shape[1]
                    chunk = torch.nn.functional.pad(chunk, (0, pad))
                est = model(chunk.unsqueeze(0).to(dev, dtype))[0].float().cpu()
                if pad:
                    est = est[..., :est.shape[-1] - pad]
                voc = est[vocal_idx]
                bg = est.sum(0) - voc
                n = bg.shape[-1]
                if ov and start > 0:
                    bg[:, :ov] *= fade_in
                    if voc_out is not None:
                        voc[:, :ov] *= fade_in
                if ov and end < total:
                    bg[:, n - ov:] *= (1 - fade_in)
                    if voc_out is not None:
                        voc[:, n - ov:] *= (1 - fade_in)
                out[:, start:start + n] += bg.numpy()
                if voc_out is not None:
                    voc_out[start:start + n] += voc.mean(0).numpy()
                start += seg
        out = out * std + 0.0
        del model
        if dev == "cuda":
            torch.cuda.empty_cache()
        os.makedirs(tmp_dir, exist_ok=True)
        fp = _fingerprint(source)
        dst = None
        if save_background:
            dst = background_path_for(tmp_dir)
            tmp = dst + ".partial.flac"
            sf.write(tmp, np.clip(out.T, -1.0, 1.0), _SR, format="FLAC")
            os.replace(tmp, dst)
            with open(dst + ".json", "w", encoding="utf-8") as fh:
                json.dump({"fingerprint": fp, "model": "HDEMUCS_HIGH_MUSDB_PLUS",
                           "seconds": total / _SR}, fh)
        vdst = None
        if voc_out is not None:
            voc_scaled = np.clip(voc_out * std, -1.0, 1.0)
            voc_16k = torchaudio.functional.resample(
                torch.from_numpy(voc_scaled).unsqueeze(0), _SR, 16000
            ).squeeze(0).numpy()
            vdst = vocals_path_for(tmp_dir)
            vtmp = vdst + ".partial.flac"
            sf.write(vtmp, np.clip(voc_16k, -1.0, 1.0), 16000, format="FLAC")
            os.replace(vtmp, vdst)
            with open(vdst + ".json", "w", encoding="utf-8") as fh:
                json.dump({"fingerprint": fp, "model": "HDEMUCS_HIGH_MUSDB_PLUS",
                           "seconds": len(voc_16k) / 16000.0, "sample_rate": 16000}, fh)
        took = time.monotonic() - started
        log(f"Đã tách giọng nói sạch & nhạc nền: {total / _SR / 60:.1f} phút audio trong {took:.0f}s ({dev}).", "ok")
        return dst or vdst


def separate_vocals_16k(
    source: str,
    tmp_dir: str,
    device: Optional[str] = None,
    *,
    save_background: bool = True,
) -> Optional[str]:
    """Trả đường dẫn giọng nói sạch 16 kHz mono (FLAC) tách bằng Demucs, hoặc None nếu lỗi.

    Khi ``save_background=True`` (mặc định), đồng thời cache ``background_novocals.flac``
    cho bước render nên không tốn thêm lần tách.
    """
    hit = cached_vocals(source, tmp_dir)
    if hit:
        log("Dùng lại giọng nói sạch đã tách (Demucs cache).", "ok")
        return hit
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    try:
        separate_background(
            source, tmp_dir, device=device,
            save_vocals=True, save_background=save_background,
        )
        return cached_vocals(source, tmp_dir)
    except InterruptedError:
        raise
    except Exception as exc:
        log(f"Chưa tách được giọng sạch trước ASR ({str(exc)[:160]}); dùng âm thanh gốc.", "warn")
        return None


class BackgroundJob:
    """Chạy tách nhạc nền song song với các bước dịch/TTS (dùng mạng, GPU rảnh)."""

    def __init__(self, source: str, tmp_dir: str):
        self.source, self.tmp_dir = source, tmp_dir
        self.result: Optional[str] = cached_background(source, tmp_dir)
        self.error: Optional[str] = None
        self._thread = None
        # Unit tests drive the whole pipeline with fake media; never load the
        # 300 MB separation model in the background there.
        if self.result is None and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._thread = threading.Thread(target=self._run, daemon=True, name="bg-separation")
            self._thread.start()

    def _run(self):
        try:
            self.result = separate_background(self.source, self.tmp_dir)
        except InterruptedError:
            self.error = "cancelled"
        except Exception as exc:  # noqa: BLE001 - optional enhancement must never break a dub
            self.error = str(exc)[:300]

    def wait(self, timeout: Optional[float] = None) -> Optional[str]:
        if self._thread is not None:
            self._thread.join(timeout)
        if self.error and self.error != "cancelled":
            log(f"Chưa tách được nhạc nền ({self.error}); giữ cách trộn tiếng gốc cũ.", "warn")
        return self.result


_JOBS: dict = {}
_JOBS_LOCK = threading.Lock()


def start_job(source: str, tmp_dir: str) -> BackgroundJob:
    """Start (or reuse) the background separation for one source/tmp_dir."""
    key = (os.path.abspath(source), os.path.abspath(tmp_dir))
    with _JOBS_LOCK:
        job = _JOBS.get(key)
        if job is None or (job.error and job.error != "cancelled"):
            job = BackgroundJob(source, tmp_dir)
            _JOBS[key] = job
        return job


def wait_background(source: str, tmp_dir: str, timeout: Optional[float] = 900) -> Optional[str]:
    """Separated background for render: cached file, a running job's result, or None."""
    hit = cached_background(source, tmp_dir)
    if hit:
        return hit
    with _JOBS_LOCK:
        job = _JOBS.get((os.path.abspath(source), os.path.abspath(tmp_dir)))
    return job.wait(timeout) if job is not None else None
