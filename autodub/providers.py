# -*- coding: utf-8 -*-
"""Một bảng provider API cho dịch, kho ý tưởng và GUI.

Trước đây URL/model mặc định nằm rải ở translate.py, config_api.py và app.js.
Đổi một chỗ ở đây là đủ; các module khác chỉ import lại.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

TOKENROUTER_DEFAULT_BASE_URL = "https://api.tokenrouter.com/v1"
TOKENROUTER_DEFAULT_MODEL = "moonshotai/kimi-k3-free"
TOKENROUTER_GEMINI_DEFAULT_BASE_URL = "https://api.tokenrouter.com/v1beta/models"
TOKENROUTER_GEMINI_DEFAULT_MODEL = "google/gemini-3.6-flash"
INFERX_DEFAULT_BASE_URL = "https://model.inferx.net/endpoints/v1"
INFERX_DEFAULT_MODEL = "deepseek-v4-flash"
NVIDIA_DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_DEFAULT_MODEL = "qwen/qwen4-35b-a3b"
NVIDIA_FAST_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
NVIDIA_FLASH_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
NVIDIA_PRO_MODEL = "nvidia/nemotron-3-ultra-550b-a55b"
NVIDIA_LIGHTNING_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"
OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_DEFAULT_MODEL = "google/gemma-4-31b-it:free"
CUSTOM_API_DEFAULT_BASE_URL = "http://localhost:20128/v1"
CUSTOM_API_DEFAULT_MODEL = "ag/gemini-4-neon-medium"
ZENMUX_DEFAULT_BASE_URL = "https://zenmux.ai/api/v1"
ZENMUX_DEFAULT_MODEL = "z-ai/glm-4.7-flash-free"
TOKENHARBOR_DEFAULT_BASE_URL = "https://tokenharbor.ai/v1"
TOKENHARBOR_DEFAULT_MODEL = "deepseek-v4-flash:free"
XKIRO_DEFAULT_BASE_URL = "https://api.xkiro.com/v1"
XKIRO_DEFAULT_MODEL = "qwen/qwen3.5-flash:free"
ZAI_DEFAULT_BASE_URL = "https://api.z.ai/api/paas/v4"
ZAI_DEFAULT_MODEL = "glm-4.7-flash"
INTERN_DEFAULT_BASE_URL = "https://discovery-api.intern-ai.org.cn/v1"
INTERN_DEFAULT_MODEL = "deepseek-v4-pro-0813"
# Model IDs supplied by Intern Discovery; keep exact casing for API requests.
INTERN_CATALOG = (
    {"id": "Agents-A1", "label": "Agents-A1"},
    {"id": "Atria-Dawn", "label": "Atria-Dawn"},
    {"id": "deepseek-v4.1-flash-1017", "label": "DeepSeek V4.1 Flash 1017 (hoạt động)"},
    {"id": "deepseek-v4-flash-0731", "label": "DeepSeek V4 Flash 0731"},
    {"id": "deepseek-v4-flash-vision", "label": "DeepSeek V4 Flash Vision"},
    {"id": "deepseek-v4-pro-0813", "label": "DeepSeek V4 Pro 0813"},
    {"id": "glm-5.3", "label": "GLM-5.3"},
    {"id": "intern-s2", "label": "Intern S2"},
    {"id": "kimi-k2.6", "label": "Kimi K2.6"},
    {"id": "minimax-m3", "label": "MiniMax M3"},
    {"id": "qwen3.8-27b", "label": "Qwen3.8 27B"},
)
ZAI_CATALOG = (
    {"id": "glm-4.7-flash", "label": "GLM-4.7-Flash · miễn phí (đã kiểm thử)"},
    {"id": "glm-4.5-flash", "label": "GLM-4.5-Flash · miễn phí, chậm hơn"},
    {"id": "glm-4.6v-flash", "label": "GLM-4.6V-Flash · vision, hay quá tải"},
)

# Catalog hiện trên Cài đặt: id gửi API + nhãn tiếng Việt.
NVIDIA_CATALOG = (
    {"id": NVIDIA_DEFAULT_MODEL, "label": "Qwen4 35B A3B · dịch phim nhanh & tự nhiên (~1.3s)"},
    {"id": NVIDIA_PRO_MODEL, "label": "Nemotron 3 Ultra 550B · ngữ cảnh sâu, dịch mượt"},
    {"id": NVIDIA_FAST_MODEL, "label": "Nemotron 3.5 Super VL 120B · dự phòng siêu nhanh (~1.5s)"},
    {"id": NVIDIA_LIGHTNING_MODEL, "label": "Nemotron 3.5 Lightning 30B · JSON cực nhanh"},
    {"id": "z-ai/glm-5.3-flash", "label": "GLM 5.3 Flash · CJK tốt (hay tải chậm)"},
)

OPENROUTER_CATALOG = (
    {"id": "google/gemma-4-31b-it:free", "label": "Gemma 4 31B · khuyến nghị cho phim/reup (262K, 140+ ngôn ngữ)"},
    {"id": "z-ai/glm-5.3:free", "label": "GLM 5.3 · hiểu sâu Trung/Nhật/Việt (1M, suy luận)"},
    {"id": "meta/muse-ember-1.1:free", "label": "Muse Ember 1.1 · nhanh, thoại Việt tự nhiên (1M)"},
    {"id": "nvidia/nemotron-3-ultra-550b-a55b:free", "label": "Nemotron 3 Ultra 550B · ngữ cảnh dài (1M)"},
    {"id": "google/gemma-4-26b-a4b-it:free", "label": "Gemma 4 26B A4B · MoE nhẹ, đa ngôn ngữ (262K)"},
    {"id": "nvidia/nemotron-3.5-super-vl:free", "label": "Nemotron 3.5 Super VL · đa phương thức (1M)"},
    {"id": "nvidia/nemotron-3.5-lightning:free", "label": "Nemotron 3.5 Lightning · thông lượng cao (1M)"},
)

_THINK_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)


def strip_think(text: str) -> str:
    """Bỏ khối <think> mà model suy luận đôi khi nhét vào JSON/dịch."""
    return _THINK_RE.sub("", str(text or "")).strip()


def nvidia_chat_extras(model: str) -> dict:
    """Tắt thinking trên NIM để JSON dịch/kho ý tưởng không lẫn chuỗi suy nghĩ."""
    name = str(model or "").strip().lower()
    if "nemotron" in name or "qwen" in name or "glm" in name:
        return {"chat_template_kwargs": {"enable_thinking": False}}
    if "kimi" in name:
        return {"reasoning_effort": "low"}
    return {"chat_template_kwargs": {"thinking": False}}


def nvidia_model_for_ideas(tr: Dict[str, Any], cp: Dict[str, Any]) -> str:
    """Model NVIDIA cho kho ý tưởng: ép riêng, rồi model chính (tiếng Việt chuẩn hơn), cuối cùng mới bản nhanh."""
    tr = tr if isinstance(tr, dict) else {}
    cp = cp if isinstance(cp, dict) else {}
    return str(
        cp.get("nvidia_model") or tr.get("nvidia_model") or tr.get("nvidia_fast_model") or ""
    ).strip()


def api_params_for_provider(tr: dict, provider: str
                            ) -> Tuple[str, str, Optional[str], int]:
    """Lấy (api_key, model, base_url, timeout) đúng theo provider trong config."""
    tr = tr or {}
    p = str(provider or "gemini").strip().lower()
    if p == "openrouter":
        return (tr.get("openrouter_api_key", ""),
                tr.get("openrouter_model") or OPENROUTER_DEFAULT_MODEL,
                tr.get("openrouter_base_url") or OPENROUTER_DEFAULT_BASE_URL,
                int(tr.get("openrouter_timeout", 180) or 180))
    if p == "custom_api":
        return (tr.get("custom_api_key", ""),
                tr.get("custom_api_model") or CUSTOM_API_DEFAULT_MODEL,
                tr.get("custom_api_base_url") or CUSTOM_API_DEFAULT_BASE_URL,
                int(tr.get("custom_api_timeout", 180) or 180))
    if p == "intern":
        return (tr.get("intern_api_key", ""),
                tr.get("intern_model") or INTERN_DEFAULT_MODEL,
                tr.get("intern_base_url") or INTERN_DEFAULT_BASE_URL,
                int(tr.get("intern_timeout", 120) or 120))
    if p == "xkiro":
        return (tr.get("xkiro_api_key", ""),
                tr.get("xkiro_model") or XKIRO_DEFAULT_MODEL,
                tr.get("xkiro_base_url") or XKIRO_DEFAULT_BASE_URL,
                int(tr.get("xkiro_timeout", 120) or 120))
    if p == "tokenrouter_gemini":
        return (tr.get("tokenrouter_gemini_api_key", ""),
                tr.get("tokenrouter_gemini_model", TOKENROUTER_GEMINI_DEFAULT_MODEL),
                tr.get("tokenrouter_gemini_base_url"),
                int(tr.get("tokenrouter_gemini_timeout", 420) or 420))
    if p == "tokenrouter":
        return (tr.get("tokenrouter_api_key", ""),
                tr.get("tokenrouter_model", TOKENROUTER_DEFAULT_MODEL),
                tr.get("tokenrouter_base_url"),
                int(tr.get("tokenrouter_timeout", 420) or 420))
    if p == "inferx":
        return (tr.get("inferx_api_key", ""),
                tr.get("inferx_model", INFERX_DEFAULT_MODEL),
                tr.get("inferx_base_url"),
                int(tr.get("inferx_timeout", 420) or 420))
    if p == "nvidia":
        return (tr.get("nvidia_api_key", ""),
                tr.get("nvidia_model", NVIDIA_DEFAULT_MODEL),
                tr.get("nvidia_base_url"),
                int(tr.get("nvidia_timeout", 420) or 420))
    if p == "zenmux":
        return (tr.get("zenmux_api_key", ""),
                tr.get("zenmux_model", ZENMUX_DEFAULT_MODEL),
                tr.get("zenmux_base_url"),
                int(tr.get("zenmux_timeout", 420) or 420))
    if p == "tokenharbor":
        return (tr.get("tokenharbor_api_key", ""),
                tr.get("tokenharbor_model", TOKENHARBOR_DEFAULT_MODEL),
                tr.get("tokenharbor_base_url"),
                int(tr.get("tokenharbor_timeout", 120) or 120))
    if p == "zai":
        return (tr.get("zai_api_key", ""),
                tr.get("zai_model") or ZAI_DEFAULT_MODEL,
                tr.get("zai_base_url") or ZAI_DEFAULT_BASE_URL,
                int(tr.get("zai_timeout", 120) or 120))
    return (tr.get("gemini_api_key", ""),
            tr.get("gemini_model", "gemini-3.6-flash"), None, 420)
