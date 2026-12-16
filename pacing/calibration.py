"""Voice-specific statistics from real, unaccelerated TTS recording evidence.

The synthesis/FFprobe caller measures clip duration. This boundary verifies
that those recordings still exist and match their recorded filesystem evidence;
it never substitutes a fixed rate when a voice has not been measured.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .budget import percentile, syllables

_VERSION = 3


def calibration_key(voice: str, rate: str | float, pitch: str | float) -> str:
    if not isinstance(voice, str) or not voice.strip():
        raise ValueError("A nonempty measured voice identity is required.")
    encoded = json.dumps([_VERSION, voice, str(rate), str(pitch)], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RecordingEvidence:
    path: str
    syllables: int
    duration_sec: float
    size: int
    mtime_ns: int
    voice: str
    rate: str
    pitch: str
    speed: float = 1.0

    def __post_init__(self) -> None:
        if isinstance(self.syllables, bool) or not isinstance(self.syllables, int) or self.syllables <= 0:
            raise ValueError("Calibration syllables must be a positive integer.")
        if not math.isfinite(self.duration_sec) or self.duration_sec <= 0:
            raise ValueError("Calibration durations must be finite and positive.")
        if not math.isfinite(self.speed) or not math.isclose(self.speed, 1.0, rel_tol=0.0, abs_tol=1e-9):
            raise ValueError("Only unaccelerated TTS recordings may calibrate a voice.")
        if self.size <= 0 or self.mtime_ns < 0:
            raise ValueError("Calibration recordings require positive sizes and valid mtimes.")
        calibration_key(self.voice, self.rate, self.pitch)

    @property
    def syl_per_sec(self) -> float:
        return self.syllables / self.duration_sec

    def verify(self) -> None:
        stat = Path(self.path).stat()
        if stat.st_size != self.size or stat.st_mtime_ns != self.mtime_ns:
            raise ValueError(f"Calibration recording changed: {self.path}")


@dataclass(frozen=True)
class CalibrationProfile:
    voice: str
    rate: str
    pitch: str
    syl_per_sec_p10: float
    syl_per_sec_p50: float
    syl_per_sec_p90: float
    syl_per_sec_mean: float
    measured_syllables: int
    measured_seconds: float
    recordings: tuple[RecordingEvidence, ...]
    version: int = _VERSION

    def __post_init__(self) -> None:
        object.__setattr__(self, "recordings", tuple(self.recordings))
        calibration_key(self.voice, self.rate, self.pitch)
        if self.version != _VERSION or not self.recordings:
            raise ValueError("A calibration profile requires current recording evidence.")
        stats = (self.syl_per_sec_p10, self.syl_per_sec_p50, self.syl_per_sec_p90, self.syl_per_sec_mean, self.measured_seconds)
        if any(not math.isfinite(value) or value <= 0 for value in stats):
            raise ValueError("Calibration statistics must be finite and positive.")
        if not self.syl_per_sec_p10 <= self.syl_per_sec_p50 <= self.syl_per_sec_p90:
            raise ValueError("Calibration percentiles must remain ordered.")
        if any((row.voice, row.rate, row.pitch) != (self.voice, self.rate, self.pitch) for row in self.recordings):
            raise ValueError("Calibration evidence mixes voices, base rates or pitches.")
        rates = [row.syl_per_sec for row in self.recordings]
        computed = (percentile(rates, .1), percentile(rates, .5), percentile(rates, .9), statistics.mean(rates), sum(row.duration_sec for row in self.recordings))
        if any(not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9) for actual, expected in zip(stats, computed)):
            raise ValueError("Calibration statistics disagree with their recording evidence.")
        if self.measured_syllables != sum(row.syllables for row in self.recordings):
            raise ValueError("Calibration syllable total disagrees with its evidence.")

    @property
    def identity(self) -> str:
        return calibration_key(self.voice, self.rate, self.pitch)

    @property
    def samples(self) -> int:
        return len(self.recordings)

    @property
    def syl_per_sec(self) -> float:
        return self.syl_per_sec_p50

    @property
    def sample_quality(self) -> str:
        return "mini" if self.samples < 10 else "limited" if self.samples < 30 else "measured"

    def verify_evidence(self) -> None:
        for row in self.recordings:
            row.verify()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.update(identity=self.identity, samples=self.samples, sample_quality=self.sample_quality, syl_per_sec=self.syl_per_sec, speed=1.0, measurement="caller-measured unaccelerated TTS recordings; filesystem evidence verified")
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)


def profile_from_recordings(recordings: Iterable[RecordingEvidence | Mapping[str, Any]], *, voice: str, rate: str | float, pitch: str | float, duration_probe: Callable[[Path], float] | None = None, min_samples: int = 1, max_samples: int = 200) -> CalibrationProfile:
    """Measure statistics from matched evidence, including small mini pipelines.

    ``duration_sec`` is an actual probe result, never a syllable-derived estimate.
    ``duration_probe`` can recheck it at this boundary when desired.
    """
    calibration_key(voice, rate, pitch)
    rate, pitch = str(rate), str(pitch)
    if isinstance(min_samples, bool) or isinstance(max_samples, bool) or not isinstance(min_samples, int) or not isinstance(max_samples, int) or not 1 <= min_samples <= max_samples:
        raise ValueError("Calibration sample bounds must satisfy 1 <= min_samples <= max_samples.")
    normalized: list[RecordingEvidence] = []
    for raw in recordings:
        if isinstance(raw, RecordingEvidence):
            row = raw
        else:
            if not isinstance(raw, Mapping):
                raise TypeError("A recording must be RecordingEvidence or a mapping.")
            path = Path(raw["path"]).resolve()
            stat = path.stat()
            measured_duration = float(raw["duration_sec"])
            if duration_probe is not None:
                probed = float(duration_probe(path))
                if not math.isfinite(probed) or probed <= 0 or not math.isclose(probed, measured_duration, rel_tol=1e-6, abs_tol=.001):
                    raise ValueError(f"Calibration duration changed: {path}")
                measured_duration = probed
            count = raw.get("syllables")
            if count is None:
                count = syllables(raw.get("text", ""))
            row = RecordingEvidence(str(path), count, measured_duration, raw.get("size", stat.st_size), raw.get("mtime_ns", stat.st_mtime_ns), str(raw.get("voice", voice)), str(raw.get("rate", rate)), str(raw.get("pitch", pitch)), float(raw.get("speed", 1.0)))
        if (row.voice, row.rate, row.pitch) != (voice, rate, pitch):
            raise ValueError("Calibration recording identity does not match the selected voice/rate/pitch.")
        row.verify()
        normalized.append(row)
    if len(normalized) < min_samples:
        raise ValueError(f"Voice calibration has {len(normalized)} samples; {min_samples} measured samples are required.")
    # A recording contributes once; repeated cache rows cannot inflate confidence.
    if len({row.path for row in normalized}) != len(normalized):
        raise ValueError("Calibration contains duplicate recording paths.")
    if len(normalized) > max_samples:
        normalized = [normalized[round(i * (len(normalized) - 1) / (max_samples - 1))] for i in range(max_samples)] if max_samples > 1 else [normalized[len(normalized) // 2]]
    rates = [row.syl_per_sec for row in normalized]
    return CalibrationProfile(voice, rate, pitch, percentile(rates, .1), percentile(rates, .5), percentile(rates, .9), statistics.mean(rates), sum(row.syllables for row in normalized), sum(row.duration_sec for row in normalized), tuple(normalized))


def save_profile(profile: CalibrationProfile, cache_dir: str | Path) -> Path:
    """Atomically save one cache entry named by voice, base rate and pitch."""
    profile.verify_evidence()
    directory = Path(cache_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"calibration_{profile.identity}.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(profile.to_json(), encoding="utf-8")
    temporary.replace(path)
    return path


def load_profile(cache_dir: str | Path, *, voice: str, rate: str | float, pitch: str | float) -> CalibrationProfile | None:
    """Reject stale/mismatched entries so the caller can remeasure the voice."""
    key = calibration_key(voice, rate, pitch)
    path = Path(cache_dir) / f"calibration_{key}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != _VERSION or data.get("identity") != key or (data.get("voice"), data.get("rate"), data.get("pitch")) != (voice, str(rate), str(pitch)):
            return None
        profile = profile_from_recordings(data["recordings"], voice=voice, rate=rate, pitch=pitch, max_samples=max(1, len(data["recordings"])))
        expected = profile.to_dict()
        checked = ("syl_per_sec_p10", "syl_per_sec_p50", "syl_per_sec_p90", "syl_per_sec_mean", "measured_syllables", "measured_seconds", "samples")
        if any(data.get(name) != expected[name] for name in checked):
            return None
        return profile
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None


calibrate = profile_from_recordings
