"""Immutable, application-independent data carried through speech pacing."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class Cue:
    index: int
    start: float
    end: float
    text: str
    source_text: str = ""
    speaker: str | None = None
    hard_boundary: bool = False
    semantic_group: str | None = None
    scene: str | None = None
    chapter: str | None = None
    allowed_source_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.index, bool) or not isinstance(self.index, int):
            raise ValueError("Cue index must be an integer.")
        if any(not math.isfinite(float(value)) for value in (self.start, self.end)):
            raise ValueError("Cue clocks must be finite.")
        if self.start < 0 or self.end < self.start:
            raise ValueError("Cue clocks must satisfy 0 <= start <= end.")
        if not isinstance(self.text, str) or not isinstance(self.source_text, str):
            raise ValueError("Cue text and source_text must be strings.")
        object.__setattr__(self, "allowed_source_names", tuple(self.allowed_source_names))

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def cue_id(self) -> str:
        return str(self.index)

    @classmethod
    def from_object(cls, value: Any) -> "Cue":
        if isinstance(value, cls):
            return value
        names = cls.__dataclass_fields__
        if isinstance(value, Mapping):
            row = {name: value[name] for name in names if name in value}
            if "index" not in row and "cue_id" in value:
                row["index"] = int(value["cue_id"])
        else:
            row = {name: getattr(value, name) for name in names if hasattr(value, name)}
        return cls(**row)


@dataclass(frozen=True)
class SentenceGroup:
    cues: tuple[Cue, ...]
    gap_before: float = 0.0
    gap_after: float = 0.0
    next_start: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "cues", tuple(self.cues))
        if not self.cues:
            raise ValueError("A sentence group must contain at least one cue.")
        if any(not math.isfinite(float(x)) or x < 0 for x in (self.gap_before, self.gap_after)):
            raise ValueError("Sentence gaps must be finite and nonnegative.")
        if self.next_start is not None and (not math.isfinite(float(self.next_start)) or self.next_start < 0):
            raise ValueError("The next sentence clock must be finite and nonnegative.")
        if any(b.start < a.start for a, b in zip(self.cues, self.cues[1:])):
            raise ValueError("Sentence cues must remain in source clock order.")

    @property
    def group_id(self) -> str:
        return str(self.cues[0].index)

    @property
    def cue_ids(self) -> tuple[int, ...]:
        return tuple(cue.index for cue in self.cues)

    @property
    def start(self) -> float:
        return self.cues[0].start

    @property
    def end(self) -> float:
        return max(cue.end for cue in self.cues)

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def text(self) -> str:
        return " ".join(cue.text.strip() for cue in self.cues if cue.text.strip())

    @property
    def speaker(self) -> str | None:
        return self.cues[0].speaker


@dataclass(frozen=True)
class FragmentBudget:
    cue_id: int
    budget_seconds: float
    max_syllables: int
    target_syllables: int | None
    exempt_shortening: bool

    @property
    def rewrite_target(self) -> int | None:
        return self.target_syllables


@dataclass(frozen=True)
class GroupBudget:
    group_id: str
    cue_ids: tuple[int, ...]
    slot_base: float
    borrowable: float
    slot_effective: float
    max_syllables: int
    speed_target: float
    fragments: tuple[FragmentBudget, ...]
    guard_reserved: float = 0.0

    @property
    def budget_seconds(self) -> float:
        return self.slot_effective
