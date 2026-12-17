"""Tests for YouTube competitor voice presets, Studio Voice EQ, FPT.AI, and ElevenLabs TTS."""
from __future__ import annotations

import math
import struct
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from autodub import tts
from autodub.tts import elevenlabs as el_mod
from autodub.tts import fpt as fpt_mod
from autodub.tts import presets as presets_mod
from autodub.utils import ffprobe_duration


def _write_test_wav(path: Path, seconds: float = 1.5, sr: int = 24000) -> Path:
    n = int(sr * seconds)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            sample = int(12000 * math.sin(2 * math.pi * 220 * i / sr))
            frames.extend(struct.pack("<h", sample))
        wf.writeframes(bytes(frames))
    return path


def test_competitor_presets_catalog_and_filter():
    all_presets = tts.list_competitor_presets()
    assert len(all_presets) >= 12
    story = tts.list_competitor_presets("story")
    reup = tts.list_competitor_presets("reup")
    assert len(story) >= 5
    assert len(reup) >= 5
    assert len(story) + len(reup) == len(all_presets)

    capcut_ids = {v["id"] for v in tts.list_voices("capcut")}
    edge_ids = {v["id"] for v in tts.list_voices("edge")}
    eq_ids = set(tts.VOICE_EQ_PROFILES.keys())

    for p in all_presets:
        assert p["voice_eq"] in eq_ids
        assert p["sample"]
        if p["engine"] == "capcut" and capcut_ids:
            assert p["voice"] in capcut_ids, f"Preset {p['id']} voice {p['voice']} missing in CapCut catalog"
        elif p["engine"] == "edge":
            assert p["voice"] in edge_ids, f"Preset {p['id']} voice {p['voice']} missing in Edge catalog"

    canh_ba = tts.get_competitor_preset("canh_ba_horror")
    assert canh_ba is not None
    assert canh_ba["voice"] == "multi_male_felipe_uranus_bigtts"
    assert canh_ba["voice_eq"] == "truyen_ma"


def test_capcut_list_voices_sorted_and_enriched():
    voices = tts.list_voices("capcut")
    if not voices:
        pytest.skip("CapCut Voice.json not present")
    ids = [v["id"] for v in voices]
    # Top competitor voices must precede novelty robot/méo effects
    assert ids.index("multi_male_felipe_uranus_bigtts") < ids.index("BV075_streaming_robot_dsp")
    assert ids.index("vi_female_huong") < ids.index("BV075_streaming_vibrato_dsp")
    assert ids.index("multi_female_yangguangnv_uranus_bigtts") < ids.index("BV075_streaming_demon_dsp")
    top = voices[0]
    assert "Truyện ma" in top["name"] or "Canh Ba" in top["name"]


def test_edge_list_voices_includes_competitor_tuned_variants():
    voices = tts.list_voices("edge")
    ids = [v["id"] for v in voices]
    # Original 6 presets keep their order
    assert ids[0] == "vi-VN-NamMinhNeural|+0Hz"
    assert ids[1] == "vi-VN-HoaiMyNeural|+0Hz"
    # New competitor horror & late-night variants added
    assert "vi-VN-NamMinhNeural|-12Hz" in ids
    assert "vi-VN-HoaiMyNeural|-6Hz" in ids


@pytest.mark.parametrize("eq_id", ["truyen_ma", "dem_khuya", "review_phim", "studio"])
def test_apply_voice_eq_ffmpeg_real_audio(tmp_path: Path, eq_id: str):
    src = _write_test_wav(tmp_path / "in.wav", seconds=1.5)
    out = tmp_path / f"out_{eq_id}.mp3"
    res = presets_mod.apply_voice_eq(str(src), str(out), eq_id)
    assert res == str(out)
    assert out.is_file() and out.stat().st_size > 2000
    dur = ffprobe_duration(str(out))
    assert 1.2 <= dur <= 2.1


def test_fpt_voices_speed_and_mocked_synth(tmp_path: Path):
    voices = tts.list_voices("fpt")
    ids = {v["id"] for v in voices}
    assert {"banmai", "minhquang", "leminh", "lannhi"}.issubset(ids)
    assert fpt_mod._fpt_speed("+10%") == "1"
    assert fpt_mod._fpt_speed("-20%") == "-2"
    assert fpt_mod._fpt_speed("+0%") == "0"

    with pytest.raises(RuntimeError, match="FPT.AI API key"):
        fpt_mod._synth_one_fpt("Xin chào", "banmai", "+0%", str(tmp_path / "x.mp3"), "")

    post_resp = MagicMock(status_code=200)
    post_resp.json.return_value = {"error": 0, "async": "https://file.fpt.ai/fake.mp3"}
    get_resp = MagicMock(status_code=200, content=b"ID3" + b"\x00" * 1200)
    out = tmp_path / "fpt_ok.mp3"
    with patch("requests.post", return_value=post_resp), patch("requests.get", return_value=get_resp):
        ok = fpt_mod._synth_one_fpt("Xin chào", "banmai", "+8%", str(out), "fake-key")
    assert ok and out.is_file() and out.stat().st_size > 1000


def test_elevenlabs_voices_speed_and_mocked_synth(tmp_path: Path):
    voices = tts.list_voices("elevenlabs", cfg={"tts": {"elevenlabs_custom_voice_id": "custom_vn_123"}})
    assert voices[0]["id"] == "custom_vn_123"
    assert any(v["id"] == el_mod.ELEVENLABS_DEFAULT_VOICE for v in voices)
    assert el_mod._elevenlabs_speed("+10%") == 1.1
    assert el_mod._elevenlabs_speed("-10%") == 0.9

    with pytest.raises(RuntimeError, match="ElevenLabs API key"):
        el_mod._synth_one_elevenlabs("Xin chào", "pNInz6obpgDQGcFmaJgB", "+0%", str(tmp_path / "x.mp3"), "")

    post_resp = MagicMock(status_code=200, content=b"ID3" + b"\x00" * 1500)
    out = tmp_path / "el_ok.mp3"
    with patch("requests.post", return_value=post_resp):
        ok = el_mod._synth_one_elevenlabs("Xin chào", "pNInz6obpgDQGcFmaJgB", "-5%", str(out), "sk_fake")
    assert ok and out.is_file() and out.stat().st_size > 1000
