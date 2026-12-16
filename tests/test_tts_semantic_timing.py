import os
import json
import tempfile
import unittest
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch

from autodub.srt_utils import Segment
from autodub.tts.timeline import build_voice_track, NaturalPacingRequired


class TTSSemanticTimingTests(unittest.TestCase):
    def build(self, segments, natural_durations, *, max_overhang=.75):
        measured = {}
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            async def synth(units, workdir, *args, **kwargs):
                self.assertEqual(len(units), len(natural_durations))
                clips = [os.path.join(workdir, f'raw_{i}.wav') for i in range(len(units))]
                measured.update(zip(clips, natural_durations))
                return clips

            def change(clip, output, speed, max_duration=None):
                duration = measured[clip] / speed
                measured[output] = min(duration, max_duration) if max_duration is not None else duration

            stack.enter_context(patch('autodub.tts.timeline._synth_all', side_effect=synth))
            stack.enter_context(patch('autodub.tts.timeline.ffprobe_duration', side_effect=lambda p: measured[p]))
            speed = stack.enter_context(patch('autodub.tts.timeline.change_speed', side_effect=change))
            stack.enter_context(patch('autodub.tts.timeline.log'))
            stack.enter_context(patch('autodub.tts.timeline.active_cancel_event', return_value=None))
            clips, starts, placements = build_voice_track(segments, folder, total_duration=5,
                narrator={'voice': 'vi-VN-NamMinhNeural', 'pitch': '+0Hz'}, semantic_cfg={},
                sync_mode='cascade', lock_av=False, max_speed=1.6, min_gap=.08,
                max_overhang=max_overhang, trim=False)
            return starts, placements, speed.call_args_list

    def test_semantic_clip_borrows_configured_nearby_silence_without_acceleration(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 2, 3, 'Câu sau.')]
        starts, placements, changes = self.build(rows, [1.5, 1.0])
        self.assertEqual(starts, [0, 2], 'semantic speech retains strict start locks')
        self.assertEqual(placements[0].speed, 1.0)
        self.assertAlmostEqual(placements[0].final_dur, 1.5)
        self.assertFalse(placements[0].trimmed)
        self.assertEqual(changes, [])
        self.assertEqual((rows[0].start, rows[0].end), (0, 1.5),
            'display follows the full fitted speech interval')

    def test_following_voice_limits_silence_borrowing_and_keeps_minimum_gap(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 1.4, 2.4, 'Câu sau.')]
        _, placements, changes = self.build(rows, [1.5, 1.0])
        self.assertAlmostEqual(placements[0].final_dur, 1.32)
        self.assertAlmostEqual(placements[0].speed, 1.5/1.32, places=4)
        self.assertFalse(placements[0].trimmed)
        self.assertLessEqual(placements[0].placed_end, placements[1].placed_start-.08+1e-8)
        self.assertEqual(len(changes), 1)

    def test_touching_next_voice_provides_no_extra_silence_budget(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 1, 2, 'Câu sau.')]
        _, placements, _ = self.build(rows, [1.5, 1.0])
        self.assertAlmostEqual(placements[0].final_dur, 1.0)
        self.assertEqual(placements[0].speed, 1.5)
        self.assertLessEqual(placements[0].placed_end, placements[1].placed_start)

    def test_zero_allowance_preserves_explicit_no_overhang_policy(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 2, 3, 'Câu sau.')]
        _, placements, changes = self.build(rows, [1.5, 1.0], max_overhang=0)
        self.assertAlmostEqual(placements[0].final_dur, 1.0)
        self.assertEqual(placements[0].speed, 1.5)
        self.assertEqual(len(changes), 1)

    def test_configured_overhang_is_capped_even_with_a_long_following_silence(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 4, 5, 'Câu sau.')]
        _, placements, _ = self.build(rows, [2.0, 1.0])
        self.assertAlmostEqual(placements[0].final_dur, 1.75)
        self.assertAlmostEqual(placements[0].speed, 2/1.75, places=4)
        self.assertFalse(placements[0].trimmed)


