import json
import math
import shutil
import struct
import wave
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from autodub.srt_utils import Segment
from autodub.tts.timeline import (
    _clip_duration, build_voice_track, probe_tempo_clip,
)
from autodub.video.process import _atempo_chain, change_speed
from pacing.config import PacingConfig
from pacing.models import Cue
from pacing.planner import (
    plan, placement_windows, tempo_measurement_key, with_measurements,
)
from pacing.validator import validate_plan


def source_case():
    # These are ordinary independent source clocks; the middle clip needs both
    # a permitted early start and a permitted late start of its next sentence.
    cues = [Cue(105, 2.74, 6.98, 'Ta đã biết chuyện đó.', hard_boundary=True),
            Cue(108, 7.3, 9.14, 'Đó là bí mật của ta, không thể lộ ra.', hard_boundary=True),
            Cue(110, 9.14, 13.06, 'Ngươi muốn hỏi gì?', hard_boundary=True)]
    raw = {105: 3.774, 108: 2.6971666666666665, 110: 2.9900416666666665}
    return cues, raw


def measured_table(result, values):
    return {tempo_measurement_key(unit, factor): duration
            for unit in result.units for factor, duration in values.get(unit.index, {}).items()}


def wav(path, seconds, rate=24000, *, tone=False, terminal_marker=False):
    frames = round(seconds * rate)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1); handle.setsampwidth(2); handle.setframerate(rate)
        samples = (b''.join(struct.pack('<h', int(8000 * math.sin(2 * math.pi *
                            (1500 if terminal_marker and i >= frames - round(.2 * rate) else 337) * i / rate)))
                           for i in range(frames)) if tone else b'\0\0' * frames)
        handle.writeframes(samples)
    return path


def test_measured_joint_fit_retains_true_raw_factor_clocks_and_invariants():
    cues, raw = source_case()
    cfg = PacingConfig()
    before = plan(cues, raw, cfg, video_duration=14., allow_grouping=False)
    assert [unit.index for unit in before.manual_review] == [108]
    table = measured_table(before, {108: {1.25: 2.121583333333333, 1.35: 1.966875}})
    after = plan(cues, raw, cfg, video_duration=14., allow_grouping=False, tempo_durations=table)
    assert not after.manual_review
    target, following = after.units[1:]
    assert target.raw_duration == raw[108]
    assert target.speed == 1.35
    assert target.expected_duration == 1.966875
    assert target.end <= following.start - cfg.min_gap_guard + 1e-9
    assert abs(target.start - cues[1].start) <= cfg.lock_av_tolerance + 1e-9
    assert abs(following.start - cues[2].start) <= cfg.lock_av_tolerance + 1e-9
    measured = with_measurements(after, {unit.index: unit.expected_duration for unit in after.units}, audio_duration=14.)
    assert validate_plan(measured).exportable
    assert after.cues == before.cues and after.config.to_dict() == before.config.to_dict()
    assert target.tail_cut_s == 0


@pytest.mark.parametrize('bad', [None, float('nan'), float('inf'), 0., -1., True, '1.966875', 1.90])
def test_invalid_or_missing_exact_probe_never_becomes_a_fit(bad):
    cues, raw = source_case()
    before = plan(cues, raw, video_duration=14., allow_grouping=False)
    table = measured_table(before, {108: {1.25: None, 1.35: bad}})
    result = plan(cues, raw, video_duration=14., allow_grouping=False, tempo_durations=table)
    assert [unit.index for unit in result.manual_review] == [108]
    assert result.units[1].raw_duration == raw[108]


@pytest.mark.parametrize('change', ['text', 'raw', 'ids'])
def test_tempo_identity_cannot_cross_rewrites_or_cue_ownership(change):
    cues, raw = source_case()
    before = plan(cues, raw, video_duration=14., allow_grouping=False)
    table = measured_table(before, {108: {1.35: 1.966875}})
    if change == 'text':
        cues[1] = replace(cues[1], text='Bí mật đó không thể lộ ra.')
    elif change == 'raw':
        raw[108] += .01
    else:
        cues[1] = replace(cues[1], index=109)
        raw[109] = raw.pop(108)
    result = plan(cues, raw, video_duration=14., allow_grouping=False, tempo_durations=table)
    assert result.units[1].manual_reason


def test_independent_short_question_stays_blocked_with_real_known_candidate():
    cues, raw = source_case()
    cues += [Cue(280, 17.22, 18.164, 'Sao lại thế?', hard_boundary=True),
             Cue(282, 18.164, 18.26, 'Sao vậy', hard_boundary=True),
             Cue(283, 18.42, 20.82, 'Đó là điều ta muốn nói.', hard_boundary=True)]
    raw.update({280: .816625, 282: .6331666666666667, 283: 2.804875})
    before = plan(cues, raw, video_duration=22., allow_grouping=False)
    table = measured_table(before, {108: {1.35: 1.966875}, 282: {1.35: .4342916666666667}})
    result = plan(cues, raw, video_duration=22., allow_grouping=False, tempo_durations=table)
    assert [unit.index for unit in result.manual_review] == [282]
    assert placement_windows(result.units, result.config, 22., tempo_durations=table)[4].slot_effective == pytest.approx(.406)
    assert [unit.cue_ids for unit in result.units] == [(105,), (108,), (110,), (280,), (282,), (283,)]


