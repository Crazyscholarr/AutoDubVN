"""Tests for Google Flow AI Video (/video & /animate), account detection, and Story wiring."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from autodub import flow_video, flow_web, slideshow
from autodub.server import manual_api
from autodub.server.state import STATE, _LOCK


def _write_fake_mp4(path: Path, size: int = 60_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41"
    path.write_bytes(header + b"\x00" * max(0, size - len(header)))
    return path


def test_parse_account_label_multiline_flow_ultra():
    raw = "Google Account: Youlanda Hevesy  \n(pinyinhub.support@gmail.com), Google membership"
    info = flow_web.parse_account_label(raw)
    assert info == {"name": "Youlanda Hevesy", "email": "pinyinhub.support@gmail.com"}

    vi = "Tài khoản Google: Nguyễn Văn A (a@example.com)"
    assert flow_web.parse_account_label(vi) == {"name": "Nguyễn Văn A", "email": "a@example.com"}


def test_parse_numbered_video_prompts_variants():
    text = """```
    1. Slow push-in on a dim Vietnamese ancestral altar with flickering oil lamp and drifting smoke.
    2. Wide shot of a foggy village lane at midnight with a silhouette passing banana trees.
    3. Close-up of an old wooden door creaking open under pale moonlight in dark 2D vector style.
    ```"""
    parsed = flow_video.parse_numbered_video_prompts(text, expected_count=3)
    assert len(parsed) == 3
    assert "ancestral altar" in parsed[0]
    assert "foggy village lane" in parsed[1]

    json_text = '["First atmospheric 2D horror scene with drifting fog", "Second eerie night scene with flickering lantern"]'
    parsed_json = flow_video.parse_numbered_video_prompts(json_text, expected_count=2)
    assert len(parsed_json) == 2


def test_generate_flow_video_prompts_api_and_fallback():
    with patch(
        "autodub.viral_studio._ask_studio_api",
        return_value=(
            "1. Dark wooden house courtyard at dusk with drifting mist and slow camera glide.\n"
            "2. Flickering red candle on ancestral altar with eerie shadows swaying softly.",
            "Custom API · mock",
        ),
    ):
        prompts = flow_video.generate_flow_video_prompts(
            "Chuyện ma đêm khuya ở làng quê.",
            "Đêm ba mươi ở miếu cổ",
            count=3,
            style="canh_ba_2d",
            mode="text_to_video",
            cfg={},
        )
    assert len(prompts) == 3
    assert all("no watermark" in p.lower() for p in prompts)
    assert "Dark wooden house" in prompts[0]

    # Fallback when API raises
    with patch("autodub.viral_studio._ask_studio_api", side_effect=RuntimeError("offline")):
        anim_prompts = flow_video.generate_flow_video_prompts(
            "Truyện dân gian",
            "Gốc mít đêm khuya",
            count=2,
            style="anime_dark",
            mode="image_to_video",
            cfg={},
        )
    assert len(anim_prompts) == 2
    assert all("start frame" in p.lower() for p in anim_prompts)


def test_flow_pack_manifest_roundtrip_and_image_to_video(tmp_path: Path):
    img1 = tmp_path / "img1.png"
    img2 = tmp_path / "img2.png"
    img1.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    img2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 100)

    pack = flow_video.create_flow_pack(
        "Chuyện Ông Bà Kể",
        ["Animate scene 1 slowly", "Animate scene 2 with flickering lamp"],
        style="canh_ba_2d",
        aspect="16:9",
        mode="image_to_video",
        image_paths=[str(img1), str(img2)],
        root=tmp_path / "packs",
    )
    assert pack["mode"] == "image_to_video"
    assert pack["scene_count"] == 2
    assert pack["ready_count"] == 0
    assert Path(pack["scenes"][0]["image_path"]).name == "img1.png"

    # Simulate scene 1 completed with a real MP4 header
    mp4_1 = Path(pack["folder"]) / "scene_001.mp4"
    _write_fake_mp4(mp4_1)
    pack["scenes"][0]["video_path"] = str(mp4_1)
    pack = flow_video.save_flow_pack(pack)
    assert pack["ready_count"] == 1
    assert pack["scenes"][0]["status"] == "done"
    assert pack["scenes"][1]["status"] == "pending"

    # Resolve & latest_flow_pack
    resolved = flow_video.resolve_flow_videos(pack["manifest_path"])
    assert resolved == [os.path.abspath(str(mp4_1))]
    latest = flow_video.latest_flow_pack(root=tmp_path / "packs")
    assert latest is not None
    assert latest["manifest_path"] == pack["manifest_path"]

    # Corrupt tiny file should be rejected
    tiny = Path(pack["folder"]) / "scene_002.mp4"
    tiny.write_bytes(b"not a video")
    assert not flow_video.is_valid_video_file(str(tiny))


def test_lap_lich_video_sequential_never_skips_middle_clip():
    sources = ["scene_001.mp4", "scene_002.mp4", "scene_003.mp4"]
    durations = {s: 8.0 for s in sources}
    plans = slideshow.lap_lich_video(
        sources, durations, audio_duration=48.0, min_seconds=8.0, max_seconds=8.0, random_pick=False
    )
    order = [p[0] for p in plans]
    assert order == [
        "scene_001.mp4",
        "scene_002.mp4",
        "scene_003.mp4",
        "scene_001.mp4",
        "scene_002.mp4",
        "scene_003.mp4",
    ]


def test_generate_videos_google_flow_skips_completed_scenes(tmp_path: Path):
    """Ensure resume only runs pending scenes and skips already-valid MP4 files."""
    pack = flow_video.create_flow_pack(
        "Test Resume Flow",
        ["Prompt one", "Prompt two"],
        root=tmp_path / "packs",
    )
    mp4_1 = _write_fake_mp4(Path(pack["folder"]) / "scene_001.mp4")
    pack["scenes"][0]["video_path"] = str(mp4_1)
    flow_video.save_flow_pack(pack)

    profile = tmp_path / "browser_profile_flow"
    profile.mkdir()
    (profile / "Local State").write_text("{}", encoding="utf-8")

    generated_indices = []

    def _fake_generate_one(page, scene, *, out_path, **kwargs):
        generated_indices.append(scene["index"])
        _write_fake_mp4(out_path)
        return f"https://flow.google.com/asb/fake_{scene['index']}"

    class _FakePage:
        url = "https://flow.google.com/project/test-proj-1"

        def wait_for_timeout(self, ms):
            pass

    class _FakeCtx:
        pages = [_FakePage()]

        def close(self):
            pass

    class _FakeChromium:
        def launch_persistent_context(self, *args, **kwargs):
            return _FakeCtx()

    class _FakePW:
        chromium = _FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    cfg = {"flow": {"browser_profile": str(profile), "headless": True}}
    with (
        patch("playwright.sync_api.sync_playwright", return_value=_FakePW()),
        patch.object(flow_video, "_ensure_flow_project", return_value=_FakePage.url),
        patch.object(flow_video, "_generate_one_scene", side_effect=_fake_generate_one),
    ):
        final = flow_video.generate_videos_google_flow(
            pack["manifest_path"], cfg, request_gap=0.0
        )

    assert generated_indices == [2]
    assert final["ready_count"] == 2
    assert len(flow_video.resolve_flow_videos(pack["manifest_path"])) == 2


def test_story_flow_api_endpoints_validation_and_styles(tmp_path: Path):
    styles_res, code = manual_api.api_story_flow_styles()
    assert code == 200
    ids = {s["id"] for s in styles_res["styles"]}
    assert {"canh_ba_2d", "cinematic_vn", "anime_dark"}.issubset(ids)

    # image_to_video without images -> 400
    err_res, err_code = manual_api.api_story_flow_generate({"mode": "image_to_video", "anh": []})
    assert err_code == 400
    assert "ảnh" in err_res["error"].lower()

    # text_to_video without title/text -> 400
    err_res2, err_code2 = manual_api.api_story_flow_generate({"mode": "text_to_video"})
    assert err_code2 == 400

    # flow_pack read roundtrip
    pack = flow_video.create_flow_pack(
        "API Pack Test",
        ["Prompt A"],
        root=tmp_path / "packs",
    )
    res, c = manual_api.api_story_flow_pack({"manifest_path": pack["manifest_path"]})
    assert c == 200
    assert res["title"] == "API Pack Test"
    assert res["scene_count"] == 1

    # Ensure STATE["manual"] carries Flow fields cleanly
    with _LOCK:
        for k in ("flow_pack_path", "flow_scene_count", "flow_ready_count", "flow_generation_status"):
            assert k in STATE["manual"]


def test_unpack_studio_reply_handles_3_tuple_and_full_story_timeline_sync(tmp_path: Path):
    from autodub import story_timeline

    # Real viral_studio._ask_studio_api returns a 3-tuple (raw, provider, model)
    with patch(
        "autodub.viral_studio._ask_studio_api",
        return_value=(
            "1. Rainy Vietnamese courtyard at midnight with an old phone ringing on a wooden table.\n"
            "2. Elderly farmer answering the phone beside a flickering oil lamp in dark 2D style.",
            "custom_api",
            "ag/gemini-4-neon-medium",
        ),
    ):
        prompts = flow_video.generate_flow_video_prompts(
            "Đêm mưa gió ngoài hiên, chiếc điện thoại bàn bỗng đổ chuông lúc nửa đêm.",
            "Cuộc gọi đêm mưa",
            count=2,
            style="canh_ba_2d",
            cfg={},
        )
    assert len(prompts) == 2
    assert "old phone ringing" in prompts[0]

    # Full-story narration planner covers 100% of audio duration (never hardcoded 6 clips)
    long_script = " ".join(f"Câu chuyện đêm mưa số {i} ở làng quê ven sông đầy bí ẩn." for i in range(400))
    scenes_8s = story_timeline.plan_narration_scenes(long_script, audio_duration=160.0, pacing_mode="full_8s")
    assert len(scenes_8s) == 20
    assert scenes_8s[0]["start_sec"] == 0.0
    assert abs(scenes_8s[-1]["end_sec"] - 160.0) < 0.01
    assert all(s["narration"] for s in scenes_8s)

    # Auto full mode on a 92-minute story plans chronological beats across the whole 5520s
    scenes_long = story_timeline.plan_narration_scenes(long_script, audio_duration=5520.0, pacing_mode="auto_full")
    assert len(scenes_long) >= 100
    assert abs(scenes_long[-1]["end_sec"] - 5520.0) < 0.1

    # SRT snapping locks cuts to exact spoken segments
    srt_segs = [
        {"start": 0.0, "end": 5.0, "text": "Mở đầu đêm mưa trên triền đê."},
        {"start": 5.0, "end": 10.5, "text": "Ông Ba nghe tiếng gọi ngoài cổng."},
        {"start": 10.5, "end": 16.2, "text": "Bóng người đứng dưới gốc cau già."},
        {"start": 16.2, "end": 22.0, "text": "Cánh cửa gỗ tự mở trong gió lạnh."},
    ]
    snapped = story_timeline.plan_narration_scenes("", audio_duration=22.0, srt_segments=srt_segs, pacing_mode="fixed", fixed_count=2)
    assert len(snapped) == 2
    assert snapped[0]["start_sec"] == 0.0
    assert snapped[0]["end_sec"] == snapped[1]["start_sec"]
    assert abs(snapped[1]["end_sec"] - 22.0) < 0.01
    assert "triền đê" in snapped[0]["narration"]
    assert "gốc cau" in snapped[1]["narration"] or "gỗ tự mở" in snapped[1]["narration"]


def test_batched_narration_prompts_and_boomerang_scene_lock(tmp_path: Path):
    from autodub import story_timeline

    # 14 scenes -> 2 API batches (10 + 4) + 1 visual bible call
    scenes = [
        {"index": i + 1, "start_sec": i * 10.0, "end_sec": (i + 1) * 10.0,
         "target_duration": 10.0, "time_label": f"00:{i*10:02d}", "narration": f"Đoạn lời kể số {i + 1}."}
        for i in range(14)
    ]

    def _fake_api(prompt, cfg=None, **kwargs):
        if "visual continuity bible" in prompt.lower():
            return ("Old Vietnamese farmer in brown shirt, misty rural village house.", "custom_api", "mock")
        n = 10 if "1-10 of 14" in prompt else 4
        lines = "\n".join(f"{k}. Atmospheric 2D scene {k} matching exact narration beat with slow push-in." for k in range(1, n + 1))
        return (lines, "custom_api", "mock")

    with patch("autodub.viral_studio._ask_studio_api", side_effect=_fake_api):
        prompts = flow_video.generate_narration_synced_prompts(scenes, "Truyện Đêm Khuya", cfg={})
    assert len(prompts) == 14
    assert all("no watermark" in p.lower() for p in prompts)

    # Boomerang timeline schedule locks each clip strictly to its own narration slot (NEVER loops back to scene 1)
    clips = ["scene_001.mp4", "scene_002.mp4", "scene_003.mp4"]
    durs = {c: 8.0 for c in clips}
    plans = slideshow.lap_lich_video_theo_canh(clips, durs, [20.0, 20.0, 20.0], audio_duration=60.0)
    assert abs(sum(p[2] for p in plans) - 60.0) < 0.05
    # All segments for scene 1 finish before scene 2 starts, and scene 1 never returns after scene 2!
    seen_order = []
    for src, _off, _part, _rev in plans:
        if not seen_order or seen_order[-1] != src:
            seen_order.append(src)
    assert seen_order == ["scene_001.mp4", "scene_002.mp4", "scene_003.mp4"]
    # Boomerang alternates forward (False) -> reverse (True) -> forward (False) inside each 20s slot
    s1_flags = [p[3] for p in plans if p[0] == "scene_001.mp4"]
    assert s1_flags == [False, True, False]

    # Manifest timeline resolution
    pack = flow_video.create_flow_pack(
        "Timeline Pack",
        ["P1", "P2"],
        scene_timeline=scenes[:2],
        pacing_mode="full_16s",
        estimated_duration=20.0,
        root=tmp_path / "packs",
    )
    for i in range(2):
        mp4 = _write_fake_mp4(Path(pack["folder"]) / f"scene_{i+1:03d}.mp4")
        pack["scenes"][i]["video_path"] = str(mp4)
    flow_video.save_flow_pack(pack)
    vids, sdurs = flow_video.resolve_flow_timeline(pack["manifest_path"], 30.0)
    assert len(vids) == 2 and len(sdurs) == 2
    assert abs(sum(sdurs) - 30.0) < 0.01


def test_detect_flow_error_catches_insufficient_credits_aria_button():
    class _FakeLoc:
        def __init__(self, n):
            self._n = n
        def count(self):
            return self._n

    class _FakePage:
        def locator(self, sel):
            return _FakeLoc(1 if "Insufficient credits" in sel else 0)
        def evaluate(self, _js):
            return ""

    msg = flow_video._detect_flow_error(_FakePage())
    assert "tín dụng" in msg.lower() and "credits" in msg.lower()
