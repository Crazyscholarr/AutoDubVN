"""Deterministic pacing decisions made from measured, unaccelerated TTS clips.

Planning never fabricates a shorter measurement or silently removes speech.  A
rendered measurement must be supplied to the validator before media export.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Callable, Mapping, Sequence

from .config import PacingConfig
from .models import Cue
from .timeline import group_sentences
from .budget import syllables


@dataclass(frozen=True)
class Placement:
    cue_ids: tuple[int, ...]
    text: str
    source_text: str
    original_start: float
    original_end: float
    start: float
    raw_duration: float | None
    speed: float = 1.0
    expected_duration: float | None = None
    measured_duration: float | None = None
    borrowed_seconds: float = 0.0
    borrowed_before_seconds: float = 0.0
    tail_cut_s: float = 0.0
    fade_ms: int = 0
    sentence_id: str = ""
    rescue_steps: tuple[str, ...] = ()
    manual_reason: str | None = None
    semantic_validated: bool = True

    @property
    def index(self) -> int:
        return self.cue_ids[0]

    @property
    def cue_id(self) -> str:
        return str(self.index)

    @property
    def duration(self) -> float | None:
        return self.measured_duration if self.measured_duration is not None else self.expected_duration

    @property
    def end(self) -> float | None:
        return self.start + self.duration if self.duration is not None else None

    @property
    def rendered_duration_is_measured(self) -> bool:
        return self.measured_duration is not None


@dataclass(frozen=True)
class RewriteRequest:
    cue_id: str
    cue_ids: tuple[int, ...]
    text: str
    source_text: str
    slot_effective: float
    max_syllables: int
    round_number: int
    previous_proposal: str = ""
    previous_rejection: str = ""


@dataclass(frozen=True)
class RewriteResult:
    """A candidate and the measured duration of its newly synthesized raw clip."""
    text: str
    measured_duration: float


@dataclass(frozen=True)
class PlacementWindow:
    """Prospective rewrite budget; never a claim that current audio fits."""
    cue_ids: tuple[int, ...]
    earliest_start: float
    latest_start: float
    latest_end: float
    slot_effective: float
    neighbors_feasible: bool


@dataclass(frozen=True)
class RoundLog:
    index: int
    max_speed: float
    configured_soft_max: float
    config_fingerprint: str
    config: dict
    observed_max_speed: float | None
    planned_max_speed: float
    overflow_count: int
    accepted_rewrites: tuple[str, ...] = ()
    rejected_rewrites: tuple[tuple[str, str], ...] = ()
    invariant_failures: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanResult:
    cues: tuple[Cue, ...]
    placements: tuple[Placement, ...]
    config: PacingConfig
    rounds: tuple[RoundLog, ...]
    video_duration: float | None
    audio_duration: float | None = None
    overflow_before: int = 0
    glossary: tuple[tuple[str, str], ...] = ()

    @property
    def units(self) -> tuple[Placement, ...]:
        return self.placements

    @property
    def manual_review(self) -> tuple[Placement, ...]:
        return tuple(unit for unit in self.placements if unit.manual_reason)

    @property
    def overflow_after(self) -> int:
        return len(self.manual_review)


RewriteCallback = Callable[[tuple[RewriteRequest, ...]], Mapping[str | int, RewriteResult | Mapping]]
SemanticValidator = Callable[[RewriteRequest, str], bool | tuple[bool, str]]
TempoKey = tuple[tuple[int, ...], str, float, float]
TempoDurations = Mapping[TempoKey, float | None]


class _IndexedTempoDurations(dict):
    """Index immutable per-plan probes once instead of scanning a whole film."""

    def __init__(self, measurements):
        super().__init__(measurements)
        self.identities = {}
        for key in self:
            if isinstance(key, tuple) and len(key) == 4:
                self.identities.setdefault(key[:3], []).append(key[3])


def rescue_speed_ceilings(config: PacingConfig) -> tuple[float, ...]:
    """Raise rescue speed in bounded stages, retaining explicit lower caps."""
    return tuple(dict.fromkeys((config.speed_cap,
        *(speed for speed in (1.5, 1.75) if config.speed_cap < speed < config.speed_soft_max),
        config.speed_soft_max)))


def tempo_measurement_key(unit: Placement, speed: float) -> TempoKey:
    """Bind an exact tempo probe to its unchanged text and natural clip."""
    return (unit.cue_ids, unit.text, float(unit.raw_duration), float(speed))


def _has_tempo(unit: Placement, measurements: TempoDurations | None) -> bool:
    identity = (unit.cue_ids, unit.text, unit.raw_duration)
    if isinstance(measurements, _IndexedTempoDurations):
        return identity in measurements.identities
    return bool(measurements) and any(isinstance(key, tuple) and len(key) == 4
        and key[:3] == identity for key in measurements)


def _tempo_duration(unit: Placement, speed: float, config: PacingConfig,
                    measurements: TempoDurations | None) -> float:
    if unit.raw_duration is None:
        return math.inf
    if speed == 1.0:
        return unit.raw_duration
    if not _has_tempo(unit, measurements):
        return unit.raw_duration / speed
    value = measurements.get(tempo_measurement_key(unit, speed))
    duration = _positive(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if duration is None or abs(unit.raw_duration / speed - duration) > config.cut_tolerance + 1e-9:
        return math.inf
    return duration


def _fit_tempo(unit: Placement, slot: float, ceiling: float, config: PacingConfig,
               measurements: TempoDurations | None, *,
               end_boundary: float | None = None) -> tuple[float, float] | None:
    if slot <= 0 or unit.raw_duration is None:
        return None
    def fits(duration):
        # Compare on the actual clock when it is available. Subtracting a late
        # timeline start to obtain a short slot loses precision; its fit epsilon
        # must never become extra speech beyond the independently fixed guard.
        return (unit.start + duration <= end_boundary if end_boundary is not None
                else duration <= slot)
    if not _has_tempo(unit, measurements):
        if fits(unit.raw_duration):
            return 1., unit.raw_duration
        speed = max(1., min(ceiling, unit.raw_duration / slot))
        for _ in range(8):
            duration = unit.raw_duration / speed
            if fits(duration):
                return speed, duration
            if speed >= ceiling:
                break
            # Division followed by timeline addition can round upward by an
            # ULP. Increase only an analytical factor, never a measured factor
            # or the literal configured ceiling.
            speed = math.nextafter(speed, ceiling)
        return None
    # atempo is quantized and may be nonmonotonic. A measured clip is usable
    # only at its literal probed factor; never interpolate a different factor.
    for factor in _tempo_factors(unit, ceiling, measurements):
        duration = _tempo_duration(unit, factor, config, measurements)
        if fits(duration):
            return factor, duration
    return None


def _tempo_factors(unit: Placement, ceiling: float,
                   measurements: TempoDurations) -> list[float]:
    factors = {1.0}
    identity = (unit.cue_ids, unit.text, unit.raw_duration)
    if isinstance(measurements, _IndexedTempoDurations):
        return sorted(factors | {float(factor) for factor in measurements.identities.get(identity, ())
            if not isinstance(factor, bool) and isinstance(factor, (int, float))
            and math.isfinite(factor) and 1 <= factor <= ceiling})
    for key in measurements:
        if isinstance(key, tuple) and len(key) == 4 and key[:3] == identity:
            factor = key[3]
            if not isinstance(factor, bool) and isinstance(factor, (int, float)) and math.isfinite(factor) and 1 <= factor <= ceiling:
                factors.add(float(factor))
    return sorted(factors)


def _minimum_tempo(unit: Placement, ceiling: float, config: PacingConfig,
                   measurements: TempoDurations | None) -> float | None:
    if unit.raw_duration is None:
        return None
    if not _has_tempo(unit, measurements):
        return unit.raw_duration / ceiling
    return min(_tempo_duration(unit, factor, config, measurements)
               for factor in _tempo_factors(unit, ceiling, measurements))


def _positive(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _duration_for(cue: Cue, durations: Mapping | Sequence[float], position: int) -> float | None:
    if isinstance(durations, Mapping):
        return _positive(durations.get(cue.index, durations.get(cue.cue_id)))
    return _positive(durations[position]) if position < len(durations) else None


def _capacity_end(unit: Placement, next_start: float | None, config: PacingConfig,
                  video_duration: float | None, borrow: bool) -> float:
    boundary = next_start - config.min_gap_guard if next_start is not None else video_duration
    if boundary is not None and video_duration is not None:
        boundary = min(boundary, video_duration)
    end = unit.original_end
    if boundary is not None:
        end = min(end, boundary)
    if borrow and boundary is not None:
        end += min(max(0.0, config.max_borrow - unit.borrowed_before_seconds),
                   max(0.0, boundary - unit.original_end))
    return min(end, boundary) if boundary is not None else end


def _capacity(unit: Placement, next_start: float | None, config: PacingConfig,
              video_duration: float | None, borrow: bool) -> float:
    return max(0.0, _capacity_end(unit, next_start, config, video_duration, borrow) - unit.start)


def _latest_start(boundary: float, duration: float) -> float:
    start = boundary - duration
    return math.nextafter(start, -math.inf) if start + duration > boundary else start


def _guarded_start(previous_end: float, guard: float) -> float:
    start = previous_end + guard
    return math.nextafter(start, math.inf) if start - guard < previous_end else start


def guarded_capacity(unit: Placement, next_start: float | None, config: PacingConfig,
                     video_duration: float | None = None, borrow: bool = True) -> float:
    """Full guarded capacity relative to actual planned neighboring starts."""
    return _capacity(unit, next_start, config, video_duration, borrow)


def _window_unit(unit: Placement | Mapping) -> Placement:
    if isinstance(unit, Placement):
        return unit
    if not isinstance(unit, Mapping):
        raise TypeError("Placement windows require placements or source unit mappings")
    start = float(unit.get("source_start", unit.get("original_start", unit.get("start"))))
    end = float(unit.get("source_end", unit.get("original_end", unit.get("end"))))
    ids = tuple(unit.get("cue_ids") or (int(unit["index"]),))
    return Placement(cue_ids=ids, text=str(unit.get("text", "")),
        source_text=str(unit.get("source_text", "")), original_start=start, original_end=end,
        start=float(unit.get("placed_start", unit.get("start", start))),
        raw_duration=_positive(unit.get("raw_duration", unit.get("natural_s"))))


def placement_windows(units: Sequence[Placement | Mapping], config: PacingConfig,
                      video_duration: float | None = None, *,
                      tempo_durations: TempoDurations | None = None) -> tuple[PlacementWindow, ...]:
    """Expose both sides of the independently anchored lockAV window.

    Known neighboring raw clips constrain the window through forward earliest
    and backward latest starts at the soft ceiling.  If those clips themselves
    need rewriting, the geometric window is retained as an optimistic budget,
    with ``neighbors_feasible=False``.  Rejecting that budget would deadlock a
    batch of adjacent long phrases; only a rebuilt measured plan authorizes
    placement.  The target clip's current duration never constrains its rewrite
    budget, and no current text, duration or source clock is changed here.
    """
    rows = tuple(_window_unit(unit) for unit in units)
    count = len(rows)
    low = [max(0., unit.original_start - min(config.lock_av_tolerance, config.max_borrow))
           for unit in rows]
    high = [unit.original_start + config.lock_av_tolerance for unit in rows]
    # Choose the shortest measured rendition, without assuming that the highest
    # atempo factor has the shortest output. Natural/analytic inputs keep the
    # original soft-ceiling geometry.
    minimum = [_minimum_tempo(unit, config.speed_soft_max, config, tempo_durations)
               for unit in rows]
    prefix_end: list[float | None] = [None] * count
    prefix_ok = [False] * count
    previous_end, known_prefix = None, True
    for pos, unit in enumerate(rows):
        start = max(low[pos], previous_end + config.min_gap_guard if previous_end is not None else low[pos])
        duration = minimum[pos]
        end = start + duration if duration is not None else None
        loan = (max(0., unit.original_start - start) + max(0., end - unit.original_end)
                if end is not None else math.inf)
        feasible = (known_prefix and duration is not None and start <= high[pos] + 1e-9
                    and loan <= config.max_borrow + 1e-9
                    and (video_duration is None or end <= video_duration + 1e-9))
        prefix_ok[pos] = feasible
        prefix_end[pos] = end if feasible else None
        previous_end, known_prefix = prefix_end[pos], feasible
    suffix_start: list[float | None] = [None] * count
    suffix_ok = [False] * count
    following_start, known_suffix = None, True
    for pos in range(count - 1, -1, -1):
        unit, duration = rows[pos], minimum[pos]
        if duration is None:
            feasible, latest = False, None
        else:
            latest = min(high[pos], unit.original_end + config.max_borrow - duration)
            if video_duration is not None:
                latest = min(latest, video_duration - duration)
            if following_start is not None:
                latest = min(latest, following_start - config.min_gap_guard - duration)
            feasible = (known_suffix and latest >= low[pos] - 1e-9
                        and duration <= unit.original_end - unit.original_start + config.max_borrow + 1e-9)
        suffix_ok[pos] = feasible
        suffix_start[pos] = latest if feasible else None
        following_start, known_suffix = suffix_start[pos], feasible
    windows = []
    for pos, unit in enumerate(rows):
        earliest = low[pos]
        before_ok = pos == 0 or prefix_ok[pos - 1]
        after_ok = pos + 1 == count or suffix_ok[pos + 1]
        if pos and prefix_end[pos - 1] is not None:
            earliest = max(earliest, prefix_end[pos - 1] + config.min_gap_guard)
        next_latest = (suffix_start[pos + 1] if pos + 1 < count and suffix_start[pos + 1] is not None
                       else high[pos + 1] if pos + 1 < count else None)
        probe = replace(unit, start=earliest,
                        borrowed_before_seconds=max(0., unit.original_start - earliest))
        slot = _capacity(probe, next_latest, config, video_duration, True)
        feasible = before_ok and after_ok and earliest <= high[pos] + 1e-9
        windows.append(PlacementWindow(unit.cue_ids, earliest, high[pos], earliest + slot,
                                       slot if earliest <= high[pos] + 1e-9 else 0., feasible))
    return tuple(windows)


guarded_windows = placement_windows


def _joint_component(units: Sequence[Placement], config: PacingConfig,
                     video_duration: float | None, *, previous_end: float | None = None,
                     next_start: float | None = None,
                     tempo_durations: TempoDurations | None = None) -> tuple[Placement, ...] | None:
    """Solve the guarded chain inside each original cue's own clock window.

    Backward latest starts reserve time for the complete remaining chain;
    forward selection stays as close to original starts as those reservations
    permit.  Natural/target/cap/soft durations are tried in that order, without
    changing any configured ceiling or propagating source clock offsets.
    """
    if any(unit.raw_duration is None or not unit.text.strip() for unit in units):
        return None
    fixed_previous_end = previous_end
    for ceiling in dict.fromkeys((1., config.speed_target, *rescue_speed_ceilings(config))):
        durations = [_minimum_tempo(unit, ceiling, config, tempo_durations) for unit in units]
        lower, latest = [], []
        feasible = True
        for unit, duration in zip(units, durations):
            first = max(0., unit.original_start - min(config.lock_av_tolerance, config.max_borrow))
            last = min(unit.original_start + config.lock_av_tolerance,
                       _latest_start(unit.original_end + config.max_borrow, duration))
            if video_duration is not None:
                last = min(last, _latest_start(video_duration, duration))
            if (duration > unit.original_end - unit.original_start + config.max_borrow + 1e-9
                    or last < first - 1e-9):
                feasible = False
                break
            lower.append(first)
            latest.append(last)
        if not feasible:
            continue
        if fixed_previous_end is not None:
            lower[0] = max(lower[0], _guarded_start(fixed_previous_end, config.min_gap_guard))
        if next_start is not None:
            latest[-1] = min(latest[-1], _latest_start(next_start - config.min_gap_guard, durations[-1]))
        if latest[-1] < lower[-1] - 1e-9:
            continue
        for pos in range(len(units) - 2, -1, -1):
            latest[pos] = min(latest[pos], _latest_start(latest[pos + 1] - config.min_gap_guard, durations[pos]))
            if latest[pos] < lower[pos] - 1e-9:
                feasible = False
                break
        if not feasible:
            continue
        candidates, cursor_end = [], None
        for pos, unit in enumerate(units):
            first = max(lower[pos], _guarded_start(cursor_end, config.min_gap_guard) if cursor_end is not None else lower[pos])
            start = max(first, min(unit.original_start, latest[pos]))
            if start > latest[pos] + 1e-9:
                feasible = False
                break
            before = max(0., unit.original_start - start)
            shift_steps = (("borrow_before",) if start < unit.original_start - 1e-9 else
                           ("start_later",) if start > unit.original_start + 1e-9 else ())
            steps = tuple(step for step in unit.rescue_steps if step not in {"borrow_before", "start_later"})
            candidates.append(replace(unit, start=start, borrowed_before_seconds=before,
                rescue_steps=tuple(dict.fromkeys(steps + shift_steps + ("joint_placement",)))))
            cursor_end = start + durations[pos]
        if feasible:
            resolved = tuple(_resolve(unit,
                candidates[pos + 1].start if pos + 1 < len(candidates) else next_start,
                config, video_duration, tempo_durations) for pos, unit in enumerate(candidates))
            if not any(unit.manual_reason for unit in resolved):
                return resolved
    return None


def _joint_resolve(units: Sequence[Placement], config: PacingConfig,
                   video_duration: float | None,
                   tempo_durations: TempoDurations | None = None) -> tuple[Placement, ...] | None:
    """Repair independent components without moving their external guards.

    A split requires silence between every possible preceding spoken end and
    the next cue's earliest independently permitted start.  Existing complete
    duration predictions are included even for unresolved clips.  Thus an
    impossible recording in one component cannot prevent a disjoint repair,
    and no repair can take time from a fixed neighboring placement.
    """
    if not units:
        return None
    components = []
    first, latest_end = 0, -math.inf
    for pos, unit in enumerate(units):
        # A complete unaccelerated clip is the longest permitted rendition;
        # the source end plus max_borrow also bounds every feasible rendition.
        possible_end = unit.original_end + config.max_borrow
        if unit.raw_duration is not None:
            possible_end = min(possible_end,
                unit.original_start + config.lock_av_tolerance + unit.raw_duration)
        if video_duration is not None:
            possible_end = min(possible_end, video_duration)
        latest_end = max(latest_end, possible_end,
                         unit.end if unit.end is not None else possible_end)
        if pos + 1 < len(units):
            earliest_next = max(0., units[pos + 1].original_start -
                                min(config.lock_av_tolerance, config.max_borrow))
            if latest_end + config.min_gap_guard <= earliest_next + 1e-9:
                components.append((first, pos + 1))
                first, latest_end = pos + 1, -math.inf
    components.append((first, len(units)))
    resolved = list(units)
    improved = False
    for first, stop in components:
        if not any(unit.manual_reason for unit in resolved[first:stop]):
            continue
        candidate = _joint_component(resolved[first:stop], config, video_duration,
            previous_end=resolved[first - 1].end if first else None,
            next_start=resolved[stop].start if stop < len(resolved) else None,
            tempo_durations=tempo_durations)
        if candidate is not None:
            resolved[first:stop] = candidate
            improved = True
    return tuple(resolved) if improved else None


def _fits(duration: float, speed: float, slot: float) -> bool:
    return slot > 0 and duration / speed <= slot + 1e-9


def _resolve(unit: Placement, next_start: float | None, config: PacingConfig,
             video_duration: float | None,
             tempo_durations: TempoDurations | None = None) -> Placement:
    """Use cap, soft cap, then available silence; never shorten a clip's tail."""
    if unit.raw_duration is None and unit.text.strip() and not any(c.isalnum() for c in unit.text):
        # Muted fallback unit (e.g. "…"): subtitle stays, no voice is placed.
        return replace(unit, speed=1.0, expected_duration=0.0, measured_duration=None,
                       borrowed_seconds=0.0, manual_reason=None)
    if unit.raw_duration is None:
        return replace(unit, manual_reason="Missing or invalid measured TTS duration")
    if not unit.text.strip():
        return replace(unit, manual_reason="Empty translated text; original cue retained")
    raw = unit.raw_duration
    base_end = _capacity_end(unit, next_start, config, video_duration, False)
    base = max(0., base_end - unit.start)
    steps = tuple(step for step in unit.rescue_steps if step not in {"speed_cap", "speed_soft", "borrow_gap"})
    fit = _fit_tempo(unit, base, config.speed_cap, config, tempo_durations, end_boundary=base_end)
    if fit is not None:
        speed, duration = fit
        borrowed, extra = unit.borrowed_before_seconds, (("speed_cap",) if speed > 1.0 else ())
    elif (fit := _fit_tempo(unit, base, config.speed_soft_max, config, tempo_durations, end_boundary=base_end)) is not None:
        speed, duration = fit
        borrowed, extra = unit.borrowed_before_seconds, ("speed_soft",)
    else:
        extended_end = _capacity_end(unit, next_start, config, video_duration, True)
        extended = max(0., extended_end - unit.start)
        if (fit := _fit_tempo(unit, extended, config.speed_cap, config, tempo_durations, end_boundary=extended_end)) is not None:
            speed, duration = fit
            borrowed = unit.borrowed_before_seconds + max(0.0, duration - base)
            extra = (("speed_cap",) if speed > 1.0 else ()) + ("borrow_gap",)
        elif (fit := _fit_tempo(unit, extended, config.speed_soft_max, config, tempo_durations, end_boundary=extended_end)) is not None:
            speed, duration = fit
            borrowed = unit.borrowed_before_seconds + max(0.0, duration - base)
            extra = ("speed_soft", "borrow_gap")
        else:
            # Keep all original content and its complete duration for review.
            speed = config.speed_cap
            required = raw / extended if extended else math.inf
            reason = ("Insufficient guarded time: "
                      f"{raw:.6f}s raw audio needs {required:.6f}x in {extended:.6f}s; "
                      f"soft maximum is {config.speed_soft_max:.6f}x")
            return replace(unit, speed=speed, expected_duration=raw / speed,
                           measured_duration=None, borrowed_seconds=0.0,
                           rescue_steps=steps, manual_reason=reason)
    # Float arithmetic at a configured cap must not create a value above it.
    speed = min(speed, config.speed_soft_max)
    return replace(unit, speed=speed, expected_duration=duration,
                   measured_duration=None, borrowed_seconds=borrowed,
                   rescue_steps=steps + extra, manual_reason=None)


