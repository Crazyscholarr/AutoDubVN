"""Regression tests for Idea Bank multilingual query mapping, strict relevance gate, and live adapters."""
from __future__ import annotations

import importlib
from unittest.mock import MagicMock, patch

from autodub.story_sources import fetch as sf
from autodub.story_sources import parse as sp
from autodub.story_sources import query_map as qm

ss = importlib.import_module("autodub.story_sources.search")


def test_bilingual_plan_handles_vietnamese_typos_and_maps_to_chinese_and_english():
    for variant in ("trùng tang", "trung tang", "truyện trùng tang", "truyệnn ttrung tang"):
        plan = qm.build_search_plan(variant)
        assert plan["genre"] == "spiritual"
        assert plan["concept_ids"] == ["trung_tang"]
        assert "trùng tang" in plan["vi_queries"]
        assert any("重丧" in q for q in plan["zh_queries"])
        assert any("funeral" in q for q in plan["en_queries"])
        assert "truyenmacothat" in plan["recommended_source_keys"]
        assert "toutiao_stories" in plan["recommended_source_keys"]

    mc = qm.build_search_plan("mẹ chồng nàng dâu")
    assert mc["genre"] == "family"
    assert "me_chong_nang_dau" in mc["concept_ids"]
    assert any("婆媳" in q for q in mc["zh_queries"])
    assert "vietnamnet_vn" in mc["recommended_source_keys"]


def test_strict_relevance_rejects_everyday_life_gossip_and_unrelated_ghosts_for_trung_tang():
    rejected_samples = [
        {"title": "孟婆与牛魔王的爱情", "excerpt": "民间爱情故事", "url": "https://660i.com/story/67460.html"},
        {"title": "渔村水鬼", "excerpt": "河边水鬼传说", "url": "https://www.6mj.com/news/gui/12345678.htm"},
        {"title": "重看了一遍色戒，忽然好丧啊", "excerpt": "王力宏角色好绝", "url": "https://www.douban.com/group/topic/201121121/"},
        {"title": "哥哥们 我能接受重案踩组 但是可不可以控制一下不要变成灵异踩组", "excerpt": "粉丝讨论", "url": "https://www.douban.com/group/topic/281589880/"},
        {"title": "Regex for string contains? - Stack Overflow", "excerpt": "python regex", "url": "https://stackoverflow.com/questions/4999064"},
        {"title": "Tuổi 52, tôi bị chồng nói không đứng đắn", "excerpt": "Tâm sự gia đình", "url": "https://vnexpress.net/tam-su-123.html"},
    ]
    for row in rejected_samples:
        rel = sp._reference_relevance(row, "trùng tang")
        assert rel["relevance_accepted"] is False, f"Should reject off-topic row: {row['title']} -> {rel}"
        assert rel["relevance_score"] <= 18

    accepted_samples = [
        {"title": "Đêm Trùng Tang Bắt Mạng – Lê Tuyết", "excerpt": "Chuỗi tang tóc trùng tang kinh hoàng", "url": "https://truyenma.net/dem-trung-tang/"},
        {"title": "Trùng tang hay oan gia trái chủ", "excerpt": "Truyện ma làng quê", "url": "https://truyenmacothat.net/truyen/trung-tang/"},
        {"title": "离奇民间故事：重丧", "excerpt": "农村白事重丧忌讳", "url": "https://www.sohu.com/a/687216012_121247443"},
        {"title": "河北小村三十年连着死人，老人说“重丧”躲不掉", "excerpt": "一个月内连着再走一个", "url": "https://toutiao.com/group/7653482072929796608/"},
        {"title": "The funeral curse that took three relatives in one month", "excerpt": "After my grandfather's burial", "url": "https://www.reddit.com/r/nosleep/comments/abc/funeral/"},
    ]
    for row in accepted_samples:
        rel = sp._reference_relevance(row, "trùng tang")
        assert rel["relevance_accepted"] is True, f"Should accept on-topic row: {row['title']} -> {rel}"
        assert rel["relevance_tier"] in {"exact", "strong"}
        assert rel["relevance_score"] >= 50


def test_site_listing_search_never_pads_zero_score_homepage_stories():
    html = (
        '<a href="/info/1001.html">孟婆与牛魔王的爱情故事</a>'
        '<a href="/info/1002.html">渔村水鬼夜间出没</a>'
        '<a href="/info/1003.html">离奇民间故事：重丧夜守灵</a>'
    )
    fake_resp = MagicMock(status_code=200, headers={"Content-Type": "text/html; charset=utf-8"})
    fake_resp.content = html.encode("utf-8")
    source = {
        "key": "gushi365", "domain": "gushi365.com", "lang": "zh",
        "article_path_pattern": r"/info/\d+\.html?",
        "listing_urls": ["https://www.gushi365.com/guigushi/"],
    }
    with patch.object(ss.requests, "get", return_value=fake_resp):
        rows = ss._site_listing_search("trùng tang", source, 10)
    assert len(rows) == 1
    assert "重丧" in rows[0]["title"]


