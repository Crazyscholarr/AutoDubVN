"""Tests for Google AI Studio Video (gemini-omni-1.2-flash) module, routes, and Story wiring."""
from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from autodub import aistudio_video, flow_video
from autodub.server.story import flow as story_flow


def _write_fake_mp4(path: Path, size: int = 60_000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41"
    path.write_bytes(header + b"\x00" * max(0, size - len(header)))
    return path


def test_parse_aistudio_account_ultra_and_pro():
    info = aistudio_video.parse_aistudio_account(
        "Google Account: Youlanda Hevesy (pinyinhub.support@gmail.com)",
        "pinyinhub.s... ULTRA",
    )
    assert info == {
        "name": "Youlanda Hevesy",
        "email": "pinyinhub.support@gmail.com",
        "tier": "ULTRA",
    }

    pro = aistudio_video.parse_aistudio_account(
        "Google Account: Thư Trần (socthuthu@gmail.com)",
        "socthuthu@gmail.com PRO",
    )
    assert pro["email"] == "socthuthu@gmail.com"
    assert pro["tier"] == "PRO"

    assert aistudio_video.parse_aistudio_account("Sign in", "Sign in") == {}


def test_normalize_duration_and_resolution():
    assert aistudio_video.normalize_clip_duration(10) == 10
    assert aistudio_video.normalize_clip_duration(1) == 3
    assert aistudio_video.normalize_clip_duration(99) == 15
    assert aistudio_video.normalize_clip_duration("bad", default=12) == 12

    assert aistudio_video.normalize_resolution("1080p") == "1080p"
    assert aistudio_video.normalize_resolution("360P") == "360p"
    assert aistudio_video.normalize_resolution("invalid") == "720p"


def test_detect_aistudio_blocker_drive_and_quota():
    kind, msg = aistudio_video.detect_aistudio_blocker(
        [
            "Temporary Chat is not supported Video features are only available when saving "
            "conversations to Google Drive. Enable Google Drive to continue."
        ],
        [],
    )
    assert kind == "drive"
    assert "Google Drive" in msg

    q_kind, q_msg = aistudio_video.detect_aistudio_blocker(
        [],
        ["RESOURCE_EXHAUSTED: You exceeded your current quota."],
    )
    assert q_kind == "quota"
    assert "hạn mức" in q_msg

    s_kind, s_msg = aistudio_video.detect_aistudio_blocker(
        [],
        ["Generation blocked by safety policy."],
    )
    assert s_kind == "error"
    assert "từ chối" in s_msg

    assert aistudio_video.detect_aistudio_blocker([], []) == ("", "")


def test_resolve_profile_prefers_aistudio_falls_back_to_flow(tmp_path: Path):
    ai_prof = tmp_path / "ai_prof"
    fl_prof = tmp_path / "fl_prof"
    cfg = {
        "aistudio": {"browser_profile": str(ai_prof), "browser_channel": "msedge"},
        "flow": {"browser_profile": str(fl_prof), "browser_channel": "msedge"},
    }

    # Neither exists -> returns dedicated AI Studio path (fallback False)
    p, _ch, fb = aistudio_video.resolve_active_aistudio_profile(cfg)
    assert Path(p) == ai_prof.resolve()
    assert fb is False

    # Flow profile exists, AI Studio missing -> graceful fallback to Flow profile
    fl_prof.mkdir()
    (fl_prof / "Default").mkdir()
    p2, _ch2, fb2 = aistudio_video.resolve_active_aistudio_profile(cfg)
    assert Path(p2) == fl_prof.resolve()
    assert fb2 is True
    st = aistudio_video.aistudio_account_status(cfg)
    assert st["using_flow_fallback"] is True

    # Dedicated AI Studio profile created -> wins immediately
    ai_prof.mkdir()
    (ai_prof / "Default").mkdir()
    aistudio_video._save_status(
        str(ai_prof),
        {"logged_in": True, "email": "ultra@example.com", "name": "Ultra User", "tier": "ULTRA"},
    )
    p3, _ch3, fb3 = aistudio_video.resolve_active_aistudio_profile(cfg)
    assert Path(p3) == ai_prof.resolve()
    assert fb3 is False
    st2 = aistudio_video.aistudio_account_status(cfg)
    assert st2["logged_in"] is True
    assert st2["email"] == "ultra@example.com"
    assert st2["tier"] == "ULTRA"


def test_create_flow_pack_stores_aistudio_engine_and_1080p(tmp_path: Path):
    pack = flow_video.create_flow_pack(
        "Truyện Ma AI Studio",
        ["Scene 1 prompt with flickering oil lamp", "Scene 2 prompt at bamboo bridge"],
        style="canh_ba_2d",
        aspect="16:9",
        resolution="1080p",
        engine="aistudio",
        clip_duration=15,
        root=tmp_path / "packs",
    )
    assert pack["engine"] == "aistudio"
    assert pack["clip_duration"] == 15
    assert pack["resolution"] == "1080p"

    summary = flow_video.public_flow_summary(pack)
    assert summary["engine"] == "aistudio"
    assert summary["clip_duration"] == 15
    assert summary["resolution"] == "1080p"


def test_prepare_generated_videos_dispatches_to_aistudio(tmp_path: Path):
    created_packs = []

    def _fake_aistudio_gen(pack_path, cfg, **kwargs):
        manifest = flow_video.load_flow_pack(pack_path)
        created_packs.append(manifest)
        for s in manifest["scenes"]:
            mp4 = Path(manifest["folder"]) / f"scene_{int(s['index']):03d}.mp4"
            _write_fake_mp4(mp4)
            s["video_path"] = str(mp4)
            s["status"] = "done"
        return flow_video.save_flow_pack(manifest)

    with (
        patch.object(flow_video, "DEFAULT_FLOW_PACK_ROOT", tmp_path / "packs"),
        patch("autodub.viral_studio._ask_studio_api", side_effect=RuntimeError("offline")),
        patch("autodub.aistudio_video.generate_videos_aistudio", side_effect=_fake_aistudio_gen) as m_ai,
        patch("autodub.flow_video.generate_videos_google_flow") as m_flow,
    ):
        videos, pack_path = story_flow._prepare_generated_flow_videos(
            {"title": "Bưu điện bỏ hoang"},
            {
                "flow_engine": "aistudio",
                "flow_clip_duration": 10,
                "flow_resolution": "1080p",
                "flow_pacing": "fixed",
                "flow_scene_count": 2,
                "aspect": "16:9",
                "text": "Đêm mưa lạnh lẽo ngoài bưu điện bỏ hoang. Tiếng chuông vang lên giữa màn đêm.",
            },
            {},
        )
    assert m_ai.call_count == 1
    assert m_flow.call_count == 0
    assert len(videos) == 2
    assert os.path.isfile(pack_path)
    saved = flow_video.load_flow_pack(pack_path)
    assert saved["engine"] == "aistudio"
    assert saved["clip_duration"] == 10
    assert saved["resolution"] == "1080p"


def test_save_video_from_page_layer3_captured_buffer(tmp_path: Path):
    class _EmptyLocator:
        def count(self):
            return 0

    class _FakePage:
        def locator(self, _sel):
            return _EmptyLocator()

        def evaluate(self, _js, _arg=None):
            return ""

    mp4_bytes = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 55_000
    target = tmp_path / "scene_001.mp4"
    ok = aistudio_video._save_video_from_page(
        _FakePage(),
        target,
        "",
        [mp4_bytes],
        flow_video.is_valid_video_file,
    )
    assert ok is True
    assert flow_video.is_valid_video_file(str(target))


def test_create_flow_pack_preserves_audio_and_srt_and_resume_reuses_audio(tmp_path: Path):
    from autodub.server import manual_api
    from autodub.server.state import STATE, _LOCK

    out_dir = tmp_path / "story_out"
    tmp_audio_dir = out_dir / "_tmp" / "truyen_ma_20261218_120000"
    tmp_audio_dir.mkdir(parents=True)
    mixed_audio = tmp_audio_dir / "giong_co_nhac.m4a"
    mixed_audio.write_bytes(b"\x00" * 8192)
    srt_file = out_dir / "truyen_ma_20261218_120000.srt"
    srt_file.write_text("1\n00:00:00,000 --> 00:00:05,000\nĐêm mưa lạnh lẽo.\n", encoding="utf-8")

    pack = flow_video.create_flow_pack(
        "Truyện Ma AI Studio Resume",
        ["Scene 1 dark hallway", "Scene 2 flickering red light"],
        engine="aistudio",
        clip_duration=10,
        audio_path=str(mixed_audio),
        srt_path=str(srt_file),
        root=tmp_path / "packs",
    )
    summary = flow_video.public_flow_summary(pack)
    assert summary["audio_path"] == str(mixed_audio)
    assert summary["srt_path"] == str(srt_file)

    # Also test discovery from story output folder when manifest has no explicit audio_path
    pack_no_audio = dict(pack)
    pack_no_audio["audio_path"] = ""
    pack_no_audio["srt_path"] = ""
    with (
        patch.object(manual_api, "_story_output_dir", return_value=str(out_dir)),
        patch("autodub.utils.ffprobe_duration", return_value=1234.5),
    ):
        found_audio, found_srt = story_flow._discover_ready_story_media(
            "Truyện Ma AI Studio Resume", {}, pack_no_audio
        )
    assert Path(found_audio).resolve() == mixed_audio.resolve()
    assert Path(found_srt).resolve() == srt_file.resolve()

    # Verify api_story_flow_resume uses AI Studio label & hands off to api_manual_slideshow (skipping TTS)
    captured_slideshow = []
    captured_run_all = []

    def _sync_submit(fn, *args, **kwargs):
        fn()

    def _fake_prepare(result, payload, cfg):
        manifest = flow_video.load_flow_pack(payload["flow_pack"])
        vids = []
        for s in manifest["scenes"]:
            mp4 = Path(manifest["folder"]) / f"scene_{int(s['index']):03d}.mp4"
            _write_fake_mp4(mp4)
            s["video_path"] = str(mp4)
            s["status"] = "done"
            vids.append(str(mp4))
        flow_video.save_flow_pack(manifest)
        return vids, payload["flow_pack"]

    def _fake_slideshow(payload):
        captured_slideshow.append(payload)
        return {"ok": True}, 200

    def _fake_run_all(payload):
        captured_run_all.append(payload)
        return {"ok": True}, 200

    with _LOCK:
        STATE["running"] = False
        STATE["busy"] = ""

    with (
        patch.object(manual_api, "submit_job", side_effect=_sync_submit),
        patch.object(manual_api, "_prepare_generated_flow_videos", side_effect=_fake_prepare),
        patch.object(manual_api, "api_manual_slideshow", side_effect=_fake_slideshow),
        patch.object(manual_api, "api_manual_run_all", side_effect=_fake_run_all),
        patch("autodub.utils.ffprobe_duration", return_value=1234.5),
    ):
        res, code = story_flow.api_story_flow_resume(
            {"flow_pack": pack["manifest_path"], "auto_render": True}
        )

    assert code == 200
    assert res["engine"] == "aistudio"
    assert len(captured_slideshow) == 1
    assert len(captured_run_all) == 0
    assert Path(captured_slideshow[0]["audio_path"]).resolve() == mixed_audio.resolve()
    assert Path(captured_slideshow[0]["srt_path"]).resolve() == srt_file.resolve()
    assert captured_slideshow[0]["source_random"] is False


def test_detect_aistudio_blocker_catches_permission_denied_immediately():
    kind, msg = aistudio_video.detect_aistudio_blocker(
        [],
        ["error Failed to create interaction stream: permission denied. Please try again. close"],
        body_tail="error Permission denied. Please check your account permissions and project settings.",
    )
    assert kind == "permission"
    assert "403 Permission denied" in msg
    assert "Gemini API Key" in msg

    # Also catch when only turn body_tail contains permission denied
    kind2, _msg2 = aistudio_video.detect_aistudio_blocker(
        [], [], body_tail="Permission denied. Please check your account permissions and project settings."
    )
    assert kind2 == "permission"


def test_generate_videos_aistudio_prefers_official_interactions_api(tmp_path: Path):
    import base64

    fake_mp4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2mp41" + b"\x00" * 55_000
    fake_b64 = base64.b64encode(fake_mp4).decode("ascii")

    pack = flow_video.create_flow_pack(
        "Truyện Ma Omni API",
        ["Dark hallway with flickering oil lamp", "Misty village courtyard at midnight"],
        engine="aistudio",
        clip_duration=10,
        resolution="720p",
        aspect="16:9",
        root=tmp_path / "packs",
    )

    captured_payloads = []

    class _FakeResp:
        status_code = 200
        content = b"ok"
        text = "ok"

        def json(self):
            return {
                "id": "inter-123",
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [
                            {"type": "video", "mime_type": "video/mp4", "data": fake_b64},
                        ],
                    }
                ],
            }

    def _fake_post(url, headers=None, json=None, timeout=None):
        captured_payloads.append((url, headers, json))
        return _FakeResp()

    cfg = {"aistudio": {"api_key": "AIzaSyTestFakeKey1234567890"}}
    with patch("requests.post", side_effect=_fake_post):
        out = aistudio_video.generate_videos_aistudio(
            pack["manifest_path"], cfg, request_gap=0.0
        )

    assert len(captured_payloads) == 2
    url0, hdr0, body0 = captured_payloads[0]
    assert url0 == aistudio_video.GEMINI_INTERACTIONS_URL
    assert hdr0["x-goog-api-key"] == "AIzaSyTestFakeKey1234567890"
    assert body0["model"] == "models/gemini-omni-1.2-flash"
    assert body0["response_modalities"] == ["video"]
    assert body0["response_format"]["aspect_ratio"] == "16:9"
    assert body0["response_format"]["duration"] == "10s"
    assert out["ready_count"] == 2
    assert len(flow_video.resolve_flow_videos(pack["manifest_path"])) == 2

    st = aistudio_video.aistudio_account_status(cfg)
    assert st["api_key_configured"] is True
    assert st["api_key_masked"].startswith("AIzaSy")
    assert st["api_key_masked"].endswith("7890")
