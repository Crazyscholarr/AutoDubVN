"""Engine ElevenLabs Multilingual v2 / Flash v2.5 TTS (Pro Storytelling & Voice Cloning).

Được các kênh YouTube kể chuyện ma / hoạt hình chuyên nghiệp dùng nhờ ngữ điệu có hơi thở,
nhấn nhá cảm xúc tự nhiên và hỗ trợ mọi Voice ID tiếng Việt / giọng nhân bản (My Voices).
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

ELEVENLABS_BASE_URL = "https://api.elevenlabs.io/v1"
ELEVENLABS_DEFAULT_MODEL = "eleven_multilingual_v2"
ELEVENLABS_DEFAULT_VOICE = "pNInz6obpgDQGcFmaJgB"  # Adam — Deep Narrator

# Curated built-in multilingual voices that read Vietnamese smoothly with eleven_multilingual_v2
ELEVENLABS_DEFAULT_VOICES: List[Dict[str, str]] = [
    {"id": "pNInz6obpgDQGcFmaJgB", "name": "Adam · Nam trầm kể chuyện ma / phim (Multilingual)", "gender": "nam"},
    {"id": "onwK4e9ZLuTAKqWW03F9", "name": "Daniel · Nam trầm ấm, đĩnh đạc kể chuyện", "gender": "nam"},
    {"id": "nPczCjzI2devNBz1zQrb", "name": "Brian · Nam sâu lắng, đọc sách / tâm linh", "gender": "nam"},
    {"id": "ErXwobaYiN019PkySvjV", "name": "Antoni · Nam tự nhiên, review phim / đời thường", "gender": "nam"},
    {"id": "EXAVITQu4vr4xnSDxMaL", "name": "Sarah · Nữ ấm áp, kể chuyện đêm khuya", "gender": "nu"},
    {"id": "21m00Tcm4TlvDq8ikWAM", "name": "Rachel · Nữ rõ ràng, review phim / thuyết minh", "gender": "nu"},
    {"id": "XB0fDUnXU5powFXDhCwa", "name": "Charlotte · Nữ sắc sảo, drama / trinh thám", "gender": "nu"},
    {"id": "XrExE9yKIg1WjnnlVkGX", "name": "Matilda · Nữ truyền cảm, tâm sự gia đình", "gender": "nu"},
]


def list_elevenlabs_voices(api_key: str = "", custom_voice_id: str = "") -> List[Dict[str, str]]:
    """Return user's ElevenLabs voices (including Vietnamese Library/Cloned voices) + curated defaults."""
    out: List[Dict[str, str]] = []
    seen = set()
    custom = str(custom_voice_id or "").strip()
    if custom:
        out.append({"id": custom, "name": f"★ Voice ID tuỳ chỉnh ({custom[:16]})", "gender": "khac"})
        seen.add(custom)

    key = str(api_key or os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if key:
        try:
            import requests

            resp = requests.get(
                f"{ELEVENLABS_BASE_URL}/voices",
                headers={"xi-api-key": key},
                timeout=12,
            )
            if resp.ok:
                for item in resp.json().get("voices") or []:
                    vid = str(item.get("voice_id") or "").strip()
                    if not vid or vid in seen:
                        continue
                    seen.add(vid)
                    name = str(item.get("name") or vid).strip()
                    cat = str(item.get("category") or "").strip()
                    tag = " · Clone/Thư viện" if cat in {"cloned", "professional", "generated"} else ""
                    labels = item.get("labels") if isinstance(item.get("labels"), dict) else {}
                    gender = "nu" if str(labels.get("gender") or "").lower() == "female" else (
                        "nam" if str(labels.get("gender") or "").lower() == "male" else "khac"
                    )
                    out.append({"id": vid, "name": f"{name}{tag}", "gender": gender})
        except Exception as exc:
            log(f"Không nạp được danh sách giọng ElevenLabs từ API ({str(exc)[:100]}); dùng danh sách sẵn.", "warn")

    for v in ELEVENLABS_DEFAULT_VOICES:
        if v["id"] not in seen:
            seen.add(v["id"])
            out.append(dict(v))
    return out


def _elevenlabs_speed(base_rate: str) -> float:
    raw = str(base_rate or "+0%").strip()
    if raw.endswith("%"):
        try:
            pct = float(raw[:-1].replace("+", "") or "0")
            return round(max(0.7, min(1.2, 1.0 + pct / 100.0)), 2)
        except ValueError:
            return 1.0
    try:
        return round(max(0.7, min(1.2, float(raw))), 2)
    except ValueError:
        return 1.0


def _synth_one_elevenlabs(
    text: str,
    voice_id: Optional[str],
    base_rate: str,
    out_path: str,
    api_key: str,
    *,
    model_id: str = ELEVENLABS_DEFAULT_MODEL,
    stability: float = 0.42,
    similarity_boost: float = 0.78,
    max_retries: int = 2,
    timeout: float = 60.0,
    label: str = "1 dòng",
    cancel_event=None,
) -> bool:
    import requests

    api_key = str(api_key or "").strip()
    if not api_key:
        raise RuntimeError(
            "Chưa nhập ElevenLabs API key. Vào Cài đặt → ♬ Giọng đọc để dán API key (elevenlabs.io)."
        )
    vid = str(voice_id or ELEVENLABS_DEFAULT_VOICE).split("|", 1)[0].strip() or ELEVENLABS_DEFAULT_VOICE
    model = str(model_id or ELEVENLABS_DEFAULT_MODEL).strip() or ELEVENLABS_DEFAULT_MODEL
    speed = _elevenlabs_speed(base_rate)
    _raise_if_cancelled(cancel_event)

    if os.path.isfile(out_path) and os.path.getsize(out_path) > 512:
        return True

    last_err: Optional[Exception] = None
    for attempt in range(1, max(1, int(max_retries)) + 1):
        try:
            _raise_if_cancelled(cancel_event)
            resp = requests.post(
                f"{ELEVENLABS_BASE_URL}/text-to-speech/{vid}",
                headers={
                    "xi-api-key": api_key,
                    "Accept": "audio/mpeg",
                    "Content-Type": "application/json",
                },
                json={
                    "text": text,
                    "model_id": model,
                    "voice_settings": {
                        "stability": float(stability),
                        "similarity_boost": float(similarity_boost),
                        "speed": speed,
                    },
                },
                timeout=timeout,
            )
            if resp.status_code in (401, 403):
                raise RuntimeError(f"ElevenLabs API key không hợp lệ hoặc hết quota (HTTP {resp.status_code}).")
            if resp.status_code >= 400:
                raise RuntimeError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:220]}")
            if len(resp.content) < 512:
                raise RuntimeError("Audio ElevenLabs trả về rỗng.")
            os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
            with open(out_path, "wb") as f:
                f.write(resp.content)
            return True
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

    log(f"TTS (ElevenLabs) lỗi {label}: {last_err}", "warn")
    return False


