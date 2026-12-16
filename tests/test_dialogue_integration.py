import json
import tempfile
import unittest
import threading
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from autodub.asr.dialogue import transcribe_dialogue, replace_review_window, LAST_REPORT
from autodub.asr.visual_text import corroborated_text
from autodub.srt_utils import Segment
from autodub import speechmap


class DialogueIntegration(unittest.TestCase):
    def tearDown(self):
        speechmap.clear_active()

    def test_cancel_keeps_finished_windows_and_resume_decodes_only_remainder(self):
        import numpy as np
        import soundfile as sf
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'input.wav'
            sf.write(path,np.zeros(16_000*48,dtype='float32'),16000)
            with patch('autodub.asr.dialogue.choose_device',return_value='cpu'), \
                 patch('autodub.asr.dialogue.AudioEvents') as events, \
                 patch('autodub.asr.qwen.QwenRecognizer') as qwen, \
                 patch('autodub.asr.funasr.cached_funasr_speech_ranges',return_value=None):
                events.return_value.scan.return_value=[dict(start=0,end=48,speech=.8,music=0,singing=0)]
                qwen.return_value.recognize.side_effect=[
                    ([Segment(0,.2,.4,'早')],'早'), InterruptedError(),
                    ([Segment(0,2,2.3,'晚')],'晚')]
                with self.assertRaises(InterruptedError):
                    transcribe_dialogue(path,visual_verify=False)
                self.assertTrue(list(path.parent.glob('dialogue_v2/*/window_0.000_24.000.json')))
                cues,_=transcribe_dialogue(path,visual_verify=False)
                self.assertEqual(''.join(s.text for s in cues),'早晚')
                self.assertEqual(qwen.return_value.recognize.call_count,3)
                self.assertEqual(events.return_value.scan.call_count,1)

    def test_checkpoint_reuses_exact_audio_and_separates_settings(self):
        import numpy as np
        import soundfile as sf
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'input.wav'
            sf.write(path,np.zeros(16_000*2,dtype='float32'),16000)
            with patch('autodub.asr.dialogue.choose_device',return_value='cpu'), \
                 patch('autodub.asr.dialogue.AudioEvents') as events, \
                 patch('autodub.asr.qwen.QwenRecognizer') as qwen, \
                 patch('autodub.asr.funasr.cached_funasr_speech_ranges',return_value=None):
                events.return_value.scan.return_value=[dict(start=0,end=2,speech=.8,music=.9,singing=0)]
                qwen.return_value.recognize.return_value=([Segment(0,.2,.4,'你'),Segment(0,.5,.7,'好')],'你好')
                out,_=transcribe_dialogue(path,visual_verify=False)
                self.assertEqual(''.join(s.text for s in out),'你好')
                transcribe_dialogue(path,visual_verify=False)
                self.assertEqual(qwen.return_value.recognize.call_count,1)
                transcribe_dialogue(path,include_singing=True,visual_verify=False)
                self.assertEqual(qwen.return_value.recognize.call_count,2)
                sf.write(path,np.ones(16_000*2,dtype='float32')*.1,16000)
                transcribe_dialogue(path,visual_verify=False)
                self.assertEqual(qwen.return_value.recognize.call_count,3)

    def test_visual_repair_needs_consensus_confidence_and_audio_match(self):
        cues=[Segment(0,i*.2,(i+1)*.2,c) for i,c in enumerate('响起几道惊恐呼喊声')]
        row=dict(text='响起几道惊恐的呼喊声',start=.1,end=1.8,confidence=.99,frames=3)
        text,edits=corroborated_text(cues,[row])
        self.assertEqual(text,row['text']); self.assertEqual(len(edits),1)
        for changes in (dict(confidence=.9),dict(frames=1),dict(text='关注我们获取更多精彩内容'),dict(start=20,end=22)):
            text,edits=corroborated_text(cues,[dict(row,**changes)])
            self.assertEqual(text,'响起几道惊恐呼喊声'); self.assertFalse(edits)
        self.assertEqual(corroborated_text([],[row]),('',[]))

    def test_retry_does_not_require_continuous_speech_and_preserves_other_blockers(self):
        source=[Segment(1,0,1,'早'),Segment(2,3,8,'错误'),Segment(3,10,11,'晚')]
        prior=[dict(start=3,end=8,withheld=True),dict(start=10,end=11,withheld=True)]
        fresh=[Segment(1,3,4,'你好'),Segment(2,7,8,'再见')]
        out,marks,review=replace_review_window(source,fresh,[(0,1),(3,8),(10,11)],[(3,4),(7,8)],prior,{},3,8)
        self.assertEqual(''.join(s.text for s in out),'早你好再见晚')
        self.assertEqual(review,[prior[-1]])
        self.assertEqual(marks,[(0,1),(3,4),(7,8),(10,11)])

    def test_visual_subtitle_cannot_eat_a_neighboring_spoken_word(self):
        row=dict(text='走我们回屋吃鸡',start=.1,end=2,confidence=.99,frames=4)
        cues=[Segment(0,0,.5,'嘿走')]+[Segment(0,.5+i*.2,.7+i*.2,c) for i,c in enumerate('我们回屋吃鸡')]
        text,edits=corroborated_text(cues,[row])
        self.assertEqual(text,'嘿走我们回屋吃鸡'); self.assertFalse(edits)

    def test_confident_ocr_misread_with_different_pronunciation_is_rejected(self):
        cues=[Segment(0,i*.2,(i+1)*.2,c) for i,c in enumerate('段坤你不得好死')]
        row=dict(text='段坤你不得好三',start=.1,end=1.8,confidence=.99,frames=3)
        text,edits=corroborated_text(cues,[row])
        self.assertEqual(text,'段坤你不得好死'); self.assertFalse(edits)
        cues=[Segment(0,i*.2,(i+1)*.2,c) for i,c in enumerate('虾人才刚到家')]
        row.update(text='虾仁才刚到家')
        self.assertEqual(corroborated_text(cues,[row])[0],row['text'])

    def test_empty_retry_only_removes_text_when_non_speech_is_verified(self):
        source=[Segment(1,3,8,'旧文字')]; prior=[dict(start=3,end=8,withheld=True)]
        out,_,review=replace_review_window(source,[],[(3,8)],[],prior,{},3,8)
        self.assertEqual(out,source); self.assertEqual(review,prior)
        out,_,review=replace_review_window(source,[],[(3,8)],[],prior,{'chunks':[{'non_speech':True}]},3,8)
        self.assertEqual(out,[]); self.assertEqual(review,[])

    def test_uncertain_retry_preserves_text_and_its_clocks(self):
        source=[Segment(1,3,5,'原文'),Segment(2,6,8,'后面')]
        notes=[dict(start=3,end=5,reason='unconfirmed_speech_candidate')]
        fresh=[Segment(1,6,8,'后边')]
        prior=[dict(start=3,end=5,withheld=True)]
        out,marks,review=replace_review_window(source,fresh,[(3,4),(4,5),(6,8)],[(6,7),(7,8)],prior,{'diagnostics':notes},3,8)
        self.assertEqual(''.join(s.text for s in out),'原文后边')
        self.assertEqual(marks,[(3,4),(4,5),(6,7),(7,8)])
        self.assertIn(prior[0],review)

    def test_gui_retry_routes_to_dialogue_and_publishes_complete_srt(self):
        from autodub.server import pipeline as gui
        from autodub.srt_utils import save_srt_file, load_srt_file
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root=Path(folder)/'output/test/_tmp/caption-review-test'; root.mkdir(parents=True)
            audio=root.parent/'audio16k.wav'; audio.write_bytes(b'test fixture')
            source=[Segment(1,1,2,'早安'),Segment(2,20,28,'错误'),Segment(3,40,41,'晚安')]
            save_srt_file(str(root/'source.srt'),source)
            speechmap.SpeechMap([(1,1.5),(1.5,2),(20,24),(24,28),(40,40.5),(40.5,41)]).save(str(root/'speechmap.json'))
            gap=dict(start=20,end=28,reason='invalid_clock',withheld=True)
            (root/'review.json').write_text(json.dumps([gap]),encoding='utf-8')
            (root/'unresolved.json').write_text(json.dumps([gap]),encoding='utf-8')
            job=dict(id=1,review_dir=str(root),review_gaps=[gap]); project=dict(video='fixture.mp4')
            def fresh(*args,**kwargs):
                self.assertTrue(kwargs['force']); self.assertTrue(kwargs['defer_review'])
                self.assertEqual(kwargs['video_path'],'fixture.mp4')
                self.assertEqual(kwargs['dialogue_batch_size'], 3)
                speechmap.set_active(speechmap.SpeechMap([(22,22.5),(22.5,23)]))
                LAST_REPORT.set(dict(diagnostics=[],chunks=[dict(start=kwargs['focus'][0],end=kwargs['focus'][1],non_speech=False)]))
                return [Segment(1,22,23,'你好')],'zh'
            values={'HERE':folder,'STATE':{'running':True},'_find':lambda _:job,
                    'get_project':lambda _:project,'_load_cfg':lambda:{'asr':{'backend':'dialogue','dialogue_batch_size':3}},
                    '_active_media_span':lambda _:dict(enabled=False,start=0,duration=60),
                    '_run_stem_for_project':lambda *_:('test','test'),
                    'current_cancel_event':lambda:threading.Event()}
            for name,value in values.items():stack.enter_context(patch.object(gui,name,value))
            for name in ('_load_existing_segments_into_project','_save_project_state','bump_rev','_progress','_log'):
                stack.enter_context(patch.object(gui,name))
            stack.enter_context(patch('autodub.server.review.review_for_job',return_value={'effective_blockers':[]}))
            stack.enter_context(patch('autodub.utils.ffprobe_duration',return_value=60))
            stack.enter_context(patch('autodub.video.ensure_audio', return_value=str(audio)))
            stack.enter_context(patch('autodub.asr.dialogue.transcribe_dialogue',side_effect=fresh))
            legacy=stack.enter_context(patch('autodub.asr.pipeline._rescue_gaps'))
            gui.rerecognize_caption_gap(1,20,28)
            legacy.assert_not_called()
            self.assertEqual(job['status'],'chờ',job)
            self.assertFalse(gui.STATE['running'])
            out=load_srt_file(str(root.parents[1]/'test.src.srt'))
            self.assertEqual(''.join(s.text for s in out),'早安你好晚安')

    def test_focused_retry_preserves_display_cues_split_inside_word_clock(self):
        from autodub.server import pipeline as gui
        from autodub.srt_utils import save_srt_file, load_srt_file
        from autodub.asr.nonspeech import load_latest_review, effective_review
        from autodub.asr.screen_pack import pack
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root=Path(folder)/'output/test/_tmp/caption-review-test'; root.mkdir(parents=True)
            (root.parent/'audio16k.wav').write_bytes(b'test fixture')
            source=[Segment(1,12.64,12.8,'话。直'),Segment(2,20,28,'错误'),Segment(3,40,41,'晚安')]
            displayed=[Segment(1,12.64,12.72,'话。'),Segment(2,12.72,12.8,'直'),
                       Segment(3,40,41,'晚安')]
            save_srt_file(str(root/'source.srt'),source)
            save_srt_file(str(root/'packed.needs-review.srt'),displayed)
            marks=speechmap.SpeechMap([(12.64,12.8),(20,24),(24,28),(40,40.5),(40.5,41)])
            marks.save(str(root/'speechmap.json'))
            diagnostics=[]
            pack(displayed,speech_map=marks,review=diagnostics)
            self.assertEqual(sum(r['reason']=='missing_speech_marks' for r in diagnostics),2)
            gap=dict(start=20,end=28,reason='recognition_clock_failure',withheld=True)
            # A real issue outside the retry must remain blocked, even after
            # successful local recognition. It is not a packing side effect.
            other=dict(start=50,end=52,reason='unconfirmed_speech_candidate',withheld=True)
            (root/'review.json').write_text(json.dumps([gap,other]),encoding='utf-8')
            (root/'unresolved.json').write_text(json.dumps([gap,other]),encoding='utf-8')
            job=dict(id=1,review_dir=str(root),review_gaps=[gap,other]); project=dict(video='fixture.mp4')
            def fresh(*args,**kwargs):
                speechmap.set_active(speechmap.SpeechMap([(22,22.5),(22.5,23)]))
                LAST_REPORT.set(dict(diagnostics=[],chunks=[dict(non_speech=False)]))
                return [Segment(1,22,23,'你好')],'zh'
            values={'HERE':folder,'STATE':{'running':True},'_find':lambda _:job,
                    'get_project':lambda _:project,'_load_cfg':lambda:{'asr':{'backend':'dialogue'}},
                    '_active_media_span':lambda _:dict(enabled=False,start=0,duration=60),
                    '_run_stem_for_project':lambda *_:('test','test'),
                    'current_cancel_event':lambda:threading.Event()}
            for name,value in values.items():stack.enter_context(patch.object(gui,name,value))
            for name in ('_load_existing_segments_into_project','_save_project_state','bump_rev','_progress','_log'):
                stack.enter_context(patch.object(gui,name))
            stack.enter_context(patch('autodub.server.review.review_for_job',
                                     return_value={'effective_blockers':[gap,other],'items':[gap,other]}))
            stack.enter_context(patch('autodub.utils.ffprobe_duration',return_value=60))
            stack.enter_context(patch('autodub.video.ensure_audio', return_value=str(root.parent/'audio16k.wav')))
            stack.enter_context(patch('autodub.asr.dialogue.transcribe_dialogue',side_effect=fresh))
            gui.rerecognize_caption_gap(1,20,28)
            self.assertEqual(job['status'],'cần kiểm tra',job)
            state=effective_review(root.parent,load_latest_review(root.parent)['rows'])
            self.assertEqual(state['unresolved'],1,state)
            self.assertEqual(state['effective_blockers'][0]['reason'],other['reason'])
            latest=Path(load_latest_review(root.parent)['review_dir'])
            result=load_srt_file(str(latest/'packed.needs-review.srt'))
            expected=[displayed[0],displayed[1],Segment(1,22,23,'你好'),displayed[2]]
            self.assertEqual([(s.start,s.end,s.text) for s in result],
                             [(s.start,s.end,s.text) for s in expected])


if __name__=='__main__':
    unittest.main()
