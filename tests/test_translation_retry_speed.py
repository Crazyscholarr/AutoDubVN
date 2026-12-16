import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from autodub.srt_utils import Segment
from autodub.translate import semantic
from autodub.translate.cache import TranslationIncomplete
from autodub.translate.resume import CueCheckpoint, artifact_paths, cue_cache_key


CFG = dict(semantic_fast_mode=True, shorten_long_lines=False, vi_beautify=False,
           semantic_batch_cues=30, semantic_batch_seconds=60, semantic_workers=1,
           semantic_glossary_prepass=False)


def source():
    return [Segment(1, 0, 1, "有3个人。"), Segment(2, 1.1, 2, "大家好。")]


def answer(ids):
    text = {1: "Có 3 người.", 2: "Xin chào mọi người."}
    return json.dumps(dict(cues=[dict(id=i, text_vi=text[i]) for i in ids],
                           new_entities=[], updated_summary="", warnings=[]),
                      ensure_ascii=False)


def targets(prompt):
    payload, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT_JSON:\n", 1)[1])
    return [row["id"] for row in payload["target_cues"]]


class TranslationRetrySpeedTests(unittest.TestCase):
    def setUp(self):
        self.quiet = patch.object(semantic, "log")
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def test_validated_cache_hit_does_not_rewrite_snapshot_or_call_provider(self):
        with tempfile.TemporaryDirectory() as folder:
            cache_path = str(Path(folder) / "translation.json")
            semantic.translate_semantic(source(), lambda prompt: answer(targets(prompt)),
                                        CFG, cache_path=cache_path)
            snapshot = artifact_paths(cache_path)["cues"]
            before = snapshot.read_bytes(), snapshot.stat().st_mtime_ns
            provider = Mock(side_effect=AssertionError("validated cache must be reused"))
            with patch.object(semantic, "atomic_json", wraps=semantic.atomic_json) as write:
                out = semantic.translate_semantic(source(), provider, CFG, cache_path=cache_path)
            self.assertEqual([cue.text for cue in out], ["Có 3 người.", "Xin chào mọi người."])
            provider.assert_not_called()
            self.assertEqual(before, (snapshot.read_bytes(), snapshot.stat().st_mtime_ns))
            self.assertFalse(Path(str(snapshot) + ".journal.jsonl").exists())
            self.assertFalse(any(str(call.args[0]) == str(snapshot) for call in write.call_args_list))

    def test_interruption_preserves_partial_and_resume_requests_only_missing_cue(self):
        with tempfile.TemporaryDirectory() as folder:
            cache_path = str(Path(folder) / "translation.json")
            first = Mock(side_effect=[answer([1]), InterruptedError("stop")])
            with self.assertRaises(InterruptedError):
                semantic.translate_semantic(source(), first, CFG, cache_path=cache_path)
            self.assertEqual(targets(first.call_args_list[1].args[0]), [2])
            snapshot = artifact_paths(cache_path)["cues"]
            checkpoint = CueCheckpoint(snapshot, {})
            accepted = [row["index"] for row in checkpoint.entries.values()
                        if row["status"] == "ok"]
            self.assertEqual(accepted, [1])
            requested = []

            def resume(prompt):
                requested.append(targets(prompt))
                return answer(requested[-1])

            out = semantic.translate_semantic(source(), resume, CFG, cache_path=cache_path)
            self.assertEqual(requested, [[2]])
            self.assertEqual([s.index for s in out], [1, 2])
            self.assertEqual([s.text for s in out], ["Có 3 người.", "Xin chào mọi người."])
            self.assertTrue(snapshot.exists())
            resumed = CueCheckpoint(snapshot, {})
            self.assertEqual(sum(row["status"] == "ok" for row in resumed.entries.values()), 2)

    def test_checkpoint_recovers_complete_records_around_interrupted_tail(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "semantic.json"
            checkpoint = semantic._SemanticCheckpoint(path)
            checkpoint.save("first", {"translation": {"value": "đã đạt"}})
            with checkpoint.journal.open("a", encoding="utf-8") as stream:
                stream.write('["interrupted", {"translation":')
            resumed = semantic._SemanticCheckpoint(path)
            self.assertEqual(resumed.cache["first"]["translation"]["value"], "đã đạt")
            resumed.save("second", {"translation": {"value": "tiếp tục"}})
            # Simulate another stop before consolidating the snapshot.
            again = semantic._SemanticCheckpoint(path)
            self.assertEqual(set(again.cache), {"first", "second"})
            again.flush()
            self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))), {"first", "second"})
            self.assertFalse(again.journal.exists())

    def test_failed_snapshot_write_keeps_recoverable_checkpoints(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "semantic.json"
            checkpoint = semantic._SemanticCheckpoint(path)
            checkpoint.save("accepted", {"translation": {"cues": [1, 2]}})
            with patch.object(semantic, "atomic_json", side_effect=OSError("disk busy")):
                with self.assertRaises(OSError):
                    checkpoint.flush()
            self.assertTrue(checkpoint.journal.exists())
            self.assertEqual(semantic._SemanticCheckpoint(path).cache, checkpoint.cache)

    def test_cached_number_failure_is_revalidated_and_retranslated(self):
        with tempfile.TemporaryDirectory() as folder:
            cache_path = str(Path(folder) / "translation.json")
            semantic.translate_semantic(source(), lambda prompt: answer(targets(prompt)),
                                        CFG, cache_path=cache_path)
            path = artifact_paths(cache_path)["cues"]
            cache = CueCheckpoint(path, {})
            entry = cache.entries[cue_cache_key(source()[0].text)]
            entry["text_vi"] = entry["vi"] = "Có người."
            cache.compact()
            provider = Mock(side_effect=lambda prompt: answer(targets(prompt)))
            out = semantic.translate_semantic(source(), provider, CFG, cache_path=cache_path)
            self.assertEqual(provider.call_count, 1)
            self.assertEqual(targets(provider.call_args.args[0]), [1])
            self.assertEqual(out[0].text, "Có 3 người.")

    def test_single_cue_keeps_feedback_and_has_three_total_attempts(self):
        invalid = json.dumps(dict(cues=[dict(id=1, text_vi="Có người.")],
                                  new_entities=[], updated_summary="", warnings=[]))
        provider = Mock(return_value=invalid)
        with self.assertRaises(TranslationIncomplete):
            semantic.translate_semantic(source()[:1], provider, CFG)
        self.assertEqual(provider.call_count, 3)
        self.assertIn("Sửa lỗi validation", provider.call_args_list[1].args[0])
        self.assertIn("3", provider.call_args_list[2].args[0])

    def test_fingerprints_detect_in_place_canonicalization(self):
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = semantic._SemanticCheckpoint(Path(folder) / "semantic.json")
            entry = {"translation": {"text": "thất nguyệt"}}
            self.assertTrue(checkpoint.save("batch", entry))
            self.assertFalse(checkpoint.save("batch", entry))
            entry["translation"]["text"] = "Thất Nguyệt"
            self.assertTrue(checkpoint.save("batch", entry))
            checkpoint.flush()
            self.assertEqual(semantic._SemanticCheckpoint(checkpoint.path).cache["batch"], entry)

    def test_compact_api_pairs_receive_the_same_coverage_number_and_name_gates(self):
        cues = [Segment(1, 0, 1, "七月有3个人。"), Segment(2, 1.1, 2, "大家好。")]
        glossary = {"七月": dict(vi="Thất Nguyệt", locked=True, type="person")}
        check = semantic.translated_validator(cues, {1: 0, 2: 0}, glossary, "han_viet")
        correct = dict(cues=[[1, "Thất Nguyệt có 3 người."], [2, "Xin chào mọi người."]])
        check(semantic._translation_object(correct))
        locally_repaired = semantic._translation_object(
            dict(cues=[[1, "Có 3 người."], [2, "Xin chào mọi người."]]))
        check(locally_repaired)
        self.assertEqual(locally_repaired["translated_sentences"][0]["text_vi"],
                         "Thất Nguyệt có 3 người.")
        for malformed in (
            [[1, "Thất Nguyệt có người."], [2, "Xin chào mọi người."]],
            [[1, "Thất Nguyệt có 3 người."]],
            [[2, "Xin chào mọi người."], [1, "Thất Nguyệt có 3 người."]],
            [[1, "Thất Nguyệt có 3 người."], [1, "Xin chào mọi người."]],
            [[True, "Thất Nguyệt có 3 người."], [2, "Xin chào mọi người."]],
            [[1, "Thất Nguyệt có 3 người.", "extra"], [2, "Xin chào mọi người."]],
        ):
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                check(semantic._translation_object(dict(cues=malformed)))
        middle_name = [Segment(1, 0, 1, "这里七月有3个人。")]
        ambiguous = semantic.translated_validator(middle_name, {1: 0}, glossary, "han_viet")
        with self.assertRaises(ValueError):
            ambiguous(semantic._translation_object(dict(cues=[[1, "Có 3 người ở đây."]])))

    def test_compact_map_defaults_for_api_and_browser_keeps_object_contract(self):
        for provider, configured, compact in (("xkiro", None, True), ("xkiro", True, True),
                                             ("xkiro", False, False), ("browser", True, False)):
            prompts = []

            def ask(prompt):
                prompts.append(prompt)
                if compact:
                    return json.dumps({str(i): "Có 3 người." if i == 1 else "Xin chào mọi người."
                                       for i in targets(prompt)}, ensure_ascii=False)
                return answer(targets(prompt))

            cfg = dict(CFG)
            if configured is not None:
                cfg["semantic_compact_api"] = configured
            out = semantic.translate_semantic(source(), ask, cfg,
                                              identity=[provider, "model"])
            self.assertEqual([s.text for s in out], ["Có 3 người.", "Xin chào mọi người."])
            self.assertEqual('Ưu tiên map ID→bản dịch' in prompts[0], compact)
            if not compact:
                self.assertIn(semantic.TRANSLATE, prompts[0])

    def test_compact_api_reuses_legacy_validated_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "translation.json")
            identity = ["xkiro", "model"]
            semantic.translate_semantic(source(), lambda prompt: answer(targets(prompt)), CFG,
                                        identity=identity, cache_path=path)
            provider = Mock(side_effect=AssertionError("old cache must remain reusable"))
            semantic.translate_semantic(source(), provider, dict(CFG, semantic_compact_api=True),
                                        identity=identity, cache_path=path)
            provider.assert_not_called()

    def test_compact_partial_retry_accepts_only_missing_id_and_keeps_validated_context(self):
        requested = []
        cues = source() + [Segment(3, 2.1, 3, "有4个人。")]

        def ask(prompt):
            requested.append(targets(prompt))
            if len(requested) == 1:
                return json.dumps(dict(cues=[[1, "Có 3 người."], [3, "Có 4 người."]]), ensure_ascii=False)
            current, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT_JSON:\n", 1)[1])
            self.assertEqual(current["target_cues"][0]["id"], 2)
            self.assertEqual([row["id"] for row in current["context_before"]], [1])
            self.assertEqual([row["id"] for row in current["context_after"]], [3])
            self.assertEqual(current["context_before"][0]["text_vi"], "Có 3 người.")
            # Object replies remain supported even when compact pairs were
            # requested, and go through the same source coverage gates.
            return answer([2])

        out = semantic.translate_semantic(cues, ask, dict(CFG, semantic_compact_api=True),
                                          identity=["xkiro", "model"])
        self.assertEqual(requested, [[1, 2, 3], [2]])
        self.assertEqual([s.text for s in out], ["Có 3 người.", "Xin chào mọi người.", "Có 4 người."])

    def test_deduplicating_non_adjacent_sources_preserves_target_time_order(self):
        cues = source() + [Segment(3, 2.1, 3, source()[0].text)]
        seen = []
        def ask(prompt):
            current, _ = json.JSONDecoder().raw_decode(prompt.split("INPUT_JSON:\n", 1)[1])
            ids = [row["id"] for row in current["target_cues"]]
            seen.append(ids)
            self.assertEqual(ids, [1, 2])
            self.assertEqual(current["context_before"], [])
            return answer(ids)
        out = semantic.translate_semantic(cues, ask, CFG)
        self.assertEqual(seen, [[1, 2]])
        self.assertEqual([s.text for s in out], ["Có 3 người.", "Xin chào mọi người.", "Có 3 người."])
        self.assertEqual([(s.start, s.end) for s in out], [(0, 1), (1.1, 2), (2.1, 3)])

    def test_gui_does_not_double_the_exhausted_single_cue_retry_budget(self):
        from autodub.server.pipeline import _translate_with_source_retry
        cues = source()[:1]
        invalid = json.dumps(dict(cues=[dict(id=1, text_vi="Có người.")],
                                  new_entities=[], updated_summary="", warnings=[]))
        provider = Mock(return_value=invalid)
        on_retry = Mock()
        with self.assertRaises(TranslationIncomplete) as raised:
            _translate_with_source_retry(cues,
                lambda rows: semantic.translate_semantic(rows, provider, CFG), on_retry)
        self.assertEqual(provider.call_count, 3)
        self.assertEqual(raised.exception.unresolved_cue_ids, (1,))
        self.assertTrue(raised.exception.retry_exhausted)
        self.assertIn("ID 1", str(raised.exception))
        on_retry.assert_not_called()
        self.assertEqual(cues[0].text, "有3个人。")

    def test_gui_still_retries_an_unexhausted_transient_failure_from_source(self):
        from autodub.server.pipeline import _translate_with_source_retry
        cues = source()
        calls = []

        def translate(rows):
            calls.append([s.text for s in rows])
            if len(calls) == 1:
                rows[0].text = "Có 3 người."
                raise TranslationIncomplete([1], 1)
            rows[0].text = "Có 3 người."
            rows[1].text = "Xin chào mọi người."

        on_retry = Mock()
        _translate_with_source_retry(cues, translate, on_retry)
        self.assertEqual(calls, [["有3个人。", "大家好。"]] * 2)
        on_retry.assert_called_once()
        self.assertEqual(cues[1].text, "Xin chào mọi người.")

    def test_split_parents_share_three_attempt_budget_and_reuse_the_good_cues(self):
        cues = [Segment(i, i * 1.1, i * 1.1 + 1, f"有{i}个人。") for i in range(1, 101)]
        requested = []

        def provider(prompt):
            ids = targets(prompt)
            requested.append(ids)
            return json.dumps(dict(cues=[dict(id=i, text_vi="Có người." if i == 17 else f"Có {i} người.")
                                          for i in ids],
                                   new_entities=[], updated_summary="", warnings=[]))

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "translation.json")
            semantic.translate_semantic(cues, provider, CFG, cache_path=path)
            self.assertEqual(requested[:3], [list(range(1, 31)), [17], [17]])
            self.assertEqual(sum(17 in ids for ids in requested), 3)
            self.assertTrue(cues[16].translation_warning)
            self.assertIn("17", cues[16].text)
            self.assertEqual([s.text for s in cues if s.index != 17],
                             [f"Có {i} người." for i in range(1, 101) if i != 17])
            original = lambda: [Segment(s.index, s.start, s.end, f"有{s.index}个人。") for s in cues]
            never = Mock(side_effect=AssertionError("warning after exhaustion must resume with zero API"))
            semantic.translate_semantic(original(), never, CFG, cache_path=path)
            never.assert_not_called()
            resume = Mock(return_value=json.dumps(dict(cues=[dict(id=17, text_vi="Có 17 người.")],
                                       new_entities=[], updated_summary="", warnings=[])))
            repaired = semantic.translate_semantic(original(), resume,
                dict(CFG, semantic_manual_retry=True, semantic_retry_cue_ids=[17]), cache_path=path)
            self.assertEqual(resume.call_count, 1)
            self.assertEqual(targets(resume.call_args.args[0]), [17])
            self.assertEqual([s.text for s in repaired], [f"Có {i} người." for i in range(1, 101)])
            self.assertFalse(repaired[16].translation_warning)
            self.assertEqual(CueCheckpoint(artifact_paths(path)["cues"], {}).get(original()[16])["attempts"], 4)


if __name__ == "__main__":
    unittest.main()
