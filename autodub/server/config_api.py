"""Đọc/ghi phần cấu hình mà giao diện được phép chỉnh (mục translation, tts).

Ghi config.yaml theo kiểu SỬA TỪNG DÒNG (giữ nguyên comment và thứ tự) chứ
không dump lại cả file - dump sẽ xoá sạch chú thích hướng dẫn của người dùng.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
from typing import Dict, Optional, Tuple

from .state import CONFIG_PATH
from ..providers import (
    XKIRO_DEFAULT_BASE_URL, XKIRO_DEFAULT_MODEL,
    INFERX_DEFAULT_BASE_URL, INFERX_DEFAULT_MODEL,
    NVIDIA_CATALOG, NVIDIA_DEFAULT_BASE_URL, NVIDIA_DEFAULT_MODEL,
    NVIDIA_FAST_MODEL, TOKENHARBOR_DEFAULT_BASE_URL, TOKENHARBOR_DEFAULT_MODEL,
    TOKENROUTER_DEFAULT_BASE_URL, TOKENROUTER_DEFAULT_MODEL,
    TOKENROUTER_GEMINI_DEFAULT_BASE_URL, TOKENROUTER_GEMINI_DEFAULT_MODEL,
    ZENMUX_DEFAULT_BASE_URL, ZENMUX_DEFAULT_MODEL,
    ZAI_DEFAULT_BASE_URL, ZAI_DEFAULT_MODEL,
    INTERN_DEFAULT_BASE_URL, INTERN_DEFAULT_MODEL,
    OPENROUTER_DEFAULT_BASE_URL, OPENROUTER_DEFAULT_MODEL,
    CUSTOM_API_DEFAULT_BASE_URL, CUSTOM_API_DEFAULT_MODEL,
    api_params_for_provider,
)


_CFG_CACHE = {"path": None, "mtime": None, "data": None}
_CFG_LOCK = threading.RLock()


def _invalidate_cfg_cache() -> None:
    with _CFG_LOCK:
        _CFG_CACHE["path"] = None
        _CFG_CACHE["mtime"] = None
        _CFG_CACHE["data"] = None


def _load_cfg() -> Dict:
    """Đọc config.yaml; cache theo (đường dẫn, mtime) để poll GUI không parse YAML mỗi nhịp."""
    import yaml
    try:
        mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return {}
    with _CFG_LOCK:
        if (_CFG_CACHE["data"] is not None
                and _CFG_CACHE["mtime"] == mtime
                and _CFG_CACHE["path"] == CONFIG_PATH):
            return _CFG_CACHE["data"]
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            raise ValueError("config.yaml phải chứa các mục cấu hình dạng key: value.")
        _CFG_CACHE["path"] = CONFIG_PATH
        _CFG_CACHE["mtime"] = mtime
        _CFG_CACHE["data"] = data
        return data


_TRANSLATION_GUI_KEYS = (
    "provider",
    "openrouter_api_key", "openrouter_model", "openrouter_base_url", "openrouter_timeout",
    "custom_api_key", "custom_api_model", "custom_api_base_url", "custom_api_timeout",
    "intern_api_key", "intern_model", "intern_base_url", "intern_timeout",
    "api_fallback_on_error", "fallback_api_provider",
    "browser_fallback_on_error",
    "gemini_api_key",
    "gemini_model",
    "tokenrouter_api_key",
    "tokenrouter_base_url",
    "tokenrouter_model",
    "tokenrouter_timeout",
    "tokenrouter_gemini_api_key",
    "tokenrouter_gemini_base_url",
    "tokenrouter_gemini_model",
    "tokenrouter_gemini_timeout",
    "inferx_api_key",
    "inferx_base_url",
    "inferx_model",
    "inferx_timeout",
    "nvidia_api_key",
    "nvidia_base_url",
    "nvidia_model",
    "nvidia_fast_model",
    "nvidia_timeout",
    "zenmux_api_key",
    "xkiro_api_key", "xkiro_model", "xkiro_base_url", "xkiro_timeout",
    "zai_api_key", "zai_model", "zai_base_url", "zai_timeout",
    "zenmux_base_url",
    "zenmux_model",
    "zenmux_timeout",
    "tokenharbor_api_key",
    "tokenharbor_base_url",
    "tokenharbor_model",
    "tokenharbor_timeout",
    "male_lead_name",
    "female_lead_name",
    "chunk_size",
    "chars_per_sec",
    "semantic_translation", "semantic_batch_cues", "semantic_context_cues", "semantic_fast_mode",
    "semantic_workers", "semantic_repair_attempts", "semantic_error_threshold",
    "semantic_run_attempts", "semantic_total_attempts",
    "semantic_han_residue_mode",
    "semantic_glossary_prepass", "semantic_batch_max_cues",
    "keep_source_timing", "sentence_captions", "shorten_long_lines", "reuse_existing",
)


def _translation_cfg_for_gui() -> Dict:
    tr = (_load_cfg().get("translation") or {})
    return {
        "provider": tr.get("provider", "custom_api"),
        "openrouter_api_key": tr.get("openrouter_api_key", ""),
        "openrouter_model": tr.get("openrouter_model", OPENROUTER_DEFAULT_MODEL),
        "openrouter_base_url": tr.get("openrouter_base_url", OPENROUTER_DEFAULT_BASE_URL),
        "openrouter_timeout": tr.get("openrouter_timeout", 180),
        "custom_api_key": tr.get("custom_api_key", ""),
        "custom_api_model": tr.get("custom_api_model", CUSTOM_API_DEFAULT_MODEL),
        "custom_api_base_url": tr.get("custom_api_base_url", CUSTOM_API_DEFAULT_BASE_URL),
        "custom_api_timeout": tr.get("custom_api_timeout", 180),
        "intern_api_key": tr.get("intern_api_key", ""),
        "intern_model": tr.get("intern_model", INTERN_DEFAULT_MODEL),
        "intern_base_url": tr.get("intern_base_url", INTERN_DEFAULT_BASE_URL),
        "intern_timeout": tr.get("intern_timeout", 120),
        "api_fallback_on_error": tr.get("api_fallback_on_error", True),
        "fallback_api_provider": tr.get("fallback_api_provider", ""),
        "browser_fallback_on_error": tr.get("browser_fallback_on_error", False),
        "gemini_api_key": tr.get("gemini_api_key", ""),
        "gemini_model": tr.get("gemini_model", "gemini-3.6-flash"),
        "tokenrouter_api_key": tr.get("tokenrouter_api_key", ""),
        "tokenrouter_base_url": tr.get("tokenrouter_base_url",
                                       TOKENROUTER_DEFAULT_BASE_URL),
        "tokenrouter_model": tr.get("tokenrouter_model",
                                    TOKENROUTER_DEFAULT_MODEL),
        "tokenrouter_timeout": tr.get("tokenrouter_timeout", 420),
        "tokenrouter_gemini_api_key": tr.get("tokenrouter_gemini_api_key", ""),
        "tokenrouter_gemini_base_url": tr.get(
            "tokenrouter_gemini_base_url",
            TOKENROUTER_GEMINI_DEFAULT_BASE_URL),
        "tokenrouter_gemini_model": tr.get(
            "tokenrouter_gemini_model", TOKENROUTER_GEMINI_DEFAULT_MODEL),
        "tokenrouter_gemini_timeout": tr.get("tokenrouter_gemini_timeout", 420),
        "inferx_api_key": tr.get("inferx_api_key", ""),
        "inferx_base_url": tr.get(
            "inferx_base_url", INFERX_DEFAULT_BASE_URL),
        "inferx_model": tr.get("inferx_model", INFERX_DEFAULT_MODEL),
        "inferx_timeout": tr.get("inferx_timeout", 420),
        "nvidia_api_key": tr.get("nvidia_api_key", ""),
        "nvidia_base_url": tr.get("nvidia_base_url", NVIDIA_DEFAULT_BASE_URL),
        "nvidia_model": tr.get("nvidia_model", NVIDIA_DEFAULT_MODEL),
        "nvidia_fast_model": tr.get("nvidia_fast_model", NVIDIA_FAST_MODEL),
        "nvidia_timeout": tr.get("nvidia_timeout", 420),
        "zenmux_api_key": tr.get("zenmux_api_key", ""),
        "xkiro_api_key": tr.get("xkiro_api_key", ""),
        "xkiro_model": tr.get("xkiro_model", XKIRO_DEFAULT_MODEL),
        "xkiro_base_url": tr.get("xkiro_base_url", XKIRO_DEFAULT_BASE_URL),
        "xkiro_timeout": tr.get("xkiro_timeout", 120),
        "zai_api_key": tr.get("zai_api_key", ""),
        "zai_model": tr.get("zai_model", ZAI_DEFAULT_MODEL),
        "zai_base_url": tr.get("zai_base_url", ZAI_DEFAULT_BASE_URL),
        "zai_timeout": tr.get("zai_timeout", 120),
        "zenmux_base_url": tr.get("zenmux_base_url", ZENMUX_DEFAULT_BASE_URL),
        "zenmux_model": tr.get("zenmux_model", ZENMUX_DEFAULT_MODEL),
        "zenmux_timeout": tr.get("zenmux_timeout", 420),
        "tokenharbor_api_key": tr.get("tokenharbor_api_key", ""),
        "tokenharbor_base_url": tr.get("tokenharbor_base_url",
                                       TOKENHARBOR_DEFAULT_BASE_URL),
        "tokenharbor_model": tr.get("tokenharbor_model",
                                    TOKENHARBOR_DEFAULT_MODEL),
        "tokenharbor_timeout": tr.get("tokenharbor_timeout", 120),
        "male_lead_name": tr.get("male_lead_name", ""),
        "female_lead_name": tr.get("female_lead_name", ""),
        "chunk_size": tr.get("chunk_size", 80),
        "chars_per_sec": tr.get("chars_per_sec", 14),
        "semantic_translation": tr.get("semantic_translation", True),
        "semantic_fast_mode": tr.get("semantic_fast_mode", False),
        "semantic_batch_cues": tr.get("semantic_batch_cues", 30),
        "semantic_context_cues": tr.get("semantic_context_cues", 10),
        "semantic_workers": tr.get("semantic_workers", 4),
        "semantic_repair_attempts": tr.get("semantic_repair_attempts", 2),
        "semantic_run_attempts": tr.get("semantic_run_attempts", 3),
        "semantic_total_attempts": tr.get("semantic_total_attempts", 4),
        "semantic_han_residue_mode": tr.get("semantic_han_residue_mode", "han_viet"),
        "semantic_error_threshold": tr.get("semantic_error_threshold", 0.02),
        "semantic_glossary_prepass": tr.get("semantic_glossary_prepass", True),
        "semantic_batch_max_cues": tr.get("semantic_batch_max_cues", 50),
        "keep_source_timing": tr.get("keep_source_timing", True),
        "sentence_captions": tr.get("sentence_captions", True),
        "shorten_long_lines": tr.get("shorten_long_lines", True),
        "reuse_existing": tr.get("reuse_existing", True),
    }


_ASR_GUI_DEFAULTS = {"backend": "dialogue", "device": "auto", "source_language": "zh", "dialogue_model": "qwen3",
                     "dialogue_batch_size": 4,
                     "include_singing": False, "visual_verify": True,
                     "vocal_clean_asr": True, "speaker_turn_split": True,
                     "reuse_existing": False}


def _asr_cfg_for_gui() -> Dict:
    cfg = _load_cfg().get("asr") or {}
    return {key: cfg.get(key, default) for key, default in _ASR_GUI_DEFAULTS.items()}


def _save_asr_cfg(updates: Dict) -> Dict:
    clean = {k: updates[k] for k in _ASR_GUI_DEFAULTS if k in updates}
    if "backend" in clean and clean["backend"] not in {"auto", "dialogue", "hardsub_ocr", "paraformer", "sensevoice", "faster-whisper", "whisperx"}:
        raise ValueError("Backend nhận dạng không hợp lệ.")
    if "device" in clean and clean["device"] not in {"auto", "cpu", "cuda"}:
        raise ValueError("Thiết bị nhận dạng không hợp lệ.")
    if "dialogue_model" in clean and clean["dialogue_model"] not in {"qwen3", "paraformer"}:
        raise ValueError("Model thoại v2 không hợp lệ.")
    if 'dialogue_batch_size' in clean and (type(clean['dialogue_batch_size']) is not int
                                         or clean['dialogue_batch_size'] not in (1,2,3,4)):
        raise ValueError("Số đoạn trong lô Qwen3 phải từ 1 đến 4.")
    if "source_language" in clean and clean["source_language"] not in {"zh", "yue", "en", "ja", "ko", None, "auto"}:
        raise ValueError("Ngôn ngữ nhận dạng không hợp lệ.")
    for key in ("include_singing", "visual_verify", "vocal_clean_asr", "speaker_turn_split", "reuse_existing"):
        if key in clean and type(clean[key]) is not bool:
            raise ValueError(key + " must be boolean")
    _patch_yaml_section("asr", clean, tuple(_ASR_GUI_DEFAULTS))
    return _asr_cfg_for_gui()


def _tts_cfg_for_gui() -> Dict:
    tc = (_load_cfg().get("tts") or {})
    from dataclasses import fields
    from pacing.config import PacingConfig
    # Only pacing options belong in this response, never arbitrary nested config.
    pacing_keys = {field.name for field in fields(PacingConfig)}
    raw_pacing = tc.get("pacing") or {}
    pacing = {key: value for key, value in raw_pacing.items() if key in pacing_keys} if isinstance(raw_pacing, dict) else {}
    engine = str(tc.get("engine", "edge") or "edge").lower()
    voice = (tc.get("vieneu_voice") if engine == "vieneu"
             else tc.get("capcut_voice") if engine == "capcut"
             else tc.get("fpt_voice") if engine == "fpt"
             else tc.get("elevenlabs_voice") if engine == "elevenlabs"
             else tc.get("narrator_voice"))
    return {
        "engine": engine,
        "voice": voice or "vi-VN-NamMinhNeural",
        "pitch": tc.get("narrator_pitch", "+0Hz"),
        "rate": tc.get("base_rate", "+0%"),
        "voice_eq": tc.get("voice_eq", "none"),
        "fpt_api_key": tc.get("fpt_api_key", ""),
        "fpt_voice": tc.get("fpt_voice", "banmai"),
        "elevenlabs_api_key": tc.get("elevenlabs_api_key", ""),
        "elevenlabs_voice": tc.get("elevenlabs_voice", "pNInz6obpgDQGcFmaJgB"),
        "elevenlabs_model": tc.get("elevenlabs_model", "eleven_multilingual_v2"),
        "elevenlabs_custom_voice_id": tc.get("elevenlabs_custom_voice_id", ""),
        "measured_tts_budget": tc.get("measured_tts_budget", engine == "capcut"),
        "pacing": pacing,
        "fit_full_text": tc.get("fit_full_text", False),
        "natural_pacing": tc.get("natural_pacing", True),
        "max_speed": min(1.4, float(tc.get("max_speed", 1.4))),
        "natural_max_speed": min(1.4, float(tc.get("natural_max_speed", 1.4))),
    }


def _save_tts_cfg(updates: Dict) -> Dict:
    """Lưu chế độ giữ lời và API key giọng Pro (FPT.AI / ElevenLabs / Voice EQ)."""
    str_keys = ("fpt_api_key", "fpt_voice", "elevenlabs_api_key", "elevenlabs_voice",
                "elevenlabs_model", "elevenlabs_custom_voice_id", "voice_eq")
    clean = {key: updates[key] for key in ("fit_full_text", "max_speed", "natural_max_speed", *str_keys)
             if key in updates}
    if "fit_full_text" in clean and type(clean["fit_full_text"]) is not bool:
        raise ValueError("fit_full_text must be boolean")
    for key in str_keys:
        if key in clean:
            clean[key] = str(clean[key] or "").strip()
    tc = _load_cfg().get('tts') or {}
    ceiling = float((tc.get('pacing') or {}).get('speed_soft_max', 1.35)) if tc.get('measured_tts_budget') else 1.4
    for key in ("max_speed", "natural_max_speed"):
        if key in clean:
            value = clean[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not 1.0 <= value <= ceiling):
                raise ValueError(f"{key} phải là số từ 1.0 đến {ceiling:g}.")
            clean[key] = float(value)
    if clean:
        _patch_yaml_section("tts", clean, tuple(clean))
    return _tts_cfg_for_gui()


def _yaml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None or value == "":
        return '""'
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def _patch_yaml_section(section: str, clean: Dict, known_keys: Tuple[str, ...]
                        ) -> None:
    """Sửa từng khoá trong một mục YAML, giữ comment và thứ tự cũ."""
    with _CFG_LOCK:
        _patch_yaml_section_locked(section, clean, known_keys)


def _patch_yaml_section_locked(section: str, clean: Dict, known_keys: Tuple[str, ...]) -> None:
    with open(CONFIG_PATH, "r", encoding="utf-8", newline="") as f:
        lines = f.readlines()

    start = next((i for i, line in enumerate(lines)
                  if re.match(r"^%s\s*:" % re.escape(section), line)), None)
    if start is None:
        lines.append("\n%s:\n" % section)
        start = len(lines) - 1
        end = len(lines)
    else:
        end = len(lines)
        for i in range(start + 1, len(lines)):
            if re.match(r"^\S", lines[i]) and not lines[i].lstrip().startswith("#"):
                end = i
                break

    seen = set()
    for i in range(start + 1, end):
        m = re.match(r"^(\s*)([A-Za-z0-9_]+)(\s*:\s*)(.*?)(\s+#.*)?(\r?\n)?$",
                     lines[i])
        if not m:
            continue
        key = m.group(2)
        if key not in clean:
            continue
        newline = m.group(6) or "\n"
        comment = m.group(5) or ""
        lines[i] = f"{m.group(1)}{key}{m.group(3)}{_yaml_scalar(clean[key])}{comment}{newline}"
        seen.add(key)

    missing = [k for k in known_keys if k in clean and k not in seen]
    if missing:
        insert = [f"  {k}: {_yaml_scalar(clean[k])}\n" for k in missing]
        lines[end:end] = insert

    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.writelines(lines)
    os.replace(tmp, CONFIG_PATH)
    _invalidate_cfg_cache()


def _save_translation_cfg(updates: Dict) -> Dict:
    clean = {k: updates[k] for k in _TRANSLATION_GUI_KEYS if k in updates}
    provider = str(clean.get("provider", "") or "").lower()
    if provider and provider not in {"browser", "gemini", "tokenrouter",
                                     "tokenrouter_gemini", "inferx", "nvidia",
                                     "zenmux", "tokenharbor", "xkiro", "zai",
                                     "intern", "openrouter", "custom_api"}:
        raise ValueError("provider must be browser, gemini, tokenrouter, "
                         "tokenrouter_gemini, inferx, nvidia, zenmux, "
                         "tokenharbor, xkiro, zai, intern, openrouter, or custom_api")
    if "openrouter_timeout" in clean:
        clean["openrouter_timeout"] = max(30, int(float(clean["openrouter_timeout"] or 180)))
    if "custom_api_timeout" in clean:
        clean["custom_api_timeout"] = max(30, int(float(clean["custom_api_timeout"] or 180)))
    if "intern_timeout" in clean:
        clean["intern_timeout"] = max(30, int(float(clean["intern_timeout"] or 120)))
    if "xkiro_timeout" in clean:
        clean["xkiro_timeout"] = max(30, int(float(clean["xkiro_timeout"] or 120)))
    if "zai_timeout" in clean:
        clean["zai_timeout"] = max(30, int(float(clean["zai_timeout"] or 120)))
    if "chunk_size" in clean:
        clean["chunk_size"] = max(1, int(float(clean["chunk_size"] or 80)))
    for key, low, high, default in (("semantic_batch_cues",6,50,30),
                                   ("semantic_context_cues",0,10,10),
                                   ("semantic_workers",1,16,4),
                                   ("semantic_repair_attempts",0,2,2),
                                   ("semantic_run_attempts",1,3,3),
                                   ("semantic_total_attempts",1,100,4),
                                   ("semantic_batch_max_cues",6,50,50)):
        if key in clean:
            value = clean[key] if clean[key] is not None else default
            clean[key] = max(low, min(high, int(float(value))))
    for key in ("api_fallback_on_error", "browser_fallback_on_error", "semantic_translation", "semantic_fast_mode", "semantic_glossary_prepass", "keep_source_timing", "sentence_captions", "shorten_long_lines", "reuse_existing"):
        if key in clean and type(clean[key]) is not bool:
            raise ValueError(key + " must be boolean")
    if "semantic_error_threshold" in clean:
        value = float(clean["semantic_error_threshold"])
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("semantic_error_threshold phải từ 0 đến 1")
        clean["semantic_error_threshold"] = value
    if 'semantic_han_residue_mode' in clean and clean['semantic_han_residue_mode'] not in {'han_viet', 'remove'}:
        raise ValueError('semantic_han_residue_mode phải là han_viet hoặc remove.')
    if "chars_per_sec" in clean:
        clean["chars_per_sec"] = max(0, float(clean["chars_per_sec"] or 0))
    if "tokenrouter_timeout" in clean:
        clean["tokenrouter_timeout"] = max(60, int(float(clean["tokenrouter_timeout"] or 420)))
    if "tokenrouter_gemini_timeout" in clean:
        clean["tokenrouter_gemini_timeout"] = max(
            60, int(float(clean["tokenrouter_gemini_timeout"] or 420)))
    if "inferx_timeout" in clean:
        clean["inferx_timeout"] = max(60, int(float(clean["inferx_timeout"] or 420)))
    if "nvidia_timeout" in clean:
        clean["nvidia_timeout"] = max(60, int(float(clean["nvidia_timeout"] or 420)))
    if "zenmux_timeout" in clean:
        clean["zenmux_timeout"] = max(60, int(float(clean["zenmux_timeout"] or 420)))
    if "tokenharbor_timeout" in clean:
        clean["tokenharbor_timeout"] = max(30, int(float(clean["tokenharbor_timeout"] or 120)))

    _patch_yaml_section("translation", clean, _TRANSLATION_GUI_KEYS)
    return _translation_cfg_for_gui()


_CONTENT_PIPELINE_GUI_KEYS = ("provider",)
_CONTENT_PIPELINE_PROVIDERS = (
    "auto", "custom_api", "nvidia", "intern", "openrouter", "gemini", "xkiro",
    "browser", "perplexity_browser", "tokenharbor",
    "heuristic", "offline",
)


def _content_pipeline_cfg_for_gui() -> Dict:
    cp = (_load_cfg().get("content_pipeline") or {})
    return {"provider": str(cp.get("provider") or "auto")}


_DANG_YOUTUBE_GUI_KEYS = (
    "auto_thumbnail",
    "auto_description",
    "auto_dub_thumbnail",
    "dub_scene_count",
    "dub_scene_seconds",
)


def _dang_youtube_cfg_for_gui() -> Dict:
    yt = (_load_cfg().get("dang_youtube") or {})
    return {
        "auto_thumbnail": bool(yt.get("auto_thumbnail", True)),
        "auto_description": bool(yt.get("auto_description", True)),
        "auto_dub_thumbnail": bool(yt.get("auto_dub_thumbnail", False)),
        "dub_scene_count": max(1, min(8, int(float(yt.get("dub_scene_count", 4) or 4)))),
        "dub_scene_seconds": max(1.5, min(8.0, float(yt.get("dub_scene_seconds", 3) or 3))),
    }


def _save_dang_youtube_cfg(updates: Dict) -> Dict:
    clean = {k: updates[k] for k in _DANG_YOUTUBE_GUI_KEYS if k in updates}
    if "auto_thumbnail" in clean:
        clean["auto_thumbnail"] = bool(clean["auto_thumbnail"])
    if "auto_description" in clean:
        clean["auto_description"] = bool(clean["auto_description"])
    if "auto_dub_thumbnail" in clean:
        clean["auto_dub_thumbnail"] = bool(clean["auto_dub_thumbnail"])
    if "dub_scene_count" in clean:
        clean["dub_scene_count"] = max(1, min(8, int(float(clean["dub_scene_count"] or 4))))
    if "dub_scene_seconds" in clean:
        clean["dub_scene_seconds"] = max(1.5, min(8.0, float(clean["dub_scene_seconds"] or 3)))
    if clean:
        _patch_yaml_section("dang_youtube", clean, _DANG_YOUTUBE_GUI_KEYS)
    return _dang_youtube_cfg_for_gui()


def _save_content_pipeline_cfg(updates: Dict) -> Dict:
    clean = {k: updates[k] for k in _CONTENT_PIPELINE_GUI_KEYS if k in updates}
    if "provider" in clean:
        provider = str(clean.get("provider") or "auto").strip().lower()
        if provider not in _CONTENT_PIPELINE_PROVIDERS:
            raise ValueError(
                "content_pipeline.provider must be one of: "
                + ", ".join(_CONTENT_PIPELINE_PROVIDERS))
        clean["provider"] = provider
    if clean:
        _patch_yaml_section("content_pipeline", clean, _CONTENT_PIPELINE_GUI_KEYS)
    return _content_pipeline_cfg_for_gui()


def _save_aistudio_cfg(updates: Dict) -> Dict:
    """Lưu API Key chính thức (Gemini Interactions API) cho Google AI Studio Video."""
    known = ("api_key", "model", "headless")
    clean = {}
    if "api_key" in updates:
        clean["api_key"] = str(updates.get("api_key") or "").strip()
    if "model" in updates and str(updates.get("model") or "").strip():
        clean["model"] = str(updates.get("model") or "").strip()
    if "headless" in updates and isinstance(updates.get("headless"), bool):
        clean["headless"] = bool(updates["headless"])
    if clean:
        _patch_yaml_section("aistudio", clean, known)
    from ..aistudio_video import aistudio_account_status
    return aistudio_account_status(_load_cfg())


def _hardware_profile_for_gui() -> Dict:
    """Detect active hardware mode and machine capabilities (CPU vs GPU)."""
    from ..utils import has_nvenc

    cfg = _load_cfg()
    asr = cfg.get("asr") or {}
    video = cfg.get("video") or {}
    backend = str(asr.get("backend") or "dialogue").strip().lower()
    device = str(asr.get("device") or "auto").strip().lower()
    use_gpu = bool(video.get("use_gpu", True))
    is_lite = (backend == "faster-whisper" and device == "cpu") or (not use_gpu and device == "cpu")
    nvenc = bool(has_nvenc())
    return {
        "profile": "lite_cpu" if is_lite else "balanced_gpu",
        "has_nvenc": nvenc,
        "cpu_count": int(os.cpu_count() or 4),
        "recommended": "balanced_gpu" if nvenc else "lite_cpu",
        "asr_backend": backend,
        "asr_device": device,
        "video_use_gpu": use_gpu,
    }


def _apply_hardware_profile(profile: str) -> Dict:
    """Apply a 1-click preset for either low-spec CPU laptops or GPU PCs."""
    mode = str(profile or "").strip().lower()
    if mode not in ("lite_cpu", "balanced_gpu"):
        raise ValueError("Chế độ máy phải là lite_cpu hoặc balanced_gpu.")
    threads = max(2, min(4, int(os.cpu_count() or 4)))
    if mode == "lite_cpu":
        _patch_yaml_section(
            "asr",
            {"backend": "faster-whisper", "model_size": "small", "device": "cpu",
             "compute_type": "int8", "visual_verify": False, "dialogue_batch_size": 1},
            ("backend", "model_size", "device", "compute_type", "visual_verify", "dialogue_batch_size"),
        )
        _patch_yaml_section(
            "video",
            {"use_gpu": False, "x264_preset": "superfast", "cpu_threads": threads,
             "audio_mix_mode": "ffmpeg"},
            ("use_gpu", "x264_preset", "cpu_threads", "audio_mix_mode"),
        )
        _patch_yaml_section(
            "translation",
            {"semantic_fast_mode": True, "acoustic_subtitles": True},
            ("semantic_fast_mode", "acoustic_subtitles"),
        )
    else:
        _patch_yaml_section(
            "asr",
            {"backend": "dialogue", "dialogue_model": "qwen3", "device": "auto",
             "compute_type": "auto", "visual_verify": True, "dialogue_batch_size": 4},
            ("backend", "dialogue_model", "device", "compute_type", "visual_verify", "dialogue_batch_size"),
        )
        _patch_yaml_section(
            "video",
            {"use_gpu": True, "audio_mix_mode": "auto"},
            ("use_gpu", "audio_mix_mode"),
        )
        _patch_yaml_section(
            "translation",
            {"semantic_fast_mode": True, "acoustic_subtitles": True},
            ("semantic_fast_mode", "acoustic_subtitles"),
        )
    return _hardware_profile_for_gui()


def _nvidia_catalog_for_gui() -> list:
    return [dict(item) for item in NVIDIA_CATALOG]


def _translation_api_params(tr: Dict, provider: str) -> Tuple[str, str, Optional[str], int]:
    """Cùng một bảng với CLI: autodub/providers.py."""
    return api_params_for_provider(tr, provider)


def _test_translation_api(overrides: Optional[Dict] = None) -> Dict:
    from .. import translate as tr_mod

    cfg_tr = _translation_cfg_for_gui()
    if isinstance(overrides, dict):
        cfg_tr.update({k: v for k, v in overrides.items()
                       if k in _TRANSLATION_GUI_KEYS})
    provider = str(cfg_tr.get("provider", "browser") or "browser").lower()
    if provider == "browser":
        return {"ok": True, "provider": provider,
                "message": "browser mode khong dung API key"}
    if provider not in {"gemini", "tokenrouter", "tokenrouter_gemini",
                        "inferx", "nvidia", "zenmux", "tokenharbor", "xkiro",
                        "zai", "intern", "openrouter", "custom_api"}:
        raise ValueError("provider khong hop le")

    api_key, model, base_url, timeout = _translation_api_params(cfg_tr, provider)
    if not api_key:
        if provider == "nvidia":
            raise ValueError(
                "Chưa lưu NVIDIA API key. Mở Cài đặt > API, dán key nvapi-... "
                "mới rồi bấm Kiểm tra kết nối API.")
        raise ValueError("Chưa điền API key cho provider đang chọn")
    raw = tr_mod._api_call(
        'Dịch đúng một dòng sau sang tiếng Việt. Chỉ trả về mảng JSON gồm '
        'một chuỗi không rỗng, không giải thích: ["你好"]',
        api_key, model, 0.1, provider, base_url, min(timeout, 45), api_retries=1)
    parsed = tr_mod._parse_json_lines(raw, 1)
    if not parsed or not parsed[0].strip() or tr_mod._contains_cjk(parsed[0]):
        return {"ok": False, "provider": provider, "model": model,
                "error": "API có phản hồi nhưng sai định dạng kiểm tra JSON; chưa xác nhận dùng được để dịch.",
                "raw": str(raw)[:200]}
    return {"ok": True, "provider": provider, "model": model,
            "message": "API key/model hoat dong"}
