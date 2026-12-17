"""Engine FPT.AI Vietnamese TTS (Ban Mai, Minh Quang, Lê Minh, Lan Nhi, ...).

FPT.AI là bộ giọng tiếng Việt nổi tiếng nhất trên các kênh Review phim & Đọc truyện
YouTube Việt Nam (đặc biệt giọng Ban Mai và Minh Quang), có gói miễn phí 50.000–100.000
ký tự/tháng tại https://console.fpt.ai/.
"""
from __future__ import annotations

import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional

from ..asr import is_speakable
from ..srt_utils import Segment
from ..utils import log
from .common import _clean_partial, _raise_if_cancelled

FPT_TTS_URL = "https://api.fpt.ai/hmi/tts/v5"
FPT_DEFAULT_VOICE = "banmai"

FPT_VOICES: List[Dict[str, str]] = [
    {"id": "banmai", "name": "Ban Mai (Nữ Bắc · Review phim quốc dân #1)", "gender": "nu"},
    {"id": "minhquang", "name": "Minh Quang (Nam Nam · Truyện ma / Đêm khuya)", "gender": "nam"},
    {"id": "leminh", "name": "Lê Minh (Nam Bắc · Phóng sự / Trinh thám / Bí ẩn)", "gender": "nam"},
    {"id": "lannhi", "name": "Lan Nhi (Nữ Nam · Tâm sự gia đình / Làng quê)", "gender": "nu"},
    {"id": "thuminh", "name": "Thu Minh (Nữ Bắc · Đọc truyện truyền cảm)", "gender": "nu"},
    {"id": "myan", "name": "Mỹ An (Nữ Trung · Truyện dân gian / Chuyện đời)", "gender": "nu"},
    {"id": "giahuy", "name": "Gia Huy (Nam Trung · Kể chuyện trầm ấm)", "gender": "nam"},
    {"id": "ngoclam", "name": "Ngọc Lam (Nữ Huế · Truyện cổ / Tâm sự)", "gender": "nu"},
    {"id": "linhsan", "name": "Linh San (Nữ Nam · Review trẻ trung)", "gender": "nu"},
]


def list_fpt_voices() -> List[Dict[str, str]]:
    return [dict(v) for v in FPT_VOICES]


def _fpt_speed(base_rate: str) -> str:
    """Map base_rate ('-10%' .. '+30%') to FPT.AI integer speed (-3 .. +3)."""
    raw = str(base_rate or "0").strip()
    if raw.endswith("%"):
        try:
            pct = float(raw[:-1].replace("+", "") or "0")
            val = max(-3, min(3, int(round(pct / 10.0))))
            return str(val)
        except ValueError:
            return "0"
    try:
        f = float(raw)
        if 0.5 <= f <= 2.0 and "." in raw:
            return str(max(-3, min(3, int(round((f - 1.0) * 10.0)))))
        return str(max(-3, min(3, int(round(f)))))
    except ValueError:
        return "0"


def _fpt_cache_key(text: str, voice: str, speed: str) -> str:
    return hashlib.md5(f"{text}\n{voice}\n{speed}".encode("utf-8")).hexdigest()[:12]


def _synth_one_fpt(
    text: str,
    voice: Optional[str],
    base_rate: str,
    out_path: str,
    api_key: str,
    *,
    max_retries: int = 2,
    timeout: float = 45.0,
    label: str = "1 dòng",
    cancel_event=None,
) -> bool:
    import requests

    api_key = str(api_key or "").strip()
    if not api_key:
        raise RuntimeError(
            "Chưa nhập FPT.AI API key. Vào Cài đặt → ♬ Giọng đọc để dán API key (miễn phí tại console.fpt.ai)."
        )
    voice = str(voice or FPT_DEFAULT_VOICE).strip() or FPT_DEFAULT_VOICE
    if voice not in {v["id"] for v in FPT_VOICES}:
        voice = FPT_DEFAULT_VOICE
    speed = _fpt_speed(base_rate)
    _raise_if_cancelled(cancel_event)

    if os.path.isfile(out_path) and os.path.getsize(out_path) > 512:
        return True

    last_err: Optional[Exception] = None
    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            _raise_if_cancelled(cancel_event)
            resp = requests.post(
                FPT_TTS_URL,
                headers={
                    "api-key": api_key,
                    "voice": voice,
                    "speed": speed,
                    "format": "mp3",
                },
                data=text.encode("utf-8"),
                timeout=timeout,
            )
            if resp.status_code in (401, 403):
                raise RuntimeError(f"FPT.AI API key không hợp lệ hoặc hết hạn mức (HTTP {resp.status_code}).")
            if resp.status_code >= 400:
                raise RuntimeError(f"FPT.AI HTTP {resp.status_code}: {resp.text[:200]}")
            payload = resp.json()
            if int(payload.get("error", 0) or 0) != 0:
                raise RuntimeError(f"FPT.AI lỗi: {payload.get('message') or payload}")
            async_url = str(payload.get("async") or "").strip()
            if not async_url:
                raise RuntimeError("FPT.AI không trả về URL audio.")

            # FPT.AI renders asynchronously; poll the returned MP3 URL until ready.
            deadline = time.monotonic() + min(45.0, float(timeout))
            while time.monotonic() < deadline:
                _raise_if_cancelled(cancel_event)
                dl = requests.get(async_url, timeout=20)
                if dl.status_code == 200 and len(dl.content) > 512:
                    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
                    with open(out_path, "wb") as f:
                        f.write(dl.content)
                    return True
                time.sleep(0.8)
            raise RuntimeError("FPT.AI timeout chờ file MP3 sẵn sàng.")
        except InterruptedError:
            _clean_partial(out_path)
            raise
        except Exception as exc:
            last_err = exc
            _clean_partial(out_path)
            if "API key" in str(exc):
                raise
            if attempt < max_retries:
                time.sleep(1.2)

    log(f"TTS (FPT.AI) lỗi {label}: {last_err}", "warn")
    return False


def _synth_all_fpt(
    segments: List[Segment],
    workdir: str,
    base_rate: str,
    concurrency: int = 3,
    max_retries: int = 2,
    fpt_options: Optional[dict] = None,
    cancel_event=None,
) -> List[Optional[str]]:
    opts = dict(fpt_options or {})
    api_key = str(opts.get("api_key") or os.environ.get("FPT_TTS_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError(
            "Chưa cấu hình FPT.AI API key. Mở Cài đặt → ♬ Giọng đọc để dán key FPT.AI."
        )
    speed = _fpt_speed(base_rate)
    workers = max(1, min(4, int(opts.get("concurrency", concurrency) or 3)))
    paths: List[Optional[str]] = [None] * len(segments)
    todo = [(i, s) for i, s in enumerate(segments) if is_speakable(s.text)]
    if not todo:
        return paths

    log(f"FPT.AI TTS: tạo {len(todo)} đoạn giọng ({workers} luồng, speed={speed})...", "step")

    def _one(i: int, seg: Segment) -> Optional[str]:
        voice = str(seg.voice or opts.get("voice") or FPT_DEFAULT_VOICE).split("|", 1)[0]
        key = _fpt_cache_key(seg.text, voice, speed)
        out = os.path.join(workdir, f"fpt_{i:05d}_{key}.mp3")
        ok = _synth_one_fpt(
            seg.text,
            voice,
            base_rate,
            out,
            api_key,
            max_retries=max_retries,
            label=f"dòng {seg.index}",
            cancel_event=cancel_event,
        )
        return out if ok else None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_one, i, s): i for i, s in todo}
        for fut in as_completed(futs):
            paths[futs[fut]] = fut.result()
    return paths
