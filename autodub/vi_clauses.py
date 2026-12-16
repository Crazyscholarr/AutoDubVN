"""Derive readable Vietnamese display clauses without changing source cues.

Translation and timing caches keep their original cue IDs. This presentation
pass only joins bounded continuations and returns independent Segment copies.
"""
from __future__ import annotations

import math
import re
from dataclasses import replace

from .srt_utils import Segment
from .vi_reflow import core, ends_strong, glue_pair


def _limit(cfg, name, default, ceiling):
    try:
        value = float(cfg.get(name, default))
    except (TypeError, ValueError):
        value = default
    return min(ceiling, max(0., value)) if math.isfinite(value) else default


def _display_copy(segment, use_placed):
    copy = replace(segment)
    if use_placed and segment.placed_start is not None:
        try:
            start = float(segment.placed_start)
            duration = float(segment.voice_duration or 0.)
        except (TypeError, ValueError):
            return copy
        if not math.isfinite(start) or not math.isfinite(duration):
            return copy
        duration = duration if duration > .01 else segment.duration
        copy.start, copy.end = start, round(start+duration, 6)
        copy.placed_start, copy.voice_duration = copy.start, duration
    return copy


def _explicit_boundary(left, right, max_gap):
    if right.hard_boundary or right.start-left.end > max_gap:
        return True
    for field in ('speaker', 'voice', 'scene', 'chapter'):
        before, after = getattr(left, field), getattr(right, field)
        if before is not None and after is not None and before != after:
            return True
    left_group, right_group = getattr(left, 'speech_group', None), getattr(right, 'speech_group', None)
    if left_group is not None and right_group is not None and left_group != right_group:
        return True
    # Overlapping unrelated cues cannot form a sequential continuation.
    if right.start < left.start or right.end < left.end:
        return True
    return False


def _linguistic_glue(left, right):
    if glue_pair(left, right):
        return True
    # The common noun phrase in the reported case is not in the reflow's
    # frozen phrases. Match the boundary words; leave all actual text intact.
    tail = left.split()[-1].strip('.,;:!?…"”’\')]').casefold()
    head = right.split()[0].strip('.,;:!?…"“‘\'(]').casefold()
    return (tail, head) in {('trò', 'cười')}


def _tiny_speech_tail(before, previous, current):
    """Recognize a delayed ASR word ending, rather than a new short reply.

    Some source cues contain only a final syllable in 40--120 ms after a
    pause. Synthesizing that syllable separately cannot fit its source slot.
    Its lowercase Vietnamese continuation belongs to the unfinished clause;
    the independent TTS union can include the pause without moving source cues.
    """
    words = current.text.strip().split()
    if not 1 <= len(words) <= 2 or not before or ends_strong(before):
        return False
    duration = current.end-current.start
    gap = current.start-previous.end
    if not 0.0 < duration <= .120001 or not 0.0 <= gap <= 1.400001:
        return False
    first = next((c for c in current.text if c.isalpha()), '')
    if not first.islower():
        return False
    # Replies and interjections have their own timing even when ASR made the
    # slot very short. "gan dạ" is a lexical compound, not a polite reply.
    reply = ' '.join(core(word) for word in words)
    if reply in {'á', 'à', 'a', 'ồ', 'ô', 'ừ', 'ừm', 'uh', 'vâng', 'dạ',
                 'hả', 'sao', 'không', 'đúng', 'phải', 'thôi', 'được'}:
        return core(before.split()[-1]) == 'gan' and reply == 'dạ'
    return True


def _source_speech_tail(previous, current):
    """Recover a packed Chinese ending even when VI added a sentence stop.

    Exact source text supplies the sentence evidence; repeated semantic IDs
    and an absent speaker label cannot by themselves authorize this join.
    """
    before = str(getattr(previous, 'source_text', '') or '').strip()
    tail = ''.join(str(getattr(current, 'source_text', '') or '').split())
    if (not re.search(r'[\u3400-\u4dbf\u4e00-\u9fff]', before)
            or ends_strong(before) or ';' in before or '；' in before):
        return False
    match = re.fullmatch(r'([\u3400-\u4dbf\u4e00-\u9fff]{1,3})[。？！]+["”’\')\]」』]*', tail)
    if not match:
        return False
    # These can be independent replies or vocal reactions, including when
    # the source pack gave them a very short clock after an unfinished line.
    if match[1] in {'啊', '嗯', '哼', '哦', '喔', '呀', '哈', '唉', '呃', '诶',
                    '喂', '嘘', '呸', '呵', '不', '是', '不是', '不对', '好',
                    '行', '对', '没', '没有', '是的', '可以', '等等', '停',
                    '不行', '不用', '谢谢', '再见'}:
        return False
    # 痛/快 is the compound 痛快 (satisfying), not two independent replies
    # meaning pain and fast. A packed 160 ms 快 ending needs its parent even
    # though it lies above the generic tiny-fragment threshold. Restrict the
    # exception to this exact source compound; keep every pause/owner bound.
    duration_limit = .200001 if before.endswith('痛') and match[1] == '快' else .150001
    return (0.0 < current.end-current.start <= duration_limit
            and 0.0 <= current.start-previous.end <= 1.400001)


