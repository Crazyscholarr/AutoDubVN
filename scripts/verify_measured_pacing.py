"""Verify media clocks, placements and decoded speech in exported movie samples.

Waveform checks prove placement/completeness relative to reference TTS clips,
not pronunciation quality or a listening review.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import math
import random
import re
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
RATE = 16000
SPEED_LIMIT = 1.25
SEED = 20261005


def decode_audio(path, start=0.0, duration=None, af=None):
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.6f}"]
    cmd += ["-i", str(path)]
    if duration is not None:
        cmd += ["-t", f"{duration:.6f}"]
    cmd += ["-map", "0:a:0", "-vn"]
    if af:
        cmd += ["-af", str(af)]
    cmd += ["-ac", "1", "-ar", str(RATE),
            "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"]
    result = subprocess.run(cmd, capture_output=True, check=True)
    audio = np.frombuffer(result.stdout, dtype="<f4").astype(np.float64)
    if not audio.size or not np.isfinite(audio).all():
        raise ValueError(f"Empty/nonfinite decoded audio: {path}")
    if duration is not None:
        # A missing end is silence, not grounds to shorten the comparison.
        wanted = round(duration * RATE)
        audio = np.pad(audio[:wanted], (0, max(0, wanted - audio.size)))
    return audio


def decoded_audio_digest(path):
    """Hash every native float sample, without retaining a film in memory."""
    result = subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error',
        '-i', str(path), '-map', '0:a:0', '-vn', '-c:a', 'pcm_f32le',
        '-f', 'hash', '-hash', 'sha256', 'pipe:1'], capture_output=True, check=True, timeout=3600)
    match = re.fullmatch(rb'SHA256=([0-9a-f]{64})\s*', result.stdout)
    if not match:
        raise ValueError('Invalid complete decoded audio digest')
    return match.group(1).decode('ascii')


def exported_loudness_evidence(output, master):
    """Reuse a measured peak only after proving all decoded samples match.

    Clock and format must match too: sample equality alone does not certify
    timestamp edits or a changed sample rate. Otherwise measure the export.
    """
    from autodub.tts.mastering import analyse_loudness
    evidence = dict(method='measured_export', complete_samples_identical=False)
    try:
        reference = master['audio']
        before, after = probe(reference), probe(output)
        a = next(s for s in before['streams'] if s['codec_type'] == 'audio')
        b = next(s for s in after['streams'] if s['codec_type'] == 'audio')
        same_format = all(a.get(k) == b.get(k) for k in ('sample_rate', 'channels', 'channel_layout'))
        ac, bc = stream_clock(a, before), stream_clock(b, after)
        rate = int(a['sample_rate'])
        same_clock = all(abs(ac[k]-bc[k]) <= 1/rate for k in ('start', 'end', 'duration'))
        stats = master['final_loudness']
        valid_stats = all(math.isfinite(float(stats[k])) for k in ('input_i', 'input_tp'))
        if same_format and same_clock and valid_stats:
            reference_digest, output_digest = decoded_audio_digest(reference), decoded_audio_digest(output)
            if reference_digest == output_digest:
                return dict(stats), dict(method='complete_decoded_sample_identity',
                    complete_samples_identical=True, sha256=output_digest, reference=str(reference))
    except (OSError, ValueError, TypeError, KeyError, StopIteration, subprocess.SubprocessError):
        pass
    return analyse_loudness(output), evidence


def prepare_locked_background(source, duration, cache_dir, source_start=0.0):
    """Normalize the complete original clock exactly as the production mixer.

    Seeking the raw original first cannot reproduce aresample's distributed
    compensation over a long movie. Cache a lossless full-clock reference and
    seek that file for subtraction, using source stat and duration as identity.
    """
    from autodub.video.common import audio_duration_lock_chain
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('Background duration must be finite and positive')
    source, cache_dir = Path(source).resolve(), Path(cache_dir).resolve()
    stat = source.stat()
    identity = dict(version=1, source=str(source), source_size=stat.st_size,
                    source_mtime_ns=stat.st_mtime_ns, duration=float(duration),
                    source_start=float(source_start), rate=48000, channels=2,
                    recipe='full-aresample-async1-firstpts0-pad-trim-reset-flac24')
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f'pacing_background_locked_{key}.flac'
    sidecar = path.with_suffix('.flac.json')
    if path.is_file() and sidecar.is_file():
        try:
            saved = json.loads(sidecar.read_text(encoding='utf-8'))
            cached_stat = path.stat()
            if (saved['identity'] == identity and saved['size'] == cached_stat.st_size
                    and saved['mtime_ns'] == cached_stat.st_mtime_ns
                    and abs(float(probe(path)['format']['duration']) - duration) < .005):
                return path
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
            pass
    temporary = cache_dir / f'{path.stem}.{uuid.uuid4().hex[:12]}.partial.flac'
    try:
        cmd = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y']
        if source_start > 0:
            cmd += ['-ss', f'{source_start:.6f}']
        cmd += ['-i', str(source), '-map', '0:a:0', '-vn', '-af', audio_duration_lock_chain(duration),
                '-ar', '48000', '-ac', '2', '-c:a', 'flac', '-sample_fmt', 's32', str(temporary)]
        subprocess.run(cmd, capture_output=True, check=True)
        measured = float(probe(temporary)['format']['duration'])
        if abs(measured - duration) >= .005:
            raise ValueError('Locked background reference duration differs')
        temporary.replace(path)
        cached_stat = path.stat()
        sidecar.write_text(json.dumps(dict(identity=identity, size=cached_stat.st_size,
            mtime_ns=cached_stat.st_mtime_ns, duration=measured), indent=2), encoding='utf-8')
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _correlations(reference, observed):
    """Pearson correlation for every complete reference-sized observed window."""
    reference = reference - reference.mean()
    size = reference.size
    fft_size = 1 << (observed.size + size - 2).bit_length()
    product = np.fft.irfft(np.fft.rfft(observed, fft_size) *
                          np.fft.rfft(reference[::-1], fft_size), fft_size)
    numerator = product[size - 1:observed.size]
    sums = np.r_[0.0, np.cumsum(observed)]
    squares = np.r_[0.0, np.cumsum(observed * observed)]
    variance = squares[size:] - squares[:-size] - (sums[size:] - sums[:-size]) ** 2 / size
    denominator = np.sqrt(np.maximum(variance, 0) * np.dot(reference, reference))
    return np.divide(numerator, denominator, out=np.zeros_like(numerator),
                     where=denominator > 1e-15)


def _local_match(reference, observed):
    centered = reference - reference.mean()
    power = np.dot(centered, centered)
    if power <= 1e-14:
        return 0.0, 0.0
    other = observed - observed.mean()
    gain = float(np.dot(centered, other) / power)
    denominator = math.sqrt(power * max(float(np.dot(other, other)), 0))
    corr = float(np.dot(centered, other) / denominator) if denominator > 1e-14 else 0.0
    return corr, gain


def compare_waveform(reference, observed, expected_offset, *, rate=RATE,
                     background=None, background_gain=0.0, expected_gain=1.0):
    """Locate speech and independently check its final 160 ms of active frames.

    Subtract the renderer's configured original-audio contribution first. The
    activity threshold is relative and lower than silencedetect's -45 dB so a
    quiet syllable is not mistaken for an expendable silent tail.
    """
    reference = np.asarray(reference, dtype=np.float64)
    observed = np.asarray(observed, dtype=np.float64)
    failures = []
    if (reference.size < round(.02 * rate) or not np.isfinite(reference).all()
            or not np.isfinite(observed).all()):
        return dict(passed=False, failures=["Invalid/empty waveform"])
    if observed.size < reference.size:
        observed = np.pad(observed, (0, reference.size - observed.size))
    if background is not None:
        background = np.asarray(background, dtype=np.float64)
        background = np.pad(background[:observed.size], (0, max(0, observed.size - background.size)))
        observed = observed - background_gain * background
    block = max(1, round(.02 * rate))
    frame_rms = np.array([np.sqrt(np.mean(reference[i:i + block] ** 2))
                          for i in range(0, reference.size, block)])
    threshold = max(1e-5, min(.001, float(frame_rms.max()) * .02))
    active = np.flatnonzero(frame_rms > threshold)
    if not active.size or np.sqrt(np.mean(reference * reference)) < 1e-5:
        return dict(passed=False, failures=["Reference clip contains no measurable speech"])
    correlation = _correlations(reference, observed)
    expected = round(expected_offset * rate)
    radius = round(.35 * rate)
    lower, upper = max(0, expected - radius), min(correlation.size, expected + radius + 1)
    if lower >= upper:
        return dict(passed=False, failures=["Reference interval outside decoded window"])
    position = lower + int(np.argmax(correlation[lower:upper]))
    match = observed[position:position + reference.size]
    clip_corr, gain = _local_match(reference, match)
    if expected_gain is None:
        # Loudnorm's dynamic gain is local to this utterance. Estimate its
        # level only after alignment, using energy (independent of phase).
        # Correlation, timing and the active-tail checks remain mandatory.
        expected_gain = float(np.sqrt(np.dot(match, match) / max(np.dot(reference, reference), 1e-14)))
        if not math.isfinite(expected_gain) or expected_gain <= 1e-5:
            return dict(passed=False, failures=['Normalized speech has no measurable gain'])
    shift = (position - expected) / rate
    active_end = min(reference.size, (int(active[-1]) + 1) * block)
    active_start = max(int(active[0]) * block, active_end - round(.16 * rate))
    tail_corr, tail_gain = _local_match(reference[active_start:active_end], match[active_start:active_end])
    tail_frames = []
    for frame in active:
        a, b = int(frame) * block, min(reference.size, (int(frame) + 1) * block)
        if b <= active_start:
            continue
        corr, local_gain = _local_match(reference[a:b], match[a:b])
        tail_frames.append(dict(start_sec=a / rate, end_sec=b / rate,
                                correlation=corr, gain=local_gain,
                                # AAC/background noise can lower correlation in
                                # quiet consonants despite a positive voice gain.
                                present=corr >= .5 or local_gain >= expected_gain * .35))
    missing_tail_sec = sum(frame['end_sec'] - frame['start_sec']
                           for frame in tail_frames if not frame['present'])
    if clip_corr < .85:
        failures.append("Speech waveform correlation < .85")
    if abs(shift) >= .1:
        failures.append("Decoded speech timing shift >= .1s")
    if not expected_gain * .5 <= gain <= expected_gain * 1.5:
        failures.append("Missing speech or unexpected speech gain")
    if tail_corr < .7 or tail_gain < expected_gain * .4 or missing_tail_sec >= .035:
        failures.append("Speech tail missing/changed")
    return dict(passed=not failures, failures=failures, correlation=clip_corr, shift_sec=shift,
                gain=gain, expected_gain=expected_gain, tail_correlation=tail_corr, tail_gain=tail_gain,
                tail_start_sec=active_start / rate, tail_end_sec=active_end / rate,
                reference_active_sec=active.size * block / rate, tail_frames=tail_frames,
                missing_active_tail_sec=missing_tail_sec)


def silence_summary(stderr, duration):
    intervals, opened = [], None
    for match in re.finditer(r"silence_(start|end):\s*([+-]?[\d.]+)", stderr):
        kind, value = match.group(1), float(match.group(2))
        if kind == "start":
            opened = max(0.0, value)
        else:
            intervals.append([0.0 if opened is None else opened, min(duration, value)])
            opened = None
    if opened is not None:
        intervals.append([opened, duration])
    intervals = [[a, b] for a, b in intervals if b > a]
    total = sum(b - a for a, b in intervals)
    return dict(noise_db=-45, minimum_silence_sec=.05, intervals=intervals, events=len(intervals),
                silence_sec=total, nonsilent_sec=max(0.0, duration - total),
                silence_fraction=total / duration if duration > 0 else None,
                longest_silence_sec=max((b - a for a, b in intervals), default=0),
                leading_silence_sec=intervals[0][1] if intervals and intervals[0][0] <= .005 else 0,
                trailing_silence_sec=duration - intervals[-1][0]
                if intervals and intervals[-1][1] >= duration - .005 else 0)


def run_silencedetect(path, duration, log_path):
    result = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path),
        "-map", "0:a:0", "-vn", "-af", "silencedetect=noise=-45dB:d=0.05", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", check=True)
    log_path.write_text(result.stderr, encoding="utf-8")
    return silence_summary(result.stderr, duration)


def silent_placements(units, silence):
    """Report whole expected clips inside sustained silence, allowing edge noise.

    Two or more clips hidden by >=1s silence is an independent failure. A single
    quiet syllable, short pause, or mixed original audio is not treated as proof
    of missing Vietnamese speech.
    """
    return [u['index'] for u in units if u['duration'] >= .2 and any(
        b - a >= 1 and a <= u['start'] + .02 and b >= u['end'] - .02
        for a, b in silence['intervals'])]


def prior_coverage(units, original):
    wanted_groups = [set(c["cue_ids"]) for c in original["clips"]]
    wanted = set().union(*wanted_groups) if wanted_groups else set()
    observed = set().union(*(set(u["cue_ids"]) for u in units)) if units else set()
    targets = {i for i, u in enumerate(units) if set(u["cue_ids"]) & wanted}
    return targets, dict(groups_expected=len(wanted_groups),
        groups_covered=sum(group <= observed for group in wanted_groups),
        cue_ids_expected=len(wanted), cue_ids_covered=len(wanted & observed),
        missing_cue_ids=sorted(wanted - observed), matched_current_groups=len(targets))


def mixer_boundary_targets(units, chunk_seconds=120.0):
    """Include speech crossing mixer windows; exact endpoint contact is safe."""
    if not math.isfinite(chunk_seconds) or chunk_seconds <= 0:
        raise ValueError('Mixer chunk duration must be finite and positive')
    return {i for i, u in enumerate(units) if
            math.floor(u['start'] / chunk_seconds) !=
            math.floor((u['end'] - 1e-9) / chunk_seconds)}


def probe(path):
    result = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                            capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(result.stdout)


def stream_clock(stream, data):
    duration = float(stream.get("duration") or data["format"]["duration"])
    start = float(stream.get("start_time") or 0)
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(start):
        raise ValueError("Nonfinite/invalid media clock")
    return dict(start=start, duration=duration, end=start + duration)


def extra_cue_targets(units, cue_ids):
    requested=set(cue_ids)
    found=set()
    targets=set()
    for i,u in enumerate(units):
        overlap=requested.intersection(u['cue_ids'])
        if overlap:targets.add(i);found.update(overlap)
    return targets,sorted(requested-found)


def select_random_sample_ids(unit_count, targets, requested_samples=15, seed=SEED):
    """Pick seeded random unit indices outside targets; short clips cover 100% of remaining units."""
    random_pool = sorted(set(range(unit_count)) - set(targets))
    target_count = min(len(random_pool), max(15, int(requested_samples)))
    return random.Random(seed).sample(random_pool, target_count), len(random_pool)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video-id", default="BV1P7Hk67EF8")
    parser.add_argument("--initial-report", default=str(ROOT / "_tmp/measured-pacing-initial-71.json"))
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument('--require-mastering',action='store_true')
    parser.add_argument('--folder')
    parser.add_argument('--source')
    parser.add_argument('--output')
    parser.add_argument('--extra-cue-id',type=int,action='append',default=[])
    parser.add_argument("--expected-duration", type=float, default=5374.156)
    parser.add_argument("--expected-prior-groups", type=int, default=71)
    parser.add_argument("--mixer-chunk-seconds", type=float, default=120.0)
    parser.add_argument("--dub", help="Actual isolated voice track; default existing dub.flac/dub.wav")
    args = parser.parse_args()
    from autodub.server.config_api import _load_cfg
    from autodub.tts.presets import get_voice_eq_filter
    from autodub.utils import ffmpeg_dir_to_path, resolve_keep_original_db
    from autodub.tts.timeline import _clip_duration
    loaded_cfg = _load_cfg()
    ffmpeg_dir_to_path(loaded_cfg.get("ffmpeg_dir", ""))
    folders = [Path(args.folder)] if args.folder else list((ROOT / "output").glob("*" + args.video_id + "*"))
    if len(folders) != 1:
        raise ValueError(f"Expected one target output folder, found {len(folders)}")
    folder = folders[0]
    source = Path(args.source) if args.source else next((ROOT / "downloads").glob("*" + args.video_id + "*.mp4"))
    output = Path(args.output) if args.output else next(folder.glob("*.vietsub_dub.mp4"))
    manifest_path = next(folder.glob("*.tts_placements.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    from pacing.config import PacingConfig
    pacing_config = PacingConfig.from_mapping(manifest['pacing_config']) if manifest.get('pacing_config') else None
    speed_limit = pacing_config.speed_soft_max if pacing_config else SPEED_LIMIT
    start_tolerance = pacing_config.lock_av_tolerance if pacing_config else .1
    cut_tolerance = pacing_config.cut_tolerance if pacing_config else .06
    speed_target = pacing_config.speed_target if pacing_config else 1.15
    natural_fraction = pacing_config.natural_speed_fraction if pacing_config else .90
    all_units = manifest["units"]
    # Muted fallback units keep their subtitle but have no voice clip.
    units = [u for u in all_units if u.get("audio_path")]
    muted_units = [u["index"] for u in all_units if not u.get("audio_path")]
    overflow = json.loads(next(folder.glob("*.ttsoverflow.json")).read_text(encoding="utf-8"))
    original = json.loads(Path(args.initial_report).read_text(encoding="utf-8"))
    project = json.loads(next(folder.glob("*.project.json")).read_text(encoding="utf-8"))
    keep_db = resolve_keep_original_db(project.get("options", {}))
    voice_eq = str(
        (project.get("options") or {}).get("voice_eq")
        or (loaded_cfg.get("tts") or {}).get("voice_eq")
        or "none"
    ).strip().lower()
    eq_filter = get_voice_eq_filter(voice_eq)
    # pipeline.py applies Studio Voice EQ onto 48 kHz dub.wav after timeline assembly;
    # filter each reference clip through the exact same 48 kHz chain so waveform and
    # active-tail checks stay strict without false positives from EQ phase/compression.
    reference_af = f"aresample=48000,{eq_filter}" if eq_filter else None
    # render.py's two-input amix defaults to normalization: each input gets 0.5.
    voice_gain = .5 if keep_db is not None else 1.0
    background_gain = voice_gain * 10 ** (keep_db / 20) if keep_db is not None else 0.0
    source_offset = float(project.get("source_offset") or 0)
    candidates = [folder / "_tmp" / name for name in ("dub.flac", "dub.wav")]
    dub = Path(args.dub) if args.dub else next((p for p in candidates if p.exists()), None)
    if dub is None or not dub.is_file():
        raise FileNotFoundError("No isolated dub.flac/dub.wav; specify --dub")
    src, dst = probe(source), probe(output)
    master=None
    master_path=Path(str(output)+'.audio_mix.json')
    if project.get('options',{}).get('tts_mastering') and master_path.exists():
        from autodub.tts.mastering import file_identity
        master=json.loads(master_path.read_text(encoding='utf-8'))
        if (master['identity']['dub']!=file_identity(dub) or
                master['identity']['video'] not in (file_identity(source), *(
                    [file_identity(separated)] if (separated := folder/'_tmp'/'background_novocals.flac').is_file()
                    else [])) or
                master['voice_identity']!=file_identity(master['voice_reference']) or
                master['audio_identity']!=file_identity(master['audio']) or
                (master.get('background_reference') and
                 master['background_identity']!=file_identity(master['background_reference']))):
            raise ValueError('Mastering references do not match current source/audio.')
        voice_gain=master['voice_gain'];background_gain=master['background_gain']
    source_video = next(s for s in src["streams"] if s["codec_type"] == "video")
    source_clock = stream_clock(source_video, src)
    source_duration = source_clock["duration"]
    videos = [s for s in dst["streams"] if s["codec_type"] == "video"]
    audios = [s for s in dst["streams"] if s["codec_type"] == "audio"]
    failures = []
    if args.require_mastering and master is None:
        failures.append('Missing verified loudness/ducking mastering')
    if len(videos) != 1 or len(audios) != 1:
        failures.append("Track count")
    video_clock = stream_clock(videos[0], dst) if videos else None
    audio_clock = stream_clock(audios[0], dst) if audios else None
    target_duration = video_clock["duration"] if video_clock else 0
    background_reference = None
    loudness_evidence = None
    if master:
        background_reference=Path(master['background_reference']) if master.get('background_reference') else None
        exported_loudness,loudness_evidence=exported_loudness_evidence(output,master)
        if exported_loudness['input_tp']> -1.5 or abs(master['voice_loudness']['input_i']+16)>1:
            failures.append('Voice loudness/encoded true peak')
    else:
        if keep_db is not None:
            background_reference = prepare_locked_background(source, source_duration, folder / '_tmp', source_offset)
        exported_loudness=None
    if videos and (videos[0].get('codec_name')!='h264'
            or videos[0].get('width')!=source_video.get('width')
            or videos[0].get('height')!=source_video.get('height')):
        failures.append('H264/source video dimensions')
    if audios and audios[0].get('codec_name')!='aac':
        failures.append('AAC audio')
    if videos and source_video.get('nb_frames') and videos[0].get('nb_frames')!=source_video['nb_frames']:
        failures.append('Video frame count changed')
    if abs(source_duration - args.expected_duration) > .5:
        failures.append("Source differs from expected original duration")
    if abs(target_duration - args.expected_duration) > .5 or abs(target_duration - source_duration) > .5:
        failures.append("Video duration")
    av_delta = abs(video_clock["duration"] - audio_clock["duration"]) if video_clock and audio_clock else None
    av_start_delta = abs(video_clock["start"] - audio_clock["start"]) if video_clock and audio_clock else None
    av_end_delta = abs(video_clock["end"] - audio_clock["end"]) if video_clock and audio_clock else None
    if av_delta is None or max(av_delta, av_start_delta, av_end_delta) >= .1:
        failures.append("AV duration/start/end drift")
    if overflow.get("overflow_after") != 0:
        failures.append("Remaining overflow")
    if not units or manifest.get("count") != len(all_units):
        failures.append("Manifest count/empty units")
    if not math.isfinite(float(manifest.get("speed_limit", float("nan")))) or manifest["speed_limit"] > speed_limit:
        failures.append("Manifest speed limit")
    _, coverage = prior_coverage(all_units, original)
    targets, _ = prior_coverage(units, original)
    if coverage["groups_expected"] != args.expected_prior_groups or coverage["missing_cue_ids"]:
        failures.append("Incomplete formerly overflowing cue/group coverage")
    with ThreadPoolExecutor(max_workers=8) as pool:
        durations = list(pool.map(lambda u: _clip_duration(u["audio_path"]), units))
    interval_errors = []
    for i, (u, actual) in enumerate(zip(units, durations)):
        errors = []
        numeric = [actual] + [u[k] for k in ("duration", "speed", "start", "end", "source_start", "budget_sec", "natural_s")]
        if not all(math.isfinite(float(value)) for value in numeric) or actual <= 0:
            errors.append("Nonfinite/empty clip or placement")
        if abs(actual - u["duration"]) > .002:
            errors.append("Clip/manifest duration differs")
        if abs(u["end"] - u["start"] - actual) > .002:
            errors.append("Manifest end differs from actual speech end")
        if not 1 <= u["speed"] <= speed_limit + 1e-9:
            errors.append(f"Speed outside 1..{speed_limit}")
        if u["trimmed"]:
            errors.append("Trimmed speech tail")
        # atempo analysis windows differ by tens of ms; flag larger shortening.
        if u["speed"] > 0 and actual < u["natural_s"] / u["speed"] - cut_tolerance:
            errors.append("Unexplained shortening beyond atempo tolerance")
        if abs(u["start"] - u["source_start"]) > start_tolerance+1e-9:
            errors.append(f"Start drift > {start_tolerance}s")
        if u["start"] < 0 or u["start"] + actual > target_duration + .003:
            errors.append("Speech outside movie")
        if audio_clock and u["start"] + actual > audio_clock["duration"] + .003:
            errors.append("Speech extends beyond final audio endpoint")
        if actual > u["budget_sec"] + .003:
            errors.append("Outside budget")
        if i + 1 < len(units):
            if u["start"] > units[i + 1]["start"]:
                errors.append("Placements not chronological")
            if u["start"] + actual > units[i + 1]["start"] + 1/48000:
                errors.append("Speech overlaps next unit")
        if errors:
            interval_errors.append(dict(id=u["index"], errors=errors))
    if interval_errors:
        failures.append("Speech interval checks")
    sample_dir = folder / "_tmp" / "pacing_samples"
    sample_dir.mkdir(parents=True, exist_ok=True)
    # The seeded random samples are additional to every prior-overflow group.
    # For short clips with fewer than 15 remaining units, sample all remaining
    # units (100% coverage) instead of failing the acceptance gate.
    random_ids, random_pool_size = select_random_sample_ids(len(units), targets, args.samples, SEED)
    if len(random_ids) < min(15, random_pool_size):
        failures.append("Fewer than fifteen additional random samples")
    targets.update(random_ids)
    boundary_ids = {0, len(units) - 1} if units else set()
    prior_targets, _ = prior_coverage(units, original)
    targets.update(boundary_ids)
    mixer_ids = mixer_boundary_targets(units, args.mixer_chunk_seconds)
    targets.update(mixer_ids)
    extra_ids,missing_extra=extra_cue_targets(units,args.extra_cue_id)
    if missing_extra:failures.append('Requested extra cue samples absent')
    targets.update(extra_ids)

    def sample(i):
        u = units[i]
        start = max(0, u["start"] - .35)
        stop = min(target_duration, (units[i + 1]["start"] if i + 1 < len(units) else u["end"]) + .5, u["end"] + 2.)
        duration = max(.01, stop - start)
        path = sample_dir / f'group_{u["index"]:04d}_{u["source_start"]:.2f}.mp4'
        result = dict(id=u["index"], cue_ids=u["cue_ids"], source_start=u["source_start"],
            source_end=u["source_end"], spoken_start=u["start"], spoken_end=u["end"],
            next_start=units[i + 1]["start"] if i + 1 < len(units) else None,
            margin_to_next=units[i + 1]["start"] - u["end"] if i + 1 < len(units) else target_duration - u["end"],
            path=str(path), random_sample=i in random_ids, previously_overflowing=i in prior_targets,
            boundary_sample=i in boundary_ids, mixer_boundary_sample=i in mixer_ids,
            extra_cue_sample=i in extra_ids)
        try:
            subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-ss", str(start), "-i", str(output), "-t", str(duration), "-map", "0:v:0", "-map", "0:a:0",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27", "-threads", "1",
                "-c:a", "aac", "-b:a", "96k", str(path)], capture_output=True, check=True)
            reference = decode_audio(u["audio_path"], af=reference_af)
            window_duration = min(target_duration - start, durations[i] + (u["start"] - start) + .35)
            mixed = decode_audio(dub, start, window_duration)
            final = decode_audio(output, start, window_duration)
            background = decode_audio(background_reference, start, window_duration) if background_reference else None
            result["dub_waveform"] = compare_waveform(reference, mixed, u["start"] - start)
            final_reference=reference
            if master:
                final_reference=decode_audio(master['voice_reference'],u['start'],durations[i])
                normalized=decode_audio(master['voice_reference'],start,window_duration)
                # A loudnorm dynamic gain can vary over a film. Independently
                # verify every source clip and its active tail against that
                # processed voice before using it as the final AAC reference.
                result['normalized_voice_waveform']=compare_waveform(reference,normalized,u['start']-start,
                    expected_gain=None)
            result["final_waveform"] = compare_waveform(final_reference, final, u["start"] - start,
                background=background, background_gain=background_gain, expected_gain=voice_gain)
            result["clip_silence"] = run_silencedetect(u["audio_path"], durations[i],
                sample_dir / f'group_{u["index"]:04d}.silence.log')
            result["passed"] = (result["dub_waveform"]["passed"] and result["final_waveform"]["passed"]
                and result.get('normalized_voice_waveform',{'passed':True})['passed'])
        except (subprocess.CalledProcessError, ValueError, OSError) as exc:
            result.update(passed=False, error=str(exc))
        return result

    with ThreadPoolExecutor(max_workers=3) as pool:
        samples = list(pool.map(sample, sorted(targets)))
    audio_errors = [dict(id=s["id"], dub=s.get("dub_waveform", {}).get("failures"),
                        final=s.get("final_waveform", {}).get("failures"), error=s.get("error"))
                    for s in samples if not s["passed"]]
    if audio_errors:
        failures.append("Decoded mixed/final speech waveform checks")
    silence_path = folder / "pacing_silencedetect.log"
    dub_duration = _clip_duration(str(dub))
    dub_silence = run_silencedetect(dub, dub_duration, silence_path)
    final_silence_path = folder / "pacing_final_audio_silencedetect.log"
    final_silence = run_silencedetect(output, audio_clock["duration"] if audio_clock else target_duration, final_silence_path)
    dub_silent_units = silent_placements(units, dub_silence)
    final_silent_units = silent_placements(units, final_silence)
    if len(dub_silent_units) >= 2 or len(final_silent_units) >= 2:
        failures.append("Prolonged silence covers multiple expected speech clips")
    from autodub.tts.pacing import percentile
    speeds=[u['speed'] for u in units]
    target_fraction=sum(s<=speed_target+1e-9 for s in speeds)/max(1,len(speeds))
    require_distribution = pacing_config.require_natural_speed_distribution if pacing_config else True
    if require_distribution and (target_fraction<natural_fraction or percentile(speeds,.95)>speed_limit):
        failures.append('Natural reading speed distribution')
    result = dict(passed=not failures, failures=failures, output=str(output), source=str(source),
        dub=str(dub), manifest=str(manifest_path), source_duration=source_duration, expected_duration=args.expected_duration,
        output_duration=target_duration, duration_delta=target_duration - source_duration,
        av_duration_delta=av_delta, av_start_delta=av_start_delta, av_end_delta=av_end_delta,
        video_clock=video_clock, audio_clock=audio_clock, video_tracks=len(videos), audio_tracks=len(audios),
        speed_limit=speed_limit, max_speed_used=max((u["speed"] for u in units), default=None),
        groups_checked=len(units), overflow_before=overflow.get("overflow_before"), overflow_after=overflow.get("overflow_after"),
        interval_errors=interval_errors, audio_errors=audio_errors, trimmed_count=sum(u["trimmed"] for u in units),
        max_start_drift=max((abs(u["start"] - u["source_start"]) for u in units), default=None),
        min_margin_to_next=min((b["start"] - a["end"] for a, b in zip(units, units[1:])), default=None),
        final_speech_end=max((u['start'] + d for u, d in zip(units, durations)), default=None),
        muted_units=muted_units,final_audio_tail_margin=audio_clock['duration'] - max((u['start'] + d for u, d in zip(units, durations)), default=0)
        if audio_clock else None,
        random_seed=SEED, random_samples=len(random_ids), prior_overflow_coverage=coverage,
        mixer_chunk_seconds=args.mixer_chunk_seconds, mixer_boundary_samples=len(mixer_ids),
        mixer_boundary_ids=[units[i]['index'] for i in sorted(mixer_ids)],
        prior_overflow_cues_checked=coverage["cue_ids_covered"], samples=samples,
        mix=dict(keep_original_db=keep_db, expected_voice_gain=voice_gain, background_gain=background_gain, voice_eq=voice_eq),
        mastering=master,exported_loudness=exported_loudness,loudness_evidence=loudness_evidence,
        width=videos[0].get('width') if videos else None,height=videos[0].get('height') if videos else None,
        source_frames=source_video.get('nb_frames'),output_frames=videos[0].get('nb_frames') if videos else None,
        speed_mean=sum(speeds)/max(1,len(speeds)),speed_p95=percentile(speeds,.95),
        fraction_at_or_below_115=target_fraction,
        background_reference=str(background_reference) if background_reference else None,
        silencedetect_path=str(silence_path), final_silencedetect_path=str(final_silence_path),
        silence_events=dub_silence["events"], dub_silence=dub_silence, final_audio_silence=final_silence,
        silence_interpretation=dict(dub_fully_silent_expected_units=dub_silent_units,
            final_fully_silent_expected_units=final_silent_units,
            rule="Fail when >=1s silence wholly covers at least two measured clips of >=.2s; "
                 "short/quiet syllables and mixed original audio are not overlap evidence."),
        evidence_scope="All placements and additional seeded samples; waveform/silence analysis, no listening review. "
                       "Silence alone cannot prove tail integrity or absence of overlapping voices.")
    report = folder / "pacing_validation.json"
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("samples", "dub_silence", "final_audio_silence")},
                     ensure_ascii=False, allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