class TTSNaturalPacingTests(unittest.TestCase):
    @contextmanager
    def fixture(self, natural_durations, *, transform_error=None, transformed_extra=0.):
        measured = {}
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            async def synth(units, workdir, *args, **kwargs):
                clips = [os.path.join(workdir, f'raw_{i}.wav') for i in range(len(units))]
                measured.update(zip(clips, natural_durations))
                return clips

            def change(clip, output, speed, max_duration=None):
                self.assertIsNone(max_duration, 'natural pacing must never cut speech tails')
                if transform_error:
                    raise transform_error
                measured[output] = measured[clip]/speed + transformed_extra

            stack.enter_context(patch('autodub.tts.timeline._synth_all', side_effect=synth))
            stack.enter_context(patch('autodub.tts.timeline.ffprobe_duration', side_effect=lambda p: measured[p]))
            speed = stack.enter_context(patch('autodub.tts.timeline.change_speed', side_effect=change))
            stack.enter_context(patch('autodub.tts.timeline.log'))
            stack.enter_context(patch('autodub.tts.timeline.active_cancel_event', return_value=None))
            report = Path(folder)/'movie.tts_overflow.json'
            defaults = dict(workdir=folder, total_duration=5, engine='edge', trim=False,
                narrator={'voice': 'vi-VN-NamMinhNeural', 'pitch': '+0Hz'},
                fail_report_path=str(Path(folder)/'movie.tts_loi.txt'), natural_pacing=True,
                max_speed=1.6, max_overhang=.75, min_gap=.08, sync_mode='cascade', lock_av=False)
            yield defaults, speed, report

    def test_natural_fit_uses_original_rate_and_clears_old_overflow_report(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 2, 3, 'Câu sau.')]
        with self.fixture([1.5, 1.0]) as (defaults, changes, report):
            report.write_text('{"count":1}', encoding='utf-8')
            _, starts, placements = build_voice_track(rows, **defaults)
            self.assertEqual(starts, [0, 2], 'natural policy must enforce strict starts even without semantic grouping')
            self.assertEqual([placement.speed for placement in placements], [1., 1.])
            changes.assert_not_called()
            self.assertFalse(report.exists())

    def test_natural_policy_caps_acceleration_at_ten_percent(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 2, 3, 'Câu sau.')]
        with self.fixture([1.925, 1.0]) as (defaults, changes, _):
            _, _, placements = build_voice_track(rows, **defaults)
            self.assertAlmostEqual(placements[0].speed, 1.1)
            self.assertAlmostEqual(placements[0].final_dur, 1.75)
            self.assertFalse(placements[0].trimmed)
            self.assertEqual(changes.call_count, 1)
            self.assertEqual(changes.call_args.args[2], 1.1)

    def test_too_long_sentence_stops_before_any_speed_transform_or_truncation(self):
        rows = [Segment(1, 0, 1, 'Câu dài quá khung.'), Segment(2, 2, 3, 'Câu sau.')]
        with self.fixture([2.2, 1.0]) as (defaults, changes, report):
            # trim_overflow=False cannot bypass the natural pacing safety plan.
            with self.assertRaisesRegex(NaturalPacingRequired, 'tốc độ đọc tự nhiên') as raised:
                build_voice_track(rows, **defaults, trim_overflow=False)
            changes.assert_not_called()
            saved = json.loads(report.read_text(encoding='utf-8'))
            self.assertTrue(saved['natural_pacing'])
            self.assertEqual(saved['phase'], 'planning')
            self.assertEqual(raised.exception.report, saved)
            self.assertEqual(saved['clips'][0]['speed'], 1.1)
            self.assertEqual(saved['clips'][0]['slot_s'], 1.75)
            self.assertAlmostEqual(saved['clips'][0]['cut_s'], .25,
                msg='deficit is natural/speed minus slot, not natural minus slot')

    def test_failed_atempo_cannot_return_original_that_overruns_safe_slot(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 2, 3, 'Câu sau.')]
        with self.fixture([1.925, 1.0], transform_error=RuntimeError('ffmpeg failed')) as (defaults, changes, report):
            with self.assertRaisesRegex(RuntimeError, 'không cắt đuôi'):
                build_voice_track(rows, **defaults)
            self.assertEqual(changes.call_count, 1, 'there must be no second truncation guard call')
            saved = json.loads(report.read_text(encoding='utf-8'))
            self.assertEqual(saved['phase'], 'measured')
            self.assertEqual(saved['clips'][0]['measured_s'], 1.925)
            self.assertEqual(saved['clips'][0]['cut_s'], .175)

    def test_measured_transformed_overrun_stops_without_tail_guard(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 2, 3, 'Câu sau.')]
        with self.fixture([1.925, 1.0], transformed_extra=.1) as (defaults, changes, report):
            with self.assertRaisesRegex(RuntimeError, 'Dừng trước khi ghép'):
                build_voice_track(rows, **defaults)
            self.assertEqual(changes.call_count, 1)
            self.assertEqual(json.loads(report.read_text(encoding='utf-8'))['phase'], 'measured')

    def test_explicit_lower_natural_cap_and_next_voice_bounds_remain_effective(self):
        rows = [Segment(1, 0, 1, 'Câu đầu.'), Segment(2, 1.4, 2.4, 'Câu sau.')]
        with self.fixture([1.386, 1.0]) as (defaults, changes, _):
            _, starts, placements = build_voice_track(rows, **defaults, natural_max_speed=1.05)
            self.assertEqual(starts, [0, 1.4])
            self.assertEqual(placements[0].speed, 1.05)
            self.assertLessEqual(placements[0].placed_end, starts[1]-.08+1e-8)

    def test_alternate_voices_change_between_sentences_not_inside_continuations(self):
        rows = [Segment(7, 0, 2.048, 'Linh căn thứ sáu hiếm có này cũng thành trò', semantic_group='s7'),
                Segment(8, 2.48, 2.741, 'cười.', semantic_group='s8'),
                Segment(9, 3.5, 4.5, 'Một câu khác.', semantic_group='s9')]
        with self.fixture([2.414, 1.0]) as (defaults, changes, _):
            _, starts, placements = build_voice_track(rows, **defaults,
                semantic_cfg={}, voice_mode='alternate')
            self.assertEqual(len(placements), 2)
            self.assertEqual(starts, [0, 3.5])
            self.assertEqual(rows[0].voice, rows[1].voice)
            self.assertNotEqual(rows[1].voice, rows[2].voice)
            self.assertEqual(rows[0].speech_group, rows[1].speech_group)
            self.assertNotEqual(rows[1].speech_group, rows[2].speech_group)
            changes.assert_not_called()

    def test_cached_alternate_tags_do_not_split_a_new_narrator_sentence(self):
        rows = [Segment(7,0,2.048,'Linh căn thứ sáu hiếm có này cũng thành trò',
                        voice='old-male', speech_group='speech:7'),
                Segment(8,2.48,2.741,'cười.', voice='old-female', speech_group='speech:8')]
        with self.fixture([2.414]) as (defaults, changes, _):
            _, _, placements = build_voice_track(rows, **defaults, semantic_cfg={}, voice_mode='narrator')
            self.assertEqual(len(placements), 1)
            self.assertEqual(rows[0].voice, rows[1].voice)
            self.assertEqual(rows[0].speech_group, rows[1].speech_group)
            changes.assert_not_called()


if __name__ == '__main__':
    unittest.main()