def test_search_web_references_translates_vi_for_zh_sources_and_drops_rejected_fallback():
    captured_queries = []

    def fake_direct(keyword, source, limit, spiritual_context=False, plan=None):
        captured_queries.append((source["key"], qm.query_for_source(plan, source)))
        if source["key"] == "toutiao_stories":
            return [
                {"title": "离奇民间故事：重丧", "url": "https://toutiao.com/group/11111111111/", "excerpt": "农村重丧忌讳"},
                {"title": "明星离婚八卦粉丝吵架", "url": "https://toutiao.com/group/22222222222/", "excerpt": "爱豆女团"},
            ]
        return [{"title": "完全无关的美食推荐", "url": "https://www.sohu.com/a/999", "excerpt": "美味菜谱"}]

    with patch.object(ss, "_direct_reference_search", side_effect=fake_direct), \
         patch.object(ss, "_web_reference_search", return_value=[]):
        rows = ss.search_web_references("trùng tang", ["toutiao_stories", "sohu_stories"], 10)

    assert any(k == "toutiao_stories" and "重丧" in q for k, q in captured_queries)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://toutiao.com/group/11111111111/"
    assert rows[0]["relevance_accepted"] is True


def test_toutiao_mobile_article_and_seed_cache_work_cleanly():
    fake_resp = MagicMock(status_code=200)
    fake_resp.json.return_value = {
        "data": {
            "title": "河北小村三十年连着死人，老人说“重丧”躲不掉",
            "content": "<p>" + ("村里老人讲起当年重丧日的规矩和离奇经历。" * 25) + "</p>",
            "media_user": {"screen_name": "乡村夜话"},
            "impression_count": 12500,
            "digg_count": 320,
            "comment_count": 48,
            "publish_time": "1700000000",
        }
    }
    with patch.object(sf.requests, "get", return_value=fake_resp):
        art = sf._toutiao_article("https://toutiao.com/group/7653482072929796608/", 15)
    assert art["fetch_mode"] == "toutiao_mobile_api"
    assert art["read_count"] == 12500
    assert art["engagement_count"] == 368
    assert "重丧" in art["content"]

    cached_url = "https://www.metruyenma.net/2026/01/test-trung-tang.html"
    sf.seed_reference_cache(cached_url, {
        "title": "Truyện ma Trùng Tang",
        "rawContent": "Câu chuyện trùng tang ở làng quê Bắc Bộ đêm mưa gió. " * 20,
        "source": "Mê Truyện Ma", "sourceUrl": cached_url, "language": "vi",
        "read_count": 0, "engagement_count": 0, "fetch_mode": "blogger_json",
    })
    with patch.object(sf.requests, "get", side_effect=AssertionError("should serve from RAM cache")):
        rec = sf.fetch_reference_article({"url": cached_url}, timeout=10)
    assert rec["fetch_mode"] == "blogger_json"
    assert "trùng tang" in rec["rawContent"].lower()


def test_enrich_ranks_exact_readable_above_related_and_drops_rejected():
    rows = [
        {"title": "Chuyện gia đình bình thường", "url": "https://example.com/offtopic", "source_name": "Web"},
        {"title": "Đám tang đêm mưa và chiếc quan tài cũ", "url": "https://example.com/related", "source_name": "Web"},
        {"title": "Đêm Trùng Tang Bắt Mạng ở làng quê", "url": "https://example.com/exact", "source_name": "Web"},
    ]

    def fake_fetch(row, timeout=18):
        if row["url"].endswith("/offtopic"):
            return {"rawContent": "Chuyện đi chợ nấu cơm hàng ngày bình thường không có gì lạ. " * 15, "read_count": 99999, "engagement_count": 500}
        if row["url"].endswith("/related"):
            return {"rawContent": "Đám tang đêm mưa bên quan tài và lời dặn thầy cúng rất linh dị. " * 15, "read_count": 5000, "engagement_count": 50}
        return {"rawContent": "Câu chuyện trùng tang bắt mạng liên tiếp ba người trong dòng họ. " * 15, "read_count": 100, "engagement_count": 10}

    with patch.object(sf, "fetch_reference_article", side_effect=fake_fetch):
        ranked = sf.enrich_reference_rows(rows, max_workers=2, query="trùng tang")

    urls = [r["url"] for r in ranked]
    assert "https://example.com/offtopic" not in urls
    assert urls[0] == "https://example.com/exact"
    assert ranked[0]["relevance_tier"] == "exact"