def _resolve_all(units: Sequence[Placement], config: PacingConfig,
                 video_duration: float | None,
                 tempo_durations: TempoDurations | None = None) -> tuple[Placement, ...]:
    return tuple(_resolve(unit, units[pos + 1].start if pos + 1 < len(units) else None,
                          config, video_duration, tempo_durations) for pos, unit in enumerate(units))


def _relax_preceding_silence(units: Sequence[Placement], config: PacingConfig,
                           video_duration: float | None,
                           tempo_durations: TempoDurations | None) -> tuple[Placement, ...]:
    """Use already free silence to reduce fast speech without moving a neighbor.

    Fit failures are handled separately. This pass also helps complete clips:
    use the smallest advance that attains the target, or the slowest attainable
    exact factor when the target cannot fit. A measured factor is never inferred
    from another recording's duration.
    """
    updated = list(units)
    for pos in range(len(updated) - 1, -1, -1):
        unit = updated[pos]
        if unit.manual_reason or unit.raw_duration is None or unit.speed <= config.speed_target:
            continue
        previous = updated[pos - 1] if pos else None
        if previous is not None and (previous.manual_reason or previous.end is None):
            continue
        earliest = max(0., unit.original_start - min(config.lock_av_tolerance, config.max_borrow),
                       _guarded_start(previous.end, config.min_gap_guard) if previous else 0.)
        if earliest >= unit.start:
            continue
        next_start = updated[pos + 1].start if pos + 1 < len(updated) else None

        def moved(start):
            return replace(unit, start=start,
                           borrowed_before_seconds=max(0., unit.original_start - start))

        candidate = moved(earliest)
        boundary = _capacity_end(candidate, next_start, config, video_duration, True)
        fit = _fit_tempo(candidate, max(0., boundary - earliest), unit.speed, config,
                         tempo_durations, end_boundary=boundary)
        if fit is None:
            continue
        speed, duration = fit
        if speed < config.speed_target:
            # Prefer a smaller start move at the normal target to spending all
            # available silence merely to remove the last few percent of tempo.
            target_duration = _tempo_duration(candidate, config.speed_target, config, tempo_durations)
            if earliest + target_duration <= boundary:
                speed, duration = config.speed_target, target_duration
        if speed >= unit.speed - 1e-12:
            continue
        low, high = earliest, unit.start
        for _ in range(40):
            middle = (low + high) / 2.
            probe = moved(middle)
            if middle + duration <= _capacity_end(probe, next_start, config, video_duration, True):
                low = middle
            else:
                high = middle
        candidate = moved(low)
        base = _capacity(candidate, next_start, config, video_duration, False)
        steps = tuple(step for step in unit.rescue_steps if step != "start_later")
        if candidate.start < unit.original_start - 1e-9:
            steps += ("borrow_before",)
        updated[pos] = replace(candidate, speed=speed, expected_duration=duration,
            measured_duration=None,
            borrowed_seconds=candidate.borrowed_before_seconds + max(0., duration - base),
            rescue_steps=tuple(dict.fromkeys(steps + ("natural_pacing",))))
    return tuple(updated)


