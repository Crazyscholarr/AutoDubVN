import tempfile
import unittest
from copy import deepcopy
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from autodub.srt_utils import Segment
from autodub.server import pipeline
from autodub.server.job_manager import JobManager
from autodub.translate.cache import TranslationIncomplete


class TranslationRecoveryPipelineTests(unittest.TestCase):
    def source(self):
        return [Segment(7, 10.16, 12.208, '有3个人，'), Segment(8, 12.64, 12.901, '他说话。')]

    def terminal_failure(self, segments):
        segments[0].text = 'Có 3 người,'
        segments[0].semantic_group = 'sentence-7'
        raise TranslationIncomplete([1], 1, unresolved_cue_ids=[8], retry_exhausted=True)

    def partial_exception(self):
        rows = self.source()
        with self.assertRaises(TranslationIncomplete) as caught:
            pipeline._translate_with_source_retry(rows, self.terminal_failure, Mock())
        return rows, caught.exception

    def test_terminal_error_retains_accepted_snapshot_and_restores_immutable_source(self):
        rows, error = self.partial_exception()
        self.assertEqual([(s.index, s.start, s.end, s.text) for s in rows],
                         [(s.index, s.start, s.end, s.text) for s in self.source()])
        self.assertEqual([(s.index, s.text, s.semantic_group) for s in error.completed_segments],
                         [(7, 'Có 3 người,', 'sentence-7')])
        rows[0].text = 'sửa sau'
        self.assertEqual(error.original_source_segments[0].text, '有3个人，')

    def test_retry_keeps_chinese_source_and_accepted_ids_are_never_reindexed(self):
        seen = []
        def translate(rows):
            seen.append([s.text for s in rows])
            rows[0].text = 'Có 3 người,'
            if len(seen) == 1:
                raise TranslationIncomplete([1], 1, unresolved_cue_ids=[8])
            rows[1].text = 'Hắn nói chuyện.'
        rows = self.source()
        retry = Mock()
        pipeline._translate_with_source_retry(rows, translate, retry)
        self.assertEqual(seen, [['有3个人，', '他说话。']]*2)
        retry.assert_called_once()
        self.assertEqual([s.index for s in rows], [7, 8])

    def store_partial(self):
        _, error = self.partial_exception()
        local_rows = [dict(start=s.start, end=s.end, src=s.text, vi='') for s in self.source()]
        span = dict(start=120., end=150., duration=30., enabled=True)
        project = dict(segments=[], options=dict(last_tts_signature='old-track', last_sync_check={'verdict': 'pass'}))
        with patch('autodub.server.projects._save_project_state') as save, \
                patch.object(pipeline, 'save_vi_srt_file') as export:
            report = pipeline._store_translation_incomplete(project, span, local_rows, error)
        save.assert_called_once()
        export.assert_not_called()
        return project, span, report

    def test_partial_state_keeps_source_text_clocks_and_only_validated_vietnamese(self):
        project, _, report = self.store_partial()
        self.assertEqual(report['missing_cue_ids'], [8])
        self.assertEqual((report['completed_cues'], report['total_cues']), (1, 2))
        self.assertEqual(project['segments'][0]['src'], '有3个人，')
        self.assertEqual(project['segments'][0]['vi'], 'Có 3 người,')
        self.assertEqual(project['segments'][1]['vi'], '')
        self.assertEqual((project['segments'][0]['start'], project['segments'][0]['end']), (130.16, 132.208))
        self.assertEqual(report['missing_cues'][0]['id'], 8)
        self.assertNotIn('last_tts_signature', project['options'])
        self.assertNotIn('last_sync_check', project['options'])

    def test_live_editor_repair_can_clear_gate_but_unknown_cjk_or_removed_clock_cannot(self):
        project, span, _ = self.store_partial()
        with self.assertRaises(TranslationIncomplete):
            pipeline._assert_translation_complete(project, span)
        project['segments'][1]['vi'] = 'Hắn còn 未知术语.'
        with self.assertRaises(TranslationIncomplete):
            pipeline._assert_translation_complete(project, span)
        project['segments'][1]['vi'] = 'Hắn nói chuyện.'
        wrong_clock = deepcopy(project)
        wrong_clock['segments'][1]['start'] += .1
        with self.assertRaises(TranslationIncomplete):
            pipeline._assert_translation_complete(wrong_clock, span)
        pipeline._assert_translation_complete(project, span)
        self.assertEqual(project['options']['last_translation_status']['status'], 'complete')

    def test_manual_repair_keeps_number_and_known_name_rules(self):
        self.assertFalse(pipeline._translation_row_ready(dict(src='有3个人', vi='Có người.')))
        self.assertFalse(pipeline._translation_row_ready(dict(src='有3个人', vi='Có 3 未知词.')))
        self.assertTrue(pipeline._translation_row_ready(dict(src='七月有3个人', vi='七月 có 3 người.', allowed_source_names=['七月'])))
        self.assertFalse(pipeline._translation_row_ready(dict(src='既然有3个人', vi='既然 có 3 người.', allowed_source_names=['既然'])))

    def test_completing_another_clip_does_not_clear_holes_outside_that_clip(self):
        project, span, _ = self.store_partial()
        elsewhere = dict(start=0., end=100., duration=100., enabled=True)
        pipeline._mark_translation_complete(project, elsewhere, 2)
        self.assertEqual(project['options']['last_translation_status']['missing_cue_ids'], [8])
        pipeline._assert_translation_complete(project, elsewhere)
        with self.assertRaises(TranslationIncomplete):
            pipeline._assert_translation_complete(project, span)
        project['segments'][1]['vi'] = 'Hắn nói chuyện.'
        pipeline._mark_translation_complete(project, span, 2)
        self.assertEqual(project['options']['last_translation_status']['status'], 'complete')

    def test_ambiguous_or_changed_source_rows_cannot_count_as_applied_translations(self):
        for kind in ('duplicate', 'source_changed'):
            _, error = self.partial_exception()
            rows = [dict(start=s.start, end=s.end, src=s.text, vi='') for s in self.source()]
            if kind == 'duplicate':
                rows.append(dict(rows[0]))
            else:
                rows[0]['src'] = '来源已改。'
            project = dict(segments=[], options={})
            span = dict(start=0., end=30., duration=30., enabled=False)
            with patch('autodub.server.projects._save_project_state'):
                report = pipeline._store_translation_incomplete(project, span, rows, error)
            self.assertEqual(report['completed_cues'], 0)
            self.assertEqual(report['missing_cue_ids'], [7, 8])
            self.assertTrue(all(not row['vi'] for row in project['segments']))
            with self.assertRaises(TranslationIncomplete):
                pipeline._assert_translation_complete(project, span)

    def test_successful_full_translation_clears_stale_source_markers(self):
        project, _, _ = self.store_partial()
        project['segments'] = [dict(start=0., end=1., src='新来源', vi='Nguồn mới.')]
        pipeline._mark_translation_complete(project, dict(start=0., end=1., duration=1., enabled=False), 1)
        self.assertEqual(project['options']['last_translation_status']['status'], 'complete')
        self.assertEqual(project['options']['last_translation_status']['missing_cue_ids'], [])

    def test_failed_translation_does_not_claim_review_ready_when_background_job_is_gated(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = JobManager(str(Path(directory)/'jobs.json'))
            try:
                for status in ('TRANSLATION_INCOMPLETE', 'TTS_PACING_REQUIRED'):
                    job_id = manager.submit(lambda status=status: {'status': status}, name=status)
                    manager._jobs[job_id].future.result(timeout=2)
                    row = next(row for row in manager.snapshot() if row['id'] == job_id)
                    self.assertEqual(row['status'], 'review_required')
                    self.assertEqual(row['error'], '')
            finally:
                manager.shutdown(timeout=2)

    def test_pipeline_returns_structured_terminal_state_for_both_recoverable_gates(self):
        for status in ('TRANSLATION_INCOMPLETE', 'TTS_PACING_REQUIRED'):
            job = dict(status='dang chay')
            def finish(*args):
                job.update(status='cần kiểm tra', result_status=status)
            with patch.object(pipeline, '_find', return_value=job), \
                    patch.object(pipeline, '_run_pipeline', side_effect=finish), \
                    patch.object(pipeline, 'PROJECTS', {}):
                result = pipeline.run_pipeline(1, ['asr'])
            self.assertEqual(result['status'], status)
            self.assertEqual(job['status'], 'cần kiểm tra')

    @contextmanager
    def consumer_pipeline(self, project):
        """Run the real entry point with external providers and persistence isolated."""
        from autodub import tts, translate
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            project['video'] = str(Path(directory)/'source.mp4')
            project['duration'] = project['picture_duration'] = 180.
            project.setdefault('options', {}).update(trim_enabled=True, trim_start=120., trim_end=150.)
            job = dict(id=1, path=project['video'], status='chờ')
            values = {
                'HERE': directory, 'PROJECTS': {1: project}, 'STATE': {'running': False},
                '_find': Mock(return_value=job), 'get_project': Mock(return_value=project),
                '_load_cfg': Mock(return_value={
                    'asr': {'source_language': 'zh'},
                    'translation': {'provider': 'api', 'keep_source_timing': True,
                                    'reuse_existing': False},
                }),
                '_translation_api_params': Mock(return_value=('fixture', 'fixture', None, 1)),
                'refresh_project_clocks': Mock(), 'start_process_log': Mock(return_value=False),
                '_save_project_state': Mock(), 'bump_rev': Mock(), '_log': Mock(), '_progress': Mock(),
                '_bao_dam_ban_do_thoai': Mock(), '_keo_dong_ho_hinh': Mock(return_value={'applied': False}),
                'save_vi_srt_file': Mock(), 'render_with_layers': Mock(), 'render_with_layers_chunked': Mock(),
            }
            for name, value in values.items():
                stack.enter_context(patch.object(pipeline, name, value))
            stack.enter_context(patch('autodub.server.projects._save_project_state'))
            stack.enter_context(patch('autodub.server.review.review_for_job', return_value={
                'effective_blockers': [], 'review_dir': '', 'prepared': True,
            }))
            stack.enter_context(patch('autodub.asr.review.log_review_state'))
            stack.enter_context(patch('autodub.asr.nonspeech.bind_source', return_value={}))
            stack.enter_context(patch('autodub.speechmap.clear_active'))
            stack.enter_context(patch('autodub.asr.set_caption_options'))
            values['source_export'] = stack.enter_context(patch.object(pipeline.srt_utils, 'save_srt_file'))
            values['tts_provider'] = stack.enter_context(patch.object(tts, 'build_voice_track'))
            values['translate_provider'] = stack.enter_context(patch.object(translate, 'translate_segments'))
            yield job, values

    def test_actual_tts_and_render_retries_preserve_missing_ids_and_never_call_consumers(self):
        project, _, report = self.store_partial()
        original_rows = deepcopy(project['segments'])
        original_report = deepcopy(report)
        with self.consumer_pipeline(project) as (job, calls):
            for steps in (['tts'], ['render'], ['tts'], ['render']):
                with self.subTest(steps=steps):
                    result = pipeline.run_pipeline(1, steps)
                    self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
                    self.assertEqual(result['translation_status']['missing_cue_ids'], [8])
                    self.assertEqual(result['translation_status']['completed_cues'], 1)
                    self.assertEqual(job['status'], 'cần kiểm tra')
                    self.assertFalse(pipeline.STATE['running'])
                    self.assertEqual(project['segments'], original_rows)
                    self.assertEqual(project['options']['last_translation_status'], original_report)
            for name in ('tts_provider', 'translate_provider', 'render_with_layers',
                         'render_with_layers_chunked', 'save_vi_srt_file', 'source_export',
                         '_bao_dam_ban_do_thoai'):
                calls[name].assert_not_called()

    def test_actual_translation_failure_retains_partial_vi_and_retries_from_source_with_same_cache(self):
        project = dict(segments=[dict(start=120+s.start, end=120+s.end, src=s.text, vi='')
                                 for s in self.source()], options={})
        seen = []
        with self.consumer_pipeline(project) as (job, calls):
            def missing_reply(rows, **kwargs):
                seen.append(([s.text for s in rows], kwargs['cache_path']))
                rows[0].text = 'Có 3 người,'
                rows[0].semantic_group = 'accepted-sentence'
                raise TranslationIncomplete([1], 1, unresolved_cue_ids=[rows[1].index], retry_exhausted=True)
            calls['translate_provider'].side_effect = missing_reply
            for _ in range(2):
                result = pipeline.run_pipeline(1, ['translate', 'tts', 'render'])
                self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
                self.assertEqual(result['translation_status']['missing_cue_ids'], [2])
                self.assertEqual(result['translation_status']['completed_cues'], 1)
                self.assertEqual(project['segments'][0]['vi'], 'Có 3 người,')
                self.assertEqual(project['segments'][0]['semantic_group'], 'accepted-sentence')
                self.assertEqual(project['segments'][1]['vi'], '')
                self.assertEqual([(r['start'], r['end'], r['src']) for r in project['segments']],
                                 [(120+s.start, 120+s.end, s.text) for s in self.source()])
                self.assertEqual(job['status'], 'cần kiểm tra')
            self.assertEqual(len(seen), 2)
            self.assertEqual([source for source, _ in seen], [[s.text for s in self.source()]]*2)
            self.assertEqual(seen[0][1], seen[1][1])
            for name in ('tts_provider', 'render_with_layers', 'render_with_layers_chunked',
                         'save_vi_srt_file', 'source_export'):
                calls[name].assert_not_called()

    def test_residue_retry_propagates_cancellation_without_another_provider_request(self):
        rows = [dict(start=s.start, end=s.end, src=s.text, vi=s.text) for s in self.source()]
        request = Mock(side_effect=InterruptedError('cancelled'))
        with self.assertRaises(InterruptedError):
            pipeline._tu_dich_lai_dong_tieng_trung('TTS', self.source(), rows, request, log=Mock())
        request.assert_called_once()

    def test_actual_legacy_tts_residue_failure_retains_unrelated_and_newly_accepted_rows(self):
        source = self.source()+[Segment(9, 14., 15., '继续说话。')]
        project = dict(segments=[dict(start=120+s.start, end=120+s.end, src=s.text,
                                     vi='Có 3 người,' if i == 0 else s.text)
                                 for i, s in enumerate(source)], options={})
        seen = []
        with self.consumer_pipeline(project) as (job, calls), \
                patch.object(pipeline, '_polish_project_vi', return_value=None), \
                patch.object(pipeline, '_finalize_project_vi', return_value=0):
            def missing_reply(rows, **kwargs):
                seen.append([(s.index, s.text) for s in rows])
                rows[0].text = 'Hắn nói chuyện.'
                raise TranslationIncomplete([1], 1, unresolved_cue_ids=[rows[1].index], retry_exhausted=True)
            calls['translate_provider'].side_effect = missing_reply
            result = pipeline.run_pipeline(1, ['tts', 'render'])
            self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
            self.assertEqual(result['translation_status']['missing_cue_ids'], [3])
            self.assertEqual(result['translation_status']['completed_cues'], 2)
            self.assertEqual(result['translation_status']['total_cues'], 3)
            self.assertEqual([row['vi'] for row in project['segments']],
                             ['Có 3 người,', 'Hắn nói chuyện.', ''])
            self.assertEqual([(r['start'], r['end'], r['src']) for r in project['segments']],
                             [(120+s.start, 120+s.end, s.text) for s in source])
            self.assertEqual(seen, [[(2, source[1].text), (3, source[2].text)]])
            for name in ('tts_provider', 'render_with_layers', 'render_with_layers_chunked',
                         'save_vi_srt_file', 'source_export'):
                calls[name].assert_not_called()

    def test_exhausted_residue_subset_stops_even_when_caller_allows_ordinary_leftovers(self):
        source = self.source()+[Segment(9, 14., 15., '继续说话。')]
        rows = [dict(start=s.start, end=s.end, src=s.text,
                     vi='Có 3 người,' if i == 0 else s.text) for i, s in enumerate(source)]
        segments = [Segment(s.index, s.start, s.end, row['vi']) for s, row in zip(source, rows)]
        def missing_reply(work):
            work[0].text = 'Hắn nói chuyện.'
            raise TranslationIncomplete([1], 1, unresolved_cue_ids=[9], retry_exhausted=True)
        request = Mock(side_effect=missing_reply)
        with self.assertRaises(TranslationIncomplete) as caught:
            pipeline._tu_dich_lai_dong_tieng_trung('lưu bản dịch', segments, rows, request,
                                                 raise_on_fail=False, log=Mock())
        request.assert_called_once()
        self.assertEqual([s.index for s in caught.exception.completed_segments], [7, 8])
        self.assertEqual(caught.exception.unresolved_cue_ids, (9,))
        self.assertEqual([s.text for s in caught.exception.original_source_segments], [s.text for s in source])
        self.assertEqual(rows[0]['vi'], 'Có 3 người,')
        self.assertEqual(rows[1]['vi'], 'Hắn nói chuyện.')

    def test_transient_residue_retry_requests_only_unresolved_original_source(self):
        source = self.source()
        rows = [dict(start=s.start, end=s.end, src=s.text, vi=s.text) for s in source]
        seen = []
        def request(work):
            seen.append([(s.index, s.text) for s in work])
            if len(seen) == 1:
                work[0].text = 'Có 3 người,'
                raise TranslationIncomplete([1], 1, unresolved_cue_ids=[8])
            work[0].text = 'Hắn nói chuyện.'
        changed = pipeline._tu_dich_lai_dong_tieng_trung('TTS', source, rows, request, log=Mock())
        self.assertTrue(changed)
        self.assertEqual(seen, [[(7, '有3个人，'), (8, '他说话。')], [(8, '他说话。')]])
        self.assertEqual([row['vi'] for row in rows], ['Có 3 người,', 'Hắn nói chuyện.'])

    def test_actual_pipeline_cancellation_is_cancelled_in_manager_without_a_set_event(self):
        project = dict(segments=[], options={})
        with self.consumer_pipeline(project) as (job, calls), tempfile.TemporaryDirectory() as directory:
            manager = JobManager(str(Path(directory)/'jobs.json'))
            try:
                calls['_bao_dam_ban_do_thoai'].side_effect = InterruptedError('stop')
                identifier = manager.submit(pipeline.run_pipeline, args=(1, ['translate']), name='translate')
                manager._jobs[identifier].future.result(timeout=2)
                row = next(row for row in manager.snapshot() if row['id'] == identifier)
                self.assertEqual(row['status'], 'cancelled')
                self.assertEqual(job['status'], 'đã huỷ')
                self.assertFalse(pipeline.STATE['running'])
                calls['translate_provider'].assert_not_called()
            finally:
                manager.shutdown(timeout=2)

    def test_pipeline_preparation_cancellation_updates_queue_status(self):
        with self.consumer_pipeline(dict(segments=[], options={})) as (job, calls):
            calls['_load_cfg'].side_effect = InterruptedError('stop config')
            with self.assertRaises(InterruptedError):
                pipeline.run_pipeline(1, ['asr'])
            self.assertEqual(job['status'], 'đã huỷ')
            self.assertFalse(pipeline.STATE['running'])

    def test_missing_project_or_queue_job_is_failed_in_manager(self):
        for absent in ('project', 'job'):
            with self.subTest(absent=absent), self.consumer_pipeline(dict(segments=[], options={})) as (job, calls), \
                    tempfile.TemporaryDirectory() as directory:
                manager = JobManager(str(Path(directory)/'jobs.json'))
                try:
                    calls['get_project' if absent == 'project' else '_find'].return_value = None
                    identifier = manager.submit(pipeline.run_pipeline, args=(1, ['asr']), name='invalid pipeline')
                    with self.assertRaises(RuntimeError):
                        manager._jobs[identifier].future.result(timeout=2)
                    row = next(row for row in manager.snapshot() if row['id'] == identifier)
                    self.assertEqual(row['status'], 'failed')
                    self.assertFalse(pipeline.STATE['running'])
                    calls['_load_cfg'].assert_not_called()
                finally:
                    manager.shutdown(timeout=2)

    def test_speech_map_loading_cancellation_is_never_treated_as_optional_map_failure(self):
        backend = SimpleNamespace(ensure_speech_map=Mock(side_effect=InterruptedError('map cancelled')))
        with patch.object(pipeline.speechmap, 'get_active', return_value=None):
            with self.assertRaises(InterruptedError):
                pipeline._bao_dam_ban_do_thoai(backend, 'fixture', 'source', {'video': 'source.mp4'},
                                              dict(enabled=False, start=0.), 30.)
        backend.ensure_speech_map.assert_called_once()

    def test_rerecognize_validation_errors_are_failed_in_manager(self):
        with self.consumer_pipeline(dict(segments=[], options={})) as (job, calls), \
                tempfile.TemporaryDirectory() as directory:
            manager = JobManager(str(Path(directory)/'jobs.json'))
            try:
                identifier = manager.submit(pipeline.rerecognize_caption_gap, args=(1, 20., 28.), name='invalid review')
                with self.assertRaises(ValueError):
                    manager._jobs[identifier].future.result(timeout=2)
                row = next(row for row in manager.snapshot() if row['id'] == identifier)
                self.assertEqual(row['status'], 'failed')
                self.assertEqual(job['status'], 'lỗi')
                self.assertFalse(pipeline.STATE['running'])
            finally:
                manager.shutdown(timeout=2)

    def test_rerecognize_exception_statuses_reach_actual_manager(self):
        from autodub.asr.screen_pack import CaptionReviewRequired
        for expected, error in (('failed', RuntimeError('invalid config')),
                                ('cancelled', InterruptedError('stop')),
                                ('review_required', CaptionReviewRequired('need review'))):
            with self.subTest(expected=expected), self.consumer_pipeline(dict(segments=[], options={})) as (job, calls), \
                    tempfile.TemporaryDirectory() as directory:
                review_dir = Path(pipeline.HERE)/'output'/'source'/'_tmp'/'caption-review-fixture'
                review_dir.mkdir(parents=True)
                job['review_dir'] = str(review_dir)
                calls['_load_cfg'].side_effect = error
                manager = JobManager(str(Path(directory)/'jobs.json'))
                try:
                    with patch('autodub.server.review.review_for_job', return_value={
                            'effective_blockers': [], 'items': [dict(start=20., end=28., reason='invalid_clock')]}):
                        identifier = manager.submit(pipeline.rerecognize_caption_gap, args=(1, 20., 28.), name='review')
                        if expected == 'failed':
                            with self.assertRaises(RuntimeError):
                                manager._jobs[identifier].future.result(timeout=2)
                        else:
                            manager._jobs[identifier].future.result(timeout=2)
                    row = next(row for row in manager.snapshot() if row['id'] == identifier)
                    self.assertEqual(row['status'], expected)
                    self.assertFalse(pipeline.STATE['running'])
                finally:
                    manager.shutdown(timeout=2)

    def test_preflight_review_gate_projects_warning_to_existing_queue_job(self):
        with self.consumer_pipeline(dict(segments=[], options={})) as (job, calls):
            job.update(status='xong', output='prior.mp4')
            issue = dict(start=20., end=28., reason='source_changed', issue_id='source-change',
                         requires_review=True)
            state = dict(effective_blockers=[issue], items=[issue], unresolved=1,
                         review_dir='', prepared=False)
            with patch('autodub.server.review.review_for_job', return_value=state):
                result = pipeline.run_pipeline(1, ['render'])
            self.assertEqual(result['status'], 'REVIEW_REQUIRED')
            self.assertEqual(job['status'], 'cần kiểm tra')
            self.assertEqual(job['result_status'], 'REVIEW_REQUIRED')
            self.assertEqual(job['review_unresolved'], 1)
            self.assertEqual(job['review_gaps'][0]['issue_id'], 'source-change')
            calls['_load_cfg'].assert_not_called()
            calls['render_with_layers'].assert_not_called()

    def test_rerecognize_validates_existing_audio_format_before_decoder(self):
        import wave
        import numpy as np
        import soundfile as sf
        project = dict(segments=[], options={})
        with self.consumer_pipeline(project) as (job, calls):
            project['options']['trim_enabled'] = False
            project['duration'] = project['picture_duration'] = 3.
            review_dir = Path(pipeline.HERE)/'output'/'source'/'_tmp'/'caption-review-fixture'
            review_dir.mkdir(parents=True)
            cache_audio = review_dir.parent/'audio16k.wav'
            signal = (.2*np.sin(2*np.pi*440*np.arange(3*44100)/44100)*32767).astype('<i2')
            for path in (Path(project['video']), cache_audio):
                with wave.open(str(path), 'wb') as audio:
                    audio.setnchannels(2)
                    audio.setsampwidth(2)
                    audio.setframerate(44100)
                    audio.writeframes(np.stack([signal, signal], axis=1).tobytes())
            self.assertEqual((sf.info(cache_audio).samplerate, sf.info(cache_audio).channels), (44100, 2))
            (review_dir/'source.srt').write_text('1\n00:00:00,200 --> 00:00:01,500\n你好。\n', encoding='utf-8')
            job['review_dir'] = str(review_dir)
            calls['_load_cfg'].return_value = {'asr': {'backend': 'dialogue', 'loudnorm': False}}
            def verify_input(audio_path, **kwargs):
                info = sf.info(audio_path)
                self.assertEqual((info.samplerate, info.channels), (16000, 1))
                self.assertEqual(info.frames, 48000)
                raise InterruptedError('stop after input verification')
            with patch('autodub.server.review.review_for_job', return_value={
                    'effective_blockers': [], 'items': [dict(start=.2, end=1.5, reason='invalid_clock')]}), \
                    patch('autodub.asr.dialogue.transcribe_dialogue', side_effect=verify_input) as decoder:
                with self.assertRaises(InterruptedError):
                    pipeline.rerecognize_caption_gap(1, .2, 1.5)
            decoder.assert_called_once()
            self.assertEqual(job['status'], 'đã huỷ')

    def test_translation_leftovers_are_recoverable_even_when_auto_retranslate_is_disabled(self):
        project = dict(segments=[dict(start=120+s.start, end=120+s.end, src=s.text, vi='')
                                 for s in self.source()], options={})
        with self.consumer_pipeline(project) as (job, calls), \
                patch.object(pipeline, '_polish_project_vi', return_value=None), \
                patch.object(pipeline, '_finalize_project_vi', return_value=0):
            calls['_load_cfg'].return_value['translation']['auto_retranslate'] = False
            def incomplete_reply(rows, **kwargs):
                rows[0].text = 'Có 3 người,'
            calls['translate_provider'].side_effect = incomplete_reply
            result = pipeline.run_pipeline(1, ['translate'])
            self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
            self.assertEqual(result['translation_status']['missing_cue_ids'], [2])
            self.assertEqual(result['translation_status']['completed_cues'], 1)
            self.assertEqual([row['vi'] for row in project['segments']], ['Có 3 người,', ''])
            self.assertEqual(job['status'], 'cần kiểm tra')
            calls['translate_provider'].assert_called_once()
            calls['save_vi_srt_file'].assert_not_called()

    def test_blank_or_number_loss_cannot_export_or_claim_success_after_translation(self):
        for invalid in ('', 'Có người,'):
            with self.subTest(invalid=invalid):
                project = dict(segments=[dict(start=120+s.start, end=120+s.end, src=s.text, vi='')
                                         for s in self.source()], options={})
                with self.consumer_pipeline(project) as (job, calls):
                    calls['_load_cfg'].return_value['translation']['auto_retranslate'] = False
                    def incomplete_reply(rows, **kwargs):
                        rows[0].text = invalid
                        rows[1].text = 'Hắn nói chuyện.'
                    calls['translate_provider'].side_effect = incomplete_reply
                    result = pipeline.run_pipeline(1, ['translate'])
                    self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
                    self.assertEqual(result['translation_status']['missing_cue_ids'], [1])
                    self.assertEqual(result['translation_status']['completed_cues'], 1)
                    self.assertEqual([row['vi'] for row in project['segments']], ['', 'Hắn nói chuyện.'])
                    calls['translate_provider'].assert_called_once()
                    calls['save_vi_srt_file'].assert_not_called()

    def test_leftover_guard_keeps_explicitly_allowed_source_names(self):
        seg = Segment(1, 0., 1., '七月 có 3 người.', allowed_source_names=('七月',))
        rows = [dict(start=0., end=1., src='七月有3个人', vi=seg.text,
                     allowed_source_names=['七月'])]
        request = Mock()
        self.assertFalse(pipeline._tu_dich_lai_dong_tieng_trung('TTS', [seg], rows, request, log=Mock()))
        request.assert_not_called()
        self.assertEqual(seg.text, '七月 có 3 người.')

    def test_actual_tts_failure_is_failed_in_manager_before_mix_or_render(self):
        project = dict(segments=[dict(start=120+s.start, end=120+s.end, src=s.text,
                                     vi='Có 3 người,' if i == 0 else 'Hắn nói chuyện.')
                                 for i, s in enumerate(self.source())], options={'engine': 'capcut'})
        original_rows = deepcopy(project['segments'])
        with self.consumer_pipeline(project) as (job, calls), \
                patch.object(pipeline, '_polish_project_vi', return_value=None), \
                patch.object(pipeline, '_finalize_project_vi', return_value=0), \
                patch('autodub.video.assemble_timeline_audio') as mix, \
                patch('autodub.video.lock_audio_to_picture_duration') as lock_audio, \
                patch.object(pipeline, '_kiem_tra_khop_hinh') as sync, \
                tempfile.TemporaryDirectory() as directory:
            calls['tts_provider'].side_effect = RuntimeError('TTS thiếu clip giọng Việt cho câu 2')
            manager = JobManager(str(Path(directory)/'jobs.json'))
            try:
                identifier = manager.submit(pipeline.run_pipeline, args=(1, ['tts', 'render']), name='TTS failure')
                with self.assertRaisesRegex(RuntimeError, 'TTS thiếu clip'):
                    manager._jobs[identifier].future.result(timeout=2)
                row = next(row for row in manager.snapshot() if row['id'] == identifier)
                self.assertEqual(row['status'], 'failed')
                self.assertIn('TTS thiếu clip', row['error'])
                self.assertEqual(job['status'], 'lỗi')
                self.assertEqual(project['segments'], original_rows)
                self.assertFalse(pipeline.STATE['running'])
                calls['tts_provider'].assert_called_once()
                mix.assert_not_called()
                lock_audio.assert_not_called()
                sync.assert_not_called()
                for name in ('render_with_layers', 'render_with_layers_chunked', 'save_vi_srt_file'):
                    calls[name].assert_not_called()
            finally:
                manager.shutdown(timeout=2)

    def test_actual_translation_split_keeps_number_on_its_sentence_and_repeated_tts_reaches_provider(self):
        project = dict(segments=[dict(start=120., end=125., src='他来了，有3个人。', vi='')],
                       options={'engine': 'capcut'})
        seen_tts = []
        with self.consumer_pipeline(project) as (job, calls), \
                patch.object(pipeline, '_polish_project_vi', return_value=None), \
                patch.object(pipeline, '_finalize_project_vi', return_value=0), \
                patch('autodub.video.assemble_timeline_audio') as mix, \
                tempfile.TemporaryDirectory() as directory:
            calls['_load_cfg'].return_value['translation'].update(
                auto_retranslate=False, split_translated_on_punctuation=True)
            def translated(rows, **kwargs):
                self.assertEqual([s.text for s in rows], ['他来了，有3个人。'])
                rows[0].text = 'Anh đến rồi. Có 3 người.'
            def stop_after_tts(rows, *args, **kwargs):
                seen_tts.append([s.text for s in rows])
                raise RuntimeError('fixture reached TTS')
            calls['translate_provider'].side_effect = translated
            calls['tts_provider'].side_effect = stop_after_tts
            manager = JobManager(str(Path(directory)/'jobs.json'))
            try:
                for steps in (['translate', 'tts', 'render'], ['tts', 'render']):
                    with self.subTest(steps=steps):
                        identifier = manager.submit(pipeline.run_pipeline, args=(1, steps), name='split numbers')
                        with self.assertRaisesRegex(RuntimeError, 'fixture reached TTS'):
                            manager._jobs[identifier].future.result(timeout=2)
                        state = next(row for row in manager.snapshot() if row['id'] == identifier)
                        self.assertEqual(state['status'], 'failed')
                        self.assertEqual(project['options']['last_translation_status']['status'], 'complete')
                        self.assertNotEqual(job.get('result_status'), 'TRANSLATION_INCOMPLETE')
                self.assertEqual(seen_tts, [['Anh đến rồi.', 'Có 3 người.']]*2)
                self.assertEqual([row['src'] for row in project['segments']], ['他来了，有3个人。']*2)
                self.assertEqual([row['vi'] for row in project['segments']], ['Anh đến rồi.', 'Có 3 người.'])
                calls['translate_provider'].assert_called_once()
                self.assertEqual(calls['tts_provider'].call_count, 2)
                mix.assert_not_called()
                calls['render_with_layers'].assert_not_called()
                calls['render_with_layers_chunked'].assert_not_called()
            finally:
                manager.shutdown(timeout=2)

    def test_actual_display_cue_gate_keeps_blank_and_cjk_checks_without_parent_number_duplication(self):
        for invalid in ('', 'Anh đến 未知术语.'):
            with self.subTest(invalid=invalid):
                project = dict(segments=[
                    dict(start=120., end=122.5, src='他来了，有3个人。', vi=invalid),
                    dict(start=122.5, end=125., src='他来了，有3个人。', vi='Có 3 người.'),
                ], options={'engine': 'capcut'})
                with self.consumer_pipeline(project) as (job, calls), \
                        patch.object(pipeline, '_polish_project_vi', return_value=None), \
                        patch.object(pipeline, '_finalize_project_vi', return_value=0):
                    calls['_load_cfg'].return_value['translation']['auto_retranslate'] = False
                    result = pipeline.run_pipeline(1, ['tts', 'render'])
                    self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
                    self.assertEqual(result['translation_status']['missing_cue_ids'], [1])
                    self.assertEqual(result['translation_status']['completed_cues'], 1)
                    self.assertEqual([row['vi'] for row in project['segments']], ['', 'Có 3 người.'])
                    calls['translate_provider'].assert_not_called()
                    calls['tts_provider'].assert_not_called()
                    calls['save_vi_srt_file'].assert_not_called()
                    project['segments'][0]['vi'] = 'Anh đến rồi.'
                    pipeline._assert_translation_complete(project, pipeline._active_media_span(project))
                    self.assertEqual(project['options']['last_translation_status']['status'], 'complete')

    def test_actual_reused_translation_checks_canonical_numbers_before_export_or_split(self):
        project = dict(segments=[dict(start=120., end=125., src='他来了，有3个人。', vi='')], options={})
        with self.consumer_pipeline(project) as (job, calls), \
                patch.object(pipeline, 'load_vi_srt_file', return_value=[
                    Segment(1, 0., 5., 'Anh đến rồi. Có người.')]):
            calls['_load_cfg'].return_value['translation'].update(
                auto_retranslate=False, reuse_existing=True, split_translated_on_punctuation=True,
                semantic_translation=False)
            stem, _ = pipeline._run_stem_for_project(project, pipeline._active_media_span(project))
            vi_path = Path(pipeline.HERE)/'output'/stem/(stem+'.vi.srt')
            vi_path.parent.mkdir(parents=True, exist_ok=True)
            vi_path.write_text('fixture', encoding='utf-8')
            result = pipeline.run_pipeline(1, ['translate', 'tts', 'render'])
            self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
            self.assertEqual(result['translation_status']['missing_cue_ids'], [1])
            self.assertEqual(result['translation_status']['completed_cues'], 0)
            self.assertEqual([row['vi'] for row in project['segments']], [''])
            calls['translate_provider'].assert_not_called()
            calls['tts_provider'].assert_not_called()
            calls['save_vi_srt_file'].assert_not_called()

    def test_actual_display_repair_still_validates_numbers_in_full_provider_reply(self):
        project = dict(segments=[dict(start=120., end=125., src='他来了，有3个人。',
                                     vi='Anh đến 未知术语.')], options={'engine': 'capcut'})
        with self.consumer_pipeline(project) as (job, calls), \
                patch.object(pipeline, '_polish_project_vi', return_value=None), \
                patch.object(pipeline, '_finalize_project_vi', return_value=0):
            def missing_number(rows, **kwargs):
                self.assertEqual([s.text for s in rows], ['他来了，有3个人。'])
                rows[0].text = 'Anh đến rồi. Có người.'
            calls['translate_provider'].side_effect = missing_number
            result = pipeline.run_pipeline(1, ['tts', 'render'])
            self.assertEqual(result['status'], 'TRANSLATION_INCOMPLETE')
            self.assertEqual(result['translation_status']['missing_cue_ids'], [1])
            self.assertEqual([row['vi'] for row in project['segments']], [''])
            self.assertEqual(calls['translate_provider'].call_count, 2)
            calls['tts_provider'].assert_not_called()
            calls['save_vi_srt_file'].assert_not_called()

    def test_display_repair_marker_does_not_relax_canonical_number_check_in_another_span(self):
        canonical = dict(start=130., end=135., src='有3个人，', vi='')
        canonical_missing = dict(id=7, start=canonical['start'], end=canonical['end'], source=canonical['src'])
        display_missing = dict(id=9, start=160., end=165., source='他来了，有3个人。',
                               check_source_numbers=False)
        project = dict(segments=[canonical, dict(start=160., end=165., src=display_missing['source'], vi='')],
                       options={'last_translation_status': dict(
                           status='TRANSLATION_INCOMPLETE', total_cues=2, completed_cues=0,
                           missing_cue_ids=[7, 9], missing_cues=[canonical_missing, display_missing])})
        canonical['vi'] = 'Có người,'
        project['segments'][-1]['vi'] = 'Anh đến rồi.'
        report = pipeline._refresh_translation_status(project)
        self.assertEqual(report['missing_cue_ids'], [7])
        self.assertEqual(report['completed_cues'], 1)


if __name__ == '__main__':
    unittest.main()
