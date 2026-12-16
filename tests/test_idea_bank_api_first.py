"""Regressions for API-first Idea Bank, login-wall filter, and Gemini empty-chat snapshot."""
from __future__ import annotations

import time
from unittest.mock import patch

import pytest

from autodub.content_pipeline import analyze
from autodub.providers import nvidia_model_for_ideas
from autodub.server.config_api import _CONTENT_PIPELINE_PROVIDERS
from autodub.server.content.common import _is_ai_analysis_provider
from autodub.story_sources.fetch import _is_login_wall_shell
from autodub.translate import browser as br
from autodub.translate import pipeline as tr_pipe


def test_is_ai_analysis_provider_counts_all_api_providers():
    for ok in ("custom_api:m", "intern:m", "openrouter:m", "nvidia:qwen4", "gemini:flash", "browser:Gemini Web"):
        assert _is_ai_analysis_provider(ok) is True
    for bad in ("", "heuristic", "heuristic-fallback", "offline-on-import", "offline:local"):
        assert _is_ai_analysis_provider(bad) is False


def test_content_pipeline_config_accepts_modern_api_providers():
    for prov in ("auto", "custom_api", "nvidia", "intern", "openrouter", "gemini"):
        assert prov in _CONTENT_PIPELINE_PROVIDERS


def test_nvidia_model_for_ideas_prefers_main_model_over_fast_model():
    tr = {"nvidia_model": "qwen/qwen4-35b-a3b", "nvidia_fast_model": "nvidia/nemotron-3.5-super-vl"}
    assert nvidia_model_for_ideas(tr, {}) == "qwen/qwen4-35b-a3b"
    assert nvidia_model_for_ideas(tr, {"nvidia_model": "custom/m"}) == "custom/m"


def test_provider_params_nonblocking_skips_cached_dead_api_and_avoids_browser():
    cfg = {
        "translation": {
            "provider": "custom_api",
            "custom_api_key": "k1",
            "custom_api_model": "m1",
            "custom_api_base_url": "http://127.0.0.1:9/v1",
            "nvidia_api_key": "k2",
            "nvidia_model": "qwen/qwen4-35b-a3b",
        },
        "content_pipeline": {"provider": "browser"},
    }
    saved = dict(tr_pipe._HEALTH_CACHE)
    try:
        tr_pipe._HEALTH_CACHE[("custom_api", "m1", "http://127.0.0.1:9/v1")] = (False, time.monotonic())
        with patch.object(tr_pipe, "_api_healthy", side_effect=AssertionError("must not probe when probe=False")):
            name, key, model, *_ = analyze._provider_params(cfg, "browser", probe=False)
        assert name == "nvidia" and key == "k2" and model == "qwen/qwen4-35b-a3b"
    finally:
        tr_pipe._HEALTH_CACHE.clear()
        tr_pipe._HEALTH_CACHE.update(saved)


def test_login_wall_shell_rejects_zhihu_modal_and_keeps_real_story():
    wall = (
        "关注推荐热榜专栏\n\n请登录后查看\n\n登录/注册\n\n立即登录/注册\n\n"
        "验证码登录\n\n密码登录\n\n扫码下载知乎App\n\n京ICP证110745号\n\n" * 3
    )
    assert _is_login_wall_shell(wall) is True
    real = (
        "请登录后查看\n\n"
        + ("那年冬天村口的老槐树下总有人半夜点着一盏白灯笼，村里的老人说那是守村人留下的规矩，谁也不许在子时过后往北边走。" * 8)
    )
    assert _is_login_wall_shell(real) is False


def test_gemini_snapshot_allows_empty_new_chat_without_root():
    class FakePage:
        def evaluate(self, _js):
            return {"mark": "__GEMINI_CONV_SNAPSHOT__", "root": "", "user_count": 0, "model_count": 0}

    snap = br._snapshot(FakePage(), allow_empty=True)
    assert snap["user_count"] == 0 and snap["model_count"] == 0
    with pytest.raises(RuntimeError, match="Gemini conversation root not found"):
        br._snapshot(FakePage(), allow_empty=False)
