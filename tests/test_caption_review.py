import json
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from autodub.asr.nonspeech import (bind_source, compact_ranges, effective_review,
    filter_non_speech_cues, load_latest_review, load_non_speech, save_latest_review,
    save_non_speech)
from autodub.asr.review import log_review_state, review_state
from autodub.srt_utils import Segment, load_srt_file, save_srt_file


class DecisionTests(unittest.TestCase):
    def test_log_distinguishes_nonblocking_notes_from_review_regions(self):
        notes = [dict(start=1, end=2, reason='approximate_character_alignment'),
                 dict(start=2, end=3, reason='visual_corroboration')]
        blocked = dict(start=4, end=4.16, reason='weak_fragment_alignment', withheld=True)
        with patch('autodub.utils.log') as logged:
            log_review_state(review_state(notes))
            message, kind = logged.call_args.args
            self.assertIn('Cổng ASR đã qua; 2 ghi chú đối chiếu.', message)
            self.assertIn('raw_issues=2 resolved=0 unresolved=0 effective_blockers=0 translation_allowed=true', message)
            self.assertEqual(kind, 'info')
            logged.reset_mock()
            log_review_state(review_state(notes+[blocked]))
            message, kind = logged.call_args_list[0].args
            self.assertIn('Cổng ASR cần kiểm tra 1 vùng; 2 ghi chú đối chiếu.', message)
            self.assertIn('raw_issues=3 resolved=0 unresolved=1 effective_blockers=1 translation_allowed=false', message)
            self.assertEqual(kind, 'warn')
            self.assertIn('type=weak_fragment_alignment', logged.call_args.args[0])

    def test_actual_end_of_movie_with_legacy_coerced_reason(self):
        raw = [dict(start=3820.99, end=3825.98,
                    reason='recognition_clock_failure', withheld=True)]
        legacy = [dict(start=3820.99, end=3825.98, reason='unresolved_speech_gap',
                       resolution='CONFIRMED_NOISE')]
        state = review_state(raw, legacy)
        self.assertEqual(state['resolved'], 1)
        self.assertEqual(state['unresolved'], 0)
        self.assertTrue(state['can_continue_translation'])
        self.assertTrue(state['can_continue_tts'])
        self.assertEqual(state['items'][0]['reason'], 'recognition_clock_failure')

    def test_local_diagnostic_names_do_not_restrict_human_decisions(self):
        for reason in ('weak_fragment_alignment', 'missing_speech_marks',
                       'suspicious_chunk', 'unresolved_speech_gap',
                       'recognition_clock_failure', 'future_local_diagnostic'):
            with self.subTest(reason=reason):
                row = dict(start=10, end=15, reason=reason, withheld=True)
                decision = dict(row, resolution='CONFIRMED_EFFECT')
                self.assertEqual(compact_ranges([decision])[0]['reason'], reason)
                self.assertEqual(review_state([row], [decision])['unresolved'], 0)

    def test_integrity_errors_remain_blocked(self):
        for reason in ('source_changed', 'review_state_corrupt', 'review_artifact_missing',
                       'invalid_source_clock', 'invalid_clock'):
            row = dict(start=0, end=1, reason=reason, withheld=True)
            state = review_state([row], [dict(row, resolution='CONFIRMED_NOISE')])
            self.assertEqual(state['unresolved'], 1)
            self.assertFalse(state['items'][0]['can_confirm_non_speech'])
        for start, end in ((-1, 2), (float('nan'), 2), (1, 1), (0, .0001)):
            self.assertEqual(compact_ranges([dict(start=start, end=end)]), [])
            state = review_state([dict(start=start, end=end, withheld=True)],
                                 [dict(start=0, end=2)])
            self.assertEqual(state['unresolved'], 1)

    def test_partial_coverage_and_other_source_do_not_resolve(self):
        row = dict(start=10, end=15, reason='recognition_clock_failure', withheld=True)
        for decision in (dict(start=10, end=12),
                         dict(start=10, end=15, source_id='old-video')):
            self.assertEqual(review_state([row], [decision], 'new-video')['unresolved'], 1)

    def test_revoke_confirmation_and_exact_last_decision_wins(self):
        row = dict(start=10, end=15, reason='recognition_clock_failure', withheld=True)
        noise = dict(row, resolution='CONFIRMED_NOISE')
        speech = dict(start=11, end=12, resolution='CONFIRMED_SPEECH')
        self.assertEqual(review_state([row], [noise, speech])['unresolved'], 1)
        self.assertEqual(review_state([row], [noise, dict(noise, resolution='UNREVIEWED')])['unresolved'], 1)
        self.assertEqual(review_state([row], [dict(noise, resolution='UNREVIEWED'), noise])['unresolved'], 0)

    def test_persistence_reload_and_source_change(self):
        with tempfile.TemporaryDirectory() as folder:
            media = Path(folder)/'movie.mp4'
            media.write_bytes(b'original')
            anchor = Path(folder)/'_tmp'
            bind_source(anchor, media)
            raw = [dict(start=3820.99, end=3825.98,
                        reason='recognition_clock_failure', withheld=True)]
            save_latest_review(anchor, raw)
            save_non_speech(anchor, raw)
            stored = json.loads((anchor/'non_speech.json').read_text(encoding='utf-8'))
            self.assertEqual(stored['ranges'][0]['reason'], 'recognition_clock_failure')
            self.assertEqual(effective_review(anchor, load_latest_review(anchor)['rows'])['unresolved'], 0)
            save_non_speech(anchor, raw)
            self.assertEqual(len(load_non_speech(anchor)), 1)
            self.assertTrue((anchor/'non_speech.json.bak').is_file())
            media.write_bytes(b'different source')
            context = bind_source(anchor, media)
            self.assertTrue(context['require_asr'])
            self.assertEqual(load_non_speech(anchor), [])
            with self.assertRaises(ValueError):
                save_non_speech(anchor, stored['ranges'])

    def test_filter_whole_noise_cues_without_erasing_boundary_words(self):
        cues = [Segment(1, 8, 11, 'boundary speech'), Segment(2, 11, 12, 'SFX'),
                Segment(3, 14, 17, 'boundary speech'), Segment(4, 20, 21, 'real speech')]
        kept, removed = filter_non_speech_cues(cues, [dict(start=10, end=15)])
        self.assertEqual([s.text for s in removed], ['SFX'])
        self.assertEqual(kept, [cues[0], cues[2], cues[3]])
        kept, removed = filter_non_speech_cues(cues, [dict(start=10, end=15),
            dict(start=11, end=12, resolution='CONFIRMED_SPEECH')])
        self.assertEqual(kept, cues)
        self.assertEqual(removed, [])

    def test_asr_republication_applies_saved_confirmation(self):
        from autodub.asr.screen_pack import ensure_complete
        with tempfile.TemporaryDirectory() as folder:
            raw = [dict(start=10, end=15, reason='recognition_clock_failure', withheld=True)]
            save_non_speech(folder, raw)
            cues = [Segment(1, 1, 3, 'speech'), Segment(2, 11, 12, 'effect')]
            ensure_complete(cues, list(cues), folder, review=raw)
            self.assertEqual([s.text for s in cues], ['speech'])


