import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autodub.srt_utils import Segment
from autodub.video.sync_check import (
    SyncCheckFailed, assert_sync_allows_render, check_dub_sync,
    max_start_drift, pick_cue_segments, verdict_from_metrics,
)


class SyncCheckTests(unittest.TestCase):
    def check(self, segments, *, duration=20., native=19.312,
              actual=None, volumes=None, **kwargs):
        with tempfile.TemporaryDirectory() as folder:
            dub = Path(folder) / 'dub.wav'
            dub.touch()
            with patch('autodub.video.sync_check.ffprobe_duration',
                       return_value=duration if actual is None else actual), \
                 patch('autodub.video.sync_check.mean_volume_db',
                       side_effect=volumes or (lambda *_: -20.)) as probe:
                result = check_dub_sync('', str(dub), segments,
                    out_dir=folder, duration=duration, native_dub_duration=native,
                    make_previews=False, **kwargs)
            return result, probe.call_args_list

    @staticmethod
    def measured_rows():
        return [dict(start=at, end=at+1., text='Có lời thoại.',
                     placed=at+.3, voice_dur=1.) for at in (2., 6., 10., 14.)]

    def test_padded_tail_after_last_measured_voice_is_not_missing_speech(self):
        result, _ = self.check(self.measured_rows(), allowed_start_shift_s=.3)
        self.assertEqual(result['verdict'], 'ok')
        self.assertEqual(result['duration_short_s'], 0.)
        self.assertAlmostEqual(result['native_tail_padding_s'], .688)
        self.assertEqual(result['expected_speech_end_s'], 15.3)
        self.assertTrue(result['speech_coverage_known'])

    def test_energy_samples_use_actual_placements(self):
        rows = self.measured_rows()
        def volume(_path, at, width=.4):
            return -20. if any(abs(at-row['placed']) < .001 for row in rows) else -90.
        result, calls = self.check(rows, volumes=volume)
        self.assertEqual(result['speech_hits'], 4)
        self.assertEqual([call.args[1] for call in calls], [2.3, 6.3, 10.3, 14.3])
        self.assertEqual(result['early_votes'], 0)

    def test_normal_onset_pause_is_retried_inside_spoken_window(self):
        rows = self.measured_rows()
        def volume(_path, at, width=.4):
            return -20. if any(abs(at-(row['placed']+.3)) < .001 for row in rows) else -90.
        result, calls = self.check(rows, volumes=volume)
        self.assertEqual(result['speech_hits'], 4)
        self.assertEqual(len(calls), 8)
        for call in calls:
            at, width = call.args[1:]
            self.assertTrue(any(row['placed'] <= at and at+width <= row['placed']+1.001
                                for row in rows))

    def test_manifest_measures_complete_utterances_and_source_drift(self):
        units = [dict(start=2.3, end=4.3, duration=2., source_start=2.,
                      source_end=4., text='Một cụm giọng hoàn chỉnh.')]
        result, calls = self.check([Segment(1, 2., 3., 'Cue con.')],
                                  speech_segments=units, allowed_start_shift_s=.3)
        self.assertEqual(result['max_drift_s'], .3)
        self.assertEqual(result['expected_speech_end_s'], 4.3)
        self.assertTrue(result['speech_coverage_known'])
        self.assertAlmostEqual(calls[0].args[1], 2.3)

    def test_native_truncation_cannot_be_hidden_by_final_padding(self):
        result, _ = self.check(self.measured_rows(), native=10.)
        self.assertEqual(result['verdict'], 'fail')
        self.assertAlmostEqual(result['speech_tail_short_s'], 5.3)
        with self.assertRaises(SyncCheckFailed):
            assert_sync_allows_render(result)

    def test_short_missing_last_word_is_also_blocked(self):
        result, _ = self.check(self.measured_rows(), native=15.)
        self.assertEqual(result['verdict'], 'fail')
        self.assertAlmostEqual(result['speech_tail_short_s'], .3)

    def test_tiny_container_rounding_difference_does_not_fail(self):
        result, _ = self.check(self.measured_rows(), native=15.298)
        self.assertEqual(result['verdict'], 'ok')

    def test_unpadded_delivery_is_still_reported(self):
        result, _ = self.check(self.measured_rows(), actual=18., native=18.)
        self.assertEqual(result['duration_short_s'], 2.)
        self.assertEqual(result['verdict'], 'warn')

    def test_unknown_speech_coverage_does_not_suppress_legacy_warning(self):
        result, _ = self.check([Segment(1, 2., 3., 'Lời thoại.')])
        self.assertFalse(result['speech_coverage_known'])
        self.assertAlmostEqual(result['duration_short_s'], .688)
        self.assertEqual(result['verdict'], 'warn')

    def test_silent_measured_windows_still_fail(self):
        result, _ = self.check(self.measured_rows(), volumes=lambda *_: -90.)
        self.assertEqual(result['verdict'], 'fail')
        self.assertEqual(result['speech_hits'], 0)

    def test_allowed_shift_does_not_hide_real_drift(self):
        self.assertEqual(verdict_from_metrics(.3, 0, 1., 0, 8,
                         allowed_start_shift_s=.3), 'ok')
        self.assertEqual(verdict_from_metrics(.4, 0, 1., 0, 8,
                         allowed_start_shift_s=.3), 'warn')
        result, _ = self.check(self.measured_rows(), placements_max_drift=-6.)
        self.assertEqual(result['verdict'], 'fail')
        self.assertEqual(result['max_drift_s'], 6.)

    def test_starting_early_counts_as_drift(self):
        self.assertAlmostEqual(max_start_drift([
            dict(start=4.7, end=5.7, source_start=5., source_end=6., text='Câu.')]), .3)

    def test_single_cue_selection_does_not_divide_by_zero(self):
        rows = self.measured_rows()
        self.assertEqual(pick_cue_segments(rows, 1), [rows[2]])


if __name__ == '__main__':
    unittest.main()
