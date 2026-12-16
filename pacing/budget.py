"""Measured sentence budgets, shared by translation and the deterministic planner."""
from __future__ import annotations

import math
import re
from dataclasses import replace
from typing import Any, Iterable, Mapping

from .config import ConfigConflictError, PacingConfig
from .models import Cue, FragmentBudget, GroupBudget, SentenceGroup
from .timeline import group_sentences

SYLLABLE_COUNTER_VERSION = 3

_DIGITS = ("không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín")
_LETTERS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", ("a", "bê", "xê", "dê", "e", "ép", "giê", "hát", "i", "giây", "ca", "e lờ", "em", "en", "o", "pê", "quy", "a rờ", "ét", "tê", "u", "vê", "vê kép", "ích", "i", "dét")))
_ABBREVIATIONS = {"TP.HCM": "thành phố Hồ Chí Minh", "UBND": "ủy ban nhân dân", "USD": "đô la Mỹ", "VND": "đồng", "TTS": "ti ti ét", "AI": "ây ai", "CPU": "xi pi iu", "GPU": "gi pi iu", "TV": "ti vi", "km": "ki lô mét", "kg": "ki lô gam"}
_CJK = re.compile(r"[\u3400-\u9fff]")


def has_spoken_content(text: Any) -> bool:
    """Punctuation alone cannot provide a measurable spoken translation."""
    return isinstance(text,str) and any(char.isalnum() for char in text)


def _read_integer(value: int | str) -> str:
    """Reproducible Vietnamese cardinal reading copied from the prior counter."""
    value = int(value)
    if value == 0:
        return "không"

    def triple(number: int, full: bool = False) -> str:
        hundreds, rest = divmod(number, 100)
        tens, digit = divmod(rest, 10)
        words = [_DIGITS[hundreds], "trăm"] if hundreds or full else []
        if tens >= 2:
            words += [_DIGITS[tens], "mươi"]
        elif tens == 1:
            words += ["mười"]
        elif digit and words:
            words += ["lẻ"]
        if digit:
            words += ["mốt" if digit == 1 and tens >= 2 else "lăm" if digit == 5 and tens else _DIGITS[digit]]
        return " ".join(words)

    groups = []
    while value:
        value, part = divmod(value, 1000)
        groups.append(part)
    if len(groups) > 4:
        return " ".join(_DIGITS[int(c)] for c in str(sum(part * 1000 ** i for i, part in enumerate(groups))))
    names = ("", "nghìn", "triệu", "tỷ")
    return " ".join(triple(number, i < len(groups) - 1 and number < 100) + (" " + names[i] if i else "") for i, number in reversed(list(enumerate(groups))) if number)


def spoken_text(text: str) -> str:
    """Expand numbers, units and acronyms before budgeting spoken syllables."""
    text = str(text or "")
    text = re.sub(r"(\d)(?=(?:km|kg)\b)", r"\1 ", text)
    for key, value in sorted(_ABBREVIATIONS.items(), key=lambda item: -len(item[0])):
        text = re.sub(r"(?<!\w)" + re.escape(key) + r"(?!\w)", lambda _: value, text)
    text = text.replace("°C", "độ xê").replace("%", " phần trăm ").replace("₫", " đồng ").replace("€", " ơ rô ").replace("$", " đô la ")

    def number(match: re.Match[str]) -> str:
        token = match.group()
        sign = "âm " if token.startswith("-") else "dương " if token.startswith("+") else ""
        token = token.lstrip("+-")
        if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", token):
            return sign + _read_integer(re.sub(r"[.,]", "", token))
        if "." in token or "," in token:
            integer, decimal = re.split(r"[.,]", token, maxsplit=1)
            return sign + _read_integer(integer) + " phẩy " + " ".join(_DIGITS[int(c)] for c in decimal if c.isdigit())
        return sign + _read_integer(token)

    text = re.sub(r"(?<!\w)[+-]?\d+(?:[.,]\d+)*(?!\w)", number, text)
    text = re.sub(r"\d", lambda match: " " + _DIGITS[int(match.group())] + " ", text)
    text = re.sub(r"\b[BCDFGHJKLMNPQRSTVWXZ]{2,8}\b", lambda match: " ".join(_LETTERS[c] for c in match.group()), text)
    return text.replace("&", " và ").replace("+", " cộng ").replace("=", " bằng ").replace("/", " trên ")


