import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autodub.asr import pipeline
from autodub.asr.common import reset_caption_options


class RuntimeConfigurationTests(unittest.TestCase):
    def tearDown(self):
        reset_caption_options()

    def test_auto_device_preserves_requested_cuda_quantization(self):
        with patch('autodub.asr.audio_events.choose_device', return_value='cuda'), \
                patch.object(pipeline, 'ffprobe_duration', return_value=1), \
                patch.object(pipeline, '_dispatch', side_effect=InterruptedError) as decode:
            with self.assertRaises(InterruptedError):
                pipeline.transcribe('fixture.wav', backend='faster-whisper',
                                    device='auto', compute_type='int8_float16')
            self.assertEqual(decode.call_args.args[4:6], ('cuda', 'int8_float16'))

    def test_auto_device_uses_cpu_compatible_precision(self):
        with patch('autodub.asr.audio_events.choose_device', return_value='cpu'), \
                patch.object(pipeline, 'ffprobe_duration', return_value=1), \
                patch.object(pipeline, '_dispatch', side_effect=InterruptedError) as decode:
            with self.assertRaises(InterruptedError):
                pipeline.transcribe('fixture.wav', backend='faster-whisper',
                                    device='auto', compute_type='int8_float16')
            self.assertEqual(decode.call_args.args[4:6], ('cpu', 'int8'))

    def test_gui_passes_beam_and_keeps_hallucination_filter(self):
        from autodub.server.pipeline import _asr_transcribe_kwargs
        options = _asr_transcribe_kwargs({'beam_size': 3})
        self.assertEqual(options['beam_size'], 3)
        self.assertIs(options['filter_hallucinations'], True)


class AudioExtractionTests(unittest.TestCase):
    def test_one_pass_meter_and_antiphase_recovery(self):
        import shutil
        import numpy as np
        import soundfile as sf
        from autodub.video import extract
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            self.skipTest('FFmpeg and FFprobe required')
        samples = (.2 * np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)).astype('float32')
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder)/'source.wav', Path(folder)/'audio.wav'
            for opposite, loudnorm in ((False, False), (True, False), (False, True), (True, True)):
                sf.write(source, np.stack([samples, -samples if opposite else samples], axis=1), 16000)
                with patch.object(extract, 'run', wraps=extract.run) as run:
                    extract.extract_audio(str(source), str(output), loudnorm=loudnorm)
                result, sr = sf.read(output)
                self.assertEqual(sr, 16000)
                self.assertEqual(result.ndim, 1)
                self.assertGreater(float(np.sqrt(np.mean(result ** 2))), .1)
                commands = [call.args[0] for call in run.call_args_list]
                # A separate volumedetect pass used to read the entire file again.
                self.assertFalse(any('-f' in cmd and 'null' in cmd for cmd in commands))
                encodes = [cmd for cmd in commands if cmd[0] == 'ffmpeg']
                self.assertEqual(len(encodes), 2 if opposite else 1)


if __name__ == '__main__':
    unittest.main()
