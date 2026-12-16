#!/usr/bin/env python3
"""Measure local ASR on a bounded clip without touching project artifacts.

Examples (run with the project's Python environment):
  python scripts/benchmark_asr.py movie.mp4 --duration 120 --device cuda
  python scripts/benchmark_asr.py movie.mp4 --reference checked-source.srt
  python scripts/benchmark_asr.py movie.mp4 --resume PATH_FROM_PREVIOUS_REPORT

Model load/download time is included in ASR elapsed time. A fresh transcript
cache is used unless --resume is explicit. A reference must be in the source
language and use the source media timeline, not the translated timeline.
"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
import sys
import tempfile
import time
import unicodedata
import uuid

ROOT = Path(__file__).resolve().parents[1]
MARKER = "autodub-asr-benchmark-v1"


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be finite and greater than zero")
    return number


def nonnegative_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("must be finite and nonnegative")
    return number


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("input", type=Path, help="Local video or audio file")
    p.add_argument("--start", type=nonnegative_seconds, default=0., help="Source offset in seconds")
    p.add_argument("--duration", type=positive_seconds, default=120., help="Maximum sampled seconds (default: 120)")
    p.add_argument("--backend", choices=("dialogue", "faster-whisper", "paraformer", "sensevoice"), default="dialogue")
    p.add_argument("--dialogue-model", choices=("qwen3", "paraformer"), default="qwen3")
    p.add_argument("--model-size", default="large-v3", help="Whisper model / dialogue alternate model")
    p.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    p.add_argument("--compute-type", default="auto", help="Whisper precision (auto: float16 on CUDA, int8 on CPU); dialogue chooses its own precision")
    p.add_argument("--batch-size", type=positive_int, default=8)
    p.add_argument("--dialogue-batch-size", type=int, choices=(1,2,3,4), default=4,
                   help="Qwen3 GPU transcription windows per batch; word alignment stays serial (default: 4)")
    p.add_argument("--beam-size", type=positive_int, default=5)
    p.add_argument("--language", default="zh", help="Source language code, or auto")
    p.add_argument("--visual-verify", action=argparse.BooleanOptionalAction, default=False, help="Enable OCR corroboration on video")
    p.add_argument("--include-singing", action="store_true")
    p.add_argument("--loudnorm", action=argparse.BooleanOptionalAction, default=True)
    p.add_argument("--reference", type=Path, help="Optional manually checked source SRT, using original media times")
    scratch = p.add_mutually_exclusive_group()
    scratch.add_argument("--output-root", type=Path, help="Create a NEW benchmark directory here (default: OS temp)")
    scratch.add_argument("--resume", type=Path, metavar="BENCHMARK_DIR", help="Explicitly reuse only this benchmark's audio/checkpoints")
    return p


def lexical_text(text):
    """Casefolded NFKC letters/digits, retaining accents but ignoring punctuation."""
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def edit_distance(left, right):
    # Linear memory; clips default to two minutes rather than entire movies.
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b)))
        previous = current
    return previous[-1]


def reference_metrics(hypothesis, reference, start, duration):
    """Lexical comparison only; boundary words cannot be inferred from an SRT."""
    end = start + duration
    selected = [s for s in reference if s.end > start and s.start < end]
    boundary = [s for s in selected if s.start < start or s.end > end]
    truth = lexical_text("".join(s.text for s in selected))
    heard = lexical_text("".join(s.text for s in hypothesis))
    distance = edit_distance(truth, heard) if truth else None
    return dict(
        metric="lexical_character_error_rate", reference_characters=len(truth),
        hypothesis_characters=len(heard), edit_distance=distance,
        cer=(distance / len(truth)) if truth else None,
        reference_cues=len(selected), boundary_reference_cues=len(boundary),
        normalization="Unicode NFKC + casefold; retain letters/digits; remove whitespace/punctuation",
        scope="Concatenated text only; does not score timing, translation or semantic correctness. CER may exceed 1.",
        boundary_policy="Include full text of every reference cue overlapping the sampled source interval.",
        warning=("Boundary reference cues may contain words outside the sampled audio. Choose subtitle-aligned clip boundaries for a fair comparison."
                 if boundary else ("Reference contains no lexical characters in this interval." if not truth else None)),
    )


def cue_metrics(segments, duration):
    valid = [s for s in segments if math.isfinite(s.start) and math.isfinite(s.end) and 0 <= s.start < s.end <= duration + .1]
    lengths = [s.end - s.start for s in valid]
    ordered = sorted(valid, key=lambda s: (s.start, s.end))
    merged = []
    for seg in ordered:
        if merged and seg.start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], seg.end)
        else:
            merged.append([seg.start, seg.end])
    return dict(
        count=len(segments), invalid_clock_count=len(segments) - len(valid),
        overlapping_adjacent_pairs=sum(b.start < a.end - .001 for a, b in zip(ordered, ordered[1:])),
        duration_min_s=min(lengths) if lengths else None,
        duration_median_s=statistics.median(lengths) if lengths else None,
        duration_max_s=max(lengths) if lengths else None,
        captioned_timeline_s=sum(b - a for a, b in merged),
        note="Captioned timeline is not a speech coverage or accuracy measurement.",
    )


def prepare_workspace(args, identity):
    if args.resume:
        folder = args.resume.expanduser().resolve()
        marker = folder / "benchmark-input.json"
        saved = json.loads(marker.read_text(encoding="utf-8"))
        if saved.get("marker") != MARKER or saved.get("identity") != identity:
            raise ValueError("Resume directory is not this benchmark, or input/options changed. Start a new benchmark.")
        return folder
    parent = args.output_root.expanduser().resolve() if args.output_root else None
    if parent:
        parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="autodub-asr-benchmark-", dir=parent))
    (folder / "benchmark-input.json").write_text(json.dumps(dict(marker=MARKER, identity=identity), ensure_ascii=False, indent=2), encoding="utf-8")
    return folder


def cuda_monitor(requested):
    """PyTorch accounting excludes non-PyTorch allocations (e.g. CTranslate2)."""
    if requested == "cpu":
        return None, "cpu"
    import torch
    if not torch.cuda.is_available():
        if requested == "cuda":
            raise RuntimeError("CUDA was explicitly requested but PyTorch cannot use it.")
        return None, "cpu"
    try:
        torch.zeros(1, device="cuda").add_(1).cpu()
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
    except Exception as exc:
        if requested == "cuda":
            raise RuntimeError(f"CUDA was explicitly requested but its runtime probe failed: {exc}") from exc
        return None, "cpu"
    return torch, "cuda"


def read_cuda_diagnostic(torch, report, operation, *args):
    """Failed device telemetry must not mask the inference error/report."""
    try:
        return getattr(torch.cuda, operation)(*args)
    except Exception as exc:
        report.setdefault("telemetry_warnings", []).append(f"{operation}: {type(exc).__name__}: {exc}")
        return None


def run_benchmark(args):
    source = args.input.expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError("Input must be a local file")
    reference = args.reference.expanduser().resolve(strict=True) if args.reference else None
    stat = source.stat()
    options = {k: v for k, v in vars(args).items() if k not in {"input", "reference", "resume", "output_root"}}
    identity = dict(source=str(source), size=stat.st_size, mtime_ns=stat.st_mtime_ns, options=options)
    folder = prepare_workspace(args, identity)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    report_path = folder / f"result-{run_id}.json"
    report = dict(schema=MARKER, input=str(source), benchmark_dir=str(folder), report_path=str(report_path),
                  options=options, cache_mode="resume" if args.resume else "fresh_transcript_cache",
                  status="error", duration_s=None, elapsed_s=None, asr_elapsed_s=None, rtf=None, cues=None,
                  requested_device=args.device, effective_device=None,
                  peak_allocated_vram_bytes=None, peak_reserved_vram_bytes=None,
                  vram_scope="PyTorch allocator only. Does not include CTranslate2, driver or other process allocations.",
                  timing_scope="ASR includes model load and any first-use downloads. RTF = ASR elapsed / sampled audio duration.")
    torch = None
    asr_started = None
    started = time.perf_counter()
    code = 1
    segments = []
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    # Keep stdout machine-readable even when model libraries print progress.
    with redirect_stdout(sys.stderr):
        try:
            from autodub import asr
            from autodub.srt_utils import load_srt_file, save_srt_file
            from autodub.utils import ffprobe_duration
            from autodub.video.extract import ensure_audio
            from autodub.asr.screen_pack import CaptionReviewRequired

            extract_started = time.perf_counter()
            audio = ensure_audio(str(source), str(folder / "sample.wav"),
                                 trim_start=args.start, trim_duration=args.duration,
                                 loudnorm=args.loudnorm, reuse_existing=bool(args.resume))
            duration = ffprobe_duration(audio)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Sample contains no audio; check --start and --duration")
            report.update(duration_s=duration, extraction_elapsed_s=time.perf_counter() - extract_started, audio_path=audio)
            torch, selected = cuda_monitor(args.device)
            report["selected_device"] = selected
            if torch:
                report["gpu_name"] = torch.cuda.get_device_name()
            asr_started = time.perf_counter()
            try:
                segments, language = asr.transcribe(
                    audio, backend=args.backend, language=args.language, device=selected,
                    model_size=args.model_size,
                    compute_type=("float16" if selected == "cuda" else "int8") if args.compute_type == "auto" else args.compute_type,
                    batch_size=args.batch_size,
                    beam_size=args.beam_size, dialogue_model=args.dialogue_model,
                    dialogue_batch_size=args.dialogue_batch_size,
                    visual_verify=args.visual_verify, video_path=str(source) if args.visual_verify else None,
                    video_offset=args.start, include_singing=args.include_singing)
                report.update(status="ok", detected_language=language)
                code = 0
            except CaptionReviewRequired as exc:
                report.update(status="review_required", error=str(exc), review_dir=getattr(exc, "review_dir", None))
                review = Path(exc.review_dir) / "packed.needs-review.srt"
                segments = load_srt_file(str(review)) if review.is_file() else []
                code = 2
            finally:
                if torch:
                    read_cuda_diagnostic(torch, report, "synchronize")
                report["asr_elapsed_s"] = time.perf_counter() - asr_started
                report["rtf"] = report["asr_elapsed_s"] / duration
                # The dialogue backend records CPU fallback in its report.
                if args.backend == "dialogue":
                    from autodub.asr.dialogue import LAST_REPORT
                    engine_report = LAST_REPORT.get() or {}
                    report["effective_device"] = engine_report.get("device", report["effective_device"])
                    report["checkpoint_dir"] = engine_report.get("checkpoint_dir")
                    report["stage_times"] = engine_report.get("stage_times")
                    report["cache_hits"] = engine_report.get("cache_hits")
                    report["fresh_audio_s"] = engine_report.get("fresh_audio_s")
                elif args.backend == "faster-whisper":
                    from autodub.asr.whisper import LAST_TELEMETRY
                    telemetry = LAST_TELEMETRY.get() or {}
                    report["whisper_telemetry"] = telemetry
                    report["effective_device"] = telemetry.get("effective_device", report["effective_device"])
            output_srt = folder / f"transcript-{run_id}.srt"
            save_srt_file(str(output_srt), segments)
            report.update(cues=cue_metrics(segments, duration), transcript_path=str(output_srt))
            if reference:
                report["reference"] = dict(path=str(reference), **reference_metrics(segments, load_srt_file(str(reference)), args.start, duration))
        except Exception as exc:
            report.update(status="error", error=f"{type(exc).__name__}: {exc}")
            code = 1
        finally:
            if torch:
                report["peak_allocated_vram_bytes"] = read_cuda_diagnostic(torch, report, "max_memory_allocated")
                report["peak_reserved_vram_bytes"] = read_cuda_diagnostic(torch, report, "max_memory_reserved")
            report["elapsed_s"] = time.perf_counter() - started
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    return report, code


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        report, code = run_benchmark(args)
    except (OSError, ValueError) as exc:
        report, code = dict(status="error", error=f"{type(exc).__name__}: {exc}"), 1
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
