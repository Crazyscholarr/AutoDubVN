import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import benchmark_asr as benchmark


def cue(start, end, text):
    return SimpleNamespace(start=start, end=end, text=text)


class BenchmarkASRTests(unittest.TestCase):
    def test_auto_device_falls_back_when_cuda_probe_fails(self):
        torch = Mock()
        torch.cuda.is_available.return_value = True
        torch.zeros.side_effect = RuntimeError('CUDA driver unavailable')
        with patch.dict(sys.modules, {'torch': torch}):
            self.assertEqual(benchmark.cuda_monitor('auto'), (None, 'cpu'))
            with self.assertRaisesRegex(RuntimeError, 'explicitly requested'):
                benchmark.cuda_monitor('cuda')

    def test_monitor_error_is_reported_without_masking_inference_error(self):
        torch = Mock()
        torch.cuda.synchronize.side_effect = RuntimeError('CUDA device lost')
        report = {'error': 'original inference error'}
        self.assertIsNone(benchmark.read_cuda_diagnostic(torch, report, 'synchronize'))
        self.assertEqual(report['error'], 'original inference error')
        self.assertIn('CUDA device lost', report['telemetry_warnings'][0])

    def test_help_does_not_import_asr_or_torch(self):
        script = Path(benchmark.__file__).resolve()
        command = "import runpy,sys; path=sys.argv[1]; sys.argv=[path,'--help']; runpy.run_path(path,run_name='__main__')"
        # -S hides site-packages, proving --help does not require ML dependencies.
        result = subprocess.run([sys.executable, "-S", "-c", command, str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--duration", result.stdout)
        self.assertIn("--resume", result.stdout)

    def test_defaults_are_bounded_and_fresh(self):
        args = benchmark.parser().parse_args(["movie.mp4"])
        self.assertEqual(args.duration, 120.)
        self.assertIsNone(args.resume)
        self.assertFalse(args.visual_verify)
        with contextlib.redirect_stderr(io.StringIO()):
            for value in ("0", "-1", "nan", "inf"):
                with self.assertRaises(SystemExit):
                    benchmark.parser().parse_args(["movie.mp4", "--duration", value])

    def test_lexical_cer_does_not_claim_semantic_accuracy(self):
        result = benchmark.reference_metrics([cue(0, 1, "Ａ，世好!")], [cue(0, 1, "a世界")], 0, 1)
        self.assertEqual(result["edit_distance"], 1)
        self.assertAlmostEqual(result["cer"], 1 / 3)
        self.assertIn("does not score", result["scope"])
        self.assertIsNone(result["warning"])
        empty = benchmark.reference_metrics([cue(0, 1, "hello")], [], 0, 1)
        self.assertIsNone(empty["cer"])

    def test_reference_uses_source_offset_and_discloses_boundary_cues(self):
        result = benchmark.reference_metrics([cue(0, 1, "inside")],
            [cue(0, 1, "outside"), cue(9, 11, "inside"), cue(12, 14, "after")], 10, 2)
        self.assertEqual(result["reference_cues"], 1)
        self.assertEqual(result["boundary_reference_cues"], 1)
        self.assertEqual(result["cer"], 0)
        self.assertIn("outside the sampled audio", result["warning"])

    def test_timing_counts_union_not_double_covered_duration(self):
        result = benchmark.cue_metrics([cue(0, 2, "a"), cue(1, 3, "b"), cue(5, 4, "bad")], 4)
        self.assertEqual(result["count"], 3)
        self.assertEqual(result["invalid_clock_count"], 1)
        self.assertEqual(result["overlapping_adjacent_pairs"], 1)
        self.assertEqual(result["captioned_timeline_s"], 3)

    def test_only_explicit_matching_benchmark_can_resume(self):
        with tempfile.TemporaryDirectory() as parent:
            args = argparse.Namespace(resume=None, output_root=Path(parent))
            identity = dict(source="video.mp4", options=dict(duration=120))
            first = benchmark.prepare_workspace(args, identity)
            second = benchmark.prepare_workspace(args, identity)
            self.assertNotEqual(first, second)
            sentinel = first / "project.src.srt"
            sentinel.write_text("untouched", encoding="utf-8")
            args.resume = first
            self.assertEqual(benchmark.prepare_workspace(args, identity), first)
            with self.assertRaisesRegex(ValueError, "changed"):
                benchmark.prepare_workspace(args, dict(source="other.mp4"))
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "untouched")
            marker = first / "benchmark-input.json"
            saved = json.loads(marker.read_text(encoding="utf-8"))
            saved["marker"] = "not-a-benchmark"
            marker.write_text(json.dumps(saved), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not this benchmark"):
                benchmark.prepare_workspace(args, identity)

    def test_report_uses_isolated_audio_and_cpu_precision(self):
        from autodub.srt_utils import Segment

        with tempfile.TemporaryDirectory() as parent:
            source = Path(parent) / "movie.mp4"
            source.write_bytes(b"source remains unchanged")
            existing_subtitle = Path(parent) / "movie.src.srt"
            existing_subtitle.write_text("user subtitle", encoding="utf-8")

            def extract(_source, output, **kwargs):
                Path(output).write_bytes(b"isolated sample")
                return output

            args = benchmark.parser().parse_args([str(source), "--device", "cpu", "--backend", "paraformer", "--output-root", parent])
            with patch("autodub.video.extract.ensure_audio", side_effect=extract), \
                 patch("autodub.utils.ffprobe_duration", return_value=1.), \
                 patch("autodub.asr.transcribe", return_value=([Segment(1, 0, .8, "你好")], "zh")) as transcribe:
                report, status = benchmark.run_benchmark(args)
            self.assertEqual(status, 0)
            self.assertEqual(report["status"], "ok")
            self.assertEqual(report["duration_s"], 1.)
            self.assertEqual(report["rtf"], report["asr_elapsed_s"])
            self.assertEqual(transcribe.call_args.kwargs["device"], "cpu")
            self.assertEqual(transcribe.call_args.kwargs["compute_type"], "int8")
            self.assertNotEqual(Path(transcribe.call_args.args[0]).parent, source.parent)
            self.assertIsNone(report["peak_allocated_vram_bytes"])
            self.assertEqual(json.loads(Path(report["report_path"]).read_text(encoding="utf-8")), report)
            self.assertEqual(source.read_bytes(), b"source remains unchanged")
            self.assertEqual(existing_subtitle.read_text(encoding="utf-8"), "user subtitle")


if __name__ == "__main__":
    unittest.main()
