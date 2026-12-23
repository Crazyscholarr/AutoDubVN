"""Unit tests for AutoDubVN v3.3.0 speech extraction & speaker-separation upgrades."""
from __future__ import annotations

import os
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import soundfile as sf

from autodub import speechmap
from autodub.asr.dialogue import LAST_REPORT, transcribe_dialogue
from autodub.asr.gender import (
    _prefer_clean_vocals,
    mark_speaker_turns_samples,
)
from autodub.asr.hardsub_ocr import (
    analyze_probe_boxes,
    snap_hardsub_to_speech_samples,
)
from autodub.asr.screen_pack import pack
from autodub.srt_utils import Segment


def _sine_wave(freq_hz: float, duration_s: float, sr: int = 16000, amp: float = 0.35) -> np.ndarray:
    t = np.arange(int(round(duration_s * sr)), dtype=np.float32) / float(sr)
    # Add 2nd/3rd harmonics like human glottal speech so autocorrelation locks onto F0 cleanly
    sig = (
        0.65 * np.sin(2.0 * np.pi * freq_hz * t)
        + 0.25 * np.sin(2.0 * np.pi * 2.0 * freq_hz * t)
        + 0.10 * np.sin(2.0 * np.pi * 3.0 * freq_hz * t)
    )
    return (amp * sig).astype(np.float32)


