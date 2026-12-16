"""Short real source slots must not force every neighboring scene to 2x."""
from dataclasses import asdict, replace
import json
import wave
from unittest.mock import patch

import pytest

from autodub.server import config_api, pipeline, tts_batch_repair
from autodub.srt_utils import Segment, load_srt_file
from autodub.vi_export import load_vi_srt_file, save_vi_srt_file
from autodub.tts.pacing_adapter import validate_manifest
from pacing.config import PacingConfig
from pacing.models import Cue
from pacing.planner import plan, rescue_speed_ceilings, tempo_measurement_key, with_measurements
from pacing.validator import validate_plan


def policy():
    return PacingConfig(speed_cap=1.35, speed_soft_max=2., extreme_speed_threshold=2.,
                        lock_av_tolerance=.3, max_borrow=.6)


def test_emergency_ceiling_only_accelerates_component_that_needs_it():
    cfg = policy()
    # The reported 133ms laughter and its following sentence need joint moves.
    cues = [Cue(44, 68.74, 68.873, 'Ha ha ha ha ha!', hard_boundary=True),
            Cue(45, 68.873, 69.86, 'Tô Thần, phục chưa?', hard_boundary=True),
            Cue(104, 146.9, 146.98, 'Ừm,', hard_boundary=True)]
    raw = {44: 1.1255, 45: 1.2889583333333334, 104: .665125}
    low = plan(cues, raw, replace(cfg, speed_soft_max=1.5), video_duration=152., allow_grouping=False)
    assert [u.index for u in low.manual_review] == [44]
    result = plan(cues, raw, cfg, video_duration=152., allow_grouping=False)
    assert not result.manual_review
    assert 1.75 < result.units[0].speed <= 2.
    assert result.units[2].speed <= 1.5
    assert all(abs(u.start-u.original_start) <= .3+1e-9 for u in result.units)
    assert result.cues == tuple(cues) and result.config == cfg
    measured = with_measurements(result, {u.index: u.duration for u in result.units}, audio_duration=152.)
    assert validate_plan(measured).exportable


def test_measured_rescue_tries_middle_tier_and_never_exceeds_user_limit():
    cfg = policy()
    cues = [Cue(1, 1., 1.133, 'Ha ha!', hard_boundary=True),
            Cue(2, 1.133, 2.5, 'Ta đến.', hard_boundary=True)]
    raw = {1: .98, 2: .5}
    initial = plan(cues, raw, cfg, video_duration=4., allow_grouping=False)
    measurements = {tempo_measurement_key(initial.units[0], factor): raw[1]/factor
                    for factor in rescue_speed_ceilings(cfg)}
    result = plan(cues, raw, cfg, video_duration=4., allow_grouping=False, tempo_durations=measurements)
    assert not result.manual_review
    assert result.units[0].speed == 1.75
    assert rescue_speed_ceilings(cfg) == (1.35, 1.5, 1.75, 2.)
    assert rescue_speed_ceilings(replace(cfg, speed_soft_max=1.4)) == (1.35, 1.4)
    strict = replace(cfg, speed_cap=1., speed_soft_max=1., speed_target=1.)
    result = plan(cues, raw, strict, video_duration=4., allow_grouping=False)
    assert result.manual_review and all(u.speed == 1. for u in result.units)


def test_saved_project_options_get_new_soft_ceiling_without_raising_normal_speed():
    settings = dict(measured_tts_budget=True, max_speed=1.35, natural_max_speed=1.35,
                    pacing=dict(speed_soft_max=2., extreme_speed_threshold=2., lock_av_tolerance=.3))
    result, _ = pipeline._resolve_measured_pacing_config(settings,
        dict(fit_full_text=True, max_speed=1.35, max_overhang_seconds=.6))
    assert result.speed_cap == 1.35 and result.speed_soft_max == 2.
    assert result.lock_av_tolerance == .3 and result.max_borrow == .6
    with patch.object(config_api, '_load_cfg', return_value={'tts': settings}), \
         patch.object(config_api, '_patch_yaml_section') as write, \
         patch.object(config_api, '_tts_cfg_for_gui', return_value={}):
        config_api._save_tts_cfg({'max_speed': 1.5, 'natural_max_speed': 1.5})
        write.assert_called_once()
        with pytest.raises(ValueError):
            config_api._save_tts_cfg({'max_speed': 2.01})


def test_export_follows_voice_and_reload_retains_original_cue_clocks(tmp_path):
    row = Segment(4, 10.08, 11.44, 'Ta đã đến.')
    row.placed_start, row.voice_duration = 9.88, 1.55
    path = tmp_path/'sample.vi.srt'
    save_vi_srt_file(path, [row], cfg=False, use_placed=True)
    exported = load_srt_file(path)[0]
    assert exported.start == 9.88 and exported.end == 11.43
    restored = load_vi_srt_file(path)[0]
    assert restored.start == 10.08 and restored.end == 11.44


