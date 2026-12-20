import unittest

from autodub.asr.audio_events import event_kind, excluded_span
from autodub.asr.dialogue import token_cues, merge_seam, deduplicate_boundary
from autodub.asr.qwen import aligned_segments
from autodub.asr.screen_pack import pack
from autodub.asr.common import reset_caption_options
from autodub.srt_utils import Segment
from autodub.speechmap import SpeechMap


class DialogueTests(unittest.TestCase):
    def tearDown(self):
        reset_caption_options()

    def test_background_music_keeps_dialogue(self):
        row = dict(start=0, end=4, speech=.8, music=.99, singing=.8)
        self.assertEqual(event_kind(row), 'speech')
        self.assertIsNone(excluded_span(1, 3, [row]))

    def test_singing_control_and_uncertain_boundaries(self):
        row = dict(start=0, end=4, speech=.01, music=.99, singing=.8)
        self.assertEqual(event_kind(row), 'singing')
        self.assertEqual(excluded_span(1, 3, [row]), 'singing')
        self.assertIsNone(excluded_span(1, 3, [row], include_singing=True))
        self.assertIsNone(excluded_span(3, 5, [row]))

    def test_no_music_guess_without_acoustic_evidence(self):
        self.assertIsNone(excluded_span(0, 1, []))
        self.assertEqual(event_kind(dict(speech=.06, music=.6, singing=.1)), 'uncertain')

    def test_sustained_instrumental_evidence_removes_real_piano_hallucination(self):
        # Scores observed on a 24-second piano recording; Qwen invented 嗯。
        rows = [dict(start=i*4, end=(i+1)*4, speech=speech, music=music,
                     singing=.005, top=[('Music',music),('Piano',.1)])
                for i,(speech,music) in enumerate([(.0093,.6509),(.0147,.6611),
                    (.0178,.6114),(.0132,.4284),(.0122,.6863),(.0192,.6019)])]
        self.assertEqual(excluded_span(.56,.64,rows), 'instrumental')
        self.assertEqual(excluded_span(0,24,rows,include_singing=True), 'instrumental')
        self.assertIsNone(excluded_span(.56,.64,rows[:2]))
        rows[0]['speech'] = .03  # weak speech still overrides music evidence
        self.assertIsNone(excluded_span(.56,.64,rows))
        self.assertIsNone(excluded_span(3,5,rows))

    def test_instrumental_filter_preserves_singing_and_discontinuous_evidence(self):
        rows = [dict(start=i*4,end=(i+1)*4,speech=.01,music=.65,
                     singing=.3,top=[('Piano',.2)]) for i in range(4)]
        self.assertIsNone(excluded_span(1,2,rows,include_singing=True))
        for row in rows:
            row['singing'] = 0
        self.assertIsNone(excluded_span(1,2,[rows[0],rows[2],rows[3]]))

    def test_lossless_alignment_with_punctuation(self):
        text = '你好，世界！'
        rows = [dict(text=c, start_time=i*.2, end_time=(i+1)*.2) for i,c in enumerate('你好世界')]
        cues = aligned_segments(text, rows, 1)
        self.assertEqual(''.join(s.text for s in cues), text)
        self.assertEqual(cues[-1].end, .8)

    def test_quantized_zero_clock_shares_observed_word_without_losing_text(self):
        rows = [dict(text='你', start_time=0, end_time=0),
                dict(text='好', start_time=0, end_time=.16)]
        cues = aligned_segments('你好！', rows, 1)
        self.assertEqual([(s.start,s.end,s.text) for s in cues], [(0,.16,'你好！')])

    def test_alignment_cannot_invent_or_lose_words(self):
        with self.assertRaises(ValueError):
            aligned_segments('你好', [dict(text='他',start_time=0,end_time=.2)],1)
        with self.assertRaises(ValueError):
            aligned_segments('你', [dict(text='你',start_time=0,end_time=4)],1)

    def test_context_belongs_to_exactly_one_core(self):
        cue=Segment(1,0,3,'你好啊')
        marks=[(0,.8),(1,1.8),(2,2.8)]
        left=token_cues([cue],marks,0,1.5)
        right=token_cues([cue],marks,1.5,3)
        self.assertEqual(''.join(s.text for s in left+right),'你好啊')

    def test_boundary_alternative_does_not_duplicate_syllable(self):
        left=[Segment(1,41.87,42.11,'干')]
        right=[Segment(1,41.91,42.15,'敢'),Segment(2,42.3,42.5,'来')]
        notes=[]
        out=merge_seam(left,right,42,notes)
        self.assertEqual(''.join(s.text for s in out),'干来')
        self.assertEqual(notes[0]['alternative'],'敢')

    def test_repeated_spoken_word_is_not_deduplicated(self):
        cues=[Segment(1,0,.2,'不'),Segment(2,.25,.45,'不')]
        self.assertEqual(len(deduplicate_boundary(cues)),2)

    def test_display_limit_never_drops_long_aligned_particle(self):
        source=[Segment(1,540.6,547.525,'了。')]
        review=[]
        cues=pack(source,speech_map=SpeechMap([(540.6,547.525)]),review=review)
        self.assertEqual(''.join(s.text for s in cues),'了。')
        self.assertFalse(any(r.get('withheld') for r in review))
        self.assertEqual((cues[0].start,cues[0].end),(540.6,547.525))

    def test_vocalization_zero_interval_and_whisper_hallucinations_do_not_block(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        import soundfile as sf
        from autodub.asr.dialogue import (
            LAST_REPORT,
            _cached_window_has_stale_whisper_hallucination,
            _is_vocalization_only,
            _is_whisper_hallucination,
            transcribe_dialogue,
        )
        from autodub.asr.qwen import AlignmentError, _has_token_repetition_loop

        self.assertTrue(_is_vocalization_only("啊！"))
        self.assertTrue(_is_vocalization_only("啊！啊！啊！啊！"))
        self.assertTrue(_is_vocalization_only("砰！"))
        self.assertFalse(_is_vocalization_only("对。"))
        self.assertFalse(_is_vocalization_only("快跑！"))

        self.assertTrue(_is_whisper_hallucination([Segment(0, 0, 2, "中文字幕提供")]))
        self.assertTrue(_is_whisper_hallucination([Segment(0, 0, 2, "中文字幕 李宗盛")]))
        self.assertTrue(_is_whisper_hallucination([Segment(0, 0, 2, "我来帮你我来帮你我来帮你")]))
        self.assertTrue(_is_whisper_hallucination([Segment(0, 0, 2, "by bwd6")], "zh", qwen_no_interval=True))
        self.assertFalse(_is_whisper_hallucination([Segment(0, 0, 2, "稳住，暂时他进不来。")]))

        self.assertTrue(_has_token_repetition_loop([99, 10] * 14))
        self.assertFalse(_has_token_repetition_loop(list(range(40))))

        # Cache invalidation: drop zero-agreement Whisper hallucinations but keep agreed/boundary speech
        self.assertTrue(_cached_window_has_stale_whisper_hallucination({
            "notes": [{"start": 702.0, "end": 708.0, "reason": "alternate_asr_used", "agreement": 0.0}],
            "segments": [{"start": 702.02, "end": 702.86, "text": "by bwd6"}],
        }, "zh"))
        self.assertFalse(_cached_window_has_stale_whisper_hallucination({
            "notes": [{"start": 792.0, "end": 798.0, "reason": "alternate_asr_used", "agreement": 0.67}],
            "segments": [{"start": 794.71, "end": 794.95, "text": "好"}],
        }, "zh"))
        self.assertFalse(_cached_window_has_stale_whisper_hallucination({
            "notes": [{"start": 1134.0, "end": 1140.0, "reason": "alternate_asr_used", "agreement": 0.0}],
            "segments": [{"start": 1133.94, "end": 1134.02, "text": "的"}],
        }, "zh"))

        # 1) Vocalization zero-interval on music resolves cleanly WITHOUT calling Whisper or blocking
        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "sfx.wav"
            sf.write(wav, np.zeros(16_000 * 12, dtype="float32"), 16000)
            with patch("autodub.asr.dialogue.choose_device", return_value="cpu"), \
                 patch("autodub.asr.dialogue.AudioEvents") as ev_cls, \
                 patch("autodub.asr.qwen.QwenRecognizer") as qwen_cls, \
                 patch("autodub.asr.funasr.cached_funasr_speech_ranges", return_value=[]), \
                 patch("autodub.asr.whisper.dialogue_alternate") as alt_mock:
                ev_cls.return_value.scan.return_value = [
                    dict(start=0.0, end=12.0, speech=0.28, music=0.65, singing=0.0)
                ]
                qwen_cls.return_value.recognize.side_effect = AlignmentError(
                    "啊！", "Qwen returned no nonempty word interval."
                )
                cues, _ = transcribe_dialogue(wav, visual_verify=False, defer_review=True)
                self.assertEqual(cues, [])
                alt_mock.assert_not_called()
                rep = LAST_REPORT.get()
                self.assertFalse(any(n.get("withheld") for n in rep["diagnostics"]))
                self.assertTrue(any(n.get("reason") == "non_speech_vocalization_filtered" for n in rep["diagnostics"]))

        # 2) Non-vocalization zero-interval ('对。') confirmed empty by Whisper resolves cleanly (no blocker)
        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "empty_confirm.wav"
            sf.write(wav, np.zeros(16_000 * 6, dtype="float32"), 16000)
            with patch("autodub.asr.dialogue.choose_device", return_value="cpu"), \
                 patch("autodub.asr.dialogue.AudioEvents") as ev_cls, \
                 patch("autodub.asr.qwen.QwenRecognizer") as qwen_cls, \
                 patch("autodub.asr.funasr.cached_funasr_speech_ranges", return_value=[]), \
                 patch("autodub.asr.whisper.dialogue_alternate", return_value=([], "zh")) as alt_mock:
                ev_cls.return_value.scan.return_value = [
                    dict(start=0.0, end=6.0, speech=0.13, music=0.67, singing=0.0)
                ]
                qwen_cls.return_value.recognize.side_effect = AlignmentError(
                    "对。", "Qwen returned no nonempty word interval."
                )
                cues, _ = transcribe_dialogue(wav, visual_verify=False, defer_review=True)
                self.assertEqual(cues, [])
                alt_mock.assert_called_once()
                rep = LAST_REPORT.get()
                self.assertFalse(any(n.get("withheld") for n in rep["diagnostics"]))
                self.assertTrue(any(n.get("reason") == "alternate_confirmed_non_speech" for n in rep["diagnostics"]))

        # 3) Real alignment corruption (NOT 'no nonempty word interval') MUST still emit withheld blocker
        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "real_clock_err.wav"
            sf.write(wav, np.zeros(16_000 * 6, dtype="float32"), 16000)
            with patch("autodub.asr.dialogue.choose_device", return_value="cpu"), \
                 patch("autodub.asr.dialogue.AudioEvents") as ev_cls, \
                 patch("autodub.asr.qwen.QwenRecognizer") as qwen_cls, \
                 patch("autodub.asr.funasr.cached_funasr_speech_ranges", return_value=[]), \
                 patch("autodub.asr.whisper.dialogue_alternate", return_value=([], "zh")):
                ev_cls.return_value.scan.return_value = [
                    dict(start=0.0, end=6.0, speech=0.80, music=0.10, singing=0.0)
                ]
                qwen_cls.return_value.recognize.side_effect = AlignmentError(
                    "你好世界", "Qwen returned invalid alignment: -1-99."
                )
                transcribe_dialogue(wav, visual_verify=False, defer_review=True)
                rep = LAST_REPORT.get()
                self.assertTrue(
                    any(n.get("reason") == "recognition_clock_failure" and n.get("withheld") for n in rep["diagnostics"])
                )

    def test_japanese_packing_kanji_fragments_seam_and_sustained_song(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        import soundfile as sf
        from autodub.asr.dialogue import (
            LAST_REPORT,
            _is_vocalization_only,
            _is_whisper_hallucination,
            transcribe_dialogue,
        )
        from autodub.asr.screen_pack import word_spans

        # 1) Sustained >=12s J-Rock song exclusion (mu>=0.50, sg>=0.02, sp<0.08)
        song_rows = [
            dict(start=i * 4.0, end=(i + 1) * 4.0, speech=0.05, music=0.65, singing=0.04)
            for i in range(4)
        ]
        self.assertEqual(excluded_span(2.0, 14.0, song_rows, include_singing=False), "singing")
        self.assertIsNone(excluded_span(2.0, 14.0, song_rows, include_singing=True))
        self.assertIsNone(excluded_span(2.0, 6.0, song_rows[:2], include_singing=False))  # <12s not excluded
        speech_bgm = [dict(r, speech=0.12) for r in song_rows]
        self.assertIsNone(excluded_span(2.0, 14.0, speech_bgm, include_singing=False))

        # 2) Japanese Shinjitai / Traditional kanji fragments must NOT be rejected by jieba
        jp_segs = [
            Segment(1, 1.0, 1.5, "頼"),
            Segment(2, 3.0, 3.4, "計。"),
            Segment(3, 5.0, 5.5, "白馬"),
            Segment(4, 7.0, 7.3, "見"),
            Segment(5, 9.0, 9.3, "験"),
            Segment(6, 11.0, 11.3, "駆"),
            Segment(7, 13.0, 13.3, "機"),
            Segment(8, 15.0, 16.2, "大丈夫ですか、ユナ。"),
        ]
        jp_review = []
        jp_cues = pack(jp_segs, speech_map=None, review=jp_review)
        self.assertFalse(any(r.get("withheld") for r in jp_review), jp_review)
        self.assertIn("頼", "".join(c.text for c in jp_cues))
        self.assertIn("白馬", "".join(c.text for c in jp_cues))
        self.assertIn("駆", "".join(c.text for c in jp_cues))

        # 3) Japanese word_spans keeps katakana names intact and pack avoids mid-word 8-char chops
        text_jp = "俺はそれを使う以外になくなっちまって。ホトスミさん倒しましたよ。"
        spans = [text_jp[a:b] for a, b in word_spans(text_jp)]
        self.assertIn("ホトスミ", spans)
        natural_segs = [
            Segment(1, 13.04, 13.40, "俺は"),
            Segment(2, 13.40, 14.00, "それを"),
            Segment(3, 14.00, 14.60, "使う"),
            Segment(4, 14.60, 15.20, "以外に"),
            Segment(5, 15.20, 16.32, "なくなっちまって。"),
        ]
        natural_review = []
        natural_cues = pack(natural_segs, speech_map=None, review=natural_review)
        self.assertEqual(len(natural_cues), 1)
        self.assertEqual(natural_cues[0].text, "俺はそれを使う以外になくなっちまって。")

        # 4) Symmetric merge_seam trims right-window context undershoot before left_end
        left = [Segment(1, 149.06, 149.38, "Run Rush"), Segment(2, 149.38, 149.70, "世界は瞬")]
        right = [Segment(3, 148.66, 153.46, "になる。")]
        merged = merge_seam(left, right, 150.0, [])
        self.assertEqual([round(s.start, 2) for s in merged], [149.06, 149.38, 149.70])
        self.assertTrue(all(s.start < s.end for s in merged))
        self.assertTrue(all(a.end <= b.start for a, b in zip(merged, merged[1:])))

        # 5) Japanese vocalizations & Whisper hallucinations
        self.assertTrue(_is_vocalization_only("ああああああああ。"))
        self.assertTrue(_is_vocalization_only("ああ。"))
        self.assertTrue(_is_vocalization_only("うわあ！"))
        self.assertFalse(_is_vocalization_only("はい。"))
        self.assertFalse(_is_vocalization_only("行く。"))
        self.assertTrue(_is_whisper_hallucination([Segment(0, 0, 2, "ご視聴ありがとうございました")], "ja"))
        self.assertTrue(_is_whisper_hallucination([Segment(0, 0, 2, "by H.")], "ja", strong_speech=False))

        # 6) Qwen token-limit repetition loop on silence (speech=0.0) resolves without Whisper or blocker
        with tempfile.TemporaryDirectory() as folder:
            wav = Path(folder) / "silence_loop.wav"
            sf.write(wav, np.zeros(16_000 * 6, dtype="float32"), 16000)
            with patch("autodub.asr.dialogue.choose_device", return_value="cpu"), \
                 patch("autodub.asr.dialogue.AudioEvents") as ev_cls, \
                 patch("autodub.asr.qwen.QwenRecognizer") as qwen_cls, \
                 patch("autodub.asr.funasr.cached_funasr_speech_ranges", return_value=[]), \
                 patch("autodub.asr.whisper.dialogue_alternate") as alt_mock:
                ev_cls.return_value.scan.return_value = [
                    dict(start=0.0, end=6.0, speech=0.0, music=0.02, singing=0.0)
                ]
                qwen_cls.return_value.recognize.side_effect = ValueError(
                    "Qwen transcription reached its token limit; retry a shorter window."
                )
                cues, _ = transcribe_dialogue(wav, language="ja", visual_verify=False, defer_review=True)
                self.assertEqual(cues, [])
                alt_mock.assert_not_called()
                rep = LAST_REPORT.get()
                self.assertFalse(any(n.get("withheld") for n in rep["diagnostics"]))
                self.assertTrue(any(n.get("reason") == "non_speech_loop_filtered" for n in rep["diagnostics"]))


if __name__ == '__main__':
    unittest.main()
