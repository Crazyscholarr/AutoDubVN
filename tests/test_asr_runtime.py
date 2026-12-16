import unittest
import weakref
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from autodub.asr.audio_events import AudioEvents
from autodub.asr.common import _MODEL_CACHE
from autodub.asr.qwen import QwenRecognizer, _audio_input, trim_cuda_cache
from autodub.asr import whisper


class FakeOOM(RuntimeError):
    pass


class AudioBatchTests(unittest.TestCase):
    def classifier(self, device='cuda'):
        classifier = AudioEvents.__new__(AudioEvents)
        classifier.device = device
        classifier.model = SimpleNamespace(config=SimpleNamespace(
            id2label={0: 'Speech', 1: 'Music', 2: 'Singing'}))
        classifier.torch = SimpleNamespace(cuda=SimpleNamespace(
            OutOfMemoryError=FakeOOM, empty_cache=Mock()))
        return classifier

    def test_batch_preserves_order_scores_and_silent_boundaries(self):
        classifier = self.classifier()
        # Silent windows do not occupy a GPU batch but retain their own clocks.
        samples = np.repeat(np.array([.1, 0, .2, .3, .4, .5], dtype='float32'), 64_000)
        calls = []

        def score(batch):
            calls.append(len(batch))
            return [[float(audio[0]), .6, .1] for audio in batch]

        classifier._scores = score
        rows = classifier.scan(samples, start=7)
        self.assertEqual(calls, [4, 1])
        self.assertEqual([(r['start'], r['end']) for r in rows],
                         [(7+i*4, 11+i*4) for i in range(6)])
        self.assertTrue(rows[1]['silence'])
        np.testing.assert_allclose([r['speech'] for r in rows], [.1, 0, .2, .3, .4, .5])

    def test_oom_retries_exact_rows_after_failed_tensors_are_released(self):
        classifier = self.classifier()
        samples = np.repeat(np.array([.1, .2, .3, .4, .5], dtype='float32'), 64_000)
        calls, allocations = [], []

        class Allocation:
            pass

        def score(batch):
            calls.append([round(float(a[0]), 1) for a in batch])
            if len(batch) > 2:
                allocation = Allocation()
                allocations.append(weakref.ref(allocation))
                raise FakeOOM('out of memory')
            return [[float(a[0]), .6, .1] for a in batch]

        classifier._scores = score
        classifier.torch.cuda.empty_cache.side_effect = lambda: self.assertIsNone(allocations[-1]())
        rows = classifier.scan(samples)
        self.assertEqual(calls, [[.1, .2, .3, .4], [.1, .2], [.3, .4], [.5]])
        np.testing.assert_allclose([r['speech'] for r in rows], [.1, .2, .3, .4, .5])
        classifier.torch.cuda.empty_cache.assert_called_once()

    def test_singleton_oom_and_cancel_propagate(self):
        classifier = self.classifier('cpu')
        for error in (FakeOOM('out of memory'), InterruptedError('cancelled')):
            classifier._scores = Mock(side_effect=error)
            with self.assertRaises(type(error)):
                classifier.scan(np.ones(64_000, dtype='float32'))
            classifier._scores.assert_called_once()

    def test_invalid_steps_and_incomplete_batches_are_rejected(self):
        classifier = self.classifier()
        for step in (0, -1, float('nan'), .000001):
            with self.assertRaises(ValueError):
                classifier.scan(np.ones(64_000), step=step)
        classifier._scores = Mock(return_value=[])
        with self.assertRaisesRegex(ValueError, 'incomplete batch'):
            classifier.scan(np.ones(64_000))


class QwenMemoryTests(unittest.TestCase):
    def test_array_input_is_not_stringified(self):
        audio = np.ones(16_000, dtype='float32')
        self.assertIs(_audio_input(audio), audio)
        self.assertEqual(_audio_input(Path('clip.wav')), 'clip.wav')

    def test_allocator_stays_warm_without_memory_pressure(self):
        cuda = SimpleNamespace(is_available=lambda: True,
            mem_get_info=Mock(return_value=(4*1024**3, 12*1024**3)), empty_cache=Mock())
        trim_cuda_cache(SimpleNamespace(cuda=cuda))
        cuda.empty_cache.assert_not_called()
        cuda.mem_get_info.return_value = (512*1024**2, 12*1024**3)
        trim_cuda_cache(SimpleNamespace(cuda=cuda))
        cuda.empty_cache.assert_called_once()

    def test_primary_restores_both_models_after_cancellation(self):
        recognizer = QwenRecognizer.__new__(QwenRecognizer)
        device = SimpleNamespace(type='cuda')
        recognizer.model = SimpleNamespace(device=device, to=Mock())
        recognizer.aligner = SimpleNamespace(to=Mock())
        recognizer.torch = SimpleNamespace(cuda=SimpleNamespace(empty_cache=Mock()))
        with self.assertRaises(InterruptedError):
            with recognizer.suspend_gpu():
                recognizer.model.to.assert_called_once_with('cpu')
                recognizer.aligner.to.assert_called_once_with('cpu')
                raise InterruptedError('cancelled')
        self.assertEqual(recognizer.model.to.call_args_list[-1].args, (device,))
        self.assertEqual(recognizer.aligner.to.call_args_list[-1].args, (device,))


