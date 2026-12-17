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


def test_story_sources_clean_html_edges_gbk_decode_and_spiritual_presets():
    from autodub.story_sources import parse as sp

    # Broken edge HTML slices like Douban nowrap="nowrap"> and trailing </spa must be stripped.
    broken = '06-10 16:08:10" nowrap="nowrap"><td>鬼故事标题</td><td class="td-time" nowrap="now'
    cleaned = sp._clean_html_fragment(broken)
    assert "nowrap=" not in cleaned and "<td" not in cleaned and "鬼故事标题" in cleaned

    # GB18030 response without header charset must decode clean Chinese.
    class FakeResp:
        headers = {"Content-Type": "text/html"}
        content = '<meta charset="gb2312"><title>鬼妻复仇</title>'.encode("gb18030")
        text = "garbled"

    assert "鬼妻复仇" in sp._decode_http_response(FakeResp())

    # Slash-separated multi-queries normalize cleanly.
    assert sp._normalize_user_query("重丧 / 撞邪 / 灵异") == "重丧 撞邪"

    # Accurate Trùng tang & Đụng ma presets present in catalog.
    kws = {row["keyword"] for row in sp.CHINESE_KEYWORDS}
    assert "重丧 灵异故事" in kws
    assert "撞邪 灵异 亲身经历" in kws


def test_douban_rexxar_fetch_and_readable_first_sorting():
    from unittest.mock import MagicMock
    from autodub.story_sources import fetch as sf

    topic_resp = MagicMock(status_code=200)
    topic_resp.json.return_value = {
        "title": "农村守灵灵异经历",
        "content": "<p>那年冬天爷爷去世后家里接连发生怪事。</p>",
        "comments_count": 5,
        "like_count": 12,
        "collections_count": 3,
        "author": {"name": "村民甲"},
        "create_time": "2026-01-01",
    }
    cmt_resp = MagicMock(status_code=200)
    cmt_resp.json.return_value = {
        "comments": [
            {"text": "我老家也有过重丧的传说，老人说守灵那晚半夜大门自己开了，大家都吓坏了，后来请先生来念经才安稳下来。"}
        ]
    }
    with patch.object(sf.requests, "get", side_effect=[topic_resp, cmt_resp]):
        art = sf._douban_group_article("https://www.douban.com/group/topic/323888382/?_spm_id=abc", 15)
    assert art["fetch_mode"] == "douban_rexxar"
    assert "农村守灵灵异经历" == art["title"]
    assert "重丧的传说" in art["content"]
    assert art["engagement_count"] == 20

    # Readable items must always rank ahead of unreadable ones.
    rows = [
        {"title": "Blocked high rel", "url": "https://www.douban.com/group/topic/1/", "source_name": "Douban"},
        {"title": "Readable story", "url": "https://www.6mj.com/news/gui/test123456.htm", "source_name": "6mj"},
    ]

    def fake_fetch(row, timeout=35):
        if "douban.com" in row["url"]:
            raise RuntimeError("403")
        return {"rawContent": "农村重丧灵异故事" * 40, "read_count": 0, "engagement_count": 0}

    with patch.object(sf, "fetch_reference_article", side_effect=fake_fetch):
        ranked = sf.enrich_reference_rows(rows, max_workers=2, query="重丧 灵异故事")
    assert ranked[0]["content_ready"] is True
    assert ranked[0]["url"].endswith("test123456.htm")