def syllables(text: str) -> int:
    return len(re.findall(r"[^\W_]+(?:['’][^\W_]+)*", spoken_text(text), re.UNICODE))


def percentile(values: Iterable[float], fraction: float) -> float:
    ordered = sorted(float(value) for value in values)
    if not ordered or not 0 <= fraction <= 1 or any(not math.isfinite(value) for value in ordered):
        raise ValueError("Percentiles require finite data and a fraction between zero and one.")
    position = (len(ordered) - 1) * fraction
    low = math.floor(position)
    return ordered[low] + (ordered[min(low + 1, len(ordered) - 1)] - ordered[low]) * (position - low)


def max_syllables(budget_sec: float, syl_per_sec: float, speed_cap: float) -> int:
    values = tuple(float(x) for x in (budget_sec, syl_per_sec, speed_cap))
    if any(not math.isfinite(x) for x in values) or values[0] < 0 or values[1] <= 0 or values[2] < 1:
        raise ValueError("Budget, measured syllable rate and speed target are invalid.")
    return math.floor(values[0] * values[1] * values[2] + 1e-9)


def effective_slot(start: float, end: float, next_start: float | None = None, config: PacingConfig | None = None, *, total: float | None = None) -> float:
    config = PacingConfig.from_mapping(config)
    values = [start, end] + ([next_start] if next_start is not None else []) + ([total] if total is not None else [])
    if any(not math.isfinite(float(value)) for value in values) or start < 0 or end < start or (total is not None and total < 0):
        raise ValueError("Slot clocks must be finite and ordered.")
    if next_start is not None and next_start < start:
        raise ValueError("The next sentence must not precede the current sentence start.")
    gap_after = max(0.0, next_start - end) if next_start is not None else max(0.0, total - end) if total is not None else 0.0
    # No evidence of trailing silence means no borrowing beyond the last cue.
    borrowed = min(config.max_borrow, max(0.0, gap_after - config.min_gap_guard))
    stop = end + borrowed
    if next_start is not None:
        stop = min(stop, next_start - config.min_gap_guard)
    if total is not None:
        stop = min(stop, total)
    return max(0.0, stop - start)


def _explicit_config(config: PacingConfig | Mapping[str, Any] | None, *, overhang: float | None = None, gap: float | None = None, cap: float | None = None) -> PacingConfig:
    resolved = PacingConfig.from_mapping(config)
    changes = {name: float(value) for name, value in (("max_borrow", overhang), ("min_gap_guard", gap), ("speed_cap", cap)) if value is not None}
    if config is not None:
        for name, value in changes.items():
            if not math.isclose(getattr(resolved, name), value, rel_tol=1e-9, abs_tol=1e-9):
                raise ConfigConflictError(f"Explicit {name}={value} conflicts with the immutable run configuration {getattr(resolved, name)}.")
    return replace(resolved, **changes)


def budget_seconds(start: float, end: float, next_start: float | None = None, *, config: PacingConfig | Mapping[str, Any] | None = None, overhang: float | None = None, gap: float | None = None, total: float | None = None) -> float:
    return effective_slot(start, end, next_start, _explicit_config(config, overhang=overhang, gap=gap), total=total)