class ServerReviewTests(unittest.TestCase):
    def setUp(self):
        from autodub.server import pipeline, helpers
        self.pipeline = pipeline
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.media = self.folder/'movie.mp4'
        self.media.write_bytes(b'fixture')
        self.out = self.folder/'output'/'movie'
        self.anchor = self.out/'_tmp'
        self.root = self.anchor/'caption-review-test'
        self.root.mkdir(parents=True)
        self.context = bind_source(self.anchor, self.media)
        self.rows = [dict(start=10, end=15, reason='recognition_clock_failure', withheld=True),
                     dict(start=30, end=35, reason='weak_fragment_alignment', withheld=True)]
        save_latest_review(self.anchor, self.rows, self.root)
        self.cues = [Segment(1, 1, 3, 'real'), Segment(2, 11, 12, 'SFX'),
                     Segment(3, 14, 17, 'boundary'), Segment(4, 31, 32, 'SFX2')]
        for name in ('source.srt', 'packed.needs-review.srt'):
            save_srt_file(str(self.root/name), self.cues)
        self.job = dict(id=1, path=str(self.media), review_dir=str(self.root),
                        result_status='REVIEW_REQUIRED', status='cần kiểm tra')
        self.pr = dict(video=str(self.media), duration=100, options={}, segments=[
            dict(start=1, end=3, src='real', vi='đã sửa'),
            dict(start=11, end=12, src='SFX', vi='không được giữ')])
        for target, value in ((f'{pipeline.__name__}.HERE', str(self.folder)),
                              (f'{helpers.__name__}.HERE', str(self.folder))):
            self.stack.enter_context(patch(target, value))
        self.stack.enter_context(patch.object(pipeline, '_find', return_value=self.job))
        self.stack.enter_context(patch.object(pipeline, 'get_project', return_value=self.pr))
        self.stack.enter_context(patch.object(pipeline, 'bump_rev'))
        self.asr = self.stack.enter_context(patch('autodub.asr.pipeline.transcribe',
                                                 side_effect=AssertionError('Must not rerun ASR')))

    def test_ack_resume_exports_filtered_source_and_retains_edits_after_reload(self):
        from autodub.server.review import review_for_job
        result = self.pipeline.ack_caption_review(1, self.rows, continue_pipeline=True)
        self.assertTrue(result['ok'])
        self.assertTrue(result['continue_pipeline'])
        self.assertEqual(result['unresolved'], 0)
        self.assertEqual(result['applied'], 2)
        self.assertEqual(result['removed_lines'], 2)
        self.assertEqual([s.text for s in load_srt_file(result['source_srt'])], ['real', 'boundary'])
        self.assertEqual(self.pr['segments'][0]['vi'], 'đã sửa')
        saved = json.loads((self.out/'movie.project.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['segments'], self.pr['segments'])
        self.assertTrue(review_for_job(dict(self.job), dict(self.pr))['prepared'])
        repeat = self.pipeline.ack_caption_review(1, [], continue_pipeline=True)
        self.assertTrue(repeat['continue_pipeline'])
        self.asr.assert_not_called()

    def test_reuse_does_not_repack_partial_word_cues_or_create_new_blockers(self):
        from autodub import asr, speechmap
        from autodub.asr.artifacts import save_caption_artifacts
        from autodub.server import pipeline as gui
        from autodub.asr.screen_pack import pack
        # One ASR clock spans two display cues. Its midpoint belongs to neither
        # interior window: the former second packing dropped both spoken words.
        raw = [Segment(1, 12.64, 12.8, '话。直'), Segment(2, 20, 21, '你好')]
        packed = [Segment(1, 12.64, 12.72, '话。'), Segment(2, 12.72, 12.8, '直'),
                  Segment(3, 20, 21, '你好')]
        marks = speechmap.SpeechMap([(12.64, 12.8), (20, 20.5), (20.5, 21)])
        diagnostics = []
        pack(packed, speech_map=marks, review=diagnostics)
        self.assertGreaterEqual(sum(r['reason']=='missing_speech_marks' for r in diagnostics), 2)
        save_caption_artifacts(self.anchor, raw, packed, [])
        save_latest_review(self.anchor, [])
        asr_path = self.out/'movie.asr.srt'
        save_srt_file(str(asr_path), packed)
        self.job['review_unresolved'] = 54
        cfg = dict(asr=dict(backend='dialogue', reuse_existing=True, caption_style='screen',
                            filter_hallucinations=False),
                   translation=dict(keep_source_timing=True), tts={}, video={})
        with ExitStack() as stack:
            stack.enter_context(patch('autodub.utils.start_file_log', return_value=False))
            stack.enter_context(patch.object(gui, '_load_cfg', return_value=cfg))
            stack.enter_context(patch.object(gui, 'refresh_project_clocks'))
            stack.enter_context(patch.object(gui, '_bao_dam_ban_do_thoai',
                                            side_effect=lambda *_:speechmap.set_active(marks)))
            stack.enter_context(patch.object(gui, '_keo_dong_ho_hinh', return_value={}))
            stack.enter_context(patch('autodub.asr.pipeline.withheld_vad_gaps', return_value=([], [])))
            normalize = stack.enter_context(patch.object(asr, 'normalize_segments',
                side_effect=AssertionError('A reused display SRT must not be packed twice')))
            for keep_timing in (True, False):
                with self.subTest(keep_timing=keep_timing):
                    cfg['translation']['keep_source_timing'] = keep_timing
                    # Separate semantic regrouping is not ASR re-packing.
                    with patch.object(gui, '_prepare_project_src_for_translation', return_value=0):
                        gui._run_pipeline(1, ['asr'])
                    result = load_srt_file(str(self.out/'movie.src.srt'))
                    self.assertEqual([(s.start,s.end,s.text) for s in result],
                                     [(s.start,s.end,s.text) for s in packed])
                    self.assertEqual(effective_review(self.anchor, load_latest_review(self.anchor)['rows'])['unresolved'], 0)
                    self.assertEqual(self.job['review_unresolved'], 0)
            normalize.assert_not_called()
            self.asr.assert_not_called()
        speechmap.clear_active()

    def test_partial_resume_returns_committed_state_and_projects_job_immediately(self):
        result = self.pipeline.ack_caption_review(1, self.rows[:1], continue_pipeline=True)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 409)
        self.assertEqual(result['resolved'], 1)
        self.assertEqual(result['unresolved'], 1)
        self.assertEqual(len(result['acked']), 1)
        self.assertEqual(self.job['review_unresolved'], 1)
        self.assertFalse(result['gaps'][0]['blocking'])
        self.assertTrue(result['gaps'][1]['blocking'])
        self.assertFalse((self.out/'movie.src.srt').exists())

    def test_invalid_batch_is_rejected_atomically(self):
        for invalid in (dict(self.rows[1], source_id='stale-source'),
                        dict(self.rows[1], issue_id='stale-issue'),
                        dict(self.rows[1], resolution='NOT_A_DECISION'),
                        dict(self.rows[1], end=float('nan'))):
            result = self.pipeline.ack_caption_review(1, [self.rows[0], invalid])
            self.assertFalse(result['ok'])
            self.assertEqual(result['unresolved'], 2)
            self.assertFalse((self.anchor/'non_speech.json').exists())

    def test_source_changed_remains_blocked(self):
        from autodub.server.review import review_for_job
        save_non_speech(self.anchor, self.rows)
        self.media.write_bytes(b'new movie')
        state = review_for_job(self.job, self.pr)
        self.assertEqual(state['unresolved'], 1)
        self.assertEqual(state['effective_blockers'][0]['reason'], 'source_changed')
        self.assertFalse(state['effective_blockers'][0]['can_confirm_non_speech'])

    def test_changed_trim_does_not_read_previous_review_directory(self):
        from autodub.server.review import review_for_job
        save_non_speech(self.anchor, self.rows)
        self.pr['options'].update(trim_enabled=True, trim_start=20, trim_end=70)
        state = review_for_job(self.job, self.pr)
        self.assertEqual(state['review_dir'], '')
        self.assertEqual(state['unresolved'], 1)
        self.assertEqual(state['effective_blockers'][0]['reason'], 'source_changed')
        self.assertEqual(state['video_offset'], 20)

    def test_multiple_videos_backends_positions_and_legacy_decisions(self):
        from autodub.server.review import review_for_job, review_payload
        from autodub.server.projects import _active_media_span, _run_stem_for_project, _load_project_state
        cases = [
            ('short clip.mp4', 12, None, 'dialogue', 'withheld'),
            ('动画 第二集.mp4', 3600, None, 'paraformer', 'requires_review'),
            ('Phim đã cắt.mkv', 300, (100, 160), 'faster-whisper', 'raw_withheld'),
            ('episode-4.webm', 5400, None, 'whisperx', 'withheld'),
        ]
        reasons = ('unresolved_speech_gap', 'weak_fragment_alignment', 'suspicious_chunk',
                   'missing_speech_marks', 'recognition_clock_failure', 'overlapping_clock',
                   'future_local_diagnostic', 'another_backend_local_issue')
        jobs, projects, artifacts = {}, {}, {}
        for jid, (name, duration, trim, backend, flag) in enumerate(cases, 11):
            media = self.folder/name
            media.write_bytes(f'video-{jid}'.encode())
            options = dict(asr_backend=backend)
            if trim:
                options.update(trim_enabled=True, trim_start=trim[0], trim_end=trim[1])
            pr = dict(video=str(media), duration=duration, options=options, segments=[])
            span = _active_media_span(pr)
            stem, _ = _run_stem_for_project(pr, span)
            anchor = self.folder/'output'/stem/'_tmp'
            root = anchor/f'caption-review-case-{jid}'
            root.mkdir(parents=True)
            bind_source(anchor, media, dict(start=span['start'], end=span['end']) if span['enabled'] else {})
            positions = (0., span['duration']/2, span['duration']-.5)
            rows = [dict(start=positions[i%3], end=positions[i%3]+.5, reason=reason,
                         **{flag:True}) for i, reason in enumerate(reasons)]
            save_latest_review(anchor, rows, root)
            cues = [Segment(1, 1, 2, f'actual dialogue {jid}')]
            cues += [Segment(i+2, start+.1, start+.4, f'effect {i}')
                     for i, start in enumerate(positions)]
            for file in ('source.srt', 'packed.needs-review.srt'):
                save_srt_file(str(root/file), cues)
            job = dict(id=jid, path=str(media), result_status='REVIEW_REQUIRED',
                       review_dir=str(root), status='cần kiểm tra')
            jobs[jid], projects[jid] = job, pr
            artifacts[jid] = (anchor, positions, cues, span)
        with patch.object(self.pipeline, '_find', side_effect=jobs.get), \
                patch.object(self.pipeline, 'get_project', side_effect=projects.get):
            for index, jid in enumerate(jobs):
                with self.subTest(video=cases[index][0], backend=cases[index][3]):
                    job, pr = jobs[jid], projects[jid]
                    anchor, positions, cues, span = artifacts[jid]
                    initial = review_for_job(job, pr)
                    self.assertEqual(initial['unresolved'], len(reasons))
                    self.assertEqual(initial['video_offset'], span['start'])
                    if index:
                        # Older versions coerced every unknown diagnostic name
                        # to unresolved_speech_gap and omitted explicit IDs.
                        legacy = [dict(start=start, end=start+.5,
                                       reason='unresolved_speech_gap') for start in positions]
                        payload = legacy if index==1 else dict(version=1, gaps=legacy)
                        (anchor/'non_speech.json').write_text(json.dumps(payload), encoding='utf-8')
                        self.assertEqual(review_for_job(job, pr)['unresolved'], 0)
                        incoming = []
                    else:
                        incoming = [dict(row, source_id=initial['source_id'],
                                         resolution='CONFIRMED_NOISE')
                                    for row in review_payload(initial)['gaps']]
                    result = self.pipeline.ack_caption_review(jid, incoming, continue_pipeline=True)
                    self.assertTrue(result['ok'], result)
                    self.assertTrue(result['continue_pipeline'])
                    self.assertEqual(result['unresolved'], 0)
                    self.assertEqual(result['removed_lines'], 3)
                    retained = load_srt_file(result['source_srt'])
                    self.assertEqual([(s.start,s.end,s.text) for s in retained],
                                     [(cues[0].start,cues[0].end,cues[0].text)])
                    self.assertEqual(pr['segments'][0]['start'], span['start']+1)
                    reloaded = dict(video=pr['video'], duration=pr['duration'], options={}, segments=[])
                    _load_project_state(reloaded)
                    restored = review_for_job(dict(id=jid, path=pr['video']), reloaded)
                    self.assertTrue(restored['prepared'])
                    self.assertEqual(restored['unresolved'], 0)
                    self.assertEqual(restored['video_offset'], span['start'])
                    # Identical time ranges in another video stay unreviewed.
                    for pending_jid in list(jobs)[index+1:]:
                        self.assertEqual(review_for_job(jobs[pending_jid], projects[pending_jid])['unresolved'], len(reasons))
            self.asr.assert_not_called()

    def test_changed_decisions_invalidate_prepared_source(self):
        from autodub.server.review import review_for_job
        self.pipeline.ack_caption_review(1, self.rows, continue_pipeline=True)
        result = self.pipeline.ack_caption_review(1, [dict(self.rows[0], resolution='CONFIRMED_SPEECH')])
        self.assertEqual(result['unresolved'], 1)
        self.assertFalse(review_for_job(self.job, self.pr)['prepared'])

    def test_http_resume_dispatches_only_translation_tts_render(self):
        import requests
        from autodub.server import http_api
        from autodub.server.review import review_for_job
        fake_state = dict(running=False, busy='')
        with patch.object(http_api, 'STATE', fake_state), \
                patch.object(http_api, '_find', return_value=self.job), \
                patch.object(http_api, 'get_project', return_value=self.pr), \
                patch.object(http_api, 'submit_job', return_value='queued') as submit:
            httpd = http_api.QuietServer(('127.0.0.1', 0), http_api.Handler)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                base = f'http://127.0.0.1:{httpd.server_port}'
                snapshot = requests.get(base+'/api/caption_review?id=1', timeout=5).json()
                self.assertTrue(snapshot['gaps'][0]['can_confirm_non_speech'])
                response = requests.post(base+'/api/caption_review/ack', json=dict(
                    id=1, ranges=[dict(r, source_id=snapshot['source_id'],
                                      resolution='CONFIRMED_NOISE') for r in snapshot['gaps']],
                    continue_pipeline=True), timeout=5)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()['started'])
                self.assertEqual(submit.call_args.kwargs['args'], (1, ['translate', 'tts', 'render']))
                self.assertTrue(review_for_job(self.job, self.pr)['prepared'])
                self.asr.assert_not_called()
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
