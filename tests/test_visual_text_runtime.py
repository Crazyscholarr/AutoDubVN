import tempfile
from io import BytesIO
import time
import unittest
import subprocess
import sys
import threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from autodub.asr.visual_text import (ExactFrameCache, VisualText, observations_from_frames,
                                     _read_jpegs, _iter_jpeg_frames)
from autodub.asr.common import _MODEL_CACHE
from autodub.utils import cancellation_scope, _RUNNING_PROCS


TEXT = '你好世界朋友'


class VisualRuntimeTests(unittest.TestCase):
    def jpeg(self):
        buffer = BytesIO()
        Image.fromarray(np.zeros((8, 8, 3), dtype=np.uint8)).save(buffer, format='JPEG')
        return buffer.getvalue()

    @contextmanager
    def child_process(self, script):
        real_popen, processes = subprocess.Popen, []

        def launch(command, **kwargs):
            proc = real_popen([sys.executable, '-u', '-c', script], **kwargs)
            processes.append(proc)
            return proc

        with patch('autodub.asr.visual_text.subprocess.Popen', side_effect=launch):
            yield processes
        for proc in processes:
            self.assertIsNotNone(proc.poll())
            self.assertNotIn(proc, _RUNNING_PROCS)
            self.assertTrue(proc.stdout.closed)
            self.assertTrue(proc.stderr.closed)
        self.assertFalse(any(thread.name.startswith('ocr-')
                             for thread in threading.enumerate()))

    def test_jpeg_parser_handles_chunk_boundaries_and_embedded_metadata_markers(self):
        jpeg = self.jpeg()
        metadata = b'\xff\xe1\x00\x06\xff\xd9ab'
        with_metadata = jpeg[:2]+metadata+jpeg[2:]

        class SmallReads(BytesIO):
            def read1(self, count):
                return self.read(min(count, 3))

        self.assertEqual(list(_read_jpegs(SmallReads(with_metadata+jpeg))),
                         [with_metadata, jpeg])

    def test_jpeg_parser_rejects_malformed_truncated_and_oversized_frames(self):
        jpeg = self.jpeg()
        for payload in [b'not-jpeg', jpeg[:-1], jpeg+b'\xff']:
            with self.subTest(payload=payload[:8]), self.assertRaises(RuntimeError):
                list(_read_jpegs(BytesIO(payload)))
        with self.assertRaisesRegex(RuntimeError, 'limit'):
            list(_read_jpegs(BytesIO(jpeg), max_frame_bytes=len(jpeg)-1))

    def test_stream_preserves_jpegs_and_drains_large_stderr(self):
        jpeg = self.jpeg()
        script = (f"import sys;sys.stdout.buffer.write(bytes.fromhex('{jpeg.hex()}')*2);"
                  "sys.stdout.buffer.flush();sys.stderr.buffer.write(b'x'*1048576)")
        stats = {}
        with self.child_process(script):
            self.assertEqual(list(_iter_jpeg_frames(['ffmpeg'], timeout=5, stats=stats)),
                             [jpeg, jpeg])
        self.assertGreaterEqual(stats['decode_s'], 0)

    def test_blocked_stream_read_times_out_and_cleans_owned_process(self):
        started = time.monotonic()
        with self.child_process('import time;time.sleep(30)'), \
                self.assertRaisesRegex(RuntimeError, 'timeout'):
            list(_iter_jpeg_frames(['ffmpeg'], timeout=.2))
        self.assertLess(time.monotonic()-started, 3)

    def test_slow_consumer_does_not_use_decoder_timeout(self):
        jpeg = self.jpeg()
        script = f"import sys;sys.stdout.buffer.write(bytes.fromhex('{jpeg.hex()}')*2)"
        with self.child_process(script):
            frames = []
            for frame in _iter_jpeg_frames(['ffmpeg'], timeout=.25):
                frames.append(frame)
                time.sleep(.3)
            self.assertEqual(frames, [jpeg, jpeg])

    def test_blocked_stream_read_cancels_and_cleans_owned_process(self):
        cancelled = threading.Event()
        timer = threading.Timer(.15, cancelled.set)
        timer.start()
        try:
            with self.child_process('import time;time.sleep(30)'), \
                    cancellation_scope(cancelled), self.assertRaises(InterruptedError):
                list(_iter_jpeg_frames(['ffmpeg'], timeout=5))
        finally:
            timer.cancel()
            timer.join()

    def test_stream_failure_reports_only_bounded_stderr_tail(self):
        script = "import sys;sys.stderr.buffer.write(b'x'*1048576+b'TAIL');sys.exit(3)"
        with self.child_process(script), self.assertRaises(RuntimeError) as failure:
            list(_iter_jpeg_frames(['ffmpeg'], timeout=5))
        self.assertIn('failed (3)', str(failure.exception))
        self.assertTrue(str(failure.exception).endswith('TAIL'))
        self.assertLess(len(str(failure.exception)), 4300)

    def test_ocr_failure_closes_stream_and_terminates_queued_decoder(self):
        jpeg = self.jpeg()
        script = (f"import sys,time;sys.stdout.buffer.write(bytes.fromhex('{jpeg.hex()}')*100);"
                  "sys.stdout.buffer.flush();time.sleep(30)")
        recognizer = self.recognizer()
        recognizer.engine.side_effect = RuntimeError('OCR failed')
        with tempfile.TemporaryDirectory() as folder, self.child_process(script), \
                self.assertRaisesRegex(RuntimeError, 'OCR failed'):
            recognizer.scan_frames('movie.mp4', 0, 5, folder)

    def test_parallel_worker_indices_get_separate_cached_engines(self):
        engines = [Mock(), Mock()]
        active, peak = 0, 0

        def construct(params):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            time.sleep(.01)  # competing constructors must wait for this setup
            active -= 1
            return engines.pop(0)

        factory = Mock(side_effect=construct)
        shared = ExactFrameCache()
        with patch('autodub.asr.ocr_runtime.create_ocr_engine', factory), \
                patch.dict(_MODEL_CACHE, clear=True), \
                patch('autodub.asr.visual_text._CV2_THREADS_CONFIGURED', False), \
                patch('cv2.setNumThreads') as configure_threads, \
                ThreadPoolExecutor(max_workers=4) as pool:
            first, reused, second, second_reused = list(pool.map(
                lambda slot: VisualText(worker_index=slot, frame_cache=shared), [0, 0, 1, 1]))
            self.assertIs(first.engine, reused.engine)
            self.assertIsNot(first.engine, second.engine)
            self.assertIs(second.engine, second_reused.engine)
            for recognizer in [first, reused, second, second_reused]:
                self.assertIs(recognizer._frame_cache, shared)
            self.assertEqual(factory.call_count, 2)
            self.assertEqual(peak, 1)
            configure_threads.assert_called_once_with(2)

    def recognizer(self):
        recognizer = VisualText.__new__(VisualText)
        recognizer.engine = Mock(return_value=SimpleNamespace(txts=[TEXT], scores=[.99]))
        return recognizer

    def write_frames(self, command, **kwargs):
        for index in range(5):
            payload = BytesIO()
            Image.fromarray(np.full((8, 8, 3), index, dtype=np.uint8)).save(payload, format='JPEG')
            yield payload.getvalue()

    def test_post_asr_filter_preserves_sequential_gaps_and_relative_clocks(self):
        recognizer = self.recognizer()
        ranges = [(.5, 1.), (3., 3.5)]
        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=self.write_frames) as run:
            sequential = recognizer.scan('movie.mp4', 100.5, 105.5, folder, ranges)
            self.assertEqual(recognizer.stats['frames'], 4)
            self.assertEqual(recognizer.engine.call_count, 4)
            records = recognizer.scan_frames('movie.mp4', 100.5, 105.5, folder)
            self.assertEqual(recognizer.stats['frames'], 5)
            self.assertEqual([r['index'] for r in records], list(range(5)))
            self.assertEqual(observations_from_frames(records, ranges), sequential)
            self.assertEqual(sequential, [
                dict(text=TEXT, start=0., end=2., frames=2, confidence=.99),
                dict(text=TEXT, start=3., end=5., frames=2, confidence=.99)])
            command = run.call_args.args[0]
            self.assertEqual(command[command.index('-ss')+1], '100.500')
            self.assertEqual(command[command.index('-threads')+1], '2')
            self.assertEqual(command[command.index('-filter_threads')+1], '1')
            self.assertEqual(command[command.index('-threads:v')+1], '2')
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_consensus_keeps_original_confidence_length_and_duration_limits(self):
        records = [dict(index=i, items=[dict(text=TEXT, score=.99),
                    dict(text='四个汉字', score=1.), dict(text='低置信度朋友', score=.959)])
                   for i in range(10)]
        self.assertEqual(observations_from_frames(records), [])  # over eight-second consensus
        records = records[:2]
        records[1]['items'][0]['score'] = .96
        self.assertEqual(observations_from_frames(records), [
            dict(text=TEXT, start=0., end=2., frames=2, confidence=.96)])
        self.assertEqual(observations_from_frames(records, []), [])

    def test_cancellation_cleans_decoded_frames_without_returning_partial_evidence(self):
        recognizer = self.recognizer()
        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=self.write_frames), \
                patch('autodub.asr.visual_text.raise_if_cancelled',
                      side_effect=[None, None, InterruptedError('cancelled')]):
            with self.assertRaises(InterruptedError):
                recognizer.scan_frames('movie.mp4', 0, 5, folder)
            recognizer.engine.assert_called_once()
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_engine_failure_cleans_its_frames(self):
        recognizer = self.recognizer()
        recognizer.engine.side_effect = RuntimeError('OCR failed')
        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=self.write_frames):
            with self.assertRaisesRegex(RuntimeError, 'OCR failed'):
                recognizer.scan_frames('movie.mp4', 0, 5, folder)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_identical_pixels_reuse_ocr_across_windows_but_keep_all_evidence(self):
        recognizer = self.recognizer()
        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=self.write_frames):
            before = recognizer.scan_frames('movie.mp4', 0, 5, folder)
            after = recognizer.scan_frames('movie.mp4', 3, 8, folder)
            self.assertEqual(after, before)
            self.assertEqual(recognizer.engine.call_count, 5)
            self.assertEqual(recognizer.stats['frames'], 5)
            self.assertEqual(recognizer.stats['inferences'], 0)
            self.assertEqual(recognizer.stats['cache_hits'], 5)
            self.assertEqual(observations_from_frames(after),
                             [dict(text=TEXT, start=0., end=5., frames=5, confidence=.99)])
            after[0]['items'][0]['text'] = 'modified'
            third = recognizer.scan_frames('movie.mp4', 3, 8, folder)
            self.assertEqual(third, before)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_a_single_different_pixel_and_different_shape_require_inference(self):
        recognizer = self.recognizer()
        base = np.zeros((8, 8, 3), dtype=np.uint8)
        changed = base.copy()
        changed[0, 0, 0] = 1
        frames = [base, changed, base.reshape(4, 16, 3), base]

        def decode(command, **kwargs):
            for i, frame in enumerate(frames):
                # Lossless fixtures distinguish a literal one-pixel change.
                payload = BytesIO()
                Image.fromarray(frame).save(payload, format='PNG')
                yield payload.getvalue()

        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=decode):
            records = recognizer.scan_frames('movie.mp4', 0, 4, folder)
            self.assertEqual([r['index'] for r in records], list(range(4)))
            self.assertEqual(recognizer.engine.call_count, 3)
            self.assertEqual(recognizer.stats['cache_hits'], 1)

    def test_pixel_cache_evicts_least_recently_used_and_respects_byte_limit(self):
        frames = [np.full((8, 8, 3), value, dtype=np.uint8) for value in [0, 1, 0, 2, 1]]

        def decode(command, **kwargs):
            for i, frame in enumerate(frames):
                payload = BytesIO()
                Image.fromarray(frame).save(payload, format='JPEG')
                yield payload.getvalue()

        for entries, size in [(128, 2 * 8 * 8 * 3), (2, 1024 * 1024)]:
            with self.subTest(entries=entries, size=size):
                recognizer = self.recognizer()
                recognizer._CACHE_ENTRIES = entries
                recognizer._CACHE_BYTES = size
                with tempfile.TemporaryDirectory() as folder, \
                        patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=decode):
                    recognizer.scan_frames('movie.mp4', 0, 5, folder)
                    self.assertEqual(recognizer.engine.call_count, 4)
                    self.assertEqual(recognizer.stats['cache_hits'], 1)
                    self.assertEqual(len(recognizer._frame_cache), 2)
                    self.assertLessEqual(recognizer._frame_cache_bytes, size)

    def test_cancellation_is_checked_even_when_all_frames_are_cached(self):
        recognizer = self.recognizer()
        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=self.write_frames):
            recognizer.scan_frames('movie.mp4', 0, 5, folder)
            with patch('autodub.asr.visual_text.raise_if_cancelled',
                       side_effect=[None, None, InterruptedError('cancelled')]):
                with self.assertRaises(InterruptedError):
                    recognizer.scan_frames('movie.mp4', 0, 5, folder)
            self.assertEqual(recognizer.engine.call_count, 5)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_shared_cache_reuses_independent_worker_evidence_without_aliases(self):
        shared = ExactFrameCache()
        first, second = self.recognizer(), self.recognizer()
        first._frame_cache = second._frame_cache = shared
        with tempfile.TemporaryDirectory() as folder, \
                patch('autodub.asr.visual_text._iter_jpeg_frames', side_effect=self.write_frames):
            before = first.scan_frames('movie.mp4', 0, 5, folder)
            after = second.scan_frames('movie.mp4', 3, 8, folder)
            self.assertEqual(after, before)
            self.assertEqual(first.engine.call_count, 5)
            second.engine.assert_not_called()
            self.assertEqual(second.stats['frames'], 5)
            self.assertEqual(second.stats['cache_hits'], 5)
            after[0]['items'][0]['text'] = 'modified'
            self.assertEqual(first.scan_frames('movie.mp4', 0, 5, folder), before)

    def test_concurrent_same_pixel_misses_run_outside_lock_and_count_bytes_once(self):
        shared = ExactFrameCache()
        first, second = self.recognizer(), self.recognizer()
        both_inside_engine = Barrier(2)
        frame = np.zeros((8, 8, 3), dtype=np.uint8)

        def infer(image):
            both_inside_engine.wait(timeout=2)
            return SimpleNamespace(txts=[TEXT], scores=[.99])

        for recognizer in [first, second]:
            recognizer._frame_cache = shared
            recognizer.stats = dict(cache_hits=0, inferences=0)
            recognizer.engine.side_effect = infer
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(recognizer._recognize_frame, frame)
                       for recognizer in [first, second]]
            results = [future.result(timeout=3) for future in futures]
        self.assertEqual(results, [((TEXT, .99),), ((TEXT, .99),)])
        first.engine.assert_called_once()
        second.engine.assert_called_once()
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared.byte_size, frame.nbytes)
        self.assertEqual(first._recognize_frame(frame), results[0])
        self.assertEqual(first.stats['cache_hits'], 1)

    def test_shared_cache_does_not_reuse_evidence_for_a_different_pixel(self):
        shared = ExactFrameCache()
        first, second = self.recognizer(), self.recognizer()
        for recognizer in [first, second]:
            recognizer._frame_cache = shared
            recognizer.stats = dict(cache_hits=0, inferences=0)
        frame = np.zeros((8, 8, 3), dtype=np.uint8)
        first._recognize_frame(frame)
        self.assertEqual(second._recognize_frame(frame), ((TEXT, .99),))
        second.engine.assert_not_called()
        frame[0, 0, 0] = 1
        second.engine.return_value = SimpleNamespace(txts=['different'], scores=[.98])
        self.assertEqual(second._recognize_frame(frame), (('different', .98),))
        second.engine.assert_called_once()
        self.assertEqual(len(shared), 2)
        self.assertEqual(shared.byte_size, 2 * frame.nbytes)

    def test_shared_cache_budget_remains_exact_during_concurrent_evictions(self):
        shared = ExactFrameCache(max_entries=3, max_bytes=32)

        def write(worker):
            for index in range(64):
                key = ((4, 4), '|u1', bytes([(index+worker) % 9]) * 16)
                shared.put(key, ((TEXT, .99),))
                shared.get(key)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write, range(4)))
        self.assertLessEqual(len(shared), 3)
        self.assertLessEqual(shared.byte_size, 32)
        self.assertEqual(shared.byte_size, sum(len(key[-1]) for key in shared._items))
        self.assertEqual(shared.byte_size, 16 * len(shared))

    def test_shared_cache_snapshots_mutable_results_and_does_not_keep_oversized_frames(self):
        shared = ExactFrameCache(max_bytes=4)
        key = ((1, 4), '|u1', b'1234')
        items = [[TEXT, .99]]
        shared.put(key, items)
        items[0][0] = 'modified'
        self.assertEqual(shared.get(key), ((TEXT, .99),))
        shared.put(((1, 5), '|u1', b'12345'), ((TEXT, .99),))
        self.assertEqual(len(shared), 1)
        self.assertEqual(shared.byte_size, 4)


if __name__ == '__main__':
    unittest.main()
