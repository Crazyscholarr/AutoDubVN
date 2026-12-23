"""Unit tests for the Classified 1978 (Hồ Sơ Tuyệt Mật 1978) audio/video/idea kit."""
from __future__ import annotations

import unittest

from autodub.content_pipeline.analyze import (
    IDEA_TONE_CATALOG,
    TONE_BRIEF_HEADERS,
    build_analysis_prompt,
    infer_record_tone,
)
from autodub.flow_video import (
    FLOW_VIDEO_STYLES,
    _fallback_flow_prompts,
    get_flow_style,
)
from autodub.overlays import build_overlay_filters
from autodub.slideshow import build_story_overlay_filter
from autodub.story_sources.parse import CHINESE_KEYWORDS, REFERENCE_SOURCES
from autodub.story_sources.query_map import build_search_plan
from autodub.tts.presets import (
    VOICE_EQ_PROFILES,
    get_competitor_preset,
    get_voice_eq_filter,
)
from autodub.video.looks import (
    VIDEO_LOOK_PROFILES,
    build_video_look_filter,
    normalize_film_look,
    video_look_catalog,
)


class TestClassified1978Kit(unittest.TestCase):
    def test_ho_so_mat_voice_eq_and_presets_exist(self):
        self.assertIn("ho_so_mat", VOICE_EQ_PROFILES)
        flt = get_voice_eq_filter("ho_so_mat")
        self.assertIn("highpass=f=110", flt)
        self.assertIn("lowpass=f=5600", flt)
        self.assertIn("aecho=", flt)

        p_vieneu = get_competitor_preset("ho_so_mat_vieneu")
        self.assertIsNotNone(p_vieneu)
        self.assertEqual(p_vieneu["engine"], "vieneu")
        self.assertEqual(p_vieneu["voice"], "Minh Đức")
        self.assertEqual(p_vieneu["voice_eq"], "ho_so_mat")

        p_capcut = get_competitor_preset("ho_so_mat_1978")
        self.assertIsNotNone(p_capcut)
        self.assertEqual(p_capcut["engine"], "capcut")
        self.assertEqual(p_capcut["voice_eq"], "ho_so_mat")

    def test_video_looks_catalog_and_filter_placement_before_subtitles(self):
        self.assertEqual(normalize_film_look("VHS_1978"), "vhs_1978")
        self.assertEqual(normalize_film_look("unknown_value"), "none")
        self.assertEqual(build_video_look_filter("none"), "")
        self.assertGreaterEqual(len(video_look_catalog()), 4)

        for key in ("vhs_1978", "vhs_1978_clean", "noir_archive"):
            self.assertIn(key, VIDEO_LOOK_PROFILES)
            flt = build_video_look_filter(key, 720, 1280)
            self.assertTrue(len(flt) > 20)
            self.assertIn("noise=", flt)
            self.assertIn("vignette=", flt)

        vhs_flt = build_video_look_filter("vhs_1978", 1920, 1080)
        self.assertIn("drawbox=", vhs_flt)

        # Dubbing overlay graph puts film_look BEFORE ass subtitles
        dub_filters, vlabel = build_overlay_filters(
            [], 1920, 1080, ass_path="C:/tmp/test.ass", film_look="vhs_1978"
        )
        self.assertEqual(len(dub_filters), 2)
        self.assertIn("vignette=", dub_filters[0])
        self.assertIn("ass=", dub_filters[1])
        self.assertEqual(vlabel, "v1")

        # Story overlay graph puts [story_look] BEFORE ass subtitles
        story_graph = build_story_overlay_filter(
            1080, 1920, ass_path="C:/tmp/story.ass", film_look="vhs_1978_clean"
        )
        self.assertIn("[story_look]", story_graph)
        self.assertLess(story_graph.index("[story_look]"), story_graph.index("ass="))

    def test_classified_1978_flow_style_and_fallbacks(self):
        self.assertIn("classified_1978", FLOW_VIDEO_STYLES)
        st = get_flow_style("classified_1978")
        self.assertIn("1978", st["directive"])
        self.assertIn("16mm", st["directive"])
        prompts = _fallback_flow_prompts("Dự án Aurora 1978", "", count=4, style="classified_1978")
        self.assertEqual(len(prompts), 4)
        self.assertTrue(any("Antarctic" in p or "facility" in p or "hazmat" in p for p in prompts))
        self.assertFalse(any("banana leaves" in p for p in prompts))

    def test_classified_archive_tone_and_idea_sources(self):
        self.assertIn("classified_archive", TONE_BRIEF_HEADERS)
        self.assertTrue(any(item["id"] == "classified_archive" for item in IDEA_TONE_CATALOG))

        tone = infer_record_tone({
            "title_original": "Project Aurora 1978: Biological Specimen Facility Antarctica",
            "content": "Declassified 1978 VHS tape recovered from underground bunker.",
        })
        self.assertEqual(tone, "classified_archive")
        resolved, prompt = build_analysis_prompt({"title_original": "SCP containment breach"}, tone="auto")
        self.assertEqual(resolved, "classified_archive")
        self.assertIn("HỒ SƠ TUYỆT MẬT 1978", prompt)

        self.assertTrue(any(s["key"] == "reddit_classified" for s in REFERENCE_SOURCES))
        classified_kw = [k for k in CHINESE_KEYWORDS if k.get("tone") == "classified_archive"]
        self.assertGreaterEqual(len(classified_kw), 5)

        plan = build_search_plan("hồ sơ tuyệt mật nam cực 1978 mẫu vật sinh học")
        self.assertEqual(plan["tone"], "classified_archive")
        self.assertIn("reddit_classified", plan["recommended_source_keys"])


if __name__ == "__main__":
    unittest.main()
