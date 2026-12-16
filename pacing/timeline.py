"""Build conservative sentence ownership without changing source clocks."""
from __future__ import annotations

import math
import re
from dataclasses import replace
from typing import Iterable

from .config import PacingConfig
from .models import Cue, SentenceGroup

_TERMINAL = re.compile(r'[.!?。？！…][\"”’\')\]」』》]*$')
_CJK = re.compile(r'[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]+')
_REACTIONS = frozenset(('啊', '嗯', '哦', '呀', '哈', '唉', '喂', '不', '是', '好', '对', '行', '不是', '不行', '谢谢'))
_FINAL_PARTICLES = frozenset(('啊', '呀', '吧', '吗', '嘛', '呢'))
_CLOSED_HAN_TAIL = re.compile(r'[\u3400-\u9fff][.!?。？！…]+[\"”’\')\]」』》]*')


def ends_sentence(text: str) -> bool:
    return bool(_TERMINAL.search(str(text or "").strip()))


def _singleton_codec_owner(cue: Cue) -> bool:
    """Per-cue codec defaults carry no multi-cue sentence boundary evidence."""
    return cue.semantic_group is None or cue.semantic_group in (f"sentence:{cue.index}", f"cue:{cue.index}")


def packed_source_tail(left: Cue, right: Cue, config: PacingConfig | None = None, *, first_start: float | None = None) -> bool:
    """Recognize a tiny delayed Chinese continuation before allocating budgets.

    Exact per-cue codec owners may be normalized by this source proof; explicit
    multi-cue/custom ownership, speaker and scene boundaries remain protected.
    A single closed grammatical particle may finish an unfinished Chinese
    clause; listed reactions and unclosed/compound particle suffixes cannot.
    This rule is shared with the legacy rescue API so a later join cannot create
    ownership that the original guarded timeline did not recognize.
    """
    config = PacingConfig.from_mapping(config)
    left, right = Cue.from_object(left), Cue.from_object(right)
    if right.hard_boundary or left.speaker != right.speaker:
        return False
    for name in ("scene", "chapter"):
        before, after = getattr(left, name), getattr(right, name)
        if before is not None and after is not None and before != after:
            return False
    owned = left.semantic_group is not None and left.semantic_group == right.semantic_group
    if not owned and not (_singleton_codec_owner(left) and _singleton_codec_owner(right)):
        return False
    before = str(left.source_text or (left.text if _CJK.search(left.text) else "")).strip()
    source_tail = "".join(str(right.source_text or right.text).split())
    closed_han = _CLOSED_HAN_TAIL.fullmatch(source_tail)
    particle = bool(closed_han and source_tail[0] in _FINAL_PARTICLES
                    and _CJK.search(before))
    tail = source_tail[0] if particle else source_tail.strip('.。？！!?,，;；')
    lexical_tail = tail not in _REACTIONS and not all(char in _FINAL_PARTICLES for char in tail)
    start = left.start if first_start is None else first_start
    return (bool(before) and not ends_sentence(before)
            and _CJK.fullmatch(tail) is not None
            and 1 <= len(tail) <= config.packed_tail_max_chars
            # A closed grammatical particle completes an unfinished Chinese
            # clause. Listed lexical/interjection reactions and unclosed particles
            # remain excluded; the source and timing guards still apply.
            and (particle or lexical_tail)
            and 0 < right.duration <= config.packed_tail_max_duration + 1e-9
            and 0 <= right.start - left.end <= config.packed_tail_max_gap
            and right.end - start <= config.packed_tail_max_group_seconds)


def can_join(left: Cue, right: Cue, config: PacingConfig, *, first_start: float | None = None, cue_count: int = 1) -> bool:
    """Join only close fragments of an unfinished or explicitly owned sentence."""
    if right.hard_boundary or left.speaker != right.speaker:
        return False
    # The delayed-tail proof concerns the immediately preceding fragment.
    # Earlier clauses still obey the whole-group limits checked below.
    packed = packed_source_tail(left, right, config)
    if right.start < left.start or (right.start - left.end > config.max_group_gap and not packed):
        return False
    for name in ("scene", "chapter"):
        before, after = getattr(left, name), getattr(right, name)
        if before is not None and after is not None and before != after:
            return False
    owned = left.semantic_group is not None and left.semantic_group == right.semantic_group
    if (left.semantic_group is not None or right.semantic_group is not None) and not owned and not packed:
        return False
    if not owned and ends_sentence(left.source_text or left.text):
        return False
    start = left.start if first_start is None else first_start
    # Automatic heuristics have limits; validated sentence ownership is already
    # the boundary evidence and must not be divided into fragment budgets again.
    if not owned and (cue_count >= config.max_group_cues or right.end - start > config.max_group_seconds):
        return False
    return True


def group_sentences(cues: Iterable[Cue], config: PacingConfig | None = None, *, total_duration: float | None = None) -> tuple[SentenceGroup, ...]:
    config = PacingConfig.from_mapping(config)
    rows = tuple(Cue.from_object(cue) for cue in cues)
    if any(b.start < a.start for a, b in zip(rows, rows[1:])):
        raise ValueError("Source cues must be ordered; grouping never sorts or moves source clocks.")
    if len({cue.index for cue in rows}) != len(rows):
        raise ValueError("Cue indexes must be unique.")
    if total_duration is not None:
        if not math.isfinite(total_duration) or total_duration < 0:
            raise ValueError("Video duration must be finite and nonnegative.")
        if rows and max(cue.end for cue in rows) > total_duration + config.duration_tolerance:
            raise ValueError("Source cue ends beyond the video duration.")
    groups: list[SentenceGroup] = []
    pending: list[Cue] = []
    for cue in rows:
        if pending and not can_join(pending[-1], cue, config, first_start=pending[0].start, cue_count=len(pending)):
            groups.append(SentenceGroup(tuple(pending)))
            pending = []
        pending.append(cue)
    if pending:
        groups.append(SentenceGroup(tuple(pending)))
    timed: list[SentenceGroup] = []
    for position, group in enumerate(groups):
        previous_end = groups[position - 1].end if position else 0.0
        next_start = groups[position + 1].start if position + 1 < len(groups) else None
        after = max(0.0, next_start - group.end) if next_start is not None else max(0.0, total_duration - group.end) if total_duration is not None else 0.0
        timed.append(replace(group, gap_before=max(0.0, group.start - previous_end), gap_after=after, next_start=next_start))
    return tuple(timed)


build_timeline = group_sentences
