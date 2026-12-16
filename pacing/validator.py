"""Fail-closed checks of pacing invariants, using rendered measurements at export."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import math
import re
from typing import Mapping, TYPE_CHECKING

from .timeline import group_sentences
from .budget import has_spoken_content

if TYPE_CHECKING:
    from .planner import PlanResult


@dataclass(frozen=True)
class Violation:
    invariant: str
    cue_ids: tuple[int, ...]
    message: str


@dataclass(frozen=True)
class ValidationReport:
    violations: tuple[Violation, ...]
    manual_fraction: float
    manual_count: int
    measurement_complete: bool

    @property
    def passed(self) -> bool:
        return not self.violations

    @property
    def exportable(self) -> bool:
        return self.passed and self.measurement_complete and self.manual_count == 0

    def to_dict(self) -> dict:
        return {"passed": self.passed, "exportable": self.exportable,
                "manual_fraction": self.manual_fraction, "manual_count": self.manual_count,
                "measurement_complete": self.measurement_complete,
                "violations": [{"invariant": v.invariant, "cue_ids": list(v.cue_ids),
                                "message": v.message} for v in self.violations]}


class PacingValidationError(ValueError):
    def __init__(self, report: ValidationReport):
        self.report = report
        super().__init__("Pacing export blocked: " + "; ".join(
            f"{v.invariant} {v.cue_ids}: {v.message}" for v in report.violations))


_SOURCE_SCRIPT = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


def text_violations(text: str, source_text: str, glossary=(), allowed_source_names=()) -> tuple[str, ...]:
    issues = []
    if not isinstance(text, str) or not text.strip():
        return ("Empty translated text",)
    if not has_spoken_content(text):
        return ("Translated text has no spoken content",)
    text = ' '.join(text.split())
    source_text = re.sub(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])','',source_text)
    residue = text
    for name in allowed_source_names:
        if name:
            residue = residue.replace(name, "")
    if _SOURCE_SCRIPT.search(residue):
        issues.append("Untranslated source script remains")
    entries = glossary.items() if isinstance(glossary, Mapping) else glossary
    for source, translated in entries:
        if source and source in source_text and not translated:
            issues.append(f"Glossary term has no required translation: {source!r}")
        elif source and source in source_text and translated:
            pattern = r"(?<!\w)" + re.escape(' '.join(translated.split())) + r"(?!\w)"
            if re.search(pattern, text, flags=re.IGNORECASE) is None:
                issues.append(f"Required glossary translation is absent: {source!r} -> {translated!r}")
    return tuple(issues)


def _finite(number) -> bool:
    return isinstance(number, (int, float)) and not isinstance(number, bool) and math.isfinite(number)


def _muted(unit) -> bool:
    """Muted fallback unit: subtitle kept, no voice clip (text has no letters)."""
    raw = unit.raw_duration
    return (not (_finite(raw) and raw > 0) and bool((unit.text or '').strip())
            and not any(c.isalnum() for c in unit.text))


def validate_plan(result: "PlanResult", *, measured_durations: Mapping[str | int, float] | None = None,
                  audio_duration: float | None = None, check_measurements: bool = True,
                  raise_on_error: bool = False) -> ValidationReport:
    """Check I1--I8; export additionally requires every measurement and no manual cue.

    Planning audits may use ``check_measurements=False``.  Such audits cannot
    authorize export.  Final audits use the durations of the *rendered clips*,
    never their original TTS duration or the planner's duration prediction.
    """
    if measured_durations is not None:
        from .planner import with_measurements
        result = with_measurements(result, measured_durations,
                                   audio_duration=audio_duration if audio_duration is not None else result.audio_duration)
    config = result.config
    units = result.placements
    violations: list[Violation] = []

    def fail(invariant, unit, message):
        violations.append(Violation(invariant, unit.cue_ids if unit is not None else (), message))

    coverage = Counter(index for unit in units for index in unit.cue_ids)
    expected_ids = {cue.index for cue in result.cues}
    if set(coverage) != expected_ids or any(count != 1 for count in coverage.values()):
        fail("I7", None, "Every original cue must be represented exactly once; missing, duplicate or invented cue ids")
    if result.cues and not units:
        fail("I7", None, "No speech placements were retained")
    cue_map = {cue.index: cue for cue in result.cues}
    owner_by_cue = {index: unit for unit in units for index in unit.cue_ids}
    measurement_complete = all(_finite(unit.measured_duration) and unit.measured_duration > 0
                               for unit in units if not _muted(unit))
    voiced_after = [None] * len(units)
    following = None
    for pos in range(len(units) - 1, -1, -1):
        voiced_after[pos] = following
        if not _muted(units[pos]):
            following = units[pos]
    for pos, unit in enumerate(units):
        members = tuple(cue_map[index] for index in unit.cue_ids if index in cue_map)
        canonical_start = min((cue.start for cue in members), default=None)
        canonical_end = max((cue.end for cue in members), default=None)
        canonical_complete = bool(members) and len(members) == len(unit.cue_ids)
        if (not canonical_complete or not _finite(unit.original_start)
                or not _finite(unit.original_end)
                or unit.original_start != canonical_start or unit.original_end != canonical_end):
            fail("I3", unit, "Placement source bounds must exactly match canonical Cue clocks: "
                 f"expected ({canonical_start!r}, {canonical_end!r}), "
                 f"received ({unit.original_start!r}, {unit.original_end!r})")
        if _muted(unit):
            continue
        if not _finite(unit.speed) or unit.speed < 1.0 or unit.speed > config.speed_soft_max + 1e-9:
            fail("I1", unit, f"Rendered speed {unit.speed!r} exceeds the configured soft maximum {config.speed_soft_max}")
        measured = unit.measured_duration
        duration = measured if check_measurements else unit.duration
        if check_measurements and (not _finite(measured) or measured <= 0):
            fail("I2", unit, "Actual rendered clip duration is missing or invalid")
        if not _finite(unit.start) or unit.start < 0:
            fail("I3", unit, "Placement start must be finite and nonnegative")
        if not _finite(duration) or duration <= 0:
            fail("I2", unit, "Speech duration is missing or invalid")
        elif _finite(unit.start):
            end = unit.start + duration
            if canonical_complete:
                # Manifest bounds are diagnostic metadata, never authority to
                # enlarge either side of the immutable source speech window.
                borrowed = max(0., canonical_start - unit.start) + max(0., end - canonical_end)
                if borrowed > config.max_borrow + 1e-9:
                    fail("I2", unit, f"Actual borrowed silence {borrowed:.6f}s from canonical Cue clocks exceeds configured {config.max_borrow:.6f}s")
            if voiced_after[pos] is not None:
                boundary = voiced_after[pos].start - config.min_gap_guard
                if end > boundary + 1e-9:
                    fail("I2", unit, f"Measured speech ends at {end:.6f}s, after the guarded next start {boundary:.6f}s")
            if result.video_duration is not None and end > result.video_duration + 1e-9:
                fail("I3", unit, f"Speech ends after the video clock: {end:.6f}s > {result.video_duration:.6f}s")
        if not _finite(unit.tail_cut_s) or unit.tail_cut_s < 0 or unit.tail_cut_s > config.cut_tolerance + 1e-9:
            fail("I4", unit, f"Speech-tail removal {unit.tail_cut_s!r}s exceeds {config.cut_tolerance}s")
        if _finite(unit.tail_cut_s) and unit.tail_cut_s > 0 and unit.fade_ms < config.fade_ms:
            fail("I4", unit, f"A recorded cut requires at least {config.fade_ms}ms fade and report evidence")
        if not _finite(unit.raw_duration) or unit.raw_duration <= 0:
            fail("I4", unit, "Measured unaccelerated speech duration is missing or invalid")
        if (check_measurements and _finite(measured) and measured > 0 and
                _finite(unit.raw_duration) and _finite(unit.speed) and unit.speed > 0 and
                _finite(unit.tail_cut_s)):
            predicted = unit.raw_duration / unit.speed
            discrepancy = abs(predicted - (measured + unit.tail_cut_s))
            if discrepancy > config.cut_tolerance + 1e-9:
                fail("I4", unit, f"Rendered clip differs from complete tempo-adjusted speech by {discrepancy:.6f}s without accounted tail evidence")
        allowed = tuple(name for index in unit.cue_ids if index in cue_map for name in cue_map[index].allowed_source_names)
        original_source = " ".join(cue_map[index].source_text for index in unit.cue_ids if index in cue_map)
        for issue in text_violations(unit.text, original_source, result.glossary, allowed):
            fail("I7", unit, issue)
        if not unit.semantic_validated:
            fail("I7", unit, "Changed text has no successful semantic validation")

    # Lock starts of whole sentences, allowing redistribution only inside them.
    for group in group_sentences(result.cues, config):
        owner = owner_by_cue.get(group.cues[0].index)
        if owner is None:
            continue  # Coverage above identifies the missing cue.
        if not _finite(owner.start) or abs(owner.start - group.start) > config.lock_av_tolerance + 1e-9:
            fail("I3", owner, f"Sentence start moved beyond {config.lock_av_tolerance}s from {group.start:.6f}s")
    assembled_duration = audio_duration if audio_duration is not None else result.audio_duration
    if check_measurements:
        if result.video_duration is None or not _finite(assembled_duration):
            fail("I3", None, "Measured assembled audio and source video durations are required")
            measurement_complete = False
        elif abs(assembled_duration - result.video_duration) > config.duration_tolerance + 1e-9:
            fail("I3", None, f"Assembled audio/video durations differ by {abs(assembled_duration - result.video_duration):.6f}s")
        elif assembled_duration <= 0:
            fail("I3", None, "Assembled audio duration must be positive")
    else:
        measurement_complete = False

    fingerprint = config.fingerprint()
    if result.cues and not result.rounds:
        fail("I5", None, "The run has no round log recording its configured speed ceilings")
    for round_log in result.rounds:
        if not _finite(round_log.max_speed) or abs(round_log.max_speed - config.speed_cap) > 1e-9:
            fail("I5", None, f"Round {round_log.index} logged max_speed={round_log.max_speed}, configured normal cap is {config.speed_cap}")
        if (not _finite(round_log.configured_soft_max) or
                abs(round_log.configured_soft_max - config.speed_soft_max) > 1e-9):
            fail("I5", None, f"Round {round_log.index} soft speed ceiling does not match configuration")
        if round_log.config_fingerprint != fingerprint or round_log.config != config.to_dict():
            fail("I6", None, f"Round {round_log.index} configuration changed within this run")

    manual_ids = {index for unit in units if unit.manual_reason for index in unit.cue_ids}
    manual_fraction = len(manual_ids) / len(result.cues) if result.cues else 0.0
    if manual_fraction > config.manual_review_fraction + 1e-12:
        fail("I8", None, f"Manual cues {len(manual_ids)}/{len(result.cues)} ({manual_fraction:.4%}) exceed {config.manual_review_fraction:.4%} after borrowing and grouping")
    report = ValidationReport(tuple(violations), manual_fraction, len(manual_ids), measurement_complete)
    if raise_on_error and (not report.passed or not report.exportable and check_measurements):
        raise PacingValidationError(report)
    return report


validate = validate_plan
