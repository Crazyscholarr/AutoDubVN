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


if __name__ == '__main__':
    unittest.main()