def _finish(units: Sequence[Placement], config: PacingConfig,
            video_duration: float | None,
            tempo_durations: TempoDurations | None = None) -> tuple[Placement, ...]:
    """Use bounded early silence for failures, then reduce avoidable acceleration.

    Each early start is anchored independently to its original source clock.
    The backward sweep rechecks the predecessor against the new actual start,
    preventing one repaired cue from overrunning a shifted following cue.
    """
    # Exhaust ordinary pacing and bounded clock moves at 1.5x before allowing
    # faster rescue. A high emergency ceiling must not speed up every cue that
    # could instead fit with a small independent move in surrounding silence.
    preferred = replace(config, speed_soft_max=max(config.speed_cap,
        min(config.speed_soft_max, 1.5)))
    updated = list(_resolve_all(units, preferred, video_duration, tempo_durations))
    for pos in range(len(updated) - 1, -1, -1):
        unit = updated[pos]
        next_start = updated[pos + 1].start if pos + 1 < len(updated) else None
        unit = _resolve(unit, next_start, preferred, video_duration, tempo_durations)
        if unit.manual_reason and unit.raw_duration is not None and unit.text.strip():
            previous = updated[pos - 1] if pos else None
            previous_end = previous.end if previous is not None and not previous.manual_reason else (0. if previous is None else None)
            if previous_end is not None:
                available = unit.original_start - previous_end - (config.min_gap_guard if previous else 0.)
                allowance = min(config.lock_av_tolerance, config.max_borrow, max(0., available), unit.original_start)
                if allowance > 0:
                    candidate = replace(unit, start=unit.original_start - allowance,
                        borrowed_before_seconds=allowance,
                        rescue_steps=unit.rescue_steps + ("borrow_before",))
                    earliest = _resolve(candidate, next_start, preferred, video_duration, tempo_durations)
                    if not earliest.manual_reason:
                        # Find the smallest independent start advance that fits.
                        low, high = 0., allowance
                        for _ in range(40):
                            middle = (low + high) / 2.
                            trial = _resolve(replace(candidate, start=unit.original_start-middle,
                                borrowed_before_seconds=middle), next_start, preferred, video_duration, tempo_durations)
                            if trial.manual_reason:
                                low = middle
                            else:
                                high = middle
                        unit = _resolve(replace(candidate, start=unit.original_start-high,
                            borrowed_before_seconds=high), next_start, preferred, video_duration, tempo_durations)
        updated[pos] = unit
    if any(unit.manual_reason for unit in updated):
        joint = _joint_resolve(updated, preferred, video_duration, tempo_durations)
        if joint is not None:
            updated = list(joint)
    if preferred.speed_soft_max < config.speed_soft_max and any(unit.manual_reason for unit in updated):
        joint = _joint_resolve(updated, config, video_duration, tempo_durations)
        if joint is not None:
            updated = list(joint)
    # Naturalness is a separate optimization after the ordered rescue pass.
    for pos, unit in enumerate(updated):
        if unit.manual_reason or unit.raw_duration is None or unit.speed <= config.speed_target:
            continue
        next_start = updated[pos + 1].start if pos + 1 < len(updated) else None
        slot = _capacity(unit, next_start, config, video_duration, True)
        if slot > 0:
            fit = _fit_tempo(unit, slot, unit.speed, config, tempo_durations,
                end_boundary=_capacity_end(unit, next_start, config, video_duration, True))
            if fit is not None and fit[0] < unit.speed:
                speed, duration = fit
                base = _capacity(unit, next_start, config, video_duration, False)
                updated[pos] = replace(unit, speed=speed, expected_duration=duration,
                    borrowed_seconds=unit.borrowed_before_seconds + max(0., duration-base),
                    rescue_steps=tuple(dict.fromkeys(unit.rescue_steps + ("borrow_gap", "natural_pacing"))))
    return _relax_preceding_silence(updated, config, video_duration, tempo_durations)