def allocate_syllables(total: int, weights: Iterable[float]) -> tuple[int, ...]:
    """Largest-remainder allocation preserves the exact group budget."""
    values = tuple(float(value) for value in weights)
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise ValueError("The syllable budget must be a nonnegative integer.")
    if not values or any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("Allocation requires finite, nonnegative weights.")
    weight_sum = sum(values)
    if weight_sum <= 0:
        values = (1.0,) * len(values)
        weight_sum = len(values)
    shares = [total * value / weight_sum for value in values]
    counts = [math.floor(share) for share in shares]
    for index in sorted(range(len(values)), key=lambda i: (-(shares[i] - counts[i]), i))[:total - sum(counts)]:
        counts[index] += 1
    return tuple(counts)


def budget_group(group: SentenceGroup, config: PacingConfig, profile: Any = None, *, speed_target: float | None = None, total_duration: float | None = None) -> GroupBudget:
    config = PacingConfig.from_mapping(config)
    if profile is not None:
        config = config.with_calibration(profile)
    if config.syl_per_sec_p50 is None:
        raise ValueError("Measured voice calibration is required before translation budgeting.")
    target = min(config.speed_cap, config.speed_target if speed_target is None else float(speed_target))
    if not math.isfinite(target) or target < 1:
        raise ValueError("Budget speed target must be finite and at least 1.")
    end = group.end
    next_start = group.next_start
    # Explicit SentenceGroup gap evidence can represent a final cue without a
    # supplied video duration; group_sentences supplies the real trailing gap.
    if next_start is None and total_duration is None and group.gap_after > 0:
        total_duration = end + group.gap_after
    slot = effective_slot(group.start, end, next_start, config, total=total_duration)
    base = min(group.duration, slot)
    borrowed = max(0.0, slot - group.duration)
    count = max_syllables(slot, config.syl_per_sec_p50, target)
    weights = [cue.duration for cue in group.cues]
    if sum(weights) <= 0:
        weights = [1.0] * len(group.cues)
    counts = allocate_syllables(count, weights)
    weight_sum = sum(weights)
    fragments = []
    for cue, weight, allocated in zip(group.cues, weights, counts):
        # The spoken Vietnamese word counter is intentionally not a Chinese
        # character counter. An entire source sentence is not a one-syllable
        # utterance simply because its glyphs contain no spaces.
        short_text = not _CJK.search(cue.text) and syllables(cue.text) <= config.short_syllables
        exempt = allocated <= config.short_syllables or short_text
        fragments.append(FragmentBudget(cue.index, slot * weight / weight_sum, allocated, None if exempt else allocated, exempt))
    fragments = tuple(fragments)
    return GroupBudget(group.group_id, group.cue_ids, base, borrowed, slot, count, target, fragments, max(0.0, group.duration - slot))


def translation_budgets(cues: Iterable[Cue], profile: Any, cap: float | None = None, *, cfg: PacingConfig | Mapping[str, Any] | None = None, overhang: float | None = None, gap: float | None = None, total: float | None = None, speed_target: float | None = None) -> dict[str, dict[str, Any]]:
    """Compatibility map consumed by existing translation prompts."""
    config = _explicit_config(cfg, overhang=overhang, gap=gap, cap=cap).with_calibration(profile)
    result: dict[str, dict[str, Any]] = {}
    for group in group_sentences(cues, config, total_duration=total):
        budget = budget_group(group, config, speed_target=speed_target, total_duration=total)
        for fragment in budget.fragments:
            result[str(fragment.cue_id)] = dict(budget_sec=round(fragment.budget_seconds, 6), slot_effective=round(fragment.budget_seconds, 6), max_syllables=fragment.max_syllables, target_syllables=fragment.target_syllables, rewrite_target=fragment.rewrite_target, tts_group_id=int(group.group_id), group_budget_sec=round(budget.slot_effective, 6), group_slot_effective=round(budget.slot_effective, 6), group_max_syllables=budget.max_syllables, group_cue_ids=list(group.cue_ids), borrow_within_group=fragment.exempt_shortening, speed_target=budget.speed_target, borrowed_sec=budget.borrowable, borrowed_from="adjacent_silence" if budget.borrowable > 0 else None, exempt_shortening=fragment.exempt_shortening, guard_reserved=budget.guard_reserved)
    return result
