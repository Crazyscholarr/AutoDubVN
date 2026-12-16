"""End-to-end tests for CPU-friendly audio_fast, media_tools, sub_tools and hardware presets."""
from __future__ import annotations

import math
import os
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

from autodub import audio_fast, media_tools, sub_tools
from autodub.srt_utils import Segment
from autodub.utils import ffprobe_audio_codec, ffprobe_duration, ffprobe_video_size


def _write_wav(path: str, layout, rate: int = 16000) -> None:
    """layout: [(seconds, voiced_bool), ...] -> 16-bit mono WAV."""
    parts = []
    for sec, voiced in layout:
        n = int(round(sec * rate))
        if voiced:
            t = np.arange(n) / float(rate)
            parts.append(0.45 * np.sin(2 * math.pi * 260 * t))
        else:
            parts.append(np.zeros(n, dtype=np.float32))
    samples = np.concatenate(parts)
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(path, "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(rate)
        fh.writeframes(pcm.tobytes())


def _make_video(path: str, wav_path: str, color: str = "blue", size: str = "320x180",
                duration: float | None = None) -> None:
    dur = duration or ffprobe_duration(wav_path)
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=24:d={dur:.2f}",
         "-i", wav_path,
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-aac_coder", "fast", "-b:a", "96k", "-shortest", path],
        check=True)


class AudioFastTests(unittest.TestCase):
    def test_probe_decode_and_trim_silence(self):
        with tempfile.TemporaryDirectory() as d:
            wav = os.path.join(d, "clip.wav")
            mp3 = os.path.join(d, "clip.mp3")
            trimmed = os.path.join(d, "trimmed.wav")
            _write_wav(wav, [(0.4, False), (0.8, True), (0.5, False)])
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-b:a", "128k", mp3], check=True)
            self.assertAlmostEqual(audio_fast.probe_duration(wav), 1.7, delta=0.02)
            self.assertAlmostEqual(audio_fast.probe_duration(mp3), ffprobe_duration(mp3), delta=0.05)

            out = audio_fast.trim_silence_fast(mp3, trimmed, threshold_db=-45.0, keep_pad=0.06)
            self.assertEqual(out, trimmed)
            # 0.8s voiced + 0.06s pad each side ≈ 0.92s
            self.assertAlmostEqual(audio_fast.probe_duration(trimmed), 0.92, delta=0.08)

            silent = os.path.join(d, "silent.wav")
            _write_wav(silent, [(0.5, False)])
            self.assertIsNone(audio_fast.trim_silence_fast(silent, os.path.join(d, "s_out.wav")))
            self.assertIsNone(audio_fast.probe_duration(os.path.join(d, "missing.mp3")))


class SubToolsTests(unittest.TestCase):
    def test_parse_clean_shift_and_export_formats(self):
        vtt = (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:04.000\n"
            "<i>Xin chào</i> {\an8}các bạn\n\n"
            "00:00:03.500 --> 00:00:05.000\n"
            "Câu thứ hai\n\n"
            "00:00:05.100 --> 00:00:06.000\n"
            "Câu thứ hai\n"
        )
        segs = sub_tools.parse_subtitles(vtt)
        self.assertEqual(len(segs), 3)
        cleaned, stats = sub_tools.clean_subtitles(segs)
        self.assertEqual(len(cleaned), 2)
        self.assertEqual(cleaned[0].text, "Xin chào các bạn")
        self.assertEqual(stats["tags_stripped"], 1)
        self.assertEqual(stats["duplicates_removed"], 1)
        self.assertEqual(stats["overlaps_fixed"], 1)
        self.assertLessEqual(cleaned[0].end, cleaned[1].start)

        shifted = sub_tools.shift_scale_subtitles(cleaned, offset_seconds=-2.0)
        self.assertEqual(shifted[0].start, 0.0)
        self.assertIn("WEBVTT", sub_tools.export_subtitles(cleaned, "vtt"))
        self.assertIn("Xin chào các bạn\nCâu thứ hai", sub_tools.export_subtitles(cleaned, "txt"))
        self.assertIn("Dialogue:", sub_tools.export_subtitles(cleaned, "ass"))
        self.assertEqual(len(sub_tools.parse_subtitles(sub_tools.export_subtitles(cleaned, "ass"))), 2)

    def test_fft_auto_sync_recovers_positive_and_negative_offsets(self):
        # Known audio speech bursts at [3.0..4.5], [6.0..7.2], [9.0..11.0]
        layout = [(3.0, False), (1.5, True), (1.5, False), (1.2, True),
                  (1.8, False), (2.0, True), (2.0, False)]
        truth = [Segment(1, 3.0, 4.5, "Câu một"),
                 Segment(2, 6.0, 7.2, "Câu hai"),
                 Segment(3, 9.0, 11.0, "Câu ba")]
        with tempfile.TemporaryDirectory() as d:
            wav = os.path.join(d, "speech.wav")
            _write_wav(wav, layout)
            for drift in (-2.4, 1.75):
                drifted = sub_tools.shift_scale_subtitles(truth, offset_seconds=drift)
                synced, info = sub_tools.auto_sync_subtitles(drifted, wav, max_offset_seconds=10.0)
                self.assertAlmostEqual(info["offset_seconds"], -drift, delta=0.05)
                self.assertAlmostEqual(synced[0].start, 3.0, delta=0.05)
                self.assertGreater(info["overlap_after"], 85.0)