def _synth_all_elevenlabs(
    segments: List[Segment],
    workdir: str,
    base_rate: str,
    concurrency: int = 3,
    max_retries: int = 2,
    elevenlabs_options: Optional[dict] = None,
    cancel_event=None,
) -> List[Optional[str]]:
    opts = dict(elevenlabs_options or {})
    api_key = str(opts.get("api_key") or os.environ.get("ELEVENLABS_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError(
            "Chưa cấu hình ElevenLabs API key. Mở Cài đặt → ♬ Giọng đọc để dán API key."
        )
    model_id = str(opts.get("model") or ELEVENLABS_DEFAULT_MODEL).strip()
    stability = float(opts.get("stability", 0.42) or 0.42)
    similarity = float(opts.get("similarity_boost", 0.78) or 0.78)
    workers = max(1, min(3, int(opts.get("concurrency", concurrency) or 3)))
    paths: List[Optional[str]] = [None] * len(segments)
    todo = [(i, s) for i, s in enumerate(segments) if is_speakable(s.text)]
    if not todo:
        return paths

    log(f"ElevenLabs TTS ({model_id}): tạo {len(todo)} đoạn giọng ({workers} luồng)...", "step")

    def _one(i: int, seg: Segment) -> Optional[str]:
        vid = str(seg.voice or opts.get("voice") or ELEVENLABS_DEFAULT_VOICE).split("|", 1)[0]
        key = hashlib.md5(f"{seg.text}\n{vid}\n{model_id}\n{base_rate}".encode("utf-8")).hexdigest()[:12]
        out = os.path.join(workdir, f"el_{i:05d}_{key}.mp3")
        ok = _synth_one_elevenlabs(
            seg.text,
            vid,
            base_rate,
            out,
            api_key,
            model_id=model_id,
            stability=stability,
            similarity_boost=similarity,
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