class AlternateDecoderTests(unittest.TestCase):
    def setUp(self):
        self.gpu_key = ('fw', 'large-v3', 'cuda', 'float16')
        self.previous = _MODEL_CACHE.pop(self.gpu_key, None)
        self.free = 5*1024**3  # Qwen resident leaves too little room: yield the GPU

    def tearDown(self):
        _MODEL_CACHE.pop(self.gpu_key, None)
        if self.previous is not None:
            _MODEL_CACHE[self.gpu_key] = self.previous

    def run_alternate(self, decode):
        order = []

        @contextmanager
        def suspend():
            order.append('suspend')
            try:
                yield
            finally:
                self.assertNotIn(self.gpu_key, _MODEL_CACHE)
                order.append('restore')

        def call(*args):
            if args[3] == 'cuda':
                self.assertEqual(order, ['suspend'])
                _MODEL_CACHE[self.gpu_key] = object()
            else:
                self.assertEqual(order, ['suspend', 'restore'])
            return decode(*args)

        with patch('torch.cuda.is_available', return_value=True), \
                patch('torch.cuda.mem_get_info', return_value=(self.free, 12*1024**3)), \
                patch('torch.cuda.empty_cache'), \
                patch.object(whisper, '_asr_faster_whisper', side_effect=call):
            return whisper.dialogue_alternate('clip.wav', 'zh', 'large-v3', 'cuda', 5,
                primary=SimpleNamespace(suspend_gpu=suspend))

    def test_3060_uses_same_large_model_fp16_and_releases_it_before_restore(self):
        decode = Mock(return_value=(['captions'], 'zh'))
        self.assertEqual(self.run_alternate(decode), (['captions'], 'zh'))
        self.assertEqual(decode.call_args.args[2:6], ('large-v3', 'cuda', 'float16', 5))

    def test_gpu_failure_restores_primary_then_falls_back_to_same_model_cpu(self):
        decode = Mock(side_effect=[RuntimeError('CUDA out of memory'), (['captions'], 'zh')])
        self.assertEqual(self.run_alternate(decode), (['captions'], 'zh'))
        self.assertEqual(decode.call_args_list[1].args[2:6], ('large-v3', 'cpu', 'int8', 5))

    def test_cancellation_and_non_cuda_failure_do_not_trigger_cpu_retry(self):
        for error in (InterruptedError('cancelled'), RuntimeError('invalid audio')):
            decode = Mock(side_effect=error)
            with self.assertRaises(type(error)):
                self.run_alternate(decode)
            decode.assert_called_once()

    def test_ample_vram_keeps_alternate_resident_without_suspending_qwen(self):
        self.free = 7*1024**3
        loads = []

        def call(*args):
            loads.append(args[3])
            _MODEL_CACHE[self.gpu_key] = object()
            return (['captions'], 'zh')
        suspend = Mock(side_effect=AssertionError('must not suspend Qwen'))
        with patch('torch.cuda.is_available', return_value=True), \
                patch('torch.cuda.mem_get_info', return_value=(self.free, 12*1024**3)), \
                patch.object(whisper, '_asr_faster_whisper', side_effect=call):
            for _ in range(3):
                self.assertEqual(whisper.dialogue_alternate('clip.wav', 'zh', 'large-v3', 'cuda', 5,
                    primary=SimpleNamespace(suspend_gpu=suspend)), (['captions'], 'zh'))
        suspend.assert_not_called()
        self.assertEqual(loads, ['cuda'] * 3)
        self.assertIn(self.gpu_key, _MODEL_CACHE)


if __name__ == '__main__':
    unittest.main()