def clause_spans(segments, cfg=None, use_placed=False, *, speech=False):
    """Return bounded (lo, hi) spans for both display and spoken sentences.

    An unfinished cue may absorb a same-owner continuation, a recognized
    phrase continuation, or a lowercase continuation. These can cross
    generated singleton semantic IDs;
    explicit scene/speaker/hard boundaries always win. Complete sentences
    stay separate. Placed mode uses the same clocks as SRT placed export.
    Speech alone may recover a tiny delayed word ending across up to 1.4 s;
    exact Chinese source endings can override an added VI sentence stop or
    capitalized name fragment. Display grouping keeps its existing boundaries.
    """
    if cfg is False or (isinstance(cfg, dict) and cfg.get('sentence_captions', True) is False):
        return [(i, i+1) for i in range(len(segments))]
    cfg = cfg or {}
    max_gap = _limit(cfg, 'vi_clause_max_gap', .7, 1.4)
    max_seconds = _limit(cfg, 'vi_clause_max_seconds', 8., 12.)
    # On-screen line length is not an audio boundary. Applying the 84-char
    # display budget to speech strands short word endings in 30--40 ms slots.
    # Speech keeps the same pause, sentence and duration boundaries, but has
    # its own bounded text budget without changing any display/source clocks.
    max_chars = int(_limit(cfg, 'tts_clause_max_chars', 240, 500) if speech else
                    _limit(cfg, 'vi_clause_max_chars', 84, 125))
    spans, lo, before = [], 0, ''
    first = None
    for index, source in enumerate(segments):
        current = _display_copy(source, use_placed)
        text = current.text.strip()
        if index == 0:
            first, before = current, text
            continue
        last_source = segments[index-1]
        previous_source = _display_copy(last_source, use_placed)
        joined = before+' '+text
        shared_speech = (getattr(last_source, 'speech_group', None) is not None and
                         getattr(last_source, 'speech_group', None) ==
                         getattr(source, 'speech_group', None))
        shared_owner = any(getattr(last_source, field, None) is not None and
                           getattr(last_source, field, None) == getattr(source, field, None)
                           for field in ('semantic_group', 'speech_group'))
        continuation = next((c for c in text if c.isalpha()), '').islower()
        # Slow speech may extend a previously bounded eight-second unit. Its
        # recorded ownership survives that fitting, with a twelve-second cap.
        duration_limit = 12. if shared_speech else max_seconds
        final_semicolon = before.rstrip('"”’\')]}').endswith((';', '；'))
        tiny_tail = speech and _tiny_speech_tail(before, previous_source, current)
        source_tail = speech and _source_speech_tail(previous_source, current)
        boundary_gap = 1.4 if tiny_tail or source_tail else max_gap
        joinable = (bool(before) and bool(text) and (not ends_strong(before) or source_tail) and not final_semicolon and
                    not _explicit_boundary(previous_source, current, boundary_gap) and
                    (shared_owner or continuation or source_tail or _linguistic_glue(before, text)))
        can_join = (joinable and len(joined) <= max_chars and
                    current.end-first.start <= duration_limit)
        if can_join:
            before = joined
        elif (joinable and source_tail and index-lo > 1 and
              len(previous_source.text.strip()+' '+text) <= max_chars and
              current.end-previous_source.start <= duration_limit):
            # Reserve a recognized closing source fragment with its immediate
            # parent instead of stranding it when the earlier group used the
            # text/time budget. Both resulting groups keep the existing bounds.
            spans.append((lo, index-1))
            lo, first = index-1, previous_source
            before = previous_source.text.strip()+' '+text
        else:
            spans.append((lo, index))
            lo, first, before = index, current, text
    if segments:
        spans.append((lo, len(segments)))
    return spans


def display_clauses(segments, cfg=None, use_placed=False) -> list[Segment]:
    """Derive independent display copies using the shared spoken clause spans.

    Merged clauses carry ``timing_anchors``: the measured clock of every
    member cue, so a later on-screen sentence split reuses those exact
    boundaries instead of re-estimating them from text length.
    """
    from .subtitle_timing import build_anchors

    out = []
    for lo, hi in clause_spans(segments, cfg, use_placed):
        first = _display_copy(segments[lo], use_placed)
        if hi-lo > 1:
            members = [_display_copy(s, use_placed) for s in segments[lo:hi]]
            last = members[-1]
            first.timing_anchors = build_anchors((m.start, m.end, s.text)
                                                 for m, s in zip(members, segments[lo:hi]))
            first.text = ' '.join(s.text.strip() for s in segments[lo:hi])
            first.end = last.end
            first.audio_path = None  # a source clip does not represent this union
            if len({s.semantic_group for s in segments[lo:hi]}) > 1:
                first.semantic_group = None
            first.allowed_source_names = tuple(dict.fromkeys(
                name for s in segments[lo:hi] for name in (s.allowed_source_names or ())))
            first.translation_warning = '; '.join(dict.fromkeys(
                s.translation_warning for s in segments[lo:hi] if s.translation_warning))
            if use_placed:
                first.placed_start = first.start
                first.voice_duration = first.duration
            else:
                first.placed_start = first.voice_duration = None
        out.append(first)
    for index, segment in enumerate(out, 1):
        segment.index = index
    return out
