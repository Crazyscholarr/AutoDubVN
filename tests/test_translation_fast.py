import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from autodub.srt_utils import Segment
from autodub.translate import semantic
from autodub.translate.resume import CueCheckpoint, artifact_paths


class FastTranslationTests(unittest.TestCase):
    def test_fast_avoids_polish_and_reuses_completed_cache(self):
        response = json.dumps(dict(cues=[dict(id=1, text_vi="Xin chào tất cả mọi người đang có mặt ở đây.")],
                                   new_entities=[], updated_summary="", warnings=[]))
        cfg = dict(shorten_long_lines=True, semantic_fast_mode=True, chars_per_sec=18)
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/"translation.json")
            ask = Mock(return_value=response)
            source = lambda: [Segment(1, 0, 1, "大家好")]
            semantic.translate_semantic(source(), ask, cfg, cache_path=path)
            self.assertEqual(ask.call_count, 1)
            cache = CueCheckpoint(artifact_paths(path)["cues"], {})
            self.assertFalse(next(iter(cache.entries.values()))['length_checked'])
            semantic.translate_semantic(source(), ask, cfg, cache_path=path)
            self.assertEqual(ask.call_count, 1)
            # Câu đã lưu phải giữ nguyên qua thay đổi chế độ; chỉ reset rõ
            # ràng mới cho phép gọi model/polish lại bản dịch đã hoàn thành.
            with patch.object(semantic, '_compact_long_sentences', side_effect=lambda ask,obj,*args: obj) as polish:
                out = semantic.translate_semantic(source(), ask, dict(cfg,semantic_fast_mode=False), cache_path=path)
                polish.assert_not_called()
                self.assertEqual(out[0].text, "Xin chào tất cả mọi người đang có mặt ở đây.")
            self.assertEqual(ask.call_count, 1)
            semantic.translate_semantic(source(), ask, cfg, cache_path=path)
            self.assertEqual(ask.call_count, 1)

    def test_fast_mode_keeps_coverage_and_number_validation(self):
        source = [Segment(1,0,1,"有3个人")]
        validate = semantic.translated_validator(source, {1:0}, {}, "han_viet")
        for rows in ([], [dict(sentence_id="s1",source_ids=[1],text_vi="Có người.",speaker=None)]):
            with self.assertRaises(ValueError):
                validate(dict(translated_sentences=rows,new_entities=[],updated_summary="",warnings=[]))


if __name__ == '__main__':
    unittest.main()
