import math
import shutil
import subprocess
import tempfile
import unittest
import wave
from unittest.mock import patch
from pathlib import Path

import numpy as np

from scripts.verify_measured_pacing import (
    RATE, compare_waveform, decode_audio, prior_coverage, silence_summary, silent_placements,
    mixer_boundary_targets,
    prepare_locked_background,
    exported_loudness_evidence,
    select_random_sample_ids,
)


class WaveformVerificationTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_loudness_reuse_requires_every_decoded_sample_and_clock_to_match(self):
        with tempfile.TemporaryDirectory() as folder:
            a = Path(folder)/'original.m4a'
            b = Path(folder)/'copied.mp4'
            changed = Path(folder)/'changed.m4a'
            delayed = Path(folder)/'delayed.mp4'
            subprocess.run(['ffmpeg','-v','error','-y','-f','lavfi','-i',
                'sine=frequency=337:sample_rate=48000:duration=1.2', '-ac','2','-c:a','aac',str(a)],
                capture_output=True,check=True)
            subprocess.run(['ffmpeg','-v','error','-y','-i',str(a),'-c:a','copy',str(b)],
                capture_output=True,check=True)
            subprocess.run(['ffmpeg','-v','error','-y','-i',str(a),'-af','volume=0.5',
                '-c:a','aac',str(changed)],capture_output=True,check=True)
            subprocess.run(['ffmpeg','-v','error','-y','-itsoffset','0.2','-i',str(a),
                '-copyts','-c:a','copy',str(delayed)],capture_output=True,check=True)
            master = dict(audio=str(a),final_loudness=dict(input_i=-16.,input_tp=-2.75))
            with patch('autodub.tts.mastering.analyse_loudness',return_value=dict(input_i=-22.,input_tp=-8.)) as measure:
                stats, evidence = exported_loudness_evidence(b, master)
                self.assertTrue(evidence['complete_samples_identical'])
                self.assertEqual(stats,master['final_loudness'])
                measure.assert_not_called()
                stats, evidence = exported_loudness_evidence(changed,master)
                self.assertFalse(evidence['complete_samples_identical'])
                self.assertEqual(stats['input_tp'],-8.)
                measure.assert_called_once_with(changed)
                measure.reset_mock()
                _, evidence = exported_loudness_evidence(delayed,master)
                self.assertFalse(evidence['complete_samples_identical'])
                measure.assert_called_once_with(delayed)

    def setUp(self):
        self.rate = RATE
        t = np.arange(self.rate) / self.rate
        envelope = .06 + .07 * np.sin(2 * math.pi * 3.7 * t) ** 2
        self.reference = envelope * (
            np.sin(2 * math.pi * (170 * t + 160 * t * t)) +
            .35 * np.sin(2 * math.pi * (487 * t + 87 * t * t)))
        self.offset = round(.35 * self.rate)
        self.window = np.zeros(self.reference.size + 2 * self.offset)

    def placed(self, shift=0.0, gain=1.0, missing_tail=0.0):
        result = self.window.copy()
        start = self.offset + round(shift * self.rate)
        length = self.reference.size - round(missing_tail * self.rate)
        result[start:start + length] = self.reference[:length] * gain
        return result

    def test_correct_speech_and_small_clock_quantization_pass(self):
        result = compare_waveform(self.reference, self.placed(.002), .35)
        self.assertTrue(result['passed'], result)
        self.assertAlmostEqual(result['shift_sec'], .002, places=4)

    def test_normalized_gain_is_measured_after_phase_alignment(self):
        t = np.arange(RATE) / RATE
        reference = self.reference + .1 * np.sin(2 * math.pi * 2900 * t)
        observed = self.window.copy()
        at = self.offset + 5  # 0.3125 ms changes a high harmonic's phase.
        observed[at:at + reference.size] = 1.095 * reference
        result = compare_waveform(reference, observed, .35, expected_gain=None)
        self.assertTrue(result['passed'], result)
        self.assertAlmostEqual(result['expected_gain'], 1.095, places=4)
        observed[at + reference.size - round(.08 * RATE):at + reference.size] = 0
        result = compare_waveform(reference, observed, .35, expected_gain=None)
        self.assertFalse(result['passed'])
        self.assertIn('Speech tail missing/changed', result['failures'])

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_fractional_millisecond_chunk_crossing_preserves_every_sample(self):
        from autodub.video.assemble import _mix_batch
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.wav'
            # Resampling is part of the production mixer. Include harmonics
            # which expose even a short repeated/dropped boundary interval.
            rate = 24000
            t = np.arange(round(1.4 * rate)) / rate
            signal = .1 * (np.sin(2 * math.pi * (377*t + 180*t*t)) +
                           .5 * np.sin(2 * math.pi * 2900*t))
            with wave.open(str(source), 'wb') as wav:
                wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(rate)
                wav.writeframes((signal * 32767).astype('<i2').tobytes())
            start_ms = 321.375
            durations = {str(source): 1400.0}
            paths = [Path(folder) / name for name in ('whole.wav', 'first.wav', 'second.wav')]
            for path, window, start in ((paths[0], 2000, 0), (paths[1], 1000, 0), (paths[2], 1000, 1000)):
                _mix_batch([(str(source), start_ms)], window, str(path), 48000,
                    window_start_ms=start, clip_durations_ms=durations)
            def samples(path):
                with wave.open(str(path), 'rb') as wav:
                    return np.frombuffer(wav.readframes(wav.getnframes()), dtype='<i2')
            np.testing.assert_array_equal(samples(paths[0]),
                np.concatenate([samples(paths[1]), samples(paths[2])]))
            resampled = Path(folder) / 'resampled.wav'
            negative = Path(folder) / 'negative.wav'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(source),
                '-ac', '2', '-ar', '48000', str(resampled)], capture_output=True, check=True)
            _mix_batch([(str(source), -start_ms)], 1000, str(negative), 48000,
                clip_durations_ms=durations)
            skip = round(start_ms * 48000 / 1000) * 2
            np.testing.assert_array_equal(samples(negative), samples(resampled)[skip:skip + 96000])

    def test_tenth_second_shift_fails_despite_perfect_correlation(self):
        result = compare_waveform(self.reference, self.placed(.1), .35)
        self.assertFalse(result['passed'])
        self.assertIn('Decoded speech timing shift >= .1s', result['failures'])
        self.assertGreater(result['correlation'], .99)

    def test_missing_speech_cannot_pass_from_background_energy(self):
        rng = np.random.default_rng(42)
        background = rng.normal(0, .3, self.window.size)
        result = compare_waveform(self.reference, .015811 * background, .35,
            background=background, background_gain=.015811, expected_gain=.5)
        self.assertFalse(result['passed'])
        self.assertIn('Missing speech or unexpected speech gain', result['failures'])

    def test_quiet_original_mix_is_subtracted(self):
        rng = np.random.default_rng(42)
        background = rng.normal(0, .3, self.window.size)
        result = compare_waveform(self.reference, self.placed(gain=.5) + .015811 * background, .35,
            background=background, background_gain=.015811, expected_gain=.5)
        self.assertTrue(result['passed'], result)
        self.assertAlmostEqual(result['gain'], .5, places=5)

    def test_lost_short_tail_fails_even_when_whole_clip_correlation_is_high(self):
        result = compare_waveform(self.reference, self.placed(missing_tail=.08), .35)
        self.assertGreater(result['correlation'], .85)
        self.assertFalse(result['passed'])
        self.assertIn('Speech tail missing/changed', result['failures'])

    def test_wrong_clip_fails(self):
        rng = np.random.default_rng(7)
        result = compare_waveform(self.reference, rng.normal(0, .1, self.window.size), .35)
        self.assertFalse(result['passed'])

    def test_dynamic_gain_cannot_certify_missing_or_unrelated_speech(self):
        for observed in (self.window, np.random.default_rng(7).normal(0, .1, self.window.size)):
            with self.subTest(silent=not np.any(observed)):
                result = compare_waveform(self.reference, observed, .35, expected_gain=None)
                self.assertFalse(result['passed'], result)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_real_aac_decoding_preserves_speech_and_tail_match(self):
        with tempfile.TemporaryDirectory() as directory:
            wav_path = Path(directory) / 'voice.wav'
            aac_path = Path(directory) / 'mixed.m4a'
            with wave.open(str(wav_path), 'wb') as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(RATE)
                stream.writeframes((self.placed(gain=.5) * 32767).astype('<i2').tobytes())
            subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
                '-i', str(wav_path), '-c:a', 'aac', '-b:a', '192k', str(aac_path)],
                capture_output=True, check=True)
            result = compare_waveform(self.reference, decode_audio(aac_path), .35, expected_gain=.5)
            self.assertTrue(result['passed'], result)
            self.assertLess(abs(result['shift_sec']), .01)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_background_reference_locks_samples_and_caches_by_duration(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source.wav'
            with wave.open(str(source), 'wb') as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(RATE)
                stream.writeframes((self.reference * 32767).astype('<i2').tobytes())
            cache = Path(directory) / 'cache'
            first = prepare_locked_background(source, 1.2, cache)
            stamp = first.stat().st_mtime_ns
            self.assertEqual(first, prepare_locked_background(source, 1.2, cache))
            self.assertEqual(first.stat().st_mtime_ns, stamp)
            self.assertEqual(decode_audio(first).size, round(1.2 * RATE))
            self.assertNotEqual(first, prepare_locked_background(source, 1.3, cache))

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg unavailable')
    def test_voice_eq_reference_matches_eq_processed_dub_and_still_catches_cut_tail(self):
        from autodub.tts.presets import apply_voice_eq, get_voice_eq_filter
        with tempfile.TemporaryDirectory() as directory:
            raw_clip = Path(directory) / 'clip.wav'
            dub_raw = Path(directory) / 'dub_raw.wav'
            dub_eq = Path(directory) / 'dub_eq.wav'
            dub_cut = Path(directory) / 'dub_cut.wav'
            # Save 48 kHz mono reference clip and 48 kHz stereo timeline dub,
            # mirroring assemble_timeline_audio + apply_voice_eq in pipeline.py.
            with wave.open(str(raw_clip), 'wb') as stream:
                stream.setnchannels(1)
                stream.setsampwidth(2)
                stream.setframerate(RATE)
                stream.writeframes((self.reference * 32767).astype('<i2').tobytes())
            for out_path, sig in ((dub_raw, self.placed()), (dub_cut, self.placed(missing_tail=.08))):
                stereo = np.column_stack([sig, sig]).reshape(-1)
                tmp = out_path.with_suffix('.16k.wav')
                with wave.open(str(tmp), 'wb') as stream:
                    stream.setnchannels(2)
                    stream.setsampwidth(2)
                    stream.setframerate(RATE)
                    stream.writeframes((stereo * 32767).astype('<i2').tobytes())
                subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
                    '-i', str(tmp), '-ar', '48000', '-ac', '2', '-c:a', 'pcm_s16le', str(out_path)],
                    capture_output=True, check=True)
            eq_id = 'review_phim'
            apply_voice_eq(str(dub_raw), str(dub_eq), eq_id)
            apply_voice_eq(str(dub_cut), str(dub_cut), eq_id)
            eq_af = f"aresample=48000,{get_voice_eq_filter(eq_id)}"
            eq_ref = decode_audio(raw_clip, af=eq_af)
            ok = compare_waveform(eq_ref, decode_audio(dub_eq), .35)
            self.assertTrue(ok['passed'], ok)
            self.assertGreater(ok['correlation'], .95)
            self.assertGreater(ok['tail_correlation'], .95)
            cut = compare_waveform(eq_ref, decode_audio(dub_cut), .35)
            self.assertFalse(cut['passed'], cut)
            self.assertIn('Speech tail missing/changed', cut['failures'])


