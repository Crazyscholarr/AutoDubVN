"""Keep recognizer clocks/text separate from already-packed display captions.

An SRT display boundary can split an observed word clock. Feeding that SRT
back through the word packer creates false missing_speech_marks and can drop
valid dialogue. Reuse preserves the display cues; focused ASR uses raw cues.
"""
from __future__ import annotations

import hashlib
import json

from ..srt_utils import Segment, load_srt_file
from .long_audio import atomic_json
from .nonspeech import (_finite_span, _read_json, load_latest_review,
                        resolve_dir, source_context)


def caption_signature(cues):
    rows = [(round(float(s.start), 3), round(float(s.end), 3), s.text.strip()) for s in cues]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode('utf-8')).hexdigest()


def _source_rows(cues):
    rows = []
    for cue in cues:
        row = dict(start=cue.start, end=cue.end, text=cue.text)
        for key in ('speaker', 'semantic_group', 'hard_boundary', 'scene', 'chapter',
                    'allowed_source_names'):
            if getattr(cue, key):
                row[key] = getattr(cue, key)
        rows.append(row)
    return rows


def _source_cues(rows):
    cues = []
    if not isinstance(rows, list):
        return None
    for index, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or not isinstance(row.get('text'), str)
                or not _finite_span(row.get('start'), row.get('end'))):
            return None
        try:
            cues.append(Segment(index=index, **row))
        except (TypeError, ValueError):
            return None
    return cues


def save_caption_artifacts(anchor, source, packed, review):
    """Commit only after the gate succeeds; retain original ASR clocks for retry."""
    root = resolve_dir(anchor)
    payload = dict(version=1, kind='asr_source_and_display_pack',
                   source_id=source_context(root).get('source_id', ''),
                   source=_source_rows(source), source_signature=caption_signature(source),
                   packed_signature=caption_signature(packed), review=list(review or []))
    atomic_json(root/'caption_artifacts.json', payload)


def load_caption_artifacts(anchor, packed=None):
    root = resolve_dir(anchor)
    context = source_context(root)
    if context.get('require_asr'):
        return None
    expected = caption_signature(packed) if packed is not None else None
    data = _read_json(root/'caption_artifacts.json', {})
    if isinstance(data, dict) and data.get('version') == 1:
        source = _source_cues(data.get('source'))
        if (source is not None and isinstance(data.get('review'), list)
                and data.get('source_id', '') == context.get('source_id', '')
                and data.get('source_signature') == caption_signature(source)
                and (expected is None or data.get('packed_signature') == expected)):
            return dict(data, source=source)
    # Recover older projects by matching the actual published pack, never by
    # picking the most recent report (it may describe a failed second packing).
    if expected is None or (context and (not context.get('allow_legacy') or
            context.get('legacy_source_id', context.get('source_id')) != context.get('source_id'))):
        return None
    directories = sorted(root.glob('caption-review-*'), key=lambda p:p.stat().st_mtime, reverse=True)
    for directory in directories:
        source_path, packed_path = directory/'source.srt', directory/'packed.needs-review.srt'
        if not source_path.is_file() or not packed_path.is_file():
            continue
        try:
            candidate = load_srt_file(str(packed_path))
            if caption_signature(candidate) != expected:
                continue
            source = load_srt_file(str(source_path))
            if not source or any(not _finite_span(s.start, s.end) for s in source):
                continue
            review = _read_json(directory/'review.json', None)
            if not isinstance(review, list):
                continue
        except (OSError, ValueError, TypeError):
            continue
        save_caption_artifacts(root, source, packed, review)
        return load_caption_artifacts(root, packed)
    return None


def reused_caption_source(anchor, packed):
    """Return original evidence while keeping reused SRT text/timing unchanged."""
    artifacts = load_caption_artifacts(anchor, packed)
    if artifacts:
        return artifacts['source'], list(artifacts['review'])
    return list(packed), list(load_latest_review(anchor).get('rows') or [])
