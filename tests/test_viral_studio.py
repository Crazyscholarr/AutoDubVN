"""Tests for Viral Studio (6 Viral Prompts), 2-style Thumbnails, and 6-block YouTube Description."""
from __future__ import annotations

import json
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from autodub import viral_studio
from autodub.server.http_api import Handler, QuietServer
from autodub.youtube_pack.overlay import draw_thumbnail_overlay, make_backdrop_image


def test_viral_tools_catalog_and_prompt_builders():
    catalog = viral_studio.viral_tools_catalog()
    assert len(catalog) == 6
    keys = [c["key"] for c in catalog]
    assert keys == [
        "moment_finder", "hook_script", "cut_plan",
        "viral_subtitle", "clip_splitter", "million_optimizer",
    ]
    sample_srt = "1\n00:00:00,500 --> 00:00:03,200\nTối nay mưa to quá, bà mẹ chồng đuổi con dâu ra khỏi nhà.\n"
    for key in keys:
        p = viral_studio.build_viral_prompt(key, sample_srt, title="Chuyện đêm khuya", duration_text="10 phút")
        assert "Chuyện đêm khuya" in p
        assert "00:00:00,500" in p
    with pytest.raises(ValueError):
        viral_studio.build_viral_prompt("unknown_tool", sample_srt)
    with pytest.raises(ValueError):
        viral_studio.build_viral_prompt("moment_finder", "")


def test_extract_srt_from_viral_subtitle_reply():
    raw = (
        "Dưới đây là subtitle viral:\n"
        "```srt\n"
        "1\n00:00:00,000 --> 00:00:02,000\nBÀ MẸ CHỒNG ĐUỔI DÂU GIỮA ĐÊM\n\n"
        "2\n00:00:02,100 --> 00:00:04,500\nMƯỜI NĂM SAU MỚI LỘ SỰ THẬT\n"
        "```"
    )
    srt = viral_studio.extract_srt_from_reply(raw)
    assert srt.startswith("1\n00:00:00,000 --> 00:00:02,000")
    assert "MƯỜI NĂM SAU" in srt


def test_draw_both_thumbnail_styles_1280x720():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bg = make_backdrop_image(root / "bg.jpg", style="drama")

        drama_out = draw_thumbnail_overlay(
            bg, root / "drama.jpg",
            line1="CON ÉP CHA",
            line2="KÝ GIẤY BÁN ĐẤT\nNHẬN NGAY\nBÀI HỌC CAY ĐẮNG",
            style="drama",
            duration_badge="54:52",
        )
        assert drama_out.is_file()
        with Image.open(drama_out) as im:
            assert im.size == (1280, 720)

        cartoon_out = draw_thumbnail_overlay(
            bg, root / "cartoon.jpg",
            line1="TIẾT THỨ",
            line2="SÁU?!",
            style="cartoon",
            badge_text="LỚP CHỈ CÓ 41 NGƯỜI",
            clock_text="11:45",
            bottom_pill="TIẾT THỨ SÁU · TRỌN BỘ 10 PHẦN",
            footer_text="PHIM NGẮN HƯ CẤU",
        )
        assert cartoon_out.is_file()
        with Image.open(cartoon_out) as im:
            assert im.size == (1280, 720)


def test_viral_http_endpoints_end_to_end():
    httpd = QuietServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()

    def req(method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        r = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=15) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    try:
        with tempfile.TemporaryDirectory() as tmp:
            code, cat = req("GET", "/api/viral/catalog")
            assert code == 200 and len(cat["tools"]) == 6

            # Render both thumbnail styles via HTTP
            for style in ("drama", "cartoon"):
                c, j = req("POST", "/api/viral/thumbnail", {
                    "style": style,
                    "line1": "CON ÉP CHA" if style == "drama" else "TIẾT THỨ",
                    "line2": "BÀI HỌC CAY ĐẮNG" if style == "drama" else "SÁU?!",
                    "badge_text": "LỚP CHỈ CÓ 41 NGƯỜI",
                    "clock_text": "11:45",
                    "bottom_pill": "TRỌN BỘ 10 PHẦN",
                    "footer_text": "PHIM NGẮN HƯ CẤU",
                    "output_dir": tmp,
                })
                assert c == 200 and j["ok"] is True and Path(j["path"]).is_file()

            # Mock AI call for description & thumbnail_suggest
            fake_desc = (
                "Tại sao mẹ chồng lại đuổi con dâu giữa đêm mưa?\n"
                "Mời quý vị nghe kể chuyện đêm khuya đầy xót xa về tình thân.\n"
                "Câu chuyện dài 1 giờ 45 phút thích hợp nghe trước khi ngủ.\n\n"
                "00:00 Tờ giấy nợ trên bàn gỗ cũ\n"
                "25:00 Đêm mưa đuổi con dâu khỏi nhà\n"
            )
            with patch.object(viral_studio, "_ask_studio_api", return_value=(fake_desc, "custom_api", "ag/gemini-4-neon-medium")):
                c_d, j_d = req("POST", "/api/viral/description", {
                    "title": "Đuổi oan con dâu sau 10 năm mẹ chồng mới biết mình sai",
                    "summary": "Bà mẹ chồng đuổi con dâu giữa đêm vì tin lời hàng xóm.",
                    "duration": "1 giờ 45 phút",
                    "output_dir": tmp,
                })
            assert c_d == 200 and j_d["ok"] is True
            assert "#kechuyendemkhuya" in j_d["description"]
            assert Path(j_d["saved_path"]).is_file()

            fake_suggest = '{"line1": "MẸ CHỒNG ĐUỔI DÂU", "line2": "10 NĂM SAU\\nMỚI LỘ SỰ THẬT"}'
            with patch.object(viral_studio, "_ask_studio_api", return_value=(fake_suggest, "custom_api", "ag/gemini-4-neon-medium")):
                c_s, j_s = req("POST", "/api/viral/thumbnail_suggest", {
                    "title": "Đuổi oan con dâu", "style": "drama",
                })
            assert c_s == 200 and j_s["line1"] == "MẸ CHỒNG ĐUỔI DÂU"

            c_sv, j_sv = req("POST", "/api/viral/save_text", {
                "text": "1\n00:00:00,000 --> 00:00:02,000\nTEST\n",
                "filename": "viral_sub", "kind": "srt", "output_dir": tmp,
            })
            assert c_sv == 200 and j_sv["path"].endswith(".srt") and Path(j_sv["path"]).is_file()

            # Invalid tool returns 400
            c_bad, _ = req("POST", "/api/viral/run", {"tool": "bogus", "transcript": "abc"})
            assert c_bad == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
