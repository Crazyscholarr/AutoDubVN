"""A partial backup failure gets one more pass on another provider, then reports only what is left."""
from unittest.mock import patch

import pytest

from autodub.srt_utils import Segment
from autodub.translate import browser_fallback as BF, content_cache as CC, pipeline as P, resume as R
from autodub.translate.cache import TranslationIncomplete


class _Checkpoint:
    def __init__(self, *a, **k):
        pass

    def get(self, cue):
        return {'status': 'failed'} if cue.index in (2, 3) else {'status': 'ok'}

    def save(self, rows):
        pass


def _run(side_effect, second):
    segs = [Segment(i, float(i), i + .5, f'源{i}') for i in (1, 2, 3)]
    original = [Segment(i, float(i), i + .5, f'源{i}') for i in (1, 2, 3)]
    calls = []

    def fake_api(**kw):
        calls.append(kw['provider'])
        return side_effect(len(calls), kw)

    with patch.object(CC, 'CueCheckpoint', _Checkpoint), \
         patch.object(BF, '_record_ready', return_value=True), \
         patch.object(BF, '_apply_saved'), \
         patch.object(R, 'load_glossary', return_value={}), \
         patch.object(P, '_translate_segments_api', side_effect=fake_api), \
         patch.object(P, '_pick_backup_api_provider', return_value=second):
        failure = TranslationIncomplete([1], 1, unresolved_cue_ids=[1, 2, 3])
        try:
            P._recover_with_backup_api(segs, original, {}, ('intern', 'k', 'm', None, 30), cache_path='x.json',
                                       failure=failure, params=dict(provider='custom_api'))
            return calls, None
        except TranslationIncomplete as exc:
            return calls, exc


def test_second_provider_finishes_leftovers():
    def effect(n, kw):
        if n == 1:
            raise TranslationIncomplete([1], 3, unresolved_cue_ids=[3])
        return None
    calls, exc = _run(effect, ('nvidia', 'k2', 'm2', None, 30))
    assert calls == ['intern', 'nvidia'] and exc is None


def test_reports_only_remaining_cues_after_both_passes():
    def effect(n, kw):
        raise TranslationIncomplete([1], 3, unresolved_cue_ids=[3])
    calls, exc = _run(effect, ('nvidia', 'k2', 'm2', None, 30))
    assert calls == ['intern', 'nvidia']
    assert exc is not None and exc.unresolved_cue_ids == (3,)


def test_backup_run_hedges_without_primary():
    seen = {}

    def effect(n, kw):
        seen.update(kw['translation_cfg'])
    _run(effect, None)
    assert seen['api_fallback_on_error'] is True
    assert set(seen['_api_exclude']) == {'custom_api', 'intern'}


if __name__ == '__main__':
    pytest.main([__file__])
