"""Regression tests for multi-window language voting, Hardsub OCR extraction,
and 2-phase drama translation (episode brief + character/pronoun guide)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from autodub.asr.hardsub_ocr import (
    _detect_ocr_language,
    clean_recurring_edge_watermarks,
    cluster_ocr_frames,
    filter_static_watermarks,
)
from autodub.asr.pipeline import _script_language_hint, _vote_detected_language
from autodub.srt_utils import Segment
from autodub.translate.resume import _brief_path, _glossary_prepass, _load_episode_brief


class LanguageVotingTests(unittest.TestCase):
    def test_script_hint_and_majority_vote_resist_english_intro_outlier(self):
        self.assertEqual(_script_language_hint("確実に目覚めかけてるな。"), "ja")
        self.assertEqual(_script_language_hint("凤凰之力正在觉醒"), "zh")
        self.assertEqual(_script_language_hint("이것은 한국어입니다"), "ko")
        self.assertEqual(_script_language_hint("Metal Mania"), "")
        # 1 loud English exclamation (weight 10) vs 2 Japanese dialogue windows (weight 35 + 32)
        winner = _vote_detected_language([("en", 10), ("ja", 35), ("ja", 32)])
        self.assertEqual(winner, "ja")


class HardsubOcrTests(unittest.TestCase):
    def test_static_watermark_credit_bar_is_stripped_while_subtitles_remain(self):
        credit = "十五话编剧：荒川稔久监督：叶山康一郎"
        frames = []
        # 30 frames (15s at 2 fps): credit banner persists on every frame,
        # while 3 distinct dialogue lines appear cleanly beneath it.
        for i in range(30):
            t = i * 0.5
            boxes = [dict(text=credit, score=0.99, y=0.15, x=0.5)]
            if 2 <= i <= 7:
                boxes.append(dict(text="是吗..凤凰之力确实是在逐渐觉醒啊..", score=0.97, y=0.82, x=0.5))
            elif 10 <= i <= 16:
                boxes.append(dict(text="稀人之力有表里两面！", score=0.98, y=0.82, x=0.5))
            elif 20 <= i <= 26:
                boxes.append(dict(text="就会像引力般被卷入残酷的命运...", score=0.97, y=0.82, x=0.5))
            frames.append((t, boxes))

        cleaned = filter_static_watermarks(frames)
        segs = cluster_ocr_frames(cleaned, fps=2.0, total_duration=15.0)
        self.assertEqual(len(segs), 3)
        self.assertFalse(any("编剧" in s.text or "监督" in s.text for s in segs))
        self.assertEqual(segs[0].text, "是吗…凤凰之力确实是在逐渐觉醒啊…")
        self.assertEqual(segs[1].text, "稀人之力有表里两面！")
        self.assertEqual(segs[2].text, "就会像引力般被卷入残酷的命运…")
        self.assertEqual(_detect_ocr_language(segs), "zh")
        self.assertTrue(all(a.end <= b.start for a, b in zip(segs, segs[1:])))

    def test_cluster_bridges_single_frame_dropout_and_picks_majority_spelling(self):
        frames = [
            (0.0, "你或许能成为人类的希望！", 0.99),
            (0.5, "", 0.0),  # 1-frame dropout
            (1.0, "你或许能成为人类的希望！", 0.98),
            (1.5, "你或许能成为人类的希塑！", 0.72),  # 1 blurry frame typo
            (2.0, "你或许能成为人类的希望！", 0.99),
            (2.5, "", 0.0),
        ]
        segs = cluster_ocr_frames(frames, fps=2.0, total_duration=4.0)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0].text, "你或许能成为人类的希望！")
        self.assertAlmostEqual(segs[0].start, 0.0, places=2)
        self.assertAlmostEqual(segs[0].end, 2.5, places=2)

    def test_recurring_edge_watermarks_are_stripped_and_merged(self):
        raw = [
            Segment(1, 1.0, 2.0, "Kamen Ric 喂喂喂！"),
            Segment(2, 3.0, 4.0, "Kamen Ri明白了面ライダーX酱"),
            Segment(3, 4.0, 5.0, "十五语编 Kame 明白了！ライダーX酱"),
            Segment(4, 6.0, 7.0, "Kamten Rider 多谢~"),
            Segment(5, 8.0, 9.0, "备：叶山"),
            Segment(6, 10.0, 12.0, "远古时代被称为稀人的未知存在"),
            Segment(7, 13.0, 15.0, "凤凰是其中最终极、最强大的力量！"),
            Segment(8, 16.0, 18.0, "优菜不会被那种力量吞噬的…"),
        ]
        cleaned = clean_recurring_edge_watermarks(
            raw,
            static_banners=["十五话编剧：荒川稔久监督：叶山康一郎", "Kamen Rider MY-TH", "@仮面ライダーX酱"],
        )
        texts = [s.text for s in cleaned]
        self.assertIn("喂喂喂！", texts)
        self.assertIn("明白了！", texts)
        self.assertIn("多谢~", texts)
        self.assertFalse(any("Kamen" in t or "ライダー" in t or "叶山" in t for t in texts), texts)


class TwoPhasePrepassTests(unittest.TestCase):
    def test_glossary_prepass_extracts_entities_and_persists_episode_brief(self):
        segs = [
            Segment(1, 0.0, 2.0, "优菜体内的凤凰之力正在觉醒。"),
            Segment(2, 2.5, 4.5, "音澄先生，请保护好优菜！"),
        ]
        glossary = {}
        brief_text = "Phim Kamen Rider MY-TH: Yuna (nữ chính, xưng cháu-ông với ông ngoại), Otosumi (đồng đội bảo vệ Yuna). Thoại kịch tính."

        def fake_ask(_prompt):
            return json.dumps({
                "new_entities": [
                    {"source": "优菜", "vi": "Yuna", "type": "person", "confidence": 0.98, "needs_review": False},
                    {"source": "音澄", "vi": "Otosumi", "type": "person", "confidence": 0.97, "needs_review": False},
                ],
                "story_brief": brief_text,
            }, ensure_ascii=False)

        with tempfile.TemporaryDirectory() as folder:
            gpath = Path(folder) / "ep15.glossary.json"
            got_brief = _glossary_prepass(fake_ask, segs, glossary, {"name_policy": "han_viet"}, gpath)
            self.assertEqual(got_brief, brief_text)
            self.assertEqual(glossary["优菜"]["vi"], "Yuna")
            self.assertEqual(glossary["音澄"]["vi"], "Otosumi")
            self.assertTrue(_brief_path(gpath).is_file())
            self.assertEqual(_load_episode_brief(gpath), brief_text)


if __name__ == "__main__":
    unittest.main()