def test_fitting_recording_does_not_trigger_rewrite_for_advisory_naturalness(tmp_path):
    cfg = replace(policy(), require_natural_speed_distribution=False)
    manifest = dict(units=[dict(index=1, cue_ids=[1], source_start=0., source_end=1.,
        text='Ta đến.', natural_s=.98, duration=.7, speed=1.4, budget_sec=1.)])
    (tmp_path/'mini.tts_placements.json').write_text(json.dumps(manifest), encoding='utf-8')
    output = (['clip.wav'], [0.], [])
    with patch('autodub.tts.timeline.build_voice_track', return_value=output), \
         patch.object(tts_batch_repair, 'repair_batch_voice_track', side_effect=AssertionError('Already fits')):
        result = tts_batch_repair.build_with_batch_rescue(
            [dict(start=0., end=1., src='来了。', vi='Ta đến.')], [Segment(1, 0., 1., 'Ta đến.')],
            str(tmp_path/'clips'), dict(pacing_config=cfg, max_speed=cfg.speed_cap,
            fail_report_path=str(tmp_path/'mini.tts_loi.txt')),
            dict(tts_voice_profile={'syl_per_sec':4.}), str(tmp_path/'cache.json'),
            str(tmp_path/'audit.json'), {}, commit=lambda: None, log=lambda *_: None)
    assert result == output
    audit = json.loads((tmp_path/'audit.json').read_text(encoding='utf-8'))
    assert audit['status'] == 'complete' and audit['overflow_after'] == 0
    assert audit['natural_speed_distribution_warning'] and audit['rewrite_rounds_used'] == 0


@pytest.mark.parametrize('value', [None, 0, 1, 'false'])
def test_naturalness_requirement_must_be_explicit_boolean(value):
    with pytest.raises(ValueError, match='boolean'):
        replace(policy(), require_natural_speed_distribution=value)


def test_manifest_uses_exact_wav_frames_at_guard_instead_of_rounded_probe(tmp_path):
    cfg = policy()
    frames = (12286, 12000)
    durations = [n/24000 for n in frames]
    cues = [Cue(1, 1., 1.+durations[0], 'Ta đến.', hard_boundary=True),
            Cue(2, 1.+durations[0]+cfg.min_gap_guard, 3., 'Đi thôi.', hard_boundary=True)]
    result = plan(cues, {1:durations[0], 2:durations[1]}, cfg, video_duration=5., allow_grouping=False)
    units = []
    for u, count in zip(result.units, frames):
        path = tmp_path/f'{u.index}.wav'
        with wave.open(str(path), 'wb') as handle:
            handle.setnchannels(1); handle.setsampwidth(2); handle.setframerate(24000)
            handle.writeframes(b'\0\0'*count)
        units.append(dict(index=u.index, cue_ids=list(u.cue_ids), text=u.text,
            source_start=u.original_start, source_end=u.original_end, start=u.start,
            end=u.end, natural_s=u.raw_duration, speed=u.speed, audio_path=str(path)))
    manifest = dict(pacing_config=cfg.to_dict(), pacing_rounds=[asdict(r) for r in result.rounds], units=units)
    (tmp_path/'mini.tts_placements.json').write_text(json.dumps(manifest), encoding='utf-8')
    rows = [dict(index=c.index, start=c.start, end=c.end, vi=c.text, hard_boundary=True) for c in cues]
    with patch('autodub.utils.ffprobe_duration', return_value=5.) as probe:
        assert validate_manifest(tmp_path, 'mini', rows, cfg, 5., str(tmp_path/'dub.flac')).exportable
    probe.assert_called_once_with(str(tmp_path/'dub.flac'))


def test_render_accepts_frozen_rescue_ceiling_but_rejects_audio_above_it():
    tc = dict(measured_tts_budget=True, max_speed=1.35,
              pacing=dict(speed_soft_max=2., extreme_speed_threshold=2.))
    rows = [dict(start=0., end=1., vi='Ha ha!', speed=2.)]
    options = dict(fit_full_text=True)
    options['last_tts_signature'] = pipeline._tts_input_signature(rows, options, tc, {}, 2.)
    report = dict(verdict='ok', tts_signature=options['last_tts_signature'])
    pipeline._assert_render_ready(rows, options, tc, {}, 2., report)
    rows[0]['speed'] = 2.01
    options['last_tts_signature'] = pipeline._tts_input_signature(rows, options, tc, {}, 2.)
    with pytest.raises(RuntimeError, match='vượt trần 2.00x'):
        pipeline._assert_render_ready(rows, options, tc, {}, 2., report)