def test_nonmonotonic_measured_factors_use_exact_shorter_clip():
    cfg = PacingConfig(speed_soft_max=1.251)
    cues = [Cue(1, 1., 2., 'Ta đến.', hard_boundary=True),
            Cue(2, 2.3, 4., 'Ta đi.', hard_boundary=True)]
    raw = {1: 1.6, 2: .5}
    initial = plan(cues, raw, cfg, video_duration=5., allow_grouping=False)
    table = measured_table(initial, {1: {1.25: 1.27, 1.251: 1.28}})
    result = plan(cues, raw, cfg, video_duration=5., allow_grouping=False, tempo_durations=table)
    assert not result.manual_review
    assert result.units[0].speed == 1.25
    assert result.units[0].expected_duration == 1.27


def test_measured_target_preserves_natural_factor_without_inventing_lower_speed():
    cfg = PacingConfig()
    cues = [Cue(1, 1., 2.55, 'Ta đã đến nơi.', hard_boundary=True),
            Cue(2, 3., 4., 'Ta đi.', hard_boundary=True)]
    raw = {1: 1.6, 2: .5}
    before = plan(cues, raw, cfg, video_duration=5., allow_grouping=False)
    assert 1. < before.units[0].speed < cfg.speed_target
    table = measured_table(before, {1: {1.15: 1.3913, 1.25: 1.28, 1.35: 1.1852}})
    after = plan(cues, raw, cfg, video_duration=5., allow_grouping=False, tempo_durations=table)
    assert not after.manual_review
    assert after.units[0].speed == cfg.speed_target
    assert after.units[0].expected_duration == 1.3913
    assert after.units[0].raw_duration == raw[1]


def test_probe_cache_reuses_only_exact_source_factor_and_reprobes(tmp_path):
    raw = wav(tmp_path / 'raw.wav', 2.7)
    calls = []
    def transform(source, output, factor, max_duration=None):
        assert max_duration is None
        calls.append(factor)
        return str(wav(Path(output), _clip_duration(source) / factor))
    with patch('autodub.tts.timeline.change_speed', side_effect=transform):
        first, duration = probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'), raw_duration=2.7)
        assert probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'), raw_duration=2.7) == (first, duration)
        assert calls == [1.35]
        # Corrupt output while leaving its manifest intact: reuse must recover,
        # never report stale duration from the metadata.
        Path(first).write_bytes(b'broken')
        assert probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'))[1] == duration
        assert calls == [1.35, 1.35]
        wav(raw, 2.8)
        newer, _ = probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'), raw_duration=2.8)
        assert newer != first
        with pytest.raises(ValueError, match='natural duration identity'):
            probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'), raw_duration=2.7)


def test_failed_or_cut_probe_preserves_source_and_cannot_authorize(tmp_path):
    raw = wav(tmp_path / 'raw.wav', 2.7)
    original = raw.read_bytes()
    with patch('autodub.tts.timeline.change_speed', side_effect=RuntimeError('conversion failed')):
        with pytest.raises(RuntimeError, match='conversion failed'):
            probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'))
    def truncated(source, output, factor, max_duration=None):
        wav(Path(output), 1.8)
    with patch('autodub.tts.timeline.change_speed', side_effect=truncated):
        with pytest.raises(ValueError, match='duration integrity'):
            probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'))
    assert raw.read_bytes() == original


def test_measured_quantization_moves_start_before_accelerating_and_reuses_cache(tmp_path):
    cfg = PacingConfig(lock_av_tolerance=.3, max_borrow=.6)
    raw = wav(tmp_path/'raw.wav', 1.2)
    rows = [Segment(1, 1., 2., 'Ta đến rồi.')]
    calls = []
    async def synth(*args, **kwargs):
        return [str(raw)]
    def transform(source, output, factor, max_duration=None):
        assert max_duration is None
        calls.append(factor)
        wav(Path(output), 1.2/factor + .02)
    options = dict(trim=False, pacing_config=cfg, max_speed=cfg.speed_cap,
        min_gap=cfg.min_gap_guard, max_overhang=cfg.max_borrow,
        semantic_cfg=dict(measured_tts_budget=True),
        fail_report_path=str(tmp_path/'movie.tts_loi.txt'))
    with patch('autodub.tts.timeline._synth_all', side_effect=synth), \
         patch('autodub.tts.timeline.change_speed', side_effect=transform), \
         patch('autodub.tts.timeline.log'):
        first = build_voice_track(rows, str(tmp_path/'clips'), 2., **options)
        transformed = len(calls)
        second = build_voice_track([Segment(1, 1., 2., 'Ta đến rồi.')], str(tmp_path/'clips'), 2., **options)
    assert first[2][0].speed == pytest.approx(cfg.speed_target)
    assert first[1][0] < 1.
    assert first[1][0] + _clip_duration(first[0][0]) <= 2.
    assert first[0] == second[0] and len(calls) == transformed
    assert rows[0].start == 1. and rows[0].end == 2.
    assert not first[2][0].trimmed


