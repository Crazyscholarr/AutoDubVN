import math
import os
import tempfile
import unittest
import wave

import numpy as np

from autodub import overlays
from autodub.semantic import stamp_display_cues_to_speech
from autodub.srt_utils import Segment
from autodub.subtitle_timing import (
    align_cues_to_voice, anchor_time, build_anchors, detect_voiced,
    speech_weight, voiced_intervals,
)
from autodub.vi_clauses import display_clauses

RATE = 16000


def tone_track(layout):
    """layout: [(seconds, voiced_bool), ...] -> float32 mono samples."""
    parts = []
    for seconds, voiced in layout:
        n = int(round(seconds * RATE))
        if voiced:
            t = np.arange(n) / RATE
            parts.append(0.4 * np.sin(2 * math.pi * 220 * t) * (1 + 0.3 * np.sin(2 * math.pi * 5 * t)))
        else:
            parts.append(np.random.default_rng(0).normal(0, 1e-4, n))
    return np.concatenate(parts).astype(np.float32)


def write_wav(path, samples):
    pcm = (np.clip(samples, -1, 1) * 32767).astype('<i2')
    with wave.open(path, 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(pcm.tobytes())


class VoiceActivityTests(unittest.TestCase):
    def test_detects_phrases_and_pause(self):
        samples = tone_track([(.2, False), (.8, True), (.3, False), (.6, True), (.1, False)])
        spans = detect_voiced(samples, RATE)
        self.assertEqual(len(spans), 2)
        self.assertAlmostEqual(spans[0][0], .2, delta=.03)
        self.assertAlmostEqual(spans[0][1], 1.0, delta=.03)
        self.assertAlmostEqual(spans[1][0], 1.3, delta=.03)
        self.assertAlmostEqual(spans[1][1], 1.9, delta=.03)

    def test_short_stop_closures_do_not_split_words(self):
        samples = tone_track([(.3, True), (.05, False), (.3, True)])
        self.assertEqual(len(detect_voiced(samples, RATE)), 1)

    def test_file_reader_and_missing_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'clip.wav')
            write_wav(path, tone_track([(.1, False), (.5, True), (.2, False)]))
            spans = voiced_intervals(path)
            self.assertEqual(len(spans), 1)
            self.assertAlmostEqual(spans[0][0], .1, delta=.03)
            self.assertIs(voiced_intervals(path), spans, 'cached by path/size/mtime')
        self.assertIsNone(voiced_intervals(os.path.join(folder, 'gone.wav')))
        self.assertIsNone(voiced_intervals(None))


class AlignmentTests(unittest.TestCase):
    def test_speech_weight_reads_numbers(self):
        self.assertGreater(speech_weight('năm 2026'), speech_weight('năm nay'))
        self.assertEqual(speech_weight(''), 1.0)

    def test_boundary_snaps_to_real_pause(self):
        texts = ['Xin chào các bạn,', 'hôm nay trời rất đẹp.']
        voiced = [(.06, 1.2), (1.6, 2.6)]
        windows = align_cues_to_voice(texts, 2.7, voiced)
        self.assertEqual(windows, [(.06, 1.2), (1.6, 2.6)])

    def test_short_breath_keeps_caption_on_screen(self):
        windows = align_cues_to_voice(['Một hai ba,', 'bốn năm sáu.'], 2.0, [(0., .9), (1.05, 1.9)])
        self.assertEqual(windows[0][1], windows[1][0], 'no flicker across a 150 ms breath')
        self.assertEqual(windows[1][0], 1.05)

    def test_skewed_text_still_uses_the_nearest_pause(self):
        # Estimated boundary (by syllables) lands 0.3 s away from the real pause.
        windows = align_cues_to_voice(['Ừ,', 'được rồi đi thôi nào.'], 2.0, [(0., .6), (.9, 1.9)])
        self.assertEqual(windows[0], (0., .6))
        self.assertEqual(windows[1], (.9, 1.9))

    def test_without_pauses_splits_by_syllables_over_voiced_time(self):
        windows = align_cues_to_voice(['một hai', 'ba bốn năm sáu bảy tám'], 2.2, [(.2, 2.2)])
        self.assertEqual(windows[0][0], .2)
        self.assertAlmostEqual(windows[0][1], .2 + 2.0 * 2 / 8, places=3)
        self.assertEqual(windows[1][1], 2.2)

    def test_monotonic_with_many_tiny_cues(self):
        windows = align_cues_to_voice(['a'] * 6, .3, [(.0, .3)])
        self.assertEqual(len(windows), 6)
        for (s0, e0), (s1, e1) in zip(windows, windows[1:]):
            self.assertLessEqual(e0, s1 + 1e-9)
            self.assertLess(s1, e1)
        self.assertLessEqual(windows[-1][1], .3 + 1e-9)

    def test_unusable_inputs_return_none(self):
        self.assertIsNone(align_cues_to_voice(['a'], 1.0, None))
        self.assertIsNone(align_cues_to_voice(['a'], 1.0, []))
        self.assertIsNone(align_cues_to_voice([], 1.0, [(0, 1)]))