def _round(result: PlanResult, index: int, accepted=(), rejected=()) -> RoundLog:
    # Local import keeps the dataclasses reusable by the validator.
    from .validator import validate_plan
    measured = [unit.speed for unit in result.placements if unit.measured_duration is not None]
    round_log = RoundLog(index=index, max_speed=result.config.speed_cap,
                    configured_soft_max=result.config.speed_soft_max,
                    config_fingerprint=result.config.fingerprint(),
                    config=result.config.to_dict(),
                    observed_max_speed=max(measured) if measured else None,
                    planned_max_speed=max((unit.speed for unit in result.placements), default=1.0),
                    overflow_count=result.overflow_after,
                    accepted_rewrites=tuple(accepted), rejected_rewrites=tuple(rejected))
    # The initial audit must include its own prospective configuration record;
    # auditing an empty log list falsely reports I5 on an otherwise valid plan.
    audit = validate_plan(replace(result, rounds=result.rounds + (round_log,)),
                          check_measurements=False)
    return replace(round_log,
                   invariant_failures=tuple(sorted({v.invariant for v in audit.violations})))


def plan(cues: Sequence[Cue], durations: Mapping[str | int, float] | Sequence[float],
         config: PacingConfig | None = None, *, video_duration: float | None = None,
         rewrite_callback: RewriteCallback | None = None,
         semantic_validator: SemanticValidator | None = None,
         glossary: Mapping[str, str] | None = None,
         allow_grouping: bool = True,
         tempo_durations: TempoDurations | None = None) -> PlanResult:
    """Plan measured raw clips without modifying config or discarding any cue.

    ``durations`` values are actual durations before tempo adjustment.  A rewrite
    callback must return newly measured raw durations, and its text is accepted
    only after ``semantic_validator(request, text)`` approves it.  Missing,
    malformed or rejected results leave the last valid text and duration intact.
    ``tempo_durations`` may supply complete audio measurements at exact factors,
    keyed by cue IDs, text and the unchanged raw measurement. Covered clips use
    only their natural recording or explicitly measured factors; no new factor
    is inferred from their measured duration. Missing identities retain normal
    analytical planning. The initial deterministic pass is round 0; at most ``max_rounds`` rewrite
    rounds follow.  A failed plan is reviewable data, never permission to export.
    """
    config = config or PacingConfig()
    if tempo_durations is not None and not isinstance(tempo_durations, _IndexedTempoDurations):
        tempo_durations = _IndexedTempoDurations(tempo_durations)
    ordered = tuple(sorted(cues, key=lambda cue: (cue.start, cue.index)))
    if len({cue.index for cue in ordered}) != len(ordered):
        raise ValueError("Cue indices must be unique")
    if video_duration is not None and _positive(video_duration) is None:
        raise ValueError("video_duration must be finite and positive")
    # Sequence measurements belong to input order, not the timeline sort order.
    by_id = {cue.index: _duration_for(cue, durations, pos) for pos, cue in enumerate(cues)}
    groups = group_sentences(ordered, config)
    sentence_ids = {cue.index: group.group_id for group in groups for cue in group.cues}
    initial = tuple(Placement(cue_ids=(cue.index,), text=cue.text, source_text=cue.source_text,
                              original_start=cue.start, original_end=cue.end, start=cue.start,
                              raw_duration=by_id[cue.index], sentence_id=sentence_ids[cue.index])
                    for cue in ordered)
    overflow_before = sum(unit.raw_duration is None or not _fits(
        unit.raw_duration, config.speed_cap,
        _capacity(unit, initial[pos + 1].start if pos + 1 < len(initial) else None,
                  config, video_duration, False)) for pos, unit in enumerate(initial))
    units = _resolve_all(initial, config, video_duration, tempo_durations)
    if allow_grouping:
        by_cue = {unit.index: unit for unit in units}
        regrouped = []
        for group in groups:
            members = tuple(by_cue[cue.index] for cue in group.cues)
            if (len(members) > 1 and any(unit.manual_reason for unit in members)
                    and all(unit.text.strip() and unit.raw_duration is not None for unit in members)):
                raw = sum(unit.raw_duration for unit in members) if all(
                    unit.raw_duration is not None for unit in members) else None
                regrouped.append(Placement(cue_ids=group.cue_ids, text=group.text,
                    source_text=" ".join(cue.source_text for cue in group.cues).strip(),
                    original_start=group.start, original_end=group.end, start=group.start,
                    raw_duration=raw, sentence_id=group.group_id,
                    rescue_steps=("group_redistribution",)))
            else:
                regrouped.extend(members)
        units = _resolve_all(regrouped, config, video_duration, tempo_durations)
    units = _finish(units, config, video_duration, tempo_durations)
    result = PlanResult(ordered, units, config, (), video_duration,
                        overflow_before=overflow_before,
                        glossary=tuple(sorted((glossary or {}).items())))
    result = replace(result, rounds=(_round(result, 0),))
    previous: dict[str, tuple[str, str]] = {}
    if rewrite_callback is not None and semantic_validator is None:
        # Content-changing operations need an explicit semantic check.
        units = tuple(replace(unit, manual_reason=unit.manual_reason +
                      "; semantic validation callback is required for rewriting")
                      if unit.manual_reason else unit for unit in result.placements)
        result = replace(result, placements=units)
    elif rewrite_callback is not None:
        for rewrite_round in range(1, config.max_rounds + 1):
            requests = []
            windows = placement_windows(result.placements, config, video_duration, tempo_durations=tempo_durations)
            for pos, unit in enumerate(result.placements):
                if not unit.manual_reason or syllables(unit.text) <= config.short_syllables or unit.raw_duration is None:
                    continue
                slot = windows[pos].slot_effective
                calibrated = config.syl_per_sec_p50
                if calibrated is None:
                    continue  # No guessed universal speaking rate.
                budget = math.floor(slot * calibrated * config.speed_target *
                                    (1.0 - config.rewrite_tightening) ** rewrite_round)
                if budget < config.short_syllables:
                    continue  # Never demand a one-syllable translation.
                proposal, rejection = previous.get(unit.cue_id, ("", ""))
                requests.append(RewriteRequest(unit.cue_id, unit.cue_ids, unit.text,
                    unit.source_text, slot, min(budget, syllables(unit.text)),
                    rewrite_round, proposal, rejection))
            if not requests:
                break
            candidates: dict[str, RewriteResult] = {}
            rejected = []
            for first in range(0, len(requests), config.rewrite_batch_size):
                batch = tuple(requests[first:first + config.rewrite_batch_size])
                try:
                    response = rewrite_callback(batch)
                    if not isinstance(response, Mapping):
                        raise TypeError("rewrite callback must return an id-keyed mapping")
                except Exception as exc:
                    for request in batch:
                        reason = f"Rewrite callback failure: {type(exc).__name__}: {exc}"
                        previous[request.cue_id] = ("", reason)
                        rejected.append((request.cue_id, reason))
                    continue
                for request in batch:
                    value = response.get(request.cue_id, response.get(int(request.cue_id)))
                    text = value.text if isinstance(value, RewriteResult) else (
                        value.get("text") if isinstance(value, Mapping) else None)
                    duration = value.measured_duration if isinstance(value, RewriteResult) else (
                        value.get("measured_duration") if isinstance(value, Mapping) else None)
                    reason = ""
                    if not isinstance(text, str) or not text.strip() or _positive(duration) is None:
                        reason = "Malformed rewrite: nonempty text and measured TTS duration are required"
                    elif syllables(text) > request.max_syllables:
                        reason = "Rewrite exceeds the requested syllable budget"
                    else:
                        try:
                            verdict = semantic_validator(request, text)
                            approved = verdict[0] if isinstance(verdict, tuple) else verdict
                            if approved is not True:
                                reason = str(verdict[1]) if isinstance(verdict, tuple) and len(verdict) > 1 else "Semantic validation rejected the rewrite"
                        except Exception as exc:
                            reason = f"Semantic validation failure: {type(exc).__name__}: {exc}"
                    if not reason:
                        from .validator import text_violations
                        issues = text_violations(text, request.source_text, result.glossary,
                            tuple(name for cue in ordered if cue.index in request.cue_ids
                                  for name in cue.allowed_source_names))
                        reason = "; ".join(issues)
                    if reason:
                        previous[request.cue_id] = (text if isinstance(text, str) else "", reason)
                        rejected.append((request.cue_id, reason))
                    else:
                        candidates[request.cue_id] = RewriteResult(text.strip(), float(duration))
            accepted = []
            updated = []
            for unit in result.placements:
                candidate = candidates.get(unit.cue_id)
                if candidate is not None and candidate.measured_duration < unit.raw_duration:
                    updated.append(replace(unit, text=candidate.text, raw_duration=candidate.measured_duration,
                        measured_duration=None, rescue_steps=unit.rescue_steps + ("batch_rewrite",),
                        semantic_validated=True))
                    accepted.append(unit.cue_id)
                else:
                    updated.append(unit)
                    if candidate is not None:
                        reason = "Candidate's measured TTS duration did not decrease"
                        previous[unit.cue_id] = (candidate.text, reason)
                        rejected.append((unit.cue_id, reason))
            result = replace(result, placements=_finish(updated, config, video_duration, tempo_durations))
            result = replace(result, rounds=result.rounds + (_round(result, rewrite_round, accepted, rejected),))
            if not result.manual_review:
                break
    # Explain why tiny reactions and uncalibrated inputs were not rewritten.
    explained = []
    for unit in result.placements:
        reason = unit.manual_reason
        if reason:
            if syllables(unit.text) <= config.short_syllables:
                reason += f"; <={config.short_syllables}-syllable reaction is exempt from shortening"
            elif config.syl_per_sec_p50 is None:
                reason += "; active voice has no measured calibration"
            elif rewrite_callback is None:
                reason += "; no measured semantic rewrite callback was supplied"
            elif result.rounds[-1].index >= config.max_rounds:
                reason += f"; maximum {config.max_rounds} rewrite rounds exhausted"
            explained.append(replace(unit, manual_reason=reason))
        else:
            explained.append(unit)
    return replace(result, placements=tuple(explained))


def with_measurements(result: PlanResult, durations: Mapping[str | int, float], *,
                      audio_duration: float | None = None) -> PlanResult:
    """Bind actual rendered durations, retaining absent measurements as absent."""
    units = tuple(replace(unit, measured_duration=_positive(
        durations.get(unit.index, durations.get(unit.cue_id)))) for unit in result.placements)
    return replace(result, placements=units, audio_duration=audio_duration)