class TestBatchedWhisperAlternate(unittest.TestCase):
    def tearDown(self):
        speechmap.clear_active()
        LAST_REPORT.set(None)

    def test_dialogue_alternate_batch_suspends_primary_once_for_multiple_items(self):
        from autodub.asr import whisper

        suspend_calls = []

        class FakePrimary:
            @contextmanager
            def suspend_gpu(self):
                suspend_calls.append("enter")
                try:
                    yield
                finally:
                    suspend_calls.append("exit")

        seen_paths = []

        def fake_fw(path, lang, model_size, dev, ctype, beam, prompt):
            seen_paths.append((path, dev, ctype))
            whisper.LAST_TELEMETRY.set({"load_count": 1, "effective_device": dev})
            from autodub.asr.common import _set_last_marks
            _set_last_marks([(0.2, 0.8)])
            return [Segment(1, 0.2, 0.8, f"ok:{Path(path).name}")], lang or "zh"

        items = [((0.0, 6.0), "a.wav"), ((12.0, 18.0), "b.wav"), ((30.0, 36.0), "c.wav")]
        with patch("torch.cuda.is_available", return_value=True), \
             patch("torch.cuda.mem_get_info", return_value=(512 * 1024**2, 12 * 1024**3)), \
             patch("torch.cuda.empty_cache"), \
             patch("autodub.asr.whisper._asr_faster_whisper", side_effect=fake_fw), \
             patch("autodub.asr.whisper.log"):
            res = whisper.dialogue_alternate_batch(
                items, "zh", "large-v3", "cuda", 5, primary=FakePrimary()
            )

        self.assertEqual(suspend_calls, ["enter", "exit"])
        self.assertEqual(len(res), 3)
        self.assertEqual([p for p, _, _ in seen_paths], ["a.wav", "b.wav", "c.wav"])
        self.assertTrue(all(dev == "cuda" for _, dev, _ in seen_paths))
        self.assertEqual(res[(12.0, 18.0)][0][0].text, "ok:b.wav")

    def test_transcribe_dialogue_batches_all_suspect_leaves_into_single_call(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            audio = root / "input.wav"
            # 12 seconds -> splits 0-12 -> 0-6 + 6-12 when both halves are suspect
            sf.write(audio, _sine_wave(140.0, 12.0), 16000)

            stack.enter_context(patch("autodub.asr.dialogue.choose_device", return_value="cuda"))
            stack.enter_context(patch("autodub.asr.dialogue.log"))
            stack.enter_context(patch("torch.cuda.empty_cache"))
            stack.enter_context(patch("torch.cuda.is_available", return_value=False))
            stack.enter_context(patch("autodub.utils._CANCEL_EVENT", None))
            stack.enter_context(patch("autodub.utils._CANCEL_EVENT_PROVIDER", None))

            events = stack.enter_context(patch("autodub.asr.dialogue.AudioEvents"))
            events.return_value.scan.return_value = [
                dict(start=0.0, end=12.0, speech=0.85, music=0.0, singing=0.0)
            ]

            qwen = stack.enter_context(patch("autodub.asr.qwen.QwenRecognizer"))
            qwen.return_value.recognize.side_effect = ValueError("No nonempty word interval")
            stack.enter_context(
                patch("autodub.asr.funasr.cached_funasr_speech_ranges", return_value=[(0.5, 5.0), (6.5, 11.0)])
            )

            batch_calls = []

            def fake_batch(items, lang, model_size, dev, beam, prompt, primary=None):
                batch_calls.append([k for k, _ in items])
                out = {}
                for k, wav_path in items:
                    self.assertTrue(Path(wav_path).is_file())
                    out[k] = (
                        [Segment(1, 1.0, 1.5, "你"), Segment(2, 1.5, 2.0, "好")],
                        [(1.0, 1.5), (1.5, 2.0)],
                        {"load_count": 1},
                        None,
                    )
                return out

            stack.enter_context(
                patch("autodub.asr.whisper.dialogue_alternate_batch", side_effect=fake_batch)
            )

            cues, lang = transcribe_dialogue(
                str(audio),
                language="zh",
                device="cuda",
                visual_verify=False,
                defer_review=True,
                dialogue_batch_size=1,
            )

            # Exactly ONE batched Whisper call covering BOTH 6s suspect leaves!
            self.assertEqual(len(batch_calls), 1)
            self.assertEqual(batch_calls[0], [(0.0, 6.0), (6.0, 12.0)])
            self.assertTrue(len(cues) >= 2)
            report = LAST_REPORT.get()
            self.assertEqual(report["batched_alternates"], 2)
            # Scratch alt_*.wav files must be cleaned up
            alt_leftovers = list(root.glob("dialogue_v2/*/alt_*.wav"))
            self.assertEqual(alt_leftovers, [])


class TestVocalCleanAsr(unittest.TestCase):
    def tearDown(self):
        speechmap.clear_active()
        LAST_REPORT.set(None)

    def test_zero_vocal_window_is_skipped_while_active_vocal_uses_clean_stem(self):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            orig_audio = root / "audio16k.wav"
            vocal_audio = root / "vocals_16k.flac"
            # 48s total:
            # 0..24s: loud BGM in orig_audio, near-zero silence in vocal_audio
            # 24..48s: loud BGM + speech in orig_audio, clean 200Hz voice in vocal_audio
            orig = np.concatenate([
                _sine_wave(440.0, 24.0, amp=0.5),
                _sine_wave(440.0, 24.0, amp=0.5),
            ])
            vocals = np.concatenate([
                np.zeros(24 * 16000, dtype=np.float32),
                _sine_wave(200.0, 24.0, amp=0.35),
            ])
            sf.write(orig_audio, orig, 16000)
            sf.write(vocal_audio, vocals, 16000, format="FLAC")

            stack.enter_context(patch("autodub.asr.dialogue.choose_device", return_value="cpu"))
            stack.enter_context(patch("autodub.asr.dialogue.log"))
            stack.enter_context(patch("torch.cuda.empty_cache"))
            stack.enter_context(patch("torch.cuda.is_available", return_value=False))
            stack.enter_context(patch("autodub.utils._CANCEL_EVENT", None))
            stack.enter_context(patch("autodub.utils._CANCEL_EVENT_PROVIDER", None))

            scanned_rms = []

            def fake_scan(buf, cursor):
                scanned_rms.append(float(np.sqrt(np.mean(buf * buf))))
                return [
                    dict(start=0.0, end=24.0, speech=0.05, music=0.80, singing=0.0),
                    dict(start=24.0, end=48.0, speech=0.85, music=0.20, singing=0.0),
                ]

            events = stack.enter_context(patch("autodub.asr.dialogue.AudioEvents"))
            events.return_value.scan.side_effect = fake_scan

            qwen_seen = []

            def fake_recognize(samples, dur, lang, vocab):
                qwen_seen.append(float(np.sqrt(np.mean(samples * samples))))
                return [
                    Segment(1, 2.0, 2.4, "你"),
                    Segment(2, 2.4, 2.8, "好"),
                    Segment(3, 2.8, 3.2, "吗"),
                ], "你好吗"

            qwen = stack.enter_context(patch("autodub.asr.qwen.QwenRecognizer"))
            qwen.return_value.recognize.side_effect = fake_recognize
            stack.enter_context(patch("autodub.asr.funasr.cached_funasr_speech_ranges", return_value=None))

            cues, _ = transcribe_dialogue(
                str(orig_audio),
                language="zh",
                device="cpu",
                visual_verify=False,
                defer_review=True,
                dialogue_batch_size=1,
                vocal_audio_path=str(vocal_audio),
            )

            # AudioEvents scanned the ORIGINAL mixed audio (loud BGM RMS ~ 0.25)
            self.assertGreater(scanned_rms[0], 0.15)
            # Qwen3 was called ONLY ONCE (window 24..48s); window 0..24s was instant-skipped!
            self.assertEqual(len(qwen_seen), 1)
            report = LAST_REPORT.get()
            self.assertTrue(report["vocal_clean_asr"])
            reasons = [n.get("reason") for n in report["diagnostics"]]
            self.assertIn("demucs_no_vocal_energy", reasons)
            self.assertEqual(len(cues), 1)
            self.assertEqual(cues[0].text, "你好吗")


class TestSpeakerTurnSplitAndCleanVocals(unittest.TestCase):
    def test_male_to_female_transition_marks_hard_boundary_and_prevents_merge(self):
        sr = 16000
        # Male 115 Hz (0.0..0.8s), 0.28s pause, Female 245 Hz (1.08..1.88s)
        wav = np.concatenate([
            _sine_wave(115.0, 0.80, sr=sr),
            np.zeros(int(0.28 * sr), dtype=np.float32),
            _sine_wave(245.0, 0.80, sr=sr),
        ])
        tokens = [
            Segment(1, 0.00, 0.25, "你"),
            Segment(2, 0.25, 0.50, "来"),
            Segment(3, 0.50, 0.80, "了"),
            Segment(4, 1.08, 1.35, "我"),
            Segment(5, 1.35, 1.60, "在"),
            Segment(6, 1.60, 1.88, "这"),
        ]
        marked = mark_speaker_turns_samples(tokens, wav, sr)
        self.assertEqual(marked, 1)
        self.assertFalse(tokens[0].hard_boundary)
        self.assertTrue(tokens[3].hard_boundary)

        # Without hard_boundary, screen_pack.pack() would merge 6 short chars across 0.28s pause!
        packed = pack(tokens)
        self.assertEqual(len(packed), 2)
        self.assertEqual(packed[0].text, "你来了")
        self.assertEqual(packed[1].text, "我在这")
        self.assertTrue(packed[1].hard_boundary)

    def test_same_speaker_slight_pitch_variation_does_not_false_split(self):
        sr = 16000
        wav = np.concatenate([
            _sine_wave(125.0, 0.80, sr=sr),
            np.zeros(int(0.25 * sr), dtype=np.float32),
            _sine_wave(138.0, 0.80, sr=sr),
        ])
        tokens = [
            Segment(1, 0.00, 0.40, "今"),
            Segment(2, 0.40, 0.80, "天"),
            Segment(3, 1.05, 1.45, "天"),
            Segment(4, 1.45, 1.85, "气"),
        ]
        marked = mark_speaker_turns_samples(tokens, wav, sr)
        self.assertEqual(marked, 0)
        self.assertFalse(any(t.hard_boundary for t in tokens))

    def test_prefer_clean_vocals_uses_sibling_vocals_16k(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = root / "audio16k.flac"
            raw.write_bytes(b"0" * 2048)
            self.assertEqual(_prefer_clean_vocals(str(raw)), str(raw))
            vocals = root / "vocals_16k.flac"
            vocals.write_bytes(b"1" * 4096)
            self.assertEqual(_prefer_clean_vocals(str(raw)), str(vocals))


class TestAutoHardsubProbeAndSpeechSnap(unittest.TestCase):
    def test_probe_rejects_static_watermark_only(self):
        sampled = [
            (i, [dict(text="我的频道LOGO", score=0.95, y=0.85, x=0.5, y_min=0.80, y_max=0.90)])
            for i in range(8)
        ]
        res = analyze_probe_boxes(sampled)
        self.assertFalse(res["has_hardsubs"])
        self.assertEqual(res["dialogue_frames"], 0)

    def test_probe_detects_16_9_bottom_hardsubs_and_strips_watermark(self):
        lines = [
            "今天天气真不错",
            "我们快点出发吧",
            "前面好像有人影",
            "千万别回头看",
            "这里到底发生了什么",
            "把灯打开看看",
        ]
        sampled = []
        for i, line in enumerate(lines):
            sampled.append((
                i,
                [
                    dict(text="Kamen Rider @X酱", score=0.92, y=0.95, x=0.1, y_min=0.91, y_max=0.99),
                    dict(text=line, score=0.96, y=0.82, x=0.5, y_min=0.76, y_max=0.88),
                ],
            ))
        res = analyze_probe_boxes(sampled, probe_y_start=0.55, probe_y_end=0.99)
        self.assertTrue(res["has_hardsubs"])
        self.assertEqual(res["dialogue_frames"], 6)
        self.assertGreaterEqual(res["y_start"], 0.78)
        self.assertLessEqual(res["y_end"], 0.995)

    def test_probe_detects_vertical_9_16_douyin_subtitles(self):
        lines = [
            "深夜两点接到奇怪电话",
            "听筒里传来熟悉声音",
            "可他明明三年前就走了",
            "门外突然响起敲门声",
            "我浑身冷汗直冒",
        ]
        # Inside probe band [0.55..0.99], y_rel=0.25 => full-frame y_abs = 0.55 + 0.25*0.44 = 0.66
        sampled = [
            (i, [dict(text=line, score=0.95, y=0.25, x=0.5, y_min=0.20, y_max=0.30)])
            for i, line in enumerate(lines)
        ]
        res = analyze_probe_boxes(sampled, probe_y_start=0.55, probe_y_end=0.99)
        self.assertTrue(res["has_hardsubs"])
        self.assertLess(res["y_start"], 0.65)
        self.assertLess(res["y_end"], 0.85)

    def test_snap_hardsub_to_speech_trims_silent_margins_without_clipping(self):
        sr = 16000
        # Total 6s: silence 0..1.7s, speech 1.7..3.5s, silence 3.5..6.0s
        wav = np.zeros(6 * sr, dtype=np.float32)
        wav[int(1.7 * sr) : int(3.5 * sr)] = _sine_wave(180.0, 1.8, sr=sr, amp=0.3)
        segs = [
            Segment(1, 1.0, 4.8, "我们现在出发"),
            Segment(2, 5.0, 5.8, "安静画面"),  # silent -> keep untouched
        ]
        snapped, count = snap_hardsub_to_speech_samples(segs, wav, sr)
        self.assertEqual(count, 1)
        self.assertGreater(snapped[0].start, 1.50)
        self.assertLessEqual(snapped[0].start, 1.70)
        self.assertGreaterEqual(snapped[0].end, 3.50)
        self.assertLess(snapped[0].end, 3.70)
        # Silent cue preserved verbatim
        self.assertEqual((snapped[1].start, snapped[1].end), (5.0, 5.8))


class TestAutoBackendRoutingAndConfig(unittest.TestCase):
    def test_auto_backend_routes_to_hardsub_when_detected(self):
        from autodub.asr import pipeline as asr_pipe

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            vid = root / "movie.mp4"
            aud = root / "audio16k.flac"
            vid.write_bytes(b"fake")
            sf.write(aud, _sine_wave(180.0, 3.0), 16000, format="FLAC")

            fake_probe = dict(
                has_hardsubs=True, dialogue_frames=6, unique_lines=6,
                samples=8, y_start=0.62, y_end=0.84, sample_texts=["你好"],
            )
            fake_segs = [Segment(1, 0.2, 2.5, "你好世界")]

            with patch("autodub.asr.hardsub_ocr.probe_hardsubs", return_value=fake_probe) as p_mock, \
                 patch("autodub.asr.hardsub_ocr.extract_hardsub_srt", return_value=(fake_segs, "zh")) as o_mock, \
                 patch("autodub.asr.hardsub_ocr.snap_hardsub_to_speech", return_value=(fake_segs, 1)) as s_mock, \
                 patch("autodub.asr.pipeline.log"):
                segs, lang = asr_pipe.transcribe(str(aud), backend="auto", video_path=str(vid))

            p_mock.assert_called_once()
            o_mock.assert_called_once()
            _, kw = o_mock.call_args
            self.assertAlmostEqual(kw["y_start"], 0.62)
            self.assertAlmostEqual(kw["y_end"], 0.84)
            s_mock.assert_called_once()
            self.assertEqual(lang, "zh")
            self.assertEqual(len(segs), 1)

    def test_auto_backend_falls_back_to_dialogue_when_no_hardsubs(self):
        from autodub.asr import pipeline as asr_pipe

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            vid = root / "movie.mp4"
            aud = root / "audio16k.flac"
            vid.write_bytes(b"fake")
            sf.write(aud, _sine_wave(180.0, 2.0), 16000, format="FLAC")

            fake_probe = dict(
                has_hardsubs=False, dialogue_frames=0, unique_lines=0,
                samples=8, y_start=0.76, y_end=0.99, sample_texts=[],
            )
            with patch("autodub.asr.hardsub_ocr.probe_hardsubs", return_value=fake_probe), \
                 patch("autodub.asr.dialogue.transcribe_dialogue", return_value=([Segment(1, 0.1, 1.5, "ok")], "zh")) as d_mock, \
                 patch("autodub.asr.audio_events.choose_device", return_value="cpu"), \
                 patch("autodub.asr.pipeline.log"):
                segs, lang = asr_pipe.transcribe(
                    str(aud), backend="auto", language="zh", video_path=str(vid),
                    vocal_clean_asr=True, speaker_turn_split=True,
                )

            d_mock.assert_called_once()
            _, kw = d_mock.call_args
            self.assertTrue(kw["speaker_turn_split"])
            self.assertEqual(lang, "zh")

    def test_config_api_accepts_v33_asr_settings(self):
        from autodub.server import config_api

        with patch.object(config_api, "_patch_yaml_section") as patch_mock, \
             patch.object(config_api, "_load_cfg", return_value={"asr": {
                 "backend": "auto", "vocal_clean_asr": True, "speaker_turn_split": True,
             }}):
            out = config_api._save_asr_cfg({
                "backend": "auto",
                "vocal_clean_asr": True,
                "speaker_turn_split": False,
            })
            patch_mock.assert_called_once()
            self.assertEqual(out["backend"], "auto")
            self.assertTrue(out["vocal_clean_asr"])
            with self.assertRaises(ValueError):
                config_api._save_asr_cfg({"vocal_clean_asr": "yes"})

    def test_audio_events_pads_tiny_trailing_tail_under_400_samples(self):
        from autodub.asr.audio_events import AudioEvents

        seen_lengths = []
        ev = object.__new__(AudioEvents)
        ev.device = "cpu"
        ev.torch = MagicMock()
        ev.model = MagicMock()
        ev.model.config.id2label = {0: "Speech", 1: "Music"}

        def fake_scores(batch):
            for arr in batch:
                seen_lengths.append(len(arr))
            return [[0.8, 0.1] for _ in batch]

        ev._scores = fake_scores
        # 4.015s -> 64000 + 240 samples (trailing 240 < 400 samples)
        wav = _sine_wave(220.0, 4.015, sr=16000)
        rows = ev.scan(wav, start=0.0, step=4.0)
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(n >= 400 for n in seen_lengths))

    def test_vieneu_load_returns_model_on_first_try_offline_and_recovers_after_install(self):
        import types
        from autodub.tts import vieneu as vmod

        old_model, old_err = vmod._VIENEU_MODEL, vmod._VIENEU_ERROR
        try:
            vmod._VIENEU_MODEL = None
            vmod._VIENEU_ERROR = RuntimeError("Chưa cài VieNeu-TTS. Chạy trong venv: python -m pip install vieneu")
            fake_instance = MagicMock()
            fake_mod = types.SimpleNamespace(Vieneu=MagicMock(return_value=fake_instance))
            with patch.dict("sys.modules", {"vieneu": fake_mod}), \
                 patch.object(vmod, "_vieneu_pkg_installed", return_value=True), \
                 patch.object(vmod, "unpatch_modelscope_hub", return_value=False), \
                 patch.object(vmod, "_hf_is_cached", return_value=True), \
                 patch.object(vmod, "_set_hf_offline"), \
                 patch.object(vmod, "log"):
                loaded = vmod._load_vieneu_model()
            self.assertIs(loaded, fake_instance)
            self.assertIs(vmod._VIENEU_MODEL, fake_instance)
            self.assertIsNone(vmod._VIENEU_ERROR)
        finally:
            vmod._VIENEU_MODEL = old_model
            vmod._VIENEU_ERROR = old_err


if __name__ == "__main__":
    unittest.main()