class StampingTests(unittest.TestCase):
    def test_tts_stamping_follows_measured_voice(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = os.path.join(folder, 'final.wav')
            # 60 ms pad, phrase, 400 ms comma pause, phrase, pad.
            write_wav(clip, tone_track([(.06, False), (1.1, True), (.4, False), (1.0, True), (.06, False)]))
            display = [Segment(1, 10, 11, 'Xin chào các bạn,'), Segment(2, 12, 13, 'hôm nay trời rất đẹp.')]
            unit = Segment(1, 10, 13, ' '.join(s.text for s in display), audio_path=clip,
                           placed_start=10.0, voice_duration=2.62, speed=1.1)
            self.assertEqual(stamp_display_cues_to_speech(display, [unit], {}, spans=[(0, 2)]), 2)
            self.assertAlmostEqual(display[0].start, 10.06, delta=.03)
            self.assertAlmostEqual(display[0].end, 11.16, delta=.03)
            self.assertAlmostEqual(display[1].start, 11.56, delta=.03)
            self.assertAlmostEqual(display[1].end, 12.56, delta=.03)
            self.assertEqual(display[1].placed_start, display[1].start)
            self.assertEqual(display[0].speed, 1.1)

    def test_disabled_or_unreadable_audio_keeps_proportional_fallback(self):
        display = [Segment(1, 0, 1, 'một hai'), Segment(2, 1, 2, 'ba bốn')]
        unit = Segment(1, 0, 2, 'x', audio_path='missing.wav', placed_start=0.0, voice_duration=2.0)
        stamp_display_cues_to_speech(display, [unit], {'acoustic_subtitles': False}, spans=[(0, 2)])
        self.assertEqual((display[0].start, display[0].end, display[1].end), (0, 1.0, 2.0))


class DisplayTimingTests(unittest.TestCase):
    def test_anchor_time_snaps_to_member_edges(self):
        anchors = build_anchors([(0., 1., 'Câu một.'), (1.5, 3., 'Câu hai dài hơn.')])
        self.assertEqual(anchor_time(anchors, len('Câu một.')), (1., 1.5))
        clock, same = anchor_time(anchors, anchors[1][0] + 8)
        self.assertEqual(clock, same)
        self.assertTrue(1.5 < clock < 3.)

    def test_hardsub_sentence_split_uses_measured_cue_boundaries(self):
        cues = [Segment(1, 0, 1, 'Anh định đi đâu vào giờ này vậy,', placed_start=5.0, voice_duration=1.0,
                        speech_group='speech:1'),
                Segment(2, 1, 2, 'mau quay về nhà ngay cho mẹ đi.', placed_start=6.6, voice_duration=1.4,
                        speech_group='speech:1')]
        clauses = display_clauses(cues, {}, use_placed=True)
        self.assertEqual(len(clauses), 1)
        self.assertTrue(getattr(clauses[0], 'timing_anchors', None))
        events = overlays._sentence_events(clauses[0].start, clauses[0].end,
                                           clauses[0].text, clauses[0].timing_anchors)
        self.assertEqual([round(e[0], 3) for e in events], [5.0, 6.6])
        self.assertEqual(round(events[0][1], 3), 6.0)
        self.assertEqual(round(events[1][1], 3), 8.0)

    def test_source_timed_caption_lasts_while_original_speech_continues(self):
        seg = Segment(1, 2.0, 7.0, 'Ngắn thôi.', voice_duration=1.2)
        start, end = overlays._display_window(seg, 2.0, 7.0, seg.text, dict(overlays.DEFAULT_SUB_STYLE), voiced=False)
        self.assertEqual((start, end), (2.0, 7.0))
        start, end = overlays._display_window(seg, 2.0, 2.2, seg.text, dict(overlays.DEFAULT_SUB_STYLE), voiced=False)
        self.assertAlmostEqual(end - start, .9, msg='too-short cue extended to min_duration')

    def test_chunk_segments_respect_clock_mode(self):
        from autodub.server.render import _local_segments_for_chunk
        seg = Segment(1, 62.0, 64.0, 'Xin chào.', placed_start=62.5, voice_duration=1.0)
        source = _local_segments_for_chunk([seg], 60.0, 60.0, use_placed=False)[0]
        self.assertEqual((source.start, source.end, source.placed_start), (2.0, 4.0, None))
        voice = _local_segments_for_chunk([seg], 60.0, 60.0, use_placed=True)[0]
        self.assertEqual((voice.placed_start, voice.voice_duration), (2.5, 1.0))


if __name__ == '__main__':
    unittest.main()