class MediaToolsTests(unittest.TestCase):
    def test_trim_silence_cut_scene_split_merge_extract_mute_compress(self):
        with tempfile.TemporaryDirectory() as d:
            # Video 1: speech + 2s silence + speech (total 6s)
            wav1 = os.path.join(d, "v1.wav")
            _write_wav(wav1, [(1.2, True), (2.4, False), (1.4, True), (1.0, False)])
            v1 = os.path.join(d, "v1.mp4")
            _make_video(v1, wav1, color="blue", size="320x180")

            # 1. Lossless trim
            trimmed = os.path.join(d, "trim.mp4")
            media_tools.trim_video_lossless(v1, trimmed, start=1.0, end=4.0, accurate=True)
            self.assertAlmostEqual(ffprobe_duration(trimmed), 3.0, delta=0.25)

            # 2. Auto-Editor silence removal
            tight = os.path.join(d, "tight.mp4")
            info = media_tools.remove_silence_video(v1, tight, threshold_db=-36.0, min_silence=0.6, margin=0.1)
            self.assertGreater(info["saved_seconds"], 1.5)
            self.assertLess(ffprobe_duration(tight), 4.2)

            # 3. Extract audio + mute lossless + compress
            mp3 = os.path.join(d, "out.mp3")
            media_tools.extract_audio(v1, mp3, fmt="mp3")
            self.assertGreater(os.path.getsize(mp3), 1000)

            muted = os.path.join(d, "muted.mp4")
            media_tools.mute_video_lossless(v1, muted)
            self.assertEqual(ffprobe_audio_codec(muted), "")

            comp = os.path.join(d, "comp.mp4")
            media_tools.compress_video(v1, comp, max_height=180, crf=26)
            self.assertEqual(ffprobe_video_size(comp), (320, 180))

            # 4. Merge mixed-size clips (blue -> white for clear scene cut)
            wav2 = os.path.join(d, "v2.wav")
            _write_wav(wav2, [(2.5, True)])
            v2 = os.path.join(d, "v2.mp4")
            _make_video(v2, wav2, color="white", size="426x240")
            merged = os.path.join(d, "merged.mp4")
            media_tools.merge_videos([v1, v2], merged)
            self.assertAlmostEqual(ffprobe_duration(merged), 8.5, delta=0.5)

            # 5. Scene cut detection & lossless split on blue->white merged video (cut at ~6s)
            scenes = media_tools.detect_scene_cuts(merged, threshold=0.25, min_scene_seconds=1.5)
            self.assertGreaterEqual(len(scenes), 2)
            self.assertAlmostEqual(scenes[0][1], 6.0, delta=0.6)
            split_dir = os.path.join(d, "scenes")
            clips = media_tools.split_by_scenes(merged, split_dir, threshold=0.25, min_scene_seconds=1.5)
            self.assertEqual(len(clips), len(scenes))


class ServerToolsAndHardwareProfileTests(unittest.TestCase):
    def test_api_subtitle_tool_and_hardware_profile_toggle(self):
        from autodub.server import config_api, video_tools_api
        with tempfile.TemporaryDirectory() as d:
            res, code = video_tools_api.api_subtitle_tool({
                "action": "clean",
                "subtitle_text": "1\n00:00:01,000 --> 00:00:03,000\n<b>Hello</b>\n",
                "output_format": "vtt",
                "output_dir": d,
            })
            self.assertEqual(code, 200)
            self.assertTrue(os.path.isfile(res["saved_path"]))
            self.assertIn("WEBVTT", res["preview"])
            self.assertIn("Hello", res["preview"])

            cfg_copy = Path(d) / "config.yaml"
            cfg_copy.write_text(
                (Path(__file__).resolve().parents[1] / "config.example.yaml").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            with patch.object(config_api, "CONFIG_PATH", str(cfg_copy)):
                config_api._invalidate_cfg_cache()
                lite = config_api._apply_hardware_profile("lite_cpu")
                self.assertEqual(lite["profile"], "lite_cpu")
                self.assertEqual(lite["asr_backend"], "faster-whisper")
                self.assertEqual(lite["asr_device"], "cpu")
                self.assertFalse(lite["video_use_gpu"])

                gpu = config_api._apply_hardware_profile("balanced_gpu")
                self.assertEqual(gpu["profile"], "balanced_gpu")
                self.assertEqual(gpu["asr_backend"], "dialogue")
                self.assertTrue(gpu["video_use_gpu"])


if __name__ == "__main__":
    unittest.main()