class CoverageAndSilenceTests(unittest.TestCase):
    def test_mixer_crossings_include_both_sides_but_not_exact_endpoint_contact(self):
        units = [dict(start=1., end=120.), dict(start=120., end=121.),
                 dict(start=119.99, end=120.1), dict(start=239.5, end=241.)]
        self.assertEqual(mixer_boundary_targets(units), {2, 3})

    def test_missing_cue_in_a_split_former_group_is_explicit(self):
        targets, coverage = prior_coverage(
            [dict(cue_ids=[1]), dict(cue_ids=[3, 4])],
            dict(clips=[dict(cue_ids=[1, 2]), dict(cue_ids=[3])]))
        self.assertEqual(targets, {0, 1})
        self.assertEqual(coverage['groups_covered'], 1)
        self.assertEqual(coverage['missing_cue_ids'], [2])

    def test_split_and_merged_groups_cover_all_original_ids(self):
        targets, coverage = prior_coverage(
            [dict(cue_ids=[1]), dict(cue_ids=[2, 3])],
            dict(clips=[dict(cue_ids=[1, 2]), dict(cue_ids=[3])]))
        self.assertEqual(targets, {0, 1})
        self.assertEqual(coverage['groups_covered'], 2)
        self.assertEqual(coverage['cue_ids_covered'], 3)

    def test_silence_intervals_are_paired_and_open_tail_is_closed(self):
        result = silence_summary('silence_start: 0\nsilence_end: 0.2 | silence_duration: 0.2\n'
                                 'silence_start: 0.8\n', 1.0)
        self.assertEqual(result['intervals'], [[0., .2], [.8, 1.]])
        self.assertAlmostEqual(result['silence_sec'], .4)
        self.assertAlmostEqual(result['nonsilent_sec'], .6)
        self.assertAlmostEqual(result['trailing_silence_sec'], .2)

    def test_full_silence_is_distinguished_from_no_silence_events(self):
        full = silence_summary('silence_start: 0\nsilence_end: 1.01', 1.)
        voiced = silence_summary('', 1.)
        self.assertEqual(full['nonsilent_sec'], 0)
        self.assertEqual(voiced['nonsilent_sec'], 1)

    def test_sustained_silence_reports_whole_clips_not_short_pauses(self):
        units = [dict(index=1, start=1., end=1.5, duration=.5),
                 dict(index=2, start=2., end=2.5, duration=.5),
                 dict(index=3, start=3., end=3.1, duration=.1)]
        self.assertEqual(silent_placements(units, dict(intervals=[[.9, 2.8], [3., 3.1]])), [1, 2])

    def test_short_clip_random_samples_cover_all_remaining_units_without_false_failure(self):
        short_ids, short_pool = select_random_sample_ids(7, {0}, 15)
        self.assertEqual(short_pool, 6)
        self.assertEqual(sorted(short_ids), [1, 2, 3, 4, 5, 6])
        self.assertGreaterEqual(len(short_ids), min(15, short_pool))
        long_ids, long_pool = select_random_sample_ids(40, {0, 1, 2}, 15)
        self.assertEqual(long_pool, 37)
        self.assertEqual(len(long_ids), 15)
        self.assertFalse(set(long_ids) & {0, 1, 2})


if __name__ == '__main__':
    unittest.main()
