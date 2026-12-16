"""Measured translation uses local repairs on the actual resumable request path."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autodub.srt_utils import Segment
from autodub.translate import resume, semantic


CFG = dict(
    measured_tts_budget=True, semantic_fast_mode=True,
    semantic_glossary_prepass=False, semantic_workers=1,
    semantic_batch_cues=6, semantic_batch_seconds=1000,
    semantic_batch_chars=10000, semantic_backoff_seconds=0,
    semantic_transport_retries=0, semantic_error_threshold=1,
    shorten_long_lines=False, vi_beautify=False,
)


def payload(prompt):
    return json.JSONDecoder().raw_decode(prompt.split("INPUT_JSON:\n", 1)[1])[0]


class ResumedMeasuredTranslationTests(unittest.TestCase):
    def test_cached_ok_translation_rechecks_changed_glossary_without_api(self):
        cue = Segment(1, 0., 1., '李世民来了。')
        with tempfile.TemporaryDirectory() as folder:
            cache = str(Path(folder)/'video.translate_cache.json')
            checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)['cues'], {})
            checkpoint.save([(cue, dict(status='ok', text_vi='Li Shimin đến rồi.', attempts=1))])
            glossary = {'李世民':dict(vi='Lý Thế Dân', locked=True, aliases=['Li Shimin'], type='person')}
            with patch.object(semantic, 'log'):
                result = resume.translate_resumable([copy.deepcopy(cue)], lambda p:self.fail('Alias needs no API'),
                    dict(CFG, glossary=glossary), cache_path=cache, identity=('xkiro','fixture'))
            self.assertEqual(result[0].text, 'Lý Thế Dân đến rồi.')
            self.assertFalse(result[0].translation_warning)
            self.assertEqual(resume.CueCheckpoint(resume.artifact_paths(cache)['cues'],{}).get(cue)['attempts'],1)

    def test_later_batch_glossary_reconciles_earlier_cache_and_preserves_human(self):
        cues = [Segment(1, 0., 1., '李世民来了。'), Segment(2, 1., 2., '李世民走了。')]
        with tempfile.TemporaryDirectory() as folder:
            cache = str(Path(folder)/'video.translate_cache.json')
            checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)['cues'], {})
            checkpoint.save([(cues[0], dict(status='ok', text_vi='Li Shimin đến rồi.', attempts=1))])
            def ask(prompt):
                return json.dumps(dict(cues={'2':'Lý Thế Dân đi rồi.'}, new_entities=[
                    dict(source='李世民',vi='Lý Thế Dân',aliases=['Li Shimin'],type='person',confidence=1.,needs_review=False)]),ensure_ascii=False)
            with patch.object(semantic,'log'):
                result = resume.translate_resumable(copy.deepcopy(cues),ask,CFG,cache_path=cache,identity=('xkiro','fixture'))
            self.assertEqual([c.text for c in result], ['Lý Thế Dân đến rồi.','Lý Thế Dân đi rồi.'])
            checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)['cues'], {})
            checkpoint.save([(cues[0],dict(status='ok',text_vi='Thế Dân đến.',human=True,attempts=1))])
            with patch.object(semantic,'log'):
                result = resume.translate_resumable(copy.deepcopy(cues),lambda p:self.fail('Human edits are protected'),
                    CFG,cache_path=cache,identity=('xkiro','fixture'))
            self.assertEqual(result[0].text,'Thế Dân đến.')

    def test_exhausted_warning_recovers_different_valid_previous_without_a_model_call(self):
        cue=Segment(1,0,1,'替咱跑一趟，')
        with tempfile.TemporaryDirectory() as folder:
            cache=str(Path(folder)/'video.translate_cache.json')
            checkpoint=resume.CueCheckpoint(resume.artifact_paths(cache)['cues'],{})
            checkpoint.save([(cue,dict(status='warning',text_vi='thay ta đi nhất (chưa dịch được)',
                warning='nghĩa chưa chắc chắn',attempts=2))])
            with patch.object(semantic,'log'):
                result=resume.translate_resumable([copy.deepcopy(cue)],lambda p:self.fail('Retry exhausted'),
                    dict(CFG,tts_translation_fallback={'1':'Thay ta đi một chuyến.'}),cache_path=cache,
                    identity=('xkiro','fixture'))
            self.assertEqual(result[0].text,'Thay ta đi một chuyến.')
            self.assertFalse(result[0].translation_warning)
            saved=resume.CueCheckpoint(resume.artifact_paths(cache)['cues'],{}).get(cue)
            self.assertEqual(saved['attempts'],2)
            self.assertTrue(saved['fallback_previous_validated'])

    def test_same_uncertain_warning_does_not_certify_itself(self):
        cue=Segment(1,0,1,'土')
        with tempfile.TemporaryDirectory() as folder:
            cache=str(Path(folder)/'video.translate_cache.json')
            checkpoint=resume.CueCheckpoint(resume.artifact_paths(cache)['cues'],{})
            checkpoint.save([(cue,dict(status='warning',text_vi='thổ',warning='nghĩa chưa chắc chắn',attempts=2))])
            with patch.object(semantic,'log'):
                result=resume.translate_resumable([copy.deepcopy(cue)],lambda p:self.fail('No additional call'),
                    dict(CFG,tts_translation_fallback={'1':'thổ'}),cache_path=cache,identity=('xkiro','fixture'))
            self.assertTrue(result[0].translation_warning)

    def test_corrected_glossary_does_not_keep_stale_missing_name_warning(self):
        cue=Segment(1,0,1,'胡亥很懦弱。')
        result,checkpoint,_=self.run_translation([cue],lambda p:'{"1":"Kẻ này yếu đuối."}',
            glossary={'胡亥':dict(vi='Hồ Hợi',locked=True,type='person')},
            tts_translation_fallback={'1':'Hồ Hợi yếu đuối.'})
        self.assertEqual(result[0].text,'Hồ Hợi kẻ này yếu đuối.')
        self.assertFalse(result[0].translation_warning)
        self.assertEqual(checkpoint.get(cue)['attempts'],1)

    def run_translation(self, cues, ask, **overrides):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cache = str(Path(folder.name) / "video.translate_cache.json")
        cfg = dict(CFG, **overrides)
        with patch.object(semantic, "log") as log:
            result = resume.translate_resumable(
                copy.deepcopy(cues), ask, cfg, cache_path=cache, identity=("xkiro", "fixture"))
        checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)["cues"], {})
        return result, checkpoint, log

    def test_empty_nonstring_and_whitespace_use_valid_previous_without_retry(self):
        cues = [Segment(1, 0, 1, "他来了。"), Segment(2, 1, 2, "她走了。"),
                Segment(3, 2, 3, "我知道了。"), Segment(4, 3, 4, "回家吧。")]
        previous = {"1": "Hắn đến rồi.", "2": "Nàng đi rồi.", "3": "Ta biết rồi."}
        calls = []

        def ask(prompt):
            calls.append(payload(prompt))
            return json.dumps({"1": "", "2": None, "3": {"invalid": "text"},
                               "4": " \n Về   nhà thôi.\t "}, ensure_ascii=False)

        result, checkpoint, log = self.run_translation(cues, ask, tts_translation_fallback=previous)
        self.assertEqual(len(calls), 1)
        self.assertEqual([cue.text for cue in result],
                         ["Hắn đến rồi.", "Nàng đi rồi.", "Ta biết rồi.", "Về nhà thôi."])
        self.assertEqual([checkpoint.get(cue)["attempts"] for cue in cues], [1] * 4)
        self.assertNotIn("SCHEMA_FAILURE", " ".join(str(c.args) for c in log.call_args_list))

    def test_latin_source_fallback_is_nonempty_and_does_not_retry(self):
        calls = []
        cues = [Segment(1, 0, 1, "Xin chào.")]

        def ask(prompt):
            calls.append(payload(prompt))
            return '{"1":false}'

        result, checkpoint, log = self.run_translation(cues, ask)
        self.assertEqual(result[0].text, "Xin chào.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(checkpoint.get(cues[0])["status"], "ok")
        self.assertNotIn("SCHEMA_FAILURE", " ".join(str(c.args) for c in log.call_args_list))

    def test_failed_candidate_does_not_replace_valid_previous_fallback(self):
        cue = Segment(1, 0, 1, "他正在审视天下。")
        with tempfile.TemporaryDirectory() as folder:
            cache = str(Path(folder) / "video.translate_cache.json")
            checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)["cues"], {})
            checkpoint.save([(cue, dict(status="failed", text_vi="Hắn đang审视 thiên hạ.",
                                        attempts=1, error="còn chữ nguồn"))])
            calls = []

            def ask(prompt):
                calls.append(payload(prompt))
                return '{"1":null}'

            cfg = dict(CFG, tts_translation_fallback={"1": "Hắn đang xem xét thiên hạ."})
            with patch.object(semantic, "log"):
                result = resume.translate_resumable([copy.deepcopy(cue)], ask, cfg,
                    cache_path=cache, identity=("xkiro", "fixture"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(result[0].text, "Hắn đang xem xét thiên hạ.")

    def test_summary_alias_does_not_hide_numeric_map_or_retry(self):
        calls = []
        cues = [Segment(1, 0, 1, "走吧。"), Segment(2, 1, 2, "等等。")]

        def ask(prompt):
            calls.append(payload(prompt))
            return json.dumps({"2": "Đợi đã.", "1": "Đi thôi.", "summary": "Lên đường.",
                               "warnings": [], "new_entities": []}, ensure_ascii=False)

        result, _, log = self.run_translation(cues, ask)
        self.assertEqual([cue.text for cue in result], ["Đi thôi.", "Đợi đã."])
        self.assertEqual(len(calls), 1)
        self.assertNotIn("SCHEMA_FAILURE", " ".join(str(c.args) for c in log.call_args_list))

    def test_measured_attempt_bound_and_ordinary_mode_keeps_three_attempts(self):
        for measured, expected in [(True, 2), (False, 3)]:
            with self.subTest(measured=measured):
                calls = []
                cues = [Segment(1, 0, 1, "他有3个人。")]

                def ask(prompt):
                    calls.append(payload(prompt))
                    return '{"1":"Có 4 người."}'

                result, checkpoint, _ = self.run_translation(
                    cues, ask, measured_tts_budget=measured,
                    semantic_run_attempts=3, semantic_repair_attempts=2)
                self.assertEqual(len(calls), expected)
                self.assertEqual(checkpoint.get(cues[0])["attempts"], expected)
                self.assertTrue(result[0].translation_warning)
                self.assertIn("3", result[0].text)

    def test_untranslated_source_fallback_is_never_accepted_as_valid_vietnamese(self):
        calls = []
        cues = [Segment(1, 0, 1, "他正在审视天下。")]

        def ask(prompt):
            calls.append(payload(prompt))
            return '{"1":null}'

        result, checkpoint, log = self.run_translation(cues, ask)
        self.assertEqual(len(calls), 2)
        record = checkpoint.get(cues[0])
        self.assertEqual(record["status"], "warning")
        self.assertTrue(result[0].translation_warning)
        self.assertIn("Chưa có bản dịch đủ nghĩa", result[0].translation_warning)
        self.assertNotIn("SCHEMA_FAILURE", " ".join(str(c.args) for c in log.call_args_list))

    def test_previous_fallback_still_obeys_numbers_before_acceptance(self):
        calls = []
        cues = [Segment(1, 0, 1, "来了3个人。")]

        def ask(prompt):
            calls.append(payload(prompt))
            return '{"1":""}' if len(calls) == 1 else '{"1":"Có 3 người đến."}'

        result, checkpoint, _ = self.run_translation(
            cues, ask, tts_translation_fallback={"1": "Có người đến."})
        self.assertEqual(len(calls), 2)
        self.assertEqual(result[0].text, "Có 3 người đến.")
        self.assertEqual(checkpoint.get(cues[0])["status"], "ok")

    def test_two_failed_calls_persist_bound_across_automatic_rerun(self):
        for measured, subsequent_calls in [(True, 0), (False, 1)]:
            with self.subTest(measured=measured), tempfile.TemporaryDirectory() as folder:
                cue = Segment(1, 0, 1, "他正在审视天下。")
                cache = str(Path(folder) / "video.translate_cache.json")
                cfg = dict(CFG, measured_tts_budget=measured)
                calls = []

                def first_ask(prompt):
                    calls.append(payload(prompt))
                    if len(calls) == 2:
                        raise resume.ProviderUnavailable("Fixture interrupts before final warning conversion.")
                    return '{"1":null}'

                with patch.object(semantic, "log"), self.assertRaises(resume.ProviderUnavailable):
                    resume.translate_resumable([copy.deepcopy(cue)], first_ask, cfg,
                        cache_path=cache, identity=("xkiro", "fixture"))
                checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)["cues"], {})
                self.assertEqual(checkpoint.get(cue)["status"], "failed")
                self.assertEqual(checkpoint.get(cue)["attempts"], 2)
                self.assertEqual(len(calls), 2)
                restarted_calls = []

                def restarted_ask(prompt):
                    restarted_calls.append(payload(prompt))
                    return '{"1":"Hắn đang xem xét thiên hạ."}'

                with patch.object(semantic, "log"):
                    result = resume.translate_resumable([copy.deepcopy(cue)], restarted_ask, cfg,
                        cache_path=cache, identity=("xkiro", "fixture"))
                self.assertEqual(len(restarted_calls), subsequent_calls)
                if measured:
                    self.assertTrue(result[0].translation_warning)
                else:
                    self.assertEqual(result[0].text, "Hắn đang xem xét thiên hạ.")

    def test_exhausted_failed_cache_can_recover_valid_previous_or_latin_source_locally(self):
        for source, previous, expected in [
            ("他来了。", {"1": "Hắn đến rồi."}, "Hắn đến rồi."),
            ("Xin chào.", {}, "Xin chào."),
        ]:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as folder:
                cue = Segment(1, 0, 1, source)
                cache = str(Path(folder) / "video.translate_cache.json")
                checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)["cues"], {})
                checkpoint.save([(cue, dict(status="failed", text_vi="", attempts=2, error="empty response"))])
                cfg = dict(CFG, tts_translation_fallback=previous)

                def forbidden_ask(prompt):
                    self.fail("Exhausted cue must recover locally without another model call.")

                with patch.object(semantic, "log"):
                    result = resume.translate_resumable([copy.deepcopy(cue)], forbidden_ask, cfg,
                        cache_path=cache, identity=("xkiro", "fixture"))
                self.assertEqual(result[0].text, expected)
                checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)["cues"], {})
                self.assertEqual(checkpoint.get(cue)["status"], "ok")
                self.assertEqual(checkpoint.get(cue)["attempts"], 2)

    def test_manual_retry_preserves_prior_warning_only_when_fallback_is_used(self):
        cue = Segment(1, 0, 1, "土")
        uncertainty = "nghĩa theo ngữ cảnh chưa chắc chắn"
        with tempfile.TemporaryDirectory() as folder:
            cache = str(Path(folder) / "video.translate_cache.json")
            checkpoint = resume.CueCheckpoint(resume.artifact_paths(cache)["cues"], {})
            checkpoint.save([(cue, dict(status="warning", text_vi="thổ", warning=uncertainty, attempts=0))])
            cfg = dict(CFG, semantic_manual_retry=True, semantic_retry_cue_ids=[1])
            for answer, expected, warning in [('{"1":null}', "thổ", True), ('{"1":"Đất"}', "Đất", False)]:
                with self.subTest(answer=answer), patch.object(semantic, "log"):
                    result = resume.translate_resumable([copy.deepcopy(cue)], lambda _: answer, cfg,
                        cache_path=cache, identity=("xkiro", "fixture"))
                self.assertEqual(result[0].text, expected)
                self.assertEqual(bool(result[0].translation_warning), warning)
                if warning:
                    self.assertIn(uncertainty, result[0].translation_warning)

    def test_legacy_private_path_persists_uncertain_fallback_warning_on_cache_resume(self):
        cue = Segment(1, 0, 1, "土")
        with tempfile.TemporaryDirectory() as folder:
            cache = str(Path(folder) / "video.translate_cache.json")
            calls = []

            def ask(prompt):
                calls.append(payload(prompt))
                return '{"cues":[[1,null]]}'

            with patch.object(semantic, "log"):
                first = semantic._translate_semantic([copy.deepcopy(cue)], ask, CFG,
                    cache_path=cache, identity=("xkiro", "fixture"))
                resumed = semantic._translate_semantic([copy.deepcopy(cue)], ask, CFG,
                    cache_path=cache, identity=("xkiro", "fixture"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(first[0].text, "thổ")
            self.assertIn("nghĩa theo ngữ cảnh chưa chắc chắn", first[0].translation_warning)
            self.assertEqual(resumed[0].translation_warning, first[0].translation_warning)

    def test_prepass_glossary_is_mandatory_on_each_measured_target(self):
        cues = [Segment(i, i - 1., i - .1, f"李世民说第{i}句话。") for i in range(1, 61)]
        budgets = {str(cue.index): dict(budget_sec=1.75, max_syllables=8) for cue in cues}
        calls = []

        def ask(prompt):
            data = payload(prompt)
            calls.append(copy.deepcopy(data))
            if "target_cues" not in data:
                return json.dumps({"new_entities": [dict(source="李世民", vi="Lý Thế Dân",
                    type="person", confidence=.99, needs_review=False)]}, ensure_ascii=False)
            for row in data["target_cues"]:
                self.assertEqual(row["mandatory_glossary"], {"李世民": "Lý Thế Dân"})
                self.assertEqual((row["budget_sec"], row["max_syllables"]), (1.75, 8))
            return json.dumps({str(row["id"]): f"Lý Thế Dân nói câu {row['id']}."
                               for row in data["target_cues"]}, ensure_ascii=False)

        result, _, _ = self.run_translation(
            cues, ask, semantic_glossary_prepass=True,
            tts_required_glossary={}, tts_cue_budgets=budgets)
        self.assertEqual(len(result), 60)
        self.assertNotIn("target_cues", calls[0])
        self.assertTrue(all("Lý Thế Dân" in cue.text for cue in result))

    def test_legacy_partial_collector_uses_fallback_and_normalizes_whitespace(self):
        cue = Segment(1, 0, 1, "他来了。")
        for text in [None, " \n Hắn   đến rồi.\t"]:
            with self.subTest(text=text):
                partial = semantic._PartialTranslation(
                    [cue], {1: 0}, {}, "han_viet", [], None,
                    fallback={"1": "Hắn đến rồi."})
                partial.collect(semantic._translation_object(dict(cues=[[1, text]])))
                self.assertTrue(partial.complete)
                self.assertEqual(partial.result()["translated_sentences"][0]["text_vi"], "Hắn đến rồi.")

    def test_source_fallback_uncertain_transliteration_retains_warning(self):
        cue = Segment(1, 0, 1, "土")
        calls = []

        def ask(prompt):
            calls.append(payload(prompt))
            return '{"1":null}'

        result, checkpoint, _ = self.run_translation([cue], ask)
        self.assertEqual(len(calls), 1)
        self.assertEqual(checkpoint.get(cue)["status"], "warning")
        self.assertIn("nghĩa theo ngữ cảnh chưa chắc chắn", result[0].translation_warning)


if __name__ == "__main__":
    unittest.main()