def test_renderer_reuses_probed_whole_clip_and_reprobes_selected_output(tmp_path):
    cues, durations = source_case()
    raw = [wav(tmp_path / f'raw{cue.index}.wav', durations[cue.index]) for cue in cues]
    rows = [Segment(cue.index, cue.start, cue.end, cue.text) for cue in cues]
    cfg = PacingConfig()
    calls = []
    async def synth(units, *args, **kwargs):
        return list(map(str, raw))
    def transform(source, output, factor, max_duration=None):
        assert max_duration is None
        calls.append((Path(source).name, factor, Path(output).name))
        duration = _clip_duration(source) / factor
        if Path(source).name == 'raw108.wav' and factor == 1.35:
            duration = 1.966875
        wav(Path(output), duration)
    with patch('autodub.tts.timeline._synth_all', side_effect=synth), \
            patch('autodub.tts.timeline.change_speed', side_effect=transform), \
            patch('autodub.tts.timeline._clip_duration', wraps=_clip_duration) as probes, \
            patch('autodub.tts.timeline.log'):
        clips, starts, placements = build_voice_track(rows, str(tmp_path / 'clips'), 14., trim=False,
            max_speed=cfg.speed_cap, min_gap=cfg.min_gap_guard, max_overhang=cfg.max_borrow,
            pacing_config=cfg, semantic_cfg=dict(measured_tts_budget=True),
            fail_report_path=str(tmp_path / 'measured.tts_loi.txt'))
    assert Path(clips[1]).name.startswith('tempo_cache_')
    assert placements[1].speed == 1.35 and not placements[1].trimmed
    assert sum(source == 'raw108.wav' and factor == 1.35 for source, factor, output in calls) == 1
    assert sum(call.args[0] == clips[1] for call in probes.call_args_list) >= 2
    manifest = json.loads((tmp_path / 'measured.tts_placements.json').read_text(encoding='utf-8'))
    target = manifest['units'][1]
    assert target['natural_s'] == durations[108]
    assert target['duration'] == 1.966875
    assert target['end'] <= starts[2] - cfg.min_gap_guard + 1e-9
    assert [(row.start, row.end, row.text) for row in rows] == [(cue.start, cue.end, cue.text) for cue in cues]


@pytest.mark.parametrize('factor', [1.23456789, 1.0005, 1.25, 1.35])
def test_literal_atempo_factor_is_roundtrip_exact_and_near_one_is_transformed(tmp_path, factor):
    chain = _atempo_chain(factor)
    assert float(chain.split('=')[1]) == factor
    commands = []
    source = wav(tmp_path / 'source.wav', 1.)
    output = tmp_path / 'out.wav'
    def run(command):
        commands.append(command)
        wav(Path(command[-1]), 1. / factor)
    with patch('autodub.video.process.run', side_effect=run):
        change_speed(str(source), str(output), factor)
    assert commands[0][commands[0].index('-filter:a') + 1] == chain


def test_actual_ffmpeg_probe_keeps_complete_samples_and_passes_injected_plan(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Local FFmpeg required for complete atempo evidence')
    natural = 2.6971666666666665
    raw = wav(tmp_path / 'tone.wav', natural, tone=True, terminal_marker=True)
    original = raw.read_bytes()
    output, actual = probe_tempo_clip(str(raw), 1.35, str(tmp_path / 'cache'), raw_duration=natural)
    assert abs(natural / 1.35 - actual) <= .05
    assert _clip_duration(output) == actual
    assert raw.read_bytes() == original
    # A distinct terminal tone marks the end of the original utterance. Its
    # pitch survives in the final 60ms, so the test also observes the tail's
    # content rather than treating a numerical duration bound as that proof.
    with wave.open(output, 'rb') as stream:
        count = round(.06 * stream.getframerate())
        stream.setpos(max(0, stream.getnframes() - count))
        tail = struct.unpack('<' + 'h' * count, stream.readframes(count))
    crossings = sum((a < 0) != (b < 0) for a, b in zip(tail, tail[1:]))
    assert crossings > 100
    # A synthetic tone can quantize in either direction on different FFmpeg
    # builds. The actual probe, rather than that direction, owns this window.
    slot = actual + .001
    cues = [Cue(1, 1., 1. + slot - .15, 'Ta đến.', hard_boundary=True),
            Cue(2, 1. + slot - .15, 5., 'Ta đi.', hard_boundary=True)]
    before = plan(cues, {1: natural, 2: .5}, video_duration=6., allow_grouping=False)
    table = measured_table(before, {1: {1.35: actual}})
    after = plan(cues, {1: natural, 2: .5}, video_duration=6., allow_grouping=False, tempo_durations=table)
    assert not after.manual_review
    assert after.units[0].speed == 1.35
