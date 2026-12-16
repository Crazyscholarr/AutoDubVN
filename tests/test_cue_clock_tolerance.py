"""Short context-dependent cues are reused after a tiny A/V clock correction."""
from autodub.srt_utils import Segment
from autodub.translate.content_cache import CueCheckpoint


def test_clock_corrected_cue_reuses_answer(tmp_path):
    cp = CueCheckpoint(tmp_path / 'cues.jsonl', {})
    cue = Segment(45, 81.3, 81.46, '射')
    cp.save([(cue, dict(status='ok', text_vi='bắn'))])
    moved = Segment(45, 81.322, 81.482, '射')
    assert (cp.get(moved) or {}).get('text_vi') == 'bắn'


def test_far_clock_or_other_id_is_not_reused(tmp_path):
    cp = CueCheckpoint(tmp_path / 'cues.jsonl', {})
    cp.save([(Segment(45, 81.3, 81.46, '射'), dict(status='ok', text_vi='bắn'))])
    assert cp.get(Segment(45, 90.0, 90.2, '射')) is None
    assert cp.get(Segment(46, 81.3, 81.46, '射')) is None


def test_closest_record_wins(tmp_path):
    cp = CueCheckpoint(tmp_path / 'cues.jsonl', {})
    cp.save([(Segment(45, 81.3, 81.46, '射'), dict(status='ok', text_vi='một')),
             (Segment(45, 81.33, 81.49, '射'), dict(status='ok', text_vi='hai'))])
    assert cp.get(Segment(45, 81.325, 81.485, '射'))['text_vi'] == 'hai'
