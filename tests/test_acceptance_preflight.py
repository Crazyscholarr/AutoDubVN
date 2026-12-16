"""Current measured content, rather than retry history, gates encoding."""
import json
from unittest.mock import patch

import pytest

from autodub.server.acceptance import acceptance_preflight
from autodub.translate.content_cache import CueCheckpoint
from autodub.translate.resume import artifact_paths
from autodub.srt_utils import Segment
from pacing.config import PacingConfig


def fixture(folder):
    stem = 'movie'
    cache = str(folder/(stem+'.translate_cache.json'))
    (folder/'_tmp').mkdir()
    def write(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    write(folder/(stem+'.ttsoverflow.json'), dict(overflow_after=0, estimated_syllable_sec=1000, budget_sec=2))
    write(folder/(stem+'.tts_placements.json'), dict(pacing_config=PacingConfig().to_dict(),
        units=[dict(index=1,cue_ids=[1],text='Lý Thế Dân đến rồi.')]))
    write(folder/'_tmp/calibration.json', dict(samples=150))
    paths = artifact_paths(cache)
    write(paths['glossary'], {'李世民':dict(vi='Lý Thế Dân',locked=True)})
    CueCheckpoint(paths['cues'],{}).save([(Segment(1,0.,2.,'李世民来了。'),
        dict(status='ok',text_vi='Lý Thế Dân đến rồi.',attempts=5))])
    return stem, cache, [dict(start=0.,end=2.,src='李世民来了。',vi='Lý Thế Dân đến rồi.')]


def test_valid_current_content_accepts_old_retry_and_estimate_diagnostics(tmp_path):
    stem, cache, rows = fixture(tmp_path)
    with patch('autodub.server.review.review_for_job',return_value=dict(can_continue_tts=True)):
        checked = acceptance_preflight({}, {}, tmp_path, stem, rows, cache)
    assert checked['attempt_stats']['max_attempts'] == 5
    assert checked['pacing']['estimated_syllable_sec'] > checked['pacing']['budget_sec']
    assert checked['terms']['failures'] == []


def test_current_glossary_failure_is_caught_before_encoding(tmp_path):
    stem, cache, rows = fixture(tmp_path)
    path = tmp_path/(stem+'.tts_placements.json')
    manifest = json.loads(path.read_text(encoding='utf-8'))
    manifest['units'][0]['text'] = 'Hắn đến rồi.'
    path.write_text(json.dumps(manifest),encoding='utf-8')
    with patch('autodub.server.review.review_for_job',return_value=dict(can_continue_tts=True)), \
         pytest.raises(RuntimeError,match='Glossary/source residue'):
        acceptance_preflight({}, {}, tmp_path, stem, rows, cache)
    assert not json.loads((tmp_path/'acceptance_report.json').read_text())['passed']
