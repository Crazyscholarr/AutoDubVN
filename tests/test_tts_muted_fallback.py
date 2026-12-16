"""One impossible phrase must not stop a whole film: keep subtitle, mute that clip."""
import json
from unittest.mock import patch

import pytest

from autodub.server import tts_batch_repair as repair
from autodub.srt_utils import Segment
from autodub.tts.timeline import NaturalPacingRequired
from pacing.config import PacingConfig


def _setup(tmp_path, n):
    cfg = PacingConfig(max_rounds=1, syl_per_sec_p50=4.)
    rows = [dict(start=float(i), end=i + .8, src='他说话。', vi='Hắn nói chuyện.') for i in range(1, n + 1)]
    segs = [Segment(i, float(i), i + .8, 'Hắn nói chuyện.') for i in range(1, n + 1)]
    units = [dict(index=i, cue_ids=[i], start=float(i), end=i + .8, text='Hắn nói chuyện.', natural_s=.7)
             for i in range(1, n + 1)]
    bad = dict(units[4], natural_s=3.0)
    report = dict(count=1, phase='measured', units=units, clips=[bad])
    kwargs = dict(total_duration=float(n + 2), max_speed=cfg.speed_cap, pacing_config=cfg,
                  fail_report_path=str(tmp_path / 'mini.tts_loi.txt'))
    placements = [dict(index=u['index'], cue_ids=u['cue_ids'], text=u['text'], speed=1.0,
                       duration=.7, natural_s=.7, budget_sec=.8) for u in units]
    (tmp_path / 'mini.tts_placements.json').write_text(json.dumps(dict(units=placements)), encoding='utf-8')
    return rows, segs, report, kwargs


def test_single_impossible_line_is_muted_and_video_completes(tmp_path):
    rows, segs, report, kwargs = _setup(tmp_path, 30)
    seen = []

    def build(segments, clips_dir, **kw):
        overrides = kw['semantic_cfg'].get('tts_pacing_overrides', [])
        seen.append(overrides)
        if not any(o.get('muted_fallback') for o in overrides):
            raise NaturalPacingRequired('overflow', report)
        return (['clip.wav'], [0.], [])

    options = {}
    with patch('autodub.tts.timeline.build_voice_track', side_effect=build), \
         patch.object(repair, 'repair_batch_voice_track') as request:
        output = repair.build_with_batch_rescue(
            rows, segs, str(tmp_path / 'clips'), kwargs, dict(tts_voice_profile={'syl_per_sec': 4.}),
            str(tmp_path / 'cache.json'), str(tmp_path / 'audit.json'), options,
            commit=lambda: None, log=lambda *_: None, _round_state=dict(max_rounds=1, used_rounds=1))
    request.assert_not_called()
    assert output == (['clip.wav'], [0.], [])
    result = json.loads((tmp_path / 'audit.json').read_text(encoding='utf-8'))
    assert result['status'] == 'complete'
    assert result['muted_fallback'] == [dict(cue_ids=[5], text='Hắn nói chuyện.')]
    muted = [o for o in options['tts_pacing_overrides'] if o.get('muted_fallback')]
    assert len(muted) == 1 and muted[0]['cue_ids'] == [5] and muted[0]['text_vi'] == '…'
    note = (tmp_path / 'cau_bo_giong_can_sua.txt').read_text(encoding='utf-8')
    assert 'Cue [5]' in note


def test_muted_override_produces_no_speakable_unit():
    from autodub.tts.pacing import cue_fingerprint, speech_units
    from autodub.asr import is_speakable
    segs = [Segment(i, float(i), i + .8, 'Hắn nói chuyện.') for i in range(1, 4)]
    override = dict(cue_ids=[2], fingerprint=cue_fingerprint([segs[1]]), fingerprint_version=2, text_vi='…')
    _, units = speech_units(segs, dict(tts_pacing_overrides=[override]))
    muted = [u for u in units if u.index == 2]
    assert muted and not is_speakable(muted[0].text)
    assert all(is_speakable(u.text) for u in units if u.index != 2)


def test_small_projects_still_stop_for_review(tmp_path):
    rows, segs, report, kwargs = _setup(tmp_path, 5)
    report['clips'] = [report['units'][0]]
    with patch('autodub.tts.timeline.build_voice_track', side_effect=NaturalPacingRequired('x', report)), \
         patch.object(repair, 'repair_batch_voice_track'), pytest.raises(NaturalPacingRequired):
        repair.build_with_batch_rescue(
            rows, segs, str(tmp_path / 'clips'), kwargs, dict(tts_voice_profile={'syl_per_sec': 4.}),
            str(tmp_path / 'cache.json'), str(tmp_path / 'audit.json'), {},
            commit=lambda: None, log=lambda *_: None, _round_state=dict(max_rounds=1, used_rounds=1))
    assert not (tmp_path / 'cau_bo_giong_can_sua.txt').exists()
