"""One validated, immutable configuration for the entire pacing run."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Mapping


class ConfigConflictError(ValueError):
    """Two explicit settings attempted to configure the same run differently."""


@dataclass(frozen=True)
class PacingConfig:
    speed_cap: float = 1.25
    speed_soft_max: float = 1.35
    min_gap_guard: float = 0.15
    max_borrow: float = 1.2
    cut_tolerance: float = 0.05
    fade_ms: int = 30
    syl_per_sec_p50: float | None = None
    max_rounds: int = 4
    max_group_gap: float = 0.5
    max_group_seconds: float = 20.0
    max_group_cues: int = 8
    packed_tail_max_gap: float = 8.0
    packed_tail_max_duration: float = 0.25
    packed_tail_max_group_seconds: float = 12.0
    packed_tail_max_chars: int = 3
    lock_av_tolerance: float = 0.15
    duration_tolerance: float = 0.5
    manual_review_fraction: float = 0.005
    rewrite_batch_size: int = 35
    rewrite_candidates_per_group: int = 3
    rewrite_tightening: float = 0.125
    extreme_speed_threshold: float = 1.6
    speed_target: float = 1.15
    natural_speed_fraction: float = 0.9
    require_natural_speed_distribution: bool = True
    short_syllables: int = 2

    def __post_init__(self) -> None:
        if type(self.require_natural_speed_distribution) is not bool:
            raise ValueError('require_natural_speed_distribution must be boolean.')
        integer_names = ("fade_ms", "max_rounds", "max_group_cues", "packed_tail_max_chars", "rewrite_batch_size", "rewrite_candidates_per_group", "short_syllables")
        for name in integer_names:
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < (0 if name == "fade_ms" else 1):
                raise ValueError(f"{name} must be a {'nonnegative' if name == 'fade_ms' else 'positive'} integer.")
        if self.max_rounds > 4:
            raise ValueError("max_rounds must not exceed the four-round repair limit.")
        if not 30 <= self.rewrite_batch_size <= 40:
            raise ValueError("rewrite_batch_size must lie between 30 and 40 cues.")
        if not 1 <= self.rewrite_candidates_per_group <= 3:
            raise ValueError("rewrite_candidates_per_group must lie between 1 and 3.")
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name in integer_names or field.name == 'require_natural_speed_distribution' or value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{field.name} must be a finite number.")
        if not 1 <= self.speed_cap <= self.speed_soft_max:
            raise ValueError(f"Speed ceilings must satisfy 1 <= speed_cap <= speed_soft_max. "
                             f"speed_cap={self.speed_cap!r}, speed_soft_max={self.speed_soft_max!r}.")
        if not 1 <= self.speed_target <= self.speed_cap:
            raise ValueError(f"speed_target must lie between 1 and speed_cap. "
                             f"speed_target={self.speed_target!r}, speed_cap={self.speed_cap!r}.")
        if self.extreme_speed_threshold < self.speed_soft_max:
            raise ValueError("extreme_speed_threshold must be at least speed_soft_max.")
        for name in ("min_gap_guard", "max_borrow", "cut_tolerance", "max_group_gap", "packed_tail_max_gap", "lock_av_tolerance", "duration_tolerance"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be nonnegative.")
        if self.max_group_seconds <= 0:
            raise ValueError("max_group_seconds must be positive.")
        for name in ("packed_tail_max_duration", "packed_tail_max_group_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive.")
        if not 0 <= self.manual_review_fraction <= 1 or not 0 <= self.natural_speed_fraction <= 1:
            raise ValueError("Review and natural speed fractions must lie between zero and one.")
        if not 0 < self.rewrite_tightening < 1:
            raise ValueError("rewrite_tightening must lie strictly between zero and one.")
        if self.syl_per_sec_p50 is not None and self.syl_per_sec_p50 <= 0:
            raise ValueError("The measured syllable rate must be positive.")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def fingerprint(self) -> str:
        serialized = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)

    def with_calibration(self, profile: Any) -> "PacingConfig":
        if isinstance(profile, Mapping):
            value = profile.get("syl_per_sec_p50", profile.get("syl_per_sec"))
        else:
            value = getattr(profile, "syl_per_sec_p50", profile)
        if value is None:
            raise ValueError("A measured voice calibration is required before computing budgets.")
        measured = float(value)
        if self.syl_per_sec_p50 is not None and not math.isclose(self.syl_per_sec_p50, measured, rel_tol=1e-9, abs_tol=1e-9):
            raise ConfigConflictError("Voice calibration conflicts with the configured measured syllable rate.")
        return replace(self, syl_per_sec_p50=measured)

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | "PacingConfig" | None = None, *, mode: str | None = None) -> "PacingConfig":
        if isinstance(mapping, cls):
            return mapping
        if mapping is None:
            return cls()
        if not isinstance(mapping, Mapping):
            raise TypeError("Pacing configuration must be a mapping.")
        raw = dict(mapping)
        tts = raw.get("tts", {})
        if not isinstance(tts, Mapping):
            raise TypeError("tts configuration must be a mapping.")
        chosen_mode = str(mode or raw.get("tts_mode") or tts.get("mode") or raw.get("mode") or "full_text").lower()
        speed_alias = "natural_max_speed" if chosen_mode in ("natural", "natural_pacing", "natural_flow") else "max_speed"
        aliases = {speed_alias: "speed_cap", "min_gap": "min_gap_guard", "max_overhang_seconds": "max_borrow", "overhang": "max_borrow"}
        names = {field.name for field in fields(cls)}
        resolved: dict[str, Any] = {}
        origins: dict[str, str] = {}

        def assign(name: str, value: Any, origin: str) -> None:
            if value is None and name not in ("syl_per_sec_p50", "rewrite_batch_size", "rewrite_candidates_per_group"):
                return
            if name in resolved and resolved[name] != value:
                raise ConfigConflictError(f"Conflicting {name}: {origins[name]}={resolved[name]!r}, {origin}={value!r}.")
            resolved[name] = value
            origins[name] = origin

        def consume(source: Mapping[str, Any], origin: str, *, strict: bool = False) -> None:
            for key, value in source.items():
                if key in names:
                    assign(key, value, f"{origin}.{key}")
                elif key in aliases:
                    assign(aliases[key], value, f"{origin}.{key}")
                elif strict and key not in ("max_speed", "natural_max_speed"):
                    raise ValueError(f"Unknown pacing option: {origin}.{key}.")

        consume(tts, "tts")
        consume(raw, "config")
        for owner, name in ((tts, "tts"), (raw, "config")):
            for nested_key in ("pacing", "pacing_config"):
                if nested_key in owner:
                    nested = owner[nested_key]
                    if not isinstance(nested, Mapping):
                        raise TypeError(f"{name}.{nested_key} must be a mapping.")
                    consume(nested, f"{name}.{nested_key}", strict=True)
        return cls(**resolved)

    @staticmethod
    def runtime_mode(mapping: Mapping[str, Any] | "PacingConfig" | None = None, *, mode: str | None = None) -> str:
        """Select the same legacy reading mode for the server and CLI."""
        if isinstance(mapping, PacingConfig) or mapping is None:
            return str(mode or "full_text").lower()
        if not isinstance(mapping, Mapping):
            raise TypeError("Pacing configuration must be a mapping.")
        tts = mapping.get("tts", {})
        if not isinstance(tts, Mapping):
            raise TypeError("tts configuration must be a mapping.")
        selected = mode or mapping.get("tts_mode") or tts.get("mode") or mapping.get("mode")
        if selected:
            selected = str(selected).lower()
            if selected in ("natural", "natural_pacing", "natural_flow"):
                return "natural"
            return "full_text" if selected in ("full_text", "fulltext") else "strict"
        if mapping.get("fit_full_text", tts.get("fit_full_text", False)):
            return "full_text"
        return "natural" if mapping.get("natural_pacing", tts.get("natural_pacing", True)) else "strict"

    @classmethod
    def from_runtime(cls, mapping: Mapping[str, Any] | "PacingConfig" | None = None, *,
                     mode: str | None = None, adaptations: list[dict[str, Any]] | None = None) -> "PacingConfig":
        """Resolve legacy application speeds without relaxing canonical policy.

        Old UI speeds describe a nominal reading limit and may predate the
        measured soft ceiling. Only those aliases receive a recorded migration;
        a declared canonical speed_cap remains subject to the strict parser.
        Low legacy limits constrain both measured ceilings so 1.0 disables
        acceleration. Inputs and persisted configuration are never modified.
        """
        if isinstance(mapping, cls) or mapping is None:
            return cls.from_mapping(mapping, mode=mode)
        if not isinstance(mapping, Mapping):
            raise TypeError("Pacing configuration must be a mapping.")
        chosen_mode = cls.runtime_mode(mapping, mode=mode)
        raw = dict(mapping)
        tts = raw.get("tts", {})
        if not isinstance(tts, Mapping):
            raise TypeError("tts configuration must be a mapping.")
        tts = dict(tts)
        if "tts" in raw:
            raw["tts"] = tts
        sources = [(tts, "tts"), (raw, "config")]
        for owner, origin in tuple(sources):
            for nested_key in ("pacing", "pacing_config"):
                if nested_key in owner:
                    nested = owner[nested_key]
                    if not isinstance(nested, Mapping):
                        raise TypeError(f"{origin}.{nested_key} must be a mapping.")
                    owner[nested_key] = dict(nested)
                    sources.append((owner[nested_key], f"{origin}.{nested_key}"))
        if any("speed_cap" in source for source, _ in sources):
            return cls.from_mapping(mapping, mode=chosen_mode)

        def declared(name: str) -> Any:
            found = [(source[name], f"{origin}.{name}") for source, origin in sources
                     if name in source and source[name] is not None]
            if not found:
                return None
            value, origin = found[0]
            for other, other_origin in found[1:]:
                if value != other:
                    raise ConfigConflictError(
                        f"Conflicting {name}: {origin}={value!r}, {other_origin}={other!r}.")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be a finite number.")
            return value

        maximum, natural = declared("max_speed"), declared("natural_max_speed")
        for name, value in (("max_speed", maximum), ("natural_max_speed", natural)):
            if value is not None and value < 1:
                raise ValueError(f"{name} must be at least 1.")
        relevant = [value for value in (maximum, natural) if value is not None] if chosen_mode == "natural" else (
            [] if maximum is None else [maximum])
        if not relevant:
            return cls.from_mapping(mapping, mode=chosen_mode)

        defaults = cls()
        requested = min(relevant)
        soft = declared("speed_soft_max")
        soft = defaults.speed_soft_max if soft is None else soft
        target = declared("speed_target")
        target = defaults.speed_target if target is None else target
        changes: list[dict[str, Any]] = []

        def record(field: str, before: Any, after: Any, reason: str) -> None:
            if before != after:
                changes.append(dict(field=field, before=before, after=after, reason=reason))

        if chosen_mode == "natural" and natural is not None and maximum is not None:
            record("speed_cap", natural, requested,
                   "Natural reading uses the lower of max_speed and natural_max_speed.")
        cap = requested
        if cap > soft:
            cap = min(defaults.speed_cap, soft)
            record("speed_cap", requested, cap,
                   "Legacy speed exceeds the measured soft ceiling; use the measured nominal default without raising the soft ceiling.")
        elif requested < defaults.speed_cap:
            reduced_soft = min(soft, requested)
            record("speed_soft_max", soft, reduced_soft,
                   "A reduced legacy speed limit also bounds measured rescue acceleration.")
            soft = reduced_soft
        if target == defaults.speed_target and target > cap:
            record("speed_target", target, cap,
                   "The default reading target must fit the reduced legacy speed limit.")
            target = cap

        # Replace every selected speed alias consistently, then let the strict
        # parser retain all other aliases, duplicate conflicts and option checks.
        selected_alias = "natural_max_speed" if chosen_mode == "natural" else "max_speed"
        for source, _ in sources:
            source.pop("max_speed", None)
            source.pop("natural_max_speed", None)
            if "speed_soft_max" in source:
                source["speed_soft_max"] = soft
            if "speed_target" in source and source["speed_target"] == defaults.speed_target:
                source["speed_target"] = target
        raw[selected_alias] = cap
        raw["speed_soft_max"] = soft
        raw["speed_target"] = target
        resolved = cls.from_mapping(raw, mode=chosen_mode)
        if adaptations is not None:
            adaptations.extend(changes)
        return resolved
