import unittest

from autodub.srt_utils import Segment
from autodub.translate.cjk_residue import (
    repair_residual_cjk,
    residue_translation_hints,
)
from autodub.translate.semantic import translated_validator


class TranslationResidueRecoveryTests(unittest.TestCase):
    def candidate(self, index, text):
        return {
            "translated_sentences": [{
                "sentence_id": "s1", "source_ids": [index],
                "text_vi": text, "speaker": None,
            }],
            "new_entities": [], "updated_summary": "", "warnings": [],
        }

    def test_untranslated_idiom_is_repaired_only_when_present_in_source(self):
        text = "Lời này nói ra滴水不漏,"
        source = "这番话说的滴水不漏，"
        self.assertEqual(repair_residual_cjk(text, source=source),
                         "Lời này nói ra không chút sơ hở,")
        self.assertEqual(repair_residual_cjk(text, source="他说话，"), text)
        self.assertEqual(repair_residual_cjk("滴水不漏", source=source), "滴水不漏")

    def test_medical_verb_recovery_is_source_grounded(self):
        source = "跳大神似的灌汤药，"
        text = "như thầy cúng, 灌 thuốc thang,"
        self.assertEqual(repair_residual_cjk(text, source=source),
                         "như thầy cúng, ép uống thuốc thang,")
        for wrong_source in ("", "给田里灌水。", "灌木生长了。"):
            self.assertEqual(repair_residual_cjk(text, source=wrong_source), text)

    def test_medical_compound_can_be_repaired_without_guessing_unknown_han(self):
        self.assertEqual(repair_residual_cjk(
            "họ 灌汤药 như thầy cúng,", source="跳大神似的灌汤药，"),
            "họ ép uống thuốc như thầy cúng,")
        self.assertEqual(repair_residual_cjk(
            "nhìn 灌木 rồi 灌 thuốc,", source="看灌木后灌汤药，"),
            "nhìn 灌木 rồi ép uống thuốc,")

    def test_verified_tax_term_preserves_all_other_words(self):
        text = "phải đổi thành 摊丁入亩,"
        expected = "phải đổi thành gộp thuế đinh vào thuế ruộng,"
        self.assertEqual(repair_residual_cjk(text, source="得改成摊丁入亩，"), expected)
        self.assertEqual(repair_residual_cjk(text, source="得改成人头税，"), text)
        self.assertEqual(repair_residual_cjk(text), text)
        self.assertEqual(repair_residual_cjk("摊丁入亩", source="摊丁入亩"), "摊丁入亩")

    def test_partial_han_viet_tax_term_requires_the_complete_known_spelling(self):
        source = "得改成摊丁入亩，"
        self.assertEqual(repair_residual_cjk("phải đổi thành 摊 đinh nhập mẫu,", source=source),
                         "phải đổi thành gộp thuế đinh vào thuế ruộng,")
        self.assertEqual(repair_residual_cjk("phải đổi thành 摊 Đinh nhập mẫu,", source=source),
                         "phải đổi thành gộp thuế đinh vào thuế ruộng,")
        for text in ("phải 摊 tiền,", "phải đổi thành 摊 đinh,", "phải 摊 một món."):
            self.assertEqual(repair_residual_cjk(text, source=source), text)
        text = "phải đổi thành 摊 đinh nhập mẫu,"
        self.assertEqual(repair_residual_cjk(text, source="他摊开手。"), text)

    def test_real_names_and_unknown_terms_remain_protected(self):
        text = "七月 đề nghị 摊丁入亩, rồi nghiên cứu 未知术语."
        self.assertEqual(repair_residual_cjk(
            text, ("七月",), source="七月提出摊丁入亩，研究未知术语。"),
            "七月 đề nghị gộp thuế đinh vào thuế ruộng, rồi nghiên cứu 未知术语.")

    def test_recovery_passes_existing_validator_at_any_cue_index(self):
        for index, source, text, expected in (
            (19, "跳大神似的灌汤药，", "như thầy cúng, 灌 thuốc,", "như thầy cúng, ép uống thuốc,"),
            (87, "得改成摊丁入亩，", "phải đổi thành 摊丁入亩,", "phải đổi thành gộp thuế đinh vào thuế ruộng,"),
        ):
            obj = self.candidate(index, text)
            translated_validator([Segment(index, 0, 2, source)], {index: "g1"}, {}, "han_viet")(obj)
            self.assertEqual(obj["translated_sentences"][0]["text_vi"], expected)

    def test_existing_coverage_number_and_unknown_han_gates_still_reject(self):
        target = [Segment(19, 0, 2, "得改成摊丁入亩，2次。")]
        validate = translated_validator(target, {19: "g1"}, {}, "han_viet")
        with self.assertRaisesRegex(ValueError, "chữ số"):
            validate(self.candidate(19, "phải đổi thành 摊丁入亩,"))
        with self.assertRaisesRegex(ValueError, "còn chữ nguồn"):
            validate(self.candidate(19, "2 lần đổi thành 摊丁入亩 và 未知术语."))
        with self.assertRaisesRegex(ValueError, "source_ids"):
            validate(self.candidate(20, "2 lần đổi thành 摊丁入亩."))

    def test_hints_are_bounded_source_suggestions_not_a_cjk_allowlist(self):
        hints = residue_translation_hints("得改成摊丁入亩，灌汤药。")
        self.assertEqual(hints["摊丁入亩"], "gộp thuế đinh vào thuế ruộng")
        self.assertEqual(hints["灌"], "ép uống")
        self.assertNotIn("灌", residue_translation_hints("给田里灌水。"))
        self.assertEqual(residue_translation_hints(""), {})
        self.assertLessEqual(len(residue_translation_hints(
            "终于既然不过但是如果因为尴尬欣慰马上后来然后迟迟顿时一直仍然随时同时此时摊丁入亩")), 16)


if __name__ == "__main__":
    unittest.main()
