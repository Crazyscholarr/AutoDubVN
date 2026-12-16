import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from autodub import tts
from autodub.srt_utils import Segment


class TTSMissingSpeechTests(unittest.TestCase):
    def test_partial_provider_success_stops_before_processing_or_assembling_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory)/'accepted.mp3'
            clip.write_bytes(b'previously synthesized clip must be preserved')
            report = Path(directory)/'tts_errors.txt'
            rows = [Segment(7, 0., 3., 'Xin chào.'), Segment(13, 4., 7., 'Câu này cần giọng đọc.')]
            with patch.object(tts, '_synth_all_capcut', return_value=[str(clip), None]), \
                    patch.object(tts, 'ffprobe_duration') as measure, \
                    patch.object(tts, 'trim_silence') as trim, \
                    patch.object(tts, 'change_speed') as speed:
                with self.assertRaisesRegex(RuntimeError, r'TTS còn thiếu giọng.*ID 13'):
                    tts.build_voice_track(rows, directory, total_duration=8., engine='capcut',
                        narrator={'voice': 'BV421_vivn_streaming', 'pitch': '+0Hz'},
                        fail_report_path=str(report), natural_pacing=True)
            measure.assert_not_called()
            trim.assert_not_called()
            speed.assert_not_called()
            self.assertEqual(clip.read_bytes(), b'previously synthesized clip must be preserved')
            self.assertIn('(dòng 13)', report.read_text(encoding='utf-8'))

    def test_all_failed_speakable_clips_are_blocked_without_a_report_path(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(tts, '_synth_all_capcut', return_value=[None]):
            with self.assertRaisesRegex(RuntimeError, r'TTS còn thiếu giọng.*ID 42'):
                tts.build_voice_track([Segment(42, 0., 3., 'Nội dung cần đọc.')], directory,
                    total_duration=4., engine='capcut', narrator={'voice': 'BV421_vivn_streaming'})

    def test_corrupt_cached_audio_is_rejected_and_only_the_bad_clip_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory)/'accepted.wav'
            with wave.open(str(good), 'wb') as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b'\x01\x00' * 16000)
            accepted_bytes = good.read_bytes()
            bad = Path(directory)/'broken.mp3'
            bad.write_bytes(b'<html>Temporary provider error</html>' * 30)
            rows = [Segment(7, 0., 3., 'Xin chào.'), Segment(13, 4., 7., 'Câu này cần giọng đọc.')]
            with patch.object(tts, '_synth_all_capcut', return_value=[str(good), str(bad)]), \
                    patch.object(tts, 'change_speed') as speed:
                with self.assertRaisesRegex(RuntimeError, r'TTS còn thiếu giọng.*ID 13'):
                    tts.build_voice_track(rows, directory, total_duration=8., engine='capcut',
                        narrator={'voice': 'BV421_vivn_streaming'}, trim=False, natural_pacing=True)
            speed.assert_not_called()
            self.assertEqual(good.read_bytes(), accepted_bytes)
            self.assertFalse(bad.exists(), 'Corrupt cache must not be reused on the next attempt')

    def test_empty_trim_result_keeps_the_valid_synthesized_original(self):
        with tempfile.TemporaryDirectory() as directory:
            good = Path(directory)/'accepted.wav'
            empty = Path(directory)/'trim_00000.wav'
            for path, frames in ((good, 16000), (empty, 0)):
                with wave.open(str(path), 'wb') as audio:
                    audio.setnchannels(1)
                    audio.setsampwidth(2)
                    audio.setframerate(16000)
                    audio.writeframes(b'\x01\x00' * frames)
            accepted_bytes = good.read_bytes()
            with patch.object(tts, '_synth_all_capcut', return_value=[str(good)]), \
                    patch.object(tts, 'trim_silence', return_value=str(empty)):
                with self.assertRaisesRegex(RuntimeError, r'TTS còn thiếu giọng.*ID 42'):
                    tts.build_voice_track([Segment(42, 0., 3., 'Nội dung cần đọc.')], directory,
                        total_duration=4., engine='capcut', narrator={'voice': 'BV421_vivn_streaming'})
            self.assertEqual(good.read_bytes(), accepted_bytes)
            self.assertFalse(empty.exists())

    def test_corrupt_speed_conversion_stops_and_preserves_valid_original(self):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory)/'accepted.wav'
            with wave.open(str(original), 'wb') as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(16000)
                audio.writeframes(b'\x01\x00' * 16000)
            accepted_bytes = original.read_bytes()
            transformed = []

            def broken_conversion(_source, target, _speed, **_kwargs):
                Path(target).write_bytes(b'corrupt converted audio')
                transformed.append(Path(target))

            with patch.object(tts, '_synth_all_capcut', return_value=[str(original)]), \
                    patch.object(tts, 'change_speed', side_effect=broken_conversion):
                with self.assertRaisesRegex(RuntimeError, r'TTS còn thiếu giọng.*ID 42'):
                    tts.build_voice_track([Segment(42, 0., .6, 'Nội dung cần đọc.')], directory,
                        total_duration=2., engine='capcut', narrator={'voice': 'BV421_vivn_streaming'},
                        trim=False, max_overhang=0., max_speed=2., natural_pacing=True,
                        natural_max_speed=2.)
            self.assertTrue(transformed)
            self.assertEqual(original.read_bytes(), accepted_bytes)
            self.assertTrue(all(not path.exists() for path in transformed))


if __name__ == '__main__':
    unittest.main()
