"""Chạy pipeline 4 bước (ASR -> dịch -> TTS -> render) trong luồng nền.

Đây là bản GUI của main.py: cùng các bước nhưng đọc/ghi dữ liệu qua project
của giao diện (rows), có tiến độ %, có huỷ giữa chừng và có cắt đoạn (span).
"""
from __future__ import annotations
from ..semantic import copy_metadata, restore_metadata, sync_cue_text
from ..vi_export import save_vi_srt_file, load_vi_srt_file
from ..vi_clauses import display_clauses

import hashlib
import math
import os
import json
import shutil
import time
import traceback
from dataclasses import replace
from pathlib import Path
from typing import Dict, List, Optional

from .. import srt_utils, overlays, speechmap
from ..timeline import MAX_START_DRIFT_SECONDS, resolve_sync_mode, summarize
from ..srt_utils import Segment
from ..utils import ffprobe_duration, start_process_log
from ..media_clock import apply_picture_clock, refresh_project_clocks, sidecar_path
from ..video.sync_check import SyncCheckFailed, assert_sync_allows_render
from .state import (HERE, STATE, PROJECTS, _LOCK, current_cancel_event,
                    bump_rev, _log, _progress, _find)
from .helpers import (
    _call_filtered, _find_existing_dub_audio, _fmt_span_range, _fmt_span_time,
)
from .config_api import _load_cfg, _translation_api_params
from .projects import (get_project, _save_project_state, _active_media_span, _run_stem_for_project,
                       _project_rows_for_span, _segments_from_rows,
                       _rows_from_segments, _sync_project_rows_for_span,
                       _load_local_rows_from_srt, _polish_project_vi,
                       _finalize_project_vi,
                       _split_project_vi_on_punctuation,
                       _prepare_project_src_for_translation,
                       _render_project_for_span,
                       _load_existing_segments_into_project)
from .render import render_with_layers, render_with_layers_chunked


def _verified_previous_translations(rows, path):
    """Retain last good translations only across identical source text/clocks."""
    try:
        with open(path,encoding='utf-8') as handle:
            previous={r['id']:r for r in json.load(handle)['rows']}
    except (OSError,ValueError,KeyError,TypeError):
        previous={}
    result={}
    for i,row in enumerate(rows,1):
        old=previous.get(i,{})
        if (old.get('src')==row.get('src') and old.get('start')==row['start']
                and old.get('end')==row['end'] and isinstance(old.get('vi'),str) and old['vi'].strip()):
            result[str(i)]=old['vi']
    return result


def _translate_with_source_retry(segs, translate, on_retry):
    """Retry from immutable source clocks/text; validated work resumes through cache."""
    from ..translate.cache import TranslationIncomplete
    source = [replace(s) for s in segs]
    for attempt in range(2):
        try:
            translate(segs)
            return
        except TranslationIncomplete as exc:
            unresolved = set(getattr(exc, 'unresolved_cue_ids', ()) or ())
            completed = []
            for old, current in zip(source, segs):
                if current.index != old.index or (current.start, current.end) != (old.start, old.end):
                    continue
                if unresolved:
                    # Cổng tỷ lệ có thể liệt kê cue cảnh báo trong unresolved;
                    # vẫn giữ lời Việt sạch để người dùng sửa ngay trong UI.
                    accepted = current.index not in unresolved or bool(current.translation_warning)
                else:
                    accepted = current.text != old.text
                accepted = accepted and _translation_row_ready(dict(
                    src=old.text, vi=current.text, allowed_source_names=current.allowed_source_names,
                    translation_warning=current.translation_warning))
                if accepted:
                    completed.append(replace(current))
            exc.completed_segments = tuple(completed)
            exc.original_source_segments = tuple(replace(s) for s in source)
            # The translator mutates completed cues before it raises. Feeding
            # those Vietnamese cues back as Chinese input corrupts context/cache.
            segs[:] = [replace(s) for s in source]
            if attempt or getattr(exc, 'retry_exhausted', False):
                raise
            on_retry(exc)


def _translation_row_ready(row: Dict, *, check_numbers: bool = True) -> bool:
    """Validate canonical numbers; display children require nonempty text and no residue."""
    from ..translate.cjk_residue import RESIDUE_KEYS, strip_standalone_names
    from ..translate.parse import _contains_cjk
    from ..translate.semantic import arabic_numbers
    text = str(row.get('vi') or '').strip()
    if _translation_warning_accepted(row):
        return True
    names = tuple(name for name in (row.get('allowed_source_names') or ()) if name not in RESIDUE_KEYS)
    if not text or _contains_cjk(strip_standalone_names(text, names)):
        return False
    if not check_numbers:
        return True
    source_numbers, target_numbers = arabic_numbers(row.get('src') or ''), arabic_numbers(text)
    return all(target_numbers[number] >= count for number, count in source_numbers.items())


def _translation_warning_accepted(row: Dict) -> bool:
    """Chỉ cho qua cảnh báo đã đánh dấu và có lời Việt để đọc."""
    from ..translate.cue_recovery import can_accept_warning
    from ..translate.semantic import arabic_numbers
    from ..translate.cjk_residue import RESIDUE_KEYS
    text = str(row.get('vi') or '').strip()
    names = tuple(name for name in row.get('allowed_source_names', ()) if name not in RESIDUE_KEYS)
    return bool(str(row.get('translation_warning') or '').strip()
                and can_accept_warning(text, 0, 1, allowed_names=names)
                and all(arabic_numbers(text)[number] >= count
                        for number, count in arabic_numbers(row.get('src') or '').items()))


def _assert_translation_warning_ratio(rows: List[Dict], tr: Optional[Dict] = None) -> None:
    """Chặn cảnh báo vượt ngưỡng, kể cả khi mở lại chỉ dựng giọng/xuất hình."""
    warning_ids = [i for i, row in enumerate(rows, 1) if row.get('translation_warning')]
    if not warning_ids:
        return
    threshold = float((tr or {}).get('semantic_error_threshold', 0.02))
    invalid = [i for i in warning_ids if not _translation_warning_accepted(rows[i - 1])]
    if invalid or len(warning_ids) / max(1, len(rows)) > threshold:
        from ..translate.cache import TranslationIncomplete
        raise TranslationIncomplete([1], 1, unresolved_cue_ids=invalid or warning_ids, retry_exhausted=True)


def _translation_run_identity(tr: Dict) -> Dict:
    """Nhận diện model/ngôn ngữ trước khi dùng lại SRT có sẵn."""
    provider = str(tr.get('provider', 'browser')).lower()
    model = (str(tr.get('browser_model') or 'selected-in-browser') if provider == 'browser'
             else _translation_api_params(tr, provider)[1])
    return dict(provider=provider, model=model, target_language=tr.get('target_language', 'vi'))


def _reset_translation_artifacts(out_dir: str, stem: str, cache_path: str,
                                 pr: Dict, span: Dict) -> List[str]:
    """Xóa đúng các file dịch của lượt chạy đã được người dùng xác nhận."""
    from pathlib import Path
    paths = [cache_path + suffix for suffix in ('', '.semantic.json', '.semantic.json.journal.jsonl',
             '.semantic.json.review.json', '.semantic.json.glossary.json', '.semantic-cues.json')]
    paths += [os.path.join(out_dir, stem + suffix) for suffix in (
        '.dich_cache.json', '.dich_cache.jsonl', '.glossary.json', '.translation_review.json', '.vi.srt', '.vi.srt.cues.json')]
    removed = []
    root = Path(out_dir).resolve()
    for item in paths:
        candidate = Path(item).resolve()
        if candidate.parent != root:
            raise ValueError('Đường dẫn cache dịch nằm ngoài thư mục output.')
        if candidate.is_file():
            candidate.unlink()
            removed.append(str(candidate))
    rows = _project_rows_for_span(pr, span)
    for row in rows:
        if row.get('translation_edited') or row.get('translation_author') == 'human':
            continue
        row['vi'] = ''
        row['translation_warning'] = ''
        row['semantic_group'] = None
        row['allowed_source_names'] = ()
        row.pop('translation_edited', None)
        row.pop('translation_author', None)
        for key in ('placed', 'voice_dur', 'speed', 'speech_group'):
            row.pop(key, None)
    _sync_project_rows_for_span(pr, span, rows)
    for key in ('last_translation_status', 'last_translation_identity', 'last_tts_signature', 'last_sync_check'):
        pr.setdefault('options', {}).pop(key, None)
    _save_project_state(pr)
    return removed


def edit_translation_review(job_id: int, cue_id: int, start: float, end: float,
                            source: str, text_vi: str) -> Dict:
    """Lưu sửa tay vào cả project và checkpoint đúng cue/đồng hồ gốc."""
    from ..translate.resume import update_review_cue
    with _LOCK:
        if STATE.get('running'):
            raise ValueError('Hãy dừng pipeline trước khi sửa lời Việt.')
        pr = get_project(job_id)
        if not pr or not 1 <= cue_id <= len(pr.get('segments') or ()):
            raise ValueError('Không tìm thấy cue cần sửa.')
        row = pr['segments'][cue_id - 1]
        if (str(row.get('src') or '') != source
                or round(float(row.get('start') or 0), 3) != round(start, 3)
                or round(float(row.get('end') or 0), 3) != round(end, 3)):
            raise ValueError('Cue đã thay đổi; tải lại danh sách trước khi sửa.')
        span = _active_media_span(pr)
        offset = float(span.get('start') or 0)
        rows = _project_rows_for_span(pr, span)
        matches = [i for i, item in enumerate(rows, 1) if str(item.get('src') or '') == source
                   and round(float(item['start']) + offset, 3) == round(start, 3)
                   and round(float(item['end']) + offset, 3) == round(end, 3)]
        if not matches and span.get('enabled'):
            # Bảng sửa dòng hiển thị toàn phim; cue ngoài đoạn cắt được lưu
            # trong checkpoint toàn phim và nhập lại khi chọn đoạn khác.
            duration = float(span.get('source_duration') or pr.get('duration') or 0.)
            span = dict(enabled=False, start=0., end=duration, duration=duration)
            offset = 0.
            rows = _project_rows_for_span(pr, span)
            matches = [i for i, item in enumerate(rows, 1) if str(item.get('src') or '') == source
                       and round(float(item['start']), 3) == round(start, 3)
                       and round(float(item['end']), 3) == round(end, 3)]
        if len(matches) != 1:
            raise ValueError('Cue không có ánh xạ nguồn/đồng hồ duy nhất.')
        stem, _ = _run_stem_for_project(pr, span)
        cache_path = os.path.join(HERE, 'output', stem, stem + '.translate_cache.json')
        cue = Segment(matches[0], start - offset, end - offset, source)
        saved_record = update_review_cue(cache_path, cue, text_vi.strip())
        saved_text = saved_record['text_vi']
        row['vi'], row['translation_warning'] = saved_text, ''
        row['translation_edited'] = True
        row['translation_author'] = 'human'
        summary = _refresh_translation_status(pr) or {}
        warnings = [dict(id=i, start=item.get('start'), end=item.get('end'),
                         source_text=item.get('src', ''), text_vi=item.get('vi', ''),
                         warning=item['translation_warning'])
                    for i, item in enumerate(pr.get('segments') or (), 1) if item.get('translation_warning')]
        missing_ids = summary.get('missing_cue_ids') or []
        total = int(summary.get('total_cues') or len(pr.get('segments') or ()))
        pr.setdefault('options', {})['last_translation_status'] = dict(
            summary, status='TRANSLATION_INCOMPLETE' if missing_ids else ('complete_with_warnings' if warnings else 'complete'),
            total_cues=total, completed_cues=total-len(missing_ids),
            accepted_cues=max(0, total-len(missing_ids)-len(warnings)), warning_cues=warnings)
        for key in ('last_tts_signature', 'last_sync_check', 'last_tts_pacing_status'):
            pr.setdefault('options', {}).pop(key, None)
        _save_project_state(pr)
    return dict(ok=True, cue_id=cue_id, text_vi=saved_text, human=True,
                translation_status=pr['options'].get('last_translation_status'))


def _checkpoint_human_translation_rows(rows: List[Dict], cache_path: str, *,
                                       cue_ids=None, checkpoint=None) -> None:
    """Chuyển lời đã sửa sang đúng cue của đoạn hiện tại trước khi gọi AI."""
    from ..translate.resume import CueCheckpoint, artifact_paths, update_review_cue
    for cue_id, row in enumerate(rows, 1):
        if cue_ids is not None and cue_id not in cue_ids:
            continue
        author = row.get('translation_author')
        if not (row.get('translation_edited') or author in {'human', 'codex'}):
            continue
        text = str(row.get('vi') or '').strip()
        if not text:
            continue
        cue = Segment(cue_id, float(row['start']), float(row['end']), str(row.get('src') or ''))
        if checkpoint is None:
            checkpoint = CueCheckpoint(artifact_paths(cache_path)['cues'], {})
        old = checkpoint.get(cue) or {}
        if old.get('cue_local') and old.get('text_vi') == text:
            continue
        if author == 'codex' and not row.get('translation_edited'):
            # An agent correction has the same cue-local ownership as a
            # review edit, while retaining its actual author and provenance.
            from ..translate import semantic as translation_semantic
            from ..translate.resume import load_glossary
            glossary = load_glossary(artifact_paths(cache_path)['glossary'], {})
            obj = translation_semantic._translation_object(dict(cues=[[cue_id, text]]))
            translation_semantic.translated_validator([cue], {cue_id: 0}, glossary, 'han_viet')(obj)
            checkpoint.save([(cue, dict(old, status='ok', text_vi=text, warning='', error='',
                                       human=False, edited_by='codex', cue_local=True))])
        else:
            update_review_cue(cache_path, cue, text)


def _translation_retry_local_id(pr: Dict, span: Dict, cue_id: int) -> int:
    """Ánh xạ cue người dùng chọn vào ID cục bộ, giữ đúng nguồn và đồng hồ."""
    if type(cue_id) is not int or not 1 <= cue_id <= len(pr.get('segments') or ()):
        raise ValueError('Không tìm thấy cue cần thử lại.')
    row = pr['segments'][cue_id - 1]
    if row.get('translation_edited') or row.get('translation_author') == 'human':
        raise ValueError('Cue đã được người sửa; chỉnh lời Việt trực tiếp để giữ bản sửa.')
    offset = float(span.get('start') or 0.)
    matches = [i for i, item in enumerate(_project_rows_for_span(pr, span), 1)
               if str(item.get('src') or '') == str(row.get('src') or '')
               and round(float(item['start']) + offset, 3) == round(float(row['start']), 3)
               and round(float(item['end']) + offset, 3) == round(float(row['end']), 3)]
    if len(matches) != 1:
        raise ValueError('Cue nằm ngoài đoạn đang chọn hoặc không có ánh xạ duy nhất.')
    return matches[0]


def _translation_summary_text(report: Dict) -> str:
    """Tóm tắt riêng câu đạt và cảnh báo, không mời tự thử lại cue đã cạn lượt."""
    warnings = report.get('warning_cues') or []
    accepted = int(report.get('accepted_cues', max(0, int(report.get('completed_cues') or 0)-len(warnings))))
    text = f"Đã dịch {accepted}/{int(report.get('total_cues') or 0)}"
    if warnings:
        ids = ', '.join(str(item['id']) for item in warnings[:8])
        if len(warnings) > 8:
            ids += ', …'
        text += f", {len(warnings)} cue cảnh báo ({ids})"
    if report.get('missing_cue_ids'):
        text += f", {len(report['missing_cue_ids'])} cue chưa có bản dịch; sửa câu hoặc thử lại từng cue."
    elif report.get('status') == 'TRANSLATION_INCOMPLETE' and warnings:
        text += '; tỷ lệ cảnh báo vượt ngưỡng, cần sửa trước khi tiếp tục.'
    else:
        text += ', có thể tiếp tục'
    return text


def _store_translation_incomplete(pr: Dict, span: Dict, local_rows: List[Dict], exc) -> Dict:
    """Keep accepted text on its source rows; never export an incomplete VI SRT."""
    source = tuple(getattr(exc, 'original_source_segments', ()) or ())
    accepted = {s.index: s for s in (getattr(exc, 'completed_segments', ()) or ())}
    unresolved = set(getattr(exc, 'unresolved_cue_ids', ()) or ())
    unresolved.update(s.index for s in source if s.index not in accepted)
    offset = float(span.get('start') or 0.)
    span_end = float(span.get('end') or offset+span.get('duration', 0.))
    prior = _refresh_translation_status(pr) or {}
    outside_holes = ([cue for cue in (prior.get('missing_cues') or ())
                      if float(cue['end']) <= offset or float(cue['start']) >= span_end]
                     if span.get('enabled') else [])
    missing = []
    rows_by_clock = {}
    for row in local_rows:
        key = (round(float(row.get('start') or 0.), 3), round(float(row.get('end') or 0.), 3),
               str(row.get('src') or ''))
        rows_by_clock.setdefault(key, []).append(row)
    for s in source:
        matches = rows_by_clock.get((round(s.start, 3), round(s.end, 3), s.text)) or ()
        row = matches[0] if len(matches) == 1 else None
        if row is not None and s.index in accepted:
            row['vi'] = accepted[s.index].text
            copy_metadata(accepted[s.index], row)
        else:
            unresolved.add(s.index)
            if row is not None:
                row['vi'] = ''
            cue = dict(id=s.index, start=round(offset+s.start, 3),
                       end=round(offset+s.end, 3), source=s.text)
            if not getattr(exc, 'check_source_numbers', True):
                cue['check_source_numbers'] = False
            missing.append(cue)
    missing = outside_holes+missing
    total_cues = max(len(source), len(pr.get('segments') or ())) if outside_holes else len(source)
    source_ids = {(round(cue.start, 3), round(cue.end, 3), cue.text): cue.index for cue in source}
    warnings = [dict(id=source_ids.get((round(float(row.get('start') or 0.), 3),
                        round(float(row.get('end') or 0.), 3), str(row.get('src') or '')), i),
                     start=round(offset+float(row.get('start') or 0.), 3),
                     end=round(offset+float(row.get('end') or 0.), 3), source_text=row.get('src', ''),
                     text_vi=row.get('vi', ''), warning=row['translation_warning'])
                for i, row in enumerate(local_rows, 1) if row.get('translation_warning')]
    report = dict(status='TRANSLATION_INCOMPLETE', total_cues=total_cues,
                  completed_cues=total_cues-len(missing),
                  accepted_cues=max(0, total_cues-len(missing)-len(warnings)), warning_cues=warnings,
                  missing_cue_ids=[cue['id'] for cue in missing], missing_cues=missing,
                  source_offset=offset, span_end=span_end,
                  retry_exhausted=bool(getattr(exc, 'retry_exhausted', False)))
    options = pr.setdefault('options', {})
    options['last_translation_status'] = report
    options.pop('last_tts_signature', None)
    options.pop('last_sync_check', None)
    _sync_project_rows_for_span(pr, span, local_rows)
    return report


def _mark_translation_complete(pr: Dict, span: Dict, total_cues: int) -> None:
    prior = _refresh_translation_status(pr) or {}
    start = float(span.get('start') or 0.)
    end = float(span.get('end') or start+span.get('duration', 0.))
    remaining = ([cue for cue in (prior.get('missing_cues') or ())
                  if float(cue['end']) <= start or float(cue['start']) >= end]
                 if span.get('enabled') else [])
    if remaining:
        total_cues = max(total_cues, len(pr.get('segments') or ()))
    warnings = [dict(id=i, start=row.get('start'), end=row.get('end'), source_text=row.get('src', ''),
                     text_vi=row.get('vi', ''), warning=row.get('translation_warning'))
                for i, row in enumerate(pr.get('segments') or (), 1) if row.get('translation_warning')]
    pr.setdefault('options', {})['last_translation_status'] = dict(
        status='TRANSLATION_INCOMPLETE' if remaining else ('complete_with_warnings' if warnings else 'complete'), total_cues=total_cues,
        completed_cues=total_cues-len(remaining), missing_cue_ids=[cue['id'] for cue in remaining],
        accepted_cues=max(0, total_cues-len(remaining)-len(warnings)), missing_cues=remaining, warning_cues=warnings)


def _refresh_translation_status(pr: Dict) -> Optional[Dict]:
    """Resolve saved holes from live editor rows without accepting removed/re-timed cues."""
    report = (pr.get('options') or {}).get('last_translation_status')
    if not isinstance(report, dict) or report.get('status') != 'TRANSLATION_INCOMPLETE':
        return report if isinstance(report, dict) else None
    by_clock = {}
    for row in pr.get('segments') or ():
        key = (round(float(row.get('start') or 0.), 3), round(float(row.get('end') or 0.), 3),
               str(row.get('src') or ''))
        by_clock.setdefault(key, []).append(row)
    remaining = []
    for cue in report.get('missing_cues') or ():
        key = (round(float(cue['start']), 3), round(float(cue['end']), 3), cue['source'])
        matches = by_clock.get(key) or ()
        if len(matches) != 1 or not _translation_row_ready(
                matches[0], check_numbers=cue.get('check_source_numbers', True)):
            remaining.append(cue)
    # A legacy report without clock-bound cue markers cannot be cleared merely
    # by having nonempty Vietnamese in an unrelated row.
    if not report.get('missing_cues') and report.get('missing_cue_ids'):
        return report
    missing_ids = [cue['id'] for cue in remaining]
    updated = dict(report, missing_cues=remaining, missing_cue_ids=missing_ids,
                   completed_cues=int(report.get('total_cues') or 0)-len(missing_ids),
                   status='TRANSLATION_INCOMPLETE' if remaining else 'complete')
    pr['options']['last_translation_status'] = updated
    return updated


def _assert_translation_complete(pr: Dict, span: Dict) -> None:
    _assert_translation_warning_ratio(_project_rows_for_span(pr, span), _load_cfg().get('translation') or {})
    report = _refresh_translation_status(pr)
    if not report or report.get('status') != 'TRANSLATION_INCOMPLETE':
        return
    start = float(span.get('start') or 0.)
    end = float(span.get('end') or start+span.get('duration', 0.))
    if report.get('missing_cues'):
        missing = [cue['id'] for cue in report['missing_cues']
                   if float(cue['end']) > start and float(cue['start']) < end]
    else:
        missing = list(report.get('missing_cue_ids') or ())
    if missing:
        from ..translate.cache import TranslationIncomplete
        raise TranslationIncomplete([1], 1, unresolved_cue_ids=missing, retry_exhausted=True)


def _asr_transcribe_kwargs(a: Dict) -> Dict:
    """Tham số ASR lấy từ config.yaml; thiếu key thì dùng mặc định an toàn."""
    return {
        "backend": a.get("backend", "dialogue"),
        "language": a.get("source_language"),
        "model_size": a.get("model_size", "large-v3"),
        "device": a.get("device", "auto"),
        "compute_type": a.get("compute_type", "float16"),
        "batch_size": a.get("batch_size", 16),
        "beam_size": a.get("beam_size", 5),
        "rescue_gaps": a.get("rescue_gaps", True),
        "min_gap_seconds": a.get("min_gap_seconds", 25),
        "max_rescue_rounds": a.get("max_rescue_rounds", 2),
        "silence_db": a.get("silence_db", -45),
        "audio_gap_rescue": a.get("audio_gap_rescue", True),
        "speech_gap_seconds": a.get("speech_gap_seconds", 1.2),
        "speech_silence_db": a.get("speech_silence_db", -42.0),
        "speech_min_silence": a.get("speech_min_silence", 0.35),
        "min_coverage": a.get("min_coverage", 0.35),
        "fallback_backend": a.get("fallback_backend", "faster-whisper"),
        "hub": a.get("hub"),
        "filter_hallucinations": a.get("filter_hallucinations", True),
        "corrections": a.get("corrections"),
        "vocab_hint": a.get("vocab_hint"),
        "caption_style": a.get("caption_style"),
        "screen_max_chars": a.get("screen_max_chars"),
        "screen_min_chars": a.get("screen_min_chars"),
        "screen_max_duration": a.get("screen_max_duration"),
        "screen_hard_max_chars": a.get("screen_hard_max_chars"),
        "screen_hard_max_duration": a.get("screen_hard_max_duration"),
        "screen_gap": a.get("screen_gap"),
        "funasr_merge_length_s": a.get("funasr_merge_length_s"),
        "include_singing": a.get("include_singing", False),
        "dialogue_model": a.get("dialogue_model", "qwen3"),
        "dialogue_batch_size": a.get("dialogue_batch_size", 4),
        "visual_verify": a.get("visual_verify", True),
        "vocal_clean_asr": a.get("vocal_clean_asr", True),
        "speaker_turn_split": a.get("speaker_turn_split", True),
    }


def _tts_retry_kwargs(tc: Dict) -> Dict:
    """Số lần thử lại TTS lấy từ config, không để mặc định cứng trong code."""
    retries = tc.get("max_retries", 4)
    delay = tc.get("retry_delay", 1.2)
    try:
        retries = max(1, int(retries or 4))
    except (TypeError, ValueError):
        retries = 4
    try:
        delay = max(0.2, float(delay or 1.2))
    except (TypeError, ValueError):
        delay = 1.2
    return {"max_retries": retries, "retry_base_delay": delay}


_TTS_SIGNATURE_KEYS = (
    "engine", "voice_mode", "narrator_voice", "narrator_pitch", "base_rate",
    "max_speed", "min_gap", "max_overhang_seconds", "sync_offset_seconds",
    "lock_av", "max_start_drift_seconds", "trim_overflow",
    "natural_pacing", "natural_max_speed", "fit_full_text", "pacing", "measured_tts_budget",
)


def _tts_input_signature(local_rows: List[Dict], opt: Dict, tc: Dict,
                         tr: Dict, duration: float) -> str:
    """Fingerprint exactly the project state that produced ``dub.wav``.

    Render is intentionally a read-only consumer of a successful TTS run.
    Binding text, clocks, placement and effective voice settings prevents a
    manually edited subtitle (or changed voice) from being muxed with stale
    audio while still looking like a successful export.
    """
    cues = []
    for row in local_rows or []:
        cues.append([
            round(float(row.get("start", 0.0) or 0.0), 3),
            round(float(row.get("end", 0.0) or 0.0), 3),
            str(row.get("vi") or row.get("src") or ""),
            str(row.get("src") or ""),
            [row.get(key) for key in ("semantic_group", "speech_group", "speaker", "hard_boundary", "scene", "chapter")],
            (None if row.get("placed") is None
             else round(float(row.get("placed") or 0.0), 3)),
            (None if row.get("voice_dur") is None
             else round(float(row.get("voice_dur") or 0.0), 3)),
            (None if row.get("speed") is None
             else round(float(row.get("speed") or 0.0), 4)),
        ])
    settings = {
        key: opt.get(key, tc.get(key))
        for key in _TTS_SIGNATURE_KEYS
    }
    settings["natural_pacing"] = opt.get("natural_pacing", tc.get("natural_pacing", True))
    settings["natural_max_speed"] = opt.get("natural_max_speed", tc.get("natural_max_speed", 1.4))
    settings["fit_full_text"] = opt.get("fit_full_text", tc.get("fit_full_text", False))
    settings["speed_limit_policy"] = "hard-cap-1.4"
    settings["sync_mode"] = resolve_sync_mode(opt, tc)
    settings["trim_silence"] = tc.get("trim_silence", True)
    settings["semantic_groups"] = tc.get(
        "semantic_groups", tr.get("semantic_translation", True))
    settings["vieneu_voice"] = (
        opt.get("narrator_voice")
        if str(settings.get("engine") or "").lower() == "vieneu"
        else tc.get("vieneu_voice")
    )
    settings["vieneu_voices"] = tc.get("vieneu_voices")
    settings["vieneu_options"] = tc.get("vieneu_options")
    settings["capcut_options"] = tc.get("capcut_options")
    settings["tts_pacing_overrides"] = opt.get("tts_pacing_overrides", [])
    payload = {
        "version": 6,
        "sentence_captions": tr.get("sentence_captions", True),
        "sentence_settings": {k: tr.get(k, default) for k, default in (
            ("vi_clause_max_gap", .7), ("vi_clause_max_seconds", 8.),
            ("vi_clause_max_chars", 84), ("max_group_gap_ms", 1400),
            ("tts_clause_max_chars", 240),
            ("semantic_group_max_cues", 6), ("semantic_group_max_seconds", 20))},
        "duration": round(float(duration or 0.0), 3),
        "cues": cues,
        "settings": settings,
    }
    raw = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _assert_render_ready(local_rows: List[Dict], opt: Dict, tc: Dict,
                         tr: Dict, duration: float, report: Dict) -> None:
    """Require render text/settings and sync evidence from the same TTS run."""
    expected = str(opt.get("last_tts_signature") or "")
    if not expected:
        raise RuntimeError(
            "Chưa có dấu xác nhận giọng đọc cho phụ đề hiện tại. "
            "Hãy chạy 'Dựng giọng đọc' trước khi xuất video."
        )
    current = _tts_input_signature(local_rows, opt, tc, tr, duration)
    if current != expected:
        raise RuntimeError(
            "Phụ đề, timestamp hoặc cấu hình giọng đã thay đổi sau lần dựng "
            "giọng gần nhất. Hãy dựng lại giọng đọc rồi mới xuất video."
        )
    measured_policy, _ = _resolve_measured_pacing_config(tc, opt)
    if measured_policy is not None:
        speed_limit = measured_policy.speed_soft_max
    else:
        speed_limit = min(1.4, float(opt.get("max_speed", tc.get("max_speed", 1.4))))
        if (opt.get("natural_pacing", tc.get("natural_pacing", True))
                and not opt.get("fit_full_text", tc.get("fit_full_text", False))):
            speed_limit = min(speed_limit, float(opt.get(
                "natural_max_speed", tc.get("natural_max_speed", 1.4))))
    speeds = [float(row.get("speed") or 1.0) for row in local_rows]
    if any(not math.isfinite(speed) or speed > speed_limit + 1e-6 for speed in speeds):
        raise RuntimeError(
            f"Track giọng cũ có cụm vượt trần {speed_limit:.2f}x. "
            "Hãy dựng lại giọng đọc theo trần mới trước khi xuất video."
        )
    checked = str((report or {}).get("tts_signature") or "")
    effective_report = report or {}
    if checked != expected:
        effective_report = {
            "verdict": "fail",
            "block_render": True,
            "message": (
                "Chưa có kết quả kiểm tra khớp hình cho đúng track giọng hiện "
                "tại. Hãy chạy lại Dựng giọng đọc/Kiểm tra khớp hình."
            ),
        }
    assert_sync_allows_render(
        effective_report, force_export=bool(opt.get("force_export")))


def _tu_dich_lai_dong_tieng_trung(stage_name: str, segs: List[Segment],
                                  local_rows: List[Dict], dich_nhom,
                                  enabled: bool = True,
                                  raise_on_fail: bool = True,
                                  attempts: int = 2,
                                  log=_log, *, check_numbers: bool = True) -> bool:
    """Tự dịch lại đúng những dòng còn tiếng Trung, thay vì dừng cả pipeline.

    Dòng còn tiếng Trung sinh ra khi một lô dịch (nhất là chế độ browser) trả
    thiếu vài dòng lẻ - trước đây tới bước TTS/render mới bị chặn bằng
    RuntimeError và người dùng phải tự chạy lại bước Dịch. Giờ gom đúng các
    dòng bẩn, gọi lại provider đang cấu hình (qua `dich_nhom`) tối đa
    `attempts` lần; sửa được dòng nào thì ghi ngược vào `local_rows` để call
    site lưu lại project/file.

    Trả về True nếu có dòng được sửa. Câu chưa đạt và chưa có cảnh báo
    ở bản dịch canonical dừng bằng TranslationIncomplete. Sau reflow/split,
    mỗi câu con giữ nguồn cha nên không yêu cầu lặp toàn bộ số của nguồn cha.
    raise_on_fail còn trong chữ ký để tương thích lời gọi cũ; không cho lưu
    bản dịch thiếu ngay cả khi tắt tự dịch lại. Huỷ được truyền ngay ra ngoài.
    """
    from dataclasses import replace
    from ..translate.cjk_residue import apply_residual_repairs, leftover_cjk_indices
    from ..translate.cache import TranslationIncomplete

    def _dirty() -> List[int]:
        cjk = set(leftover_cjk_indices(segs))
        return [i for i, seg in enumerate(segs) if not _translation_warning_accepted(dict(
            vi=seg.text, translation_warning=seg.translation_warning)) and (i in cjk or not _translation_row_ready(dict(
            src=_row(i).get('src') or '', vi=seg.text, allowed_source_names=seg.allowed_source_names,
            translation_warning=seg.translation_warning), check_numbers=check_numbers))]

    def _liet_ke(indices: List[int]) -> str:
        sample = ", ".join(str(segs[i].index) for i in indices[:8])
        more = "" if len(indices) <= 8 else f", ... +{len(indices) - 8}"
        return sample + more

    def _row(i: int) -> Dict:
        return local_rows[i] if i < len(local_rows) else {}

    def _sources(indices=None):
        idxs = range(len(segs)) if indices is None else indices
        return [str(_row(i).get("src") or "").strip() for i in idxs]

    def _retry_source(i: int) -> str:
        src = str(_row(i).get("src") or "").strip()
        current = (segs[i].text or "").strip()
        if src:
            return src
        return current

    def _ghi_nguoc(indices=None) -> None:
        for i in (indices if indices is not None else range(len(segs))):
            if i < len(local_rows):
                local_rows[i]["vi"] = segs[i].text
                copy_metadata(segs[i], local_rows[i])

    changed = False
    repaired = apply_residual_repairs(segs, sources=_sources())
    if repaired:
        _ghi_nguoc()
        changed = True
        log(f"Đã thay {repaired} từ Trung còn sót trong câu Việt trước khi {stage_name}.",
            "ok")

    if not _dirty():
        return changed

    source_snapshot = tuple(replace(seg, text=str(_row(i).get('src') or seg.text))
                            for i, seg in enumerate(segs))

    def _attach_incomplete(error):
        unresolved = set(getattr(error, 'unresolved_cue_ids', ()) or ())
        completed = tuple(replace(seg) for original, seg in zip(source_snapshot, segs)
                          if seg.index not in unresolved and _translation_row_ready(dict(
                              src=original.text, vi=seg.text, allowed_source_names=seg.allowed_source_names,
                              translation_warning=seg.translation_warning),
                              check_numbers=check_numbers))
        accepted_ids = {seg.index for seg in completed}
        error.completed_segments = completed
        error.original_source_segments = source_snapshot
        error.unresolved_cue_ids = tuple(seg.index for seg in source_snapshot if seg.index not in accepted_ids)
        error.check_source_numbers = check_numbers
        return error

    if enabled:
        for attempt in range(1, max(1, int(attempts)) + 1):
            dirty = _dirty()
            if not dirty:
                break
            log(f"Còn {len(dirty)} câu chưa đạt trước khi {stage_name} "
                f"(dòng {_liet_ke(dirty)}) -> tự dịch lại, "
                f"lần {attempt}/{attempts}...", "warn")
            work = [replace(segs[i], text=_retry_source(i)) for i in dirty]
            try:
                dich_nhom(work)
            except InterruptedError:
                raise
            except TranslationIncomplete as e:
                unresolved = set(getattr(e, 'unresolved_cue_ids', ()) or ())
                for piece, i in zip(work, dirty):
                    original = source_snapshot[i]
                    if (piece.index == original.index
                            and (piece.start, piece.end) == (original.start, original.end)
                            and piece.index not in unresolved
                            and _translation_row_ready(dict(src=original.text, vi=piece.text,
                                                           allowed_source_names=piece.allowed_source_names,
                                                           translation_warning=piece.translation_warning))):
                        segs[i].text = piece.text
                        copy_metadata(piece, segs[i])
                _ghi_nguoc(dirty)
                if getattr(e, 'retry_exhausted', False) or attempt >= max(1, int(attempts)):
                    # The provider already validated/retried these IDs. Keep
                    # its partial work and the complete source context, including
                    # unrelated rows that were translated before this subset.
                    raise _attach_incomplete(e)
                log(f"Tự dịch lại còn thiếu: {str(e)[:200]}", "warn")
            except Exception as e:
                log(f"Tự dịch lại thất bại: {str(e)[:200]}", "warn")
            else:
                for piece, i in zip(work, dirty):
                    original = source_snapshot[i]
                    # A provider request translates the full source, even when
                    # repairing a display child: validate its numbers here.
                    if (piece.index == original.index
                            and (piece.start, piece.end) == (original.start, original.end)
                            and _translation_row_ready(dict(src=original.text, vi=piece.text,
                                                           allowed_source_names=piece.allowed_source_names,
                                                           translation_warning=piece.translation_warning))):
                        segs[i].text = piece.text
                        copy_metadata(piece, segs[i])
            apply_residual_repairs(
                [segs[i] for i in dirty], sources=_sources(dirty))
            _ghi_nguoc(dirty)
            if len(_dirty()) < len(dirty):
                changed = True

    still = _dirty()
    if still:
        error = TranslationIncomplete([1], 1, unresolved_cue_ids=[segs[i].index for i in still],
                                      retry_exhausted=bool(enabled))
        raise _attach_incomplete(error)
    elif changed:
        log(f"Đã tự dịch lại xong các dòng còn tiếng Trung trước khi {stage_name}.", "ok")
    return changed


def _hydrate_vi_onto_source(segs: List[Segment], vi_segments: List[Segment],
                            local_rows: List[Dict]) -> int:
    """Copy a matching-length VI file onto source cues after a local residue repair."""
    from ..translate.reuse import hydrate_equal_length
    return hydrate_equal_length(segs, vi_segments, local_rows)


def _gan_metadata_dich(segs: List[Segment], local_rows: List[Dict],
                       cache_path: str) -> bool:
    """Gắn lại semantic_group từ sidecar để finalize không chia lại 1-1."""
    if not segs or not cache_path:
        return False
    if not restore_metadata(segs, cache_path):
        return False
    for row, s in zip(local_rows, segs):
        copy_metadata(s, row)
    return True


def _bao_dam_ban_do_thoai(asr_mod, out_dir: str, stem: str, pr: Dict,
                          span: Dict, effective_duration: float):
    """Nạp/dựng BẢN ĐỒ THOẠI cho job hiện tại (mốc thời gian từng ký tự).

    Người dùng GUI hay bấm riêng từng bước (chỉ Dịch, chỉ Dựng giọng đọc), nên
    bước nào cũng phải tự bảo đảm có bản đồ - nếu không, đúng bước đó sẽ chia
    lại phụ đề theo tỉ lệ và làm voice lệch khỏi hình.
    """
    if speechmap.get_active() is not None:
        want = os.path.abspath(speechmap.default_path(out_dir, stem))
        bound = speechmap.active_path()
        if bound is None or os.path.abspath(bound) == want:
            return speechmap.get_active()
        speechmap.clear_active()
    try:
        return asr_mod.ensure_speech_map(
            out_dir, stem, video_path=pr.get("video"),
            trim_start=span["start"] if span.get("enabled") else 0.0,
            trim_duration=effective_duration if span.get("enabled") else None)
    except InterruptedError:
        raise
    except Exception as e:
        _log(f"Không nạp được bản đồ thoại: {e}", "warn")
        return None


def _kiem_tra_khop_hinh(vid_mod, pr: Dict, span: Dict, segs: List[Segment],
                        dub_wav: Optional[str], out_dir: str, stem: str,
                        duration: float, job_id: int, places=None,
                        native_dub_duration: Optional[float] = None) -> Dict:
    """Cắt 3 đoạn mẫu + đo lệch, lưu vào project để GUI hiện nút nghe."""
    if not dub_wav or not os.path.exists(dub_wav):
        raise RuntimeError(
            "Chưa có track giọng Việt. Hãy dựng giọng đọc trước khi kiểm tra khớp.")
    if not segs:
        raise RuntimeError("Chưa có phụ đề Việt để đối chiếu mốc hình.")
    max_drift = None
    if places:
        max_drift = max((abs(getattr(p, "drift", 0.0)) for p in places), default=0.0)
    speech_units = None
    allowed_shift = 0.35
    manifest_path = Path(out_dir, stem + '.tts_placements.json')
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        speech_units = manifest.get('units')
        from pacing.config import PacingConfig
        if manifest.get('pacing_config'):
            allowed_shift = PacingConfig.from_mapping(manifest['pacing_config']).lock_av_tolerance
    _log("Đang cắt 3 đoạn mẫu đầu/giữa/cuối để nghe khớp hình (thường dưới 1 phút)...",
         "step")
    report = vid_mod.check_dub_sync(
        pr["video"], dub_wav, segs,
        out_dir=out_dir,
        duration=duration,
        source_offset=float(span.get("start") or 0.0),
        stem=stem,
        make_previews=True,
        placements_max_drift=max_drift,
        native_dub_duration=native_dub_duration,
        speech_segments=speech_units,
        allowed_start_shift_s=allowed_shift,
    )
    compact = {k: report.get(k) for k in (
        "verdict", "ok", "block_render", "max_drift_s", "duration_short_s",
        "speech_hit_ratio", "speech_checked", "speech_hits", "early_votes",
        "message", "previews", "checked_at", "report_path",
        "native_dub_duration_s", "dub_duration_s", "allowed_start_shift_s",
        "speech_coverage_known", "expected_speech_end_s", "speech_tail_short_s",
        "native_tail_padding_s")}
    tts_signature = str(
        pr.setdefault("options", {}).get("last_tts_signature") or "")
    if tts_signature:
        compact["tts_signature"] = tts_signature
        report["tts_signature"] = tts_signature
    pr.setdefault("options", {})["last_sync_check"] = compact
    try:
        _save_project_state(pr)
    except Exception:
        pass
    bump_rev(job_id)
    kind = "ok" if report.get("verdict") == "ok" else (
        "warn" if report.get("verdict") == "warn" else "err")
    _log(report.get("message") or "Đã kiểm tra khớp hình.", kind)
    return report


def _keo_dong_ho_hinh(pr: Dict, segs: List[Segment], span: Dict,
                      out_dir: str, stem: str, audio_wav: str,
                      reset: bool) -> Dict:
    """Kéo timestamp sang PTS hình — một lần, chống nhân đôi."""
    wav = audio_wav if audio_wav and os.path.exists(audio_wav) else None
    return apply_picture_clock(
        segs,
        video_path=pr.get("video") or "",
        pr=pr,
        audio_wav=wav,
        trust_wav=bool(wav) and not span.get("enabled"),
        sidecar=sidecar_path(out_dir, stem),
        speechmap_path=speechmap.default_path(out_dir, stem),
        reset=reset,
        log_fn=_log,
    )


def _ghi_moc_sau_keo(local_rows: List[Dict], segs: List[Segment]) -> None:
    for row, s in zip(local_rows or [], segs or []):
        row["start"] = round(float(s.start), 3)
        row["end"] = round(float(s.end), 3)
        if s.end <= s.start:
            row["end"] = round(row["start"] + 0.01, 3)
        row.pop("placed", None)


def ack_caption_review(job_id: int, ranges, continue_pipeline: bool = False) -> Dict:
    """Record human-confirmed non-speech, then optionally resume without re-ASR."""
    from pathlib import Path
    from ..asr.nonspeech import (save_non_speech, filter_non_speech_cues,
                                decision_signature)
    from ..asr.long_audio import atomic_json, atomic_srt

    from .review import (review_for_job, review_payload, project_review_to_job,
                         validate_review_decisions)
    from ..asr.review import log_review_state
    job = _find(job_id)
    if not job:
        return {"ok": False, "error": "no job", "code": 404}
    pr = get_project(job_id)
    state = review_for_job(job, pr)
    root = state['review_dir']
    if not root:
        return {"ok": False, "error": "Chưa có thư mục kiểm tra hợp lệ.", "code": 400}
    try:
        incoming = validate_review_decisions(state, ranges)
    except ValueError as exc:
        return dict(review_payload(state), ok=False, code=409, error=str(exc))
    # Explicit decisions are committed first; failure propagates to HTTP (no false success).
    acked = save_non_speech(root, incoming, extra={"job_id": job_id})
    state = review_for_job(job, pr)
    log_review_state(state)
    with _LOCK:
        project_review_to_job(job, state)
    bump_rev(job_id)
    payload = dict(review_payload(state), applied=len(incoming), continue_pipeline=False)
    remaining = payload['remaining']
    _log(f"Đã lưu quyết định; còn {state['unresolved']} blocker hiệu lực.",
         "warn" if remaining else "ok")
    if not continue_pipeline:
        return payload
    if remaining:
        payload.update(ok=False, code=409,
                       error="Còn đoạn chưa xác nhận. Nghe hết rồi mới tiếp tục dịch.")
        return payload
    if state.get('prepared'):
        payload['continue_pipeline'] = True
        return payload
    pr = get_project(job_id)
    if not pr:
        return {"ok": False, "error": "Chưa có dự án video.", "code": 404}
    span = _active_media_span(pr)
    stem, _raw = _run_stem_for_project(pr, span)
    out_dir = os.path.join(HERE, "output", stem)
    os.makedirs(out_dir, exist_ok=True)
    packed = Path(root) / "packed.needs-review.srt"
    source = Path(root) / "source.srt"
    packed_segs = srt_utils.load_srt_file(str(packed)) if packed.is_file() else []
    source_segs = srt_utils.load_srt_file(str(source)) if source.is_file() else []
    # Empty is a valid filtered result, not permission to resurrect raw ASR
    # hallucinations. Raw fallback is only for legacy artifacts without a pack.
    chosen_segs = packed_segs if packed.is_file() else source_segs
    chosen_segs, removed = filter_non_speech_cues(chosen_segs, acked)
    if not chosen_segs:
        return dict(payload, ok=False, error="Không có phụ đề thoại Trung để tiếp tục.", code=400)
    asr_srt = os.path.join(out_dir, f"{stem}.asr.srt")
    src_srt = os.path.join(out_dir, f"{stem}.src.srt")
    atomic_srt(asr_srt, chosen_segs)
    atomic_srt(src_srt, chosen_segs)
    atomic_json(Path(root)/'applied-decisions.json', dict(
        source_id=state['source_id'], decision_signature=decision_signature(acked),
        retained_cues=len(chosen_segs),
        removed_cues=[dict(start=s.start, end=s.end, text=s.text) for s in removed]))
    smap = Path(root) / "speechmap.json"
    if smap.is_file():
        shutil.copy2(smap, speechmap.default_path(out_dir, stem))
    # Review artifacts use clip-local clocks. Preserve edits only for an
    # unambiguous, unchanged cue; positional matching can reuse a wrong translation.
    def cue_key(row):
        return (round(float(row['start']), 3), round(float(row['end']), 3),
                row.get('src', ''))

    previous = {}
    for row in _project_rows_for_span(pr, span):
        previous.setdefault(cue_key(row), []).append(row)
    local_rows = _load_local_rows_from_srt(src_srt)
    for index, row in enumerate(local_rows):
        matches = previous.get(cue_key(row), [])
        if len(matches) == 1:
            local_rows[index] = dict(matches[0])
    _sync_project_rows_for_span(pr, span, local_rows)
    from ..asr.artifacts import reused_caption_source, save_caption_artifacts
    raw_source, _raw_review = reused_caption_source(root, source_segs)
    save_caption_artifacts(root, raw_source, chosen_segs, state['items'])
    from ..asr.nonspeech import mark_review_prepared
    mark_review_prepared(root, state['items'], root)
    bump_rev(job_id)
    with _LOCK:
        job["status"] = "chờ"
        job["note"] = "Đã xác nhận tạp âm, không phải thoại."
        job.pop("result_status", None)
        job.pop("review_gaps", None)
    _log(f"Đã áp dụng xác nhận: giữ {len(chosen_segs)} dòng Trung, loại {len(removed)} "
         "dòng nằm trọn trong tạp âm. Sẵn sàng dịch/TTS, không nhận dạng lại.", "ok")
    payload.update(continue_pipeline=True, prepared=True, source_srt=src_srt,
                   lines=len(chosen_segs), removed_lines=len(removed))
    return payload


def _expand_rerecognize_window(start: float, end: float, duration: float,
                               min_span: float = 1.2,
                               pad_before: float = 1.5,
                               pad_after: float = 1.0):
    """Give short speech fragments enough context for another ASR attempt."""
    if not all(math.isfinite(float(v)) for v in (start, end, duration)):
        raise ValueError("Mốc thời gian phải là số hữu hạn.")
    if start < 0 or end <= start or duration <= 0 or start >= duration:
        raise ValueError("Khoảng nhận dạng nằm ngoài audio.")
    start = max(0.0, float(start))
    end = float(end)
    if duration and duration > 0:
        end = min(float(duration), end)
    if end - start >= min_span:
        return start, end, False
    padded_start = max(0.0, start - pad_before)
    padded_end = end + pad_after
    if duration and duration > 0:
        padded_end = min(float(duration), padded_end)
    if padded_end - padded_start < min_span and duration and duration > 0:
        extra = min_span - (padded_end - padded_start)
        padded_start = max(0.0, padded_start - extra)
        padded_end = min(float(duration), padded_end + extra)
    return padded_start, padded_end, True


def _range_has_cues(cues, start: float, end: float, tolerance: float = 0.05) -> bool:
    """Require continuous coverage, not merely one intersecting subtitle."""
    cursor = start
    for cue in sorted(cues, key=lambda s: (s.start, s.end)):
        if not (cue.text or "").strip() or cue.end <= cursor:
            continue
        if cue.start > cursor + tolerance:
            return False
        cursor = max(cursor, cue.end)
        if cursor >= end - tolerance:
            return True
    return False


def _restore_retry_source(originals, candidates):
    """Keep old source text if a retry recovered only part of its interval."""
    restore = []
    kept = list(candidates)
    while True:
        missing = [s for s in originals if s not in restore
                   and not _range_has_cues(kept, s.start, s.end)]
        if not missing:
            return sorted(kept + restore, key=lambda s: (s.start, s.end))
        restore.extend(missing)
        kept = [s for s in kept
                if not any(s.start < old.end and s.end > old.start for old in missing)]


def _isolate_retry_result(source, result, start, end):
    """ASR may clone/stitch the whole movie. Only commit the requested window."""
    outside = [s for s in source if s.end <= start or s.start >= end]
    inside = [s for s in source if s.start < end and s.end > start]
    # Cross-boundary candidates cannot safely replace a whole source sentence.
    candidates = [s for s in result if s.start >= start and s.end <= end]
    return sorted(outside + _restore_retry_source(inside, candidates),
                  key=lambda s: (s.start, s.end))


def _union_prior_review(prior, focused_start: float, focused_end: float,
                        recovered, review: List[Dict]) -> List[Dict]:
    """Keep withheld gaps outside the focused rerecognize span.

    Resolving one hole must not pop REVIEW_REQUIRED for the rest of the film.
    """
    out = [dict(row) for row in (review or [])]

    def _covered(start: float, end: float) -> bool:
        for row in out:
            try:
                rs = float(row.get("start") or 0.0)
                re = float(row.get("end") or 0.0)
            except (TypeError, ValueError):
                continue
            if abs(rs - start) < 0.05 and abs(re - end) < 0.05:
                return True
        return False

    for row in prior or []:
        try:
            start = float(row.get("start") or 0.0)
            end = float(row.get("end") or 0.0)
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        focused = start < focused_end and end > focused_start
        if (focused and start >= focused_start and end <= focused_end
                and _range_has_cues(recovered, start, end)):
            continue
        if _covered(start, end):
            continue
        item = dict(row)
        item["start"] = start
        item["end"] = end
        item["withheld"] = True
        item["needs_review"] = True
        item.setdefault("reason", "unresolved_speech_gap")
        out.append(item)
    return out


def rerecognize_caption_gap(job_id: int, start: float, end: float):
    """Re-ASR one withheld span in ~12s slices. Never invent Chinese text."""
    from pathlib import Path
    from .. import asr as asr_mod, speechmap, video as vid_mod
    from ..asr.attempts import Attempts
    from ..asr.detect import confirm_speech_holes
    from ..asr.merge import find_uncovered_speech_ranges, normalize_segments
    from ..asr.pipeline import _rescue_gaps
    from ..asr.long_audio import save_working, atomic_srt
    from ..asr.screen_pack import CaptionReviewRequired, last_review
    from ..asr.funasr import cached_funasr_speech_ranges
    from ..utils import ffprobe_duration
    from .helpers import _path_under

    job = None
    pr = None
    try:
        job = _find(job_id)
        pr = get_project(job_id)
        if not job or not pr:
            raise RuntimeError("Không nhận dạng lại được: thiếu job hoặc video.")
        from .review import review_for_job
        current_review = review_for_job(job, pr, base_dir=HERE)
        if any(r['reason']=='source_changed' for r in current_review['effective_blockers']):
            raise ValueError('Nguồn video đã đổi; không dùng bản kiểm tra của nguồn cũ.')
        review_dir = str(job.get("review_dir") or "")
        output_root = os.path.abspath(os.path.join(HERE, "output"))
        root = os.path.abspath(review_dir) if review_dir else ""
        safe = bool(
            root
            and os.path.isdir(root)
            and os.path.basename(root).startswith("caption-review-")
            and _path_under(output_root, root)
        )
        if not safe:
            raise ValueError("Không nhận dạng lại được: thư mục kiểm tra không hợp lệ.")
        try:
            start = float(start)
            end = float(end)
        except (TypeError, ValueError):
            raise ValueError("Không nhận dạng lại được: mốc thời gian không hợp lệ.") from None
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            raise ValueError("Không nhận dạng lại được: khoảng thời gian trống.")
        from ..asr.screen_pack import load_review_gaps
        listed = (current_review.get('items') if isinstance(current_review.get('items'), list)
                  else load_review_gaps(root) or job.get("review_gaps") or [])
        if not any(float(g.get("end") or 0) > start and float(g.get("start") or 0) < end
                   for g in listed):
            raise ValueError("Đoạn này không nằm trong danh sách cần kiểm tra.")
        cfg = _load_cfg()
        a = cfg.get("asr", {}) or {}
        asr_mod.set_caption_options(a)
        span = _active_media_span(pr)
        stem, _raw = _run_stem_for_project(pr, span)
        out_dir = os.path.join(HERE, "output", stem)
        tmp_dir = os.path.join(out_dir, "_tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        audio_wav = os.path.join(tmp_dir, "audio16k.wav")
        # Existence alone does not bind an extract to this source/trim or
        # guarantee mono 16 kHz. Reuse goes through the same validation as ASR.
        audio_wav = _call_filtered(
            vid_mod.ensure_audio, pr["video"], audio_wav,
            _kw={
                "loudnorm": a.get("loudnorm", True),
                "trim_start": span["start"] if span.get("enabled") else 0.0,
                "trim_duration": float(span["duration"]) if span.get("enabled") else None,
            },
        ) or audio_wav
        src_srt = os.path.join(out_dir, f"{stem}.src.srt")
        asr_srt = os.path.join(out_dir, f"{stem}.asr.srt")
        listed_start, listed_end = start, end
        with _LOCK:
            job["status"] = "dang chay"
            job["note"] = (
                f"Nhận dạng lại {_fmt_span_range(listed_start, listed_end)} "
                "(cắt nhỏ ~12s, không bịa chữ)."
            )
        _progress(pct=8, step="Nhận dạng lại đoạn", sub=1)
        _log(job["note"], "step")
        if current_cancel_event().is_set():
            raise InterruptedError
        duration = float(ffprobe_duration(audio_wav) or 0.0)
        start, end, padded = _expand_rerecognize_window(listed_start, listed_end, duration)
        if duration <= 0 or end - start < 0.4:
            _log("Không nhận dạng lại được: audio hoặc khoảng thời gian không dùng được.", "err")
            with _LOCK:
                job["status"] = "cần kiểm tra"
                job["result_status"] = "REVIEW_REQUIRED"
                job["note"] = "Audio hoặc khoảng thời gian không dùng được; chưa nhận dạng lại."
            return {'status': 'REVIEW_REQUIRED', 'review_dir': root}
        if padded:
            _log(
                f"Khoảng {_fmt_span_range(listed_start, listed_end)} ngắn "
                f"({listed_end - listed_start:.2f}s); nhận dạng lại kèm ngữ cảnh "
                f"{_fmt_span_range(start, end)}.",
                "info",
            )
        source_path = Path(root) / "source.srt"
        working = Path(out_dir) / f"{stem}.asr.working.srt"
        if not source_path.is_file() and working.is_file():
            source_path = working
        source_segs = srt_utils.load_srt_file(str(source_path)) if source_path.is_file() else []
        previous_pack_path = Path(root)/'packed.needs-review.srt'
        previous_pack = (srt_utils.load_srt_file(str(previous_pack_path))
                         if previous_pack_path.is_file() else list(source_segs))
        from ..asr.artifacts import load_caption_artifacts
        raw_artifacts = load_caption_artifacts(tmp_dir, source_segs)
        if raw_artifacts:
            # The source SRT in an old re-use report can itself be the published
            # pack. Keep those display cues; restore raw tokens for the decoder.
            previous_pack = list(source_segs)
            source_segs = raw_artifacts['source']
            listed = raw_artifacts['review']
        # A display boundary may split a raw ASR observation. Expand to whole
        # intersecting cues in both representations before replacing the window.
        # Repeat because either representation can expose one more boundary.
        while True:
            boundary_cues = [s for s in previous_pack + source_segs
                             if s.start < end and s.end > start]
            lo = max(0., min([start] + [s.start for s in boundary_cues]))
            hi = min(duration, max([end] + [s.end for s in boundary_cues]))
            if (lo, hi) == (start, end):
                break
            start, end = lo, hi
        # A withheld cue can already have text but lack reliable word clocks.
        # Remove that cue from the retry input so gap rescue actually calls ASR.
        # Retry its entire interval to avoid silently dropping either end.
        retry_source = [s for s in source_segs
                        if s.start < end and s.end > start]
        retry_input = [s for s in source_segs if s not in retry_source]
        forgotten = Attempts(audio_wav).forget_range(start, end)
        if forgotten:
            _log(f"Quên {forgotten} lần nhận dạng cũ trên đoạn này để thử lại.", "info")
        sm_path = Path(root) / "speechmap.json"
        if not sm_path.is_file():
            sm_path = Path(speechmap.default_path(out_dir, stem))
        existing_map = speechmap.SpeechMap.load(str(sm_path)) if sm_path.is_file() else None
        if existing_map is not None:
            speechmap.set_active(existing_map, str(sm_path))
        else:
            speechmap.clear_active()
        kw = _asr_transcribe_kwargs(a)
        if kw['backend'] in ('dialogue', 'auto'):
            from ..asr.dialogue import transcribe_dialogue, replace_review_window, LAST_REPORT
            from ..asr.screen_pack import pack
            from ..asr.gender import _prefer_clean_vocals
            retry_vocal = _prefer_clean_vocals(audio_wav) if kw.get('vocal_clean_asr', True) else None
            if retry_vocal == audio_wav:
                retry_vocal = None
            fresh, _lang = transcribe_dialogue(
                audio_wav, language=kw['language'] or 'zh', device=kw['device'],
                model_size=kw['model_size'], include_singing=kw['include_singing'],
                dialogue_model=kw['dialogue_model'], corrections=kw['corrections'],
                dialogue_batch_size=kw['dialogue_batch_size'],
                vocab_hint=kw['vocab_hint'], visual_verify=kw['visual_verify'],
                vocal_audio_path=retry_vocal,
                speaker_turn_split=bool(kw.get('speaker_turn_split', True)),
                video_path=pr['video'], video_offset=span['start'] if span.get('enabled') else 0.,
                focus=(start,end), force=True, defer_review=True)
            report = LAST_REPORT.get() or {}
            new_map = speechmap.get_active()
            segs, marks, review = replace_review_window(
                source_segs, fresh, existing_map.marks if existing_map else [],
                new_map.marks if new_map else [], listed, report, start, end)
            speechmap.set_active(speechmap.SpeechMap(marks))
            added = fresh
            # Repack only the reviewed window. Repacking unrelated display
            # cues against word clocks can create dozens of false blockers.
            focused = [s for s in segs if s.start >= start and s.end <= end]
            packed = pack(focused, review=review)
            packed += [s for s in previous_pack if s.end <= start or s.start >= end]
            packed.sort(key=lambda s:(s.start,s.end))
            _log(f"Đã kiểm tra lại {end-start:.1f}s bằng Thoại Trung v2: {len(fresh)} câu.", 'info')
        else:
            report: Dict = {}
            marks: List = []
            segs = _rescue_gaps(
                audio_wav, retry_input, duration,
                kw["backend"], kw["language"] or "zh", kw["model_size"],
                kw["device"], kw["compute_type"], int(kw["batch_size"] or 8), 5,
                float(kw["min_gap_seconds"] or 25), 3, float(kw["silence_db"] or -45),
                audio_gap_rescue=True,
                speech_gap_seconds=float(kw["speech_gap_seconds"] or 1.2),
                speech_silence_db=float(kw["speech_silence_db"] or -42),
                speech_min_silence=float(kw["speech_min_silence"] or 0.35),
                marks_out=marks,
                fallback_backend=kw.get("fallback_backend") or "faster-whisper",
                report_out=report,
                force_retry=True,
                focus=(start, end),
                max_slice=12.0,
            )
            if current_cancel_event().is_set():
                raise InterruptedError
            retry_cues = [s for s in segs if s.start < listed_end and s.end > listed_start]
            retry_result = list(segs)
            segs = _isolate_retry_result(source_segs, segs, start, end)
            kept_ids = {id(s) for s in segs}
            retry_cues = [s for s in retry_cues if id(s) in kept_ids]
            input_ids = {id(s) for s in retry_input}
            replaced = [s for s in retry_result
                        if s.start >= start and s.end <= end
                        and id(s) in kept_ids and id(s) not in input_ids]
            # Word clocks belong to the accepted text. Appending new clocks to old
            # clocks doubles word counts and can withhold the very same cue again.
            marks = [(a, b) for a, b in marks
                     if any(a >= s.start - .001 and b <= s.end + .001 for s in replaced)]
            if existing_map is not None:
                existing_map = speechmap.SpeechMap([
                    (a, b) for a, b in existing_map.marks
                    if not any(a < s.end and b > s.start for s in replaced)
                ], time_scale=existing_map.time_scale)
            extra = speechmap.SpeechMap(marks) if marks else None
            sm_save = speechmap.default_path(out_dir, stem)
            if existing_map and extra:
                speechmap.set_active(existing_map.merge(extra), sm_save)
            elif extra:
                speechmap.set_active(extra, sm_save)
            elif existing_map:
                speechmap.set_active(existing_map, sm_save)
            else:
                speechmap.clear_active()
            added = [
                s for s in segs
                if (s.text or "").strip()
                and s.end > listed_start and s.start < listed_end
                and not any(
                    abs(s.start - o.start) < 0.05 and abs(s.end - o.end) < 0.05
                    and (s.text or "") == (o.text or "")
                    for o in source_segs
                )
            ]
            _log(
                f"Nhận dạng lại {_fmt_span_range(listed_start, listed_end)}: "
                f"thêm {len(added)} câu Trung (không bịa).",
                "ok" if added else "warn",
            )
            max_chars = asr_mod._max_chars_for(kw["language"] or "zh", 80)
            focused = [s for s in segs if s.start >= start and s.end <= end]
            packed = normalize_segments(focused, max_chars)
            review = list(last_review() or [])
            packed += [s for s in previous_pack if s.end <= start or s.start >= end]
            packed.sort(key=lambda s:(s.start,s.end))
            try:
                vad = cached_funasr_speech_ranges(audio_wav, duration)
            except InterruptedError:
                raise
            except Exception:
                vad = None
            gap_s = float(kw["speech_gap_seconds"] or 1.2)
            if vad is not None:
                holes = find_uncovered_speech_ranges(
                    segs, vad, duration, min_gap=gap_s, edge_pad=0, subtitle_pad=0)
                holes, _silent = confirm_speech_holes(
                    audio_wav, holes, float(kw["speech_silence_db"] or -42))
                review += [
                    dict(reason="unresolved_speech_gap", start=a, end=b,
                         withheld=True, needs_review=True, threshold_s=gap_s,
                         detector="fsmn-vad")
                    for a, b in holes
                ]
            recovered = [s for s in packed if _range_has_cues(retry_cues, s.start, s.end)]
            # VAD-confirmed pauses need no subtitles. Require every speech island
            # in a reviewed interval, while never auto-accepting an all-silent row.
            if vad is not None:
                for row in listed:
                    ra, rb = float(row.get("start") or 0), float(row.get("end") or 0)
                    if ra < listed_start or rb > listed_end:
                        continue
                    islands = [(max(ra, a), min(rb, b)) for a, b in vad
                               if a < rb and b > ra]
                    if islands and all(_range_has_cues(retry_cues, a, b)
                                       and _range_has_cues(packed, a, b) for a, b in islands):
                        recovered.append(Segment(0, ra, rb, "covered speech"))
            has_text = _range_has_cues(recovered, listed_start, listed_end)
            if not has_text:
                review.append(dict(
                    reason="suspicious_chunk", start=listed_start, end=listed_end,
                    withheld=True, needs_review=True,
                    diagnostics={"source": "rerecognize", "empty_after_sliced_asr": True},
                ))
            review = _union_prior_review(
                listed, listed_start, listed_end, recovered, review)
        if current_cancel_event().is_set():
            raise InterruptedError
        save_working(audio_wav, segs)
        from ..asr.screen_pack import ensure_complete
        ensure_complete(packed, segs, tmp_dir, review=review, repair_report=report)
        atomic_srt(asr_srt, packed)
        atomic_srt(src_srt, packed)
        sm = speechmap.get_active()
        if sm is not None:
            path = speechmap.default_path(out_dir, stem)
            sm.save(path)
            speechmap.set_active(sm, path)
        _load_existing_segments_into_project(pr, src_srt)
        _save_project_state(pr)
        bump_rev(job_id)
        with _LOCK:
            job["status"] = "chờ"
            job["note"] = (
                f"Đã nhận dạng lại đoạn {_fmt_span_range(listed_start, listed_end)}: "
                f"{len(added)} câu Trung."
            )
            job.pop("result_status", None)
            job.pop("review_dir", None)
            job.pop("working_source", None)
            job.pop("review_gaps", None)
        _log("Cổng kiểm tra đã qua. Có thể dịch; không chạy lại cả phim.", "ok")
    except InterruptedError:
        with _LOCK:
            if job:
                job["status"] = "đã huỷ"
                job["note"] = "Đã huỷ nhận dạng lại đoạn."
        _log("Đã huỷ nhận dạng lại đoạn.", "warn")
        raise
    except CaptionReviewRequired as e:
        with _LOCK:
            if job:
                job["status"] = "cần kiểm tra"
                job["result_status"] = "REVIEW_REQUIRED"
                job["review_dir"] = getattr(e, "review_dir", "")
                job["working_source"] = getattr(e, "source_srt", "")
                job["review_gaps"] = list(getattr(e, "gaps", None) or [])
                job["note"] = str(e)[:200]
        try:
            new_source = getattr(e, "source_srt", "") or ""
            if new_source and os.path.isfile(new_source) and pr:
                _load_existing_segments_into_project(pr, new_source)
                _save_project_state(pr)
                bump_rev(job_id)
        except InterruptedError:
            raise
        except Exception:
            pass
        _log(f"CẦN KIỂM TRA sau nhận dạng lại: {e}", "warn")
        return {'status': 'REVIEW_REQUIRED', 'review_dir': job.get('review_dir', '') if job else ''}
    except Exception as e:
        with _LOCK:
            if job:
                job["status"] = "lỗi"
                job["note"] = str(e)[:200]
        _log(f"LỖI nhận dạng lại đoạn: {e}", "err")
        _log(traceback.format_exc()[-800:], "err")
        raise
    finally:
        with _LOCK:
            STATE["running"] = False


BATCH_SKIP_STATUSES = ("xong", "đang tải", "dang chay")


def batch_candidates(ids: Optional[List[int]] = None) -> List[int]:
    """Queue items a batch run should process, in queue order.

    Finished, downloading or running items are skipped; a missing file is
    never eligible. ``ids`` restricts the selection while keeping order.
    """
    wanted = None if ids is None else {int(i) for i in ids}
    out = []
    with _LOCK:
        for item in STATE["queue"]:
            if wanted is not None and int(item.get("id") or 0) not in wanted:
                continue
            if str(item.get("status") or "") in BATCH_SKIP_STATUSES:
                continue
            path = str(item.get("path") or "").strip()
            if path and os.path.isfile(path):
                out.append(int(item["id"]))
    return out


def run_queue_batch(job_ids: List[int], steps: List[str]):
    """Run several queue items one after another in a single background job.

    One video failing or needing review does not stop the rest; Cancel stops
    the current video and the remaining queue.
    """
    from .state import current_cancel_event
    event = current_cancel_event()
    total = len(job_ids)
    results = []
    try:
        for number, jid in enumerate(job_ids, 1):
            if event is not None and event.is_set():
                raise InterruptedError("Đã huỷ hàng đợi.")
            job = _find(jid)
            name = (job or {}).get("name") or f"#{jid}"
            if not job or not os.path.isfile(str(job.get("path") or "")):
                results.append(dict(id=jid, name=name, status="skipped"))
                continue
            with _LOCK:
                STATE["running"] = True
                STATE["batch"] = dict(index=number, total=total, id=jid, name=name,
                                      done=[dict(r) for r in results])
            _log(f"Hàng đợi {number}/{total}: {name}", "step")
            try:
                outcome = run_pipeline(jid, list(steps)) or {}
                status = str(outcome.get("status") or "ok")
            except InterruptedError:
                results.append(dict(id=jid, name=name, status="cancelled"))
                raise
            except Exception as exc:  # keep going with the next video
                status = "error"
                _log(f"Video {name} lỗi, chuyển sang video kế tiếp: {exc}", "warn")
            results.append(dict(id=jid, name=name, status=status))
    finally:
        ok = sum(r["status"] in ("ok", "complete_with_warnings") for r in results)
        review = sum(r["status"] not in ("ok", "complete_with_warnings", "error",
                                         "skipped", "cancelled") for r in results)
        failed = sum(r["status"] == "error" for r in results)
        _log(f"Hàng đợi xong: {ok}/{total} video hoàn tất, {review} cần kiểm tra, "
             f"{failed} lỗi.", "ok" if ok == total else "warn")
        with _LOCK:
            STATE["running"] = False
            STATE["batch"] = None
    return {"status": "batch", "results": results}


def run_pipeline(job_id: int, steps: List[str], reset_translation: bool = False,
                 retry_translation_cue_id: Optional[int] = None,
                 repair_tts_pacing: bool = False):
    """steps ⊂ {asr, translate, tts, sync_check, render}. Chạy trong luồng riêng."""
    if type(repair_tts_pacing) is not bool:
        raise ValueError('repair_tts_pacing phải là boolean.')
    blocked_review = None
    job = _find(job_id)
    if job and 'asr' not in steps:
        try:
            from .review import review_for_job
            from ..asr.review import log_review_state
            state = review_for_job(job, get_project(job_id))
            log_review_state(state)
            if state['effective_blockers']:
                from .review import project_review_to_job
                with _LOCK:
                    project_review_to_job(job, state)
                blocked_review = dict(status='REVIEW_REQUIRED',review_dir=state['review_dir'],
                                      effective_blockers=state['effective_blockers'])
            elif state['review_dir'] and not state.get('prepared'):
                # Materialize reviewed source artifacts without re-running ASR.
                prepared = ack_caption_review(job_id, [], continue_pipeline=True)
                if not prepared.get('continue_pipeline'):
                    blocked_review = dict(status='REVIEW_REQUIRED',error=prepared.get('error'))
        except InterruptedError:
            with _LOCK:
                STATE['running'] = False
                job.update(status='đã huỷ', note='Đã huỷ theo yêu cầu.')
            raise
        except Exception as exc:
            with _LOCK:
                STATE['running'] = False
                job.update(status='lỗi', note=str(exc)[:200])
            raise
    if blocked_review is not None:
        with _LOCK:
            STATE['running'] = False
        return blocked_review
    if job:
        for key in ('result_status','review_dir','working_source','review_gaps','muted_voice_lines'):
            job.pop(key,None)
    try:
        run_options = {}
        if reset_translation:
            run_options['reset_translation'] = True
        if retry_translation_cue_id is not None:
            run_options['retry_translation_cue_id'] = retry_translation_cue_id
        if repair_tts_pacing:
            run_options['repair_tts_pacing'] = True
        _run_pipeline(job_id, steps, **run_options)
        job = _find(job_id)
        if job and job.get('result_status') == 'REVIEW_REQUIRED':
            return {'status': 'REVIEW_REQUIRED', 'review_dir': job.get('review_dir'),
                    'working_source': job.get('working_source')}
        if job and job.get("result_status") == "SYNC_CHECK_FAILED":
            return {
                "status": "SYNC_CHECK_FAILED",
                "report": job.get("last_sync_check") or {},
            }
        if job and job.get('result_status') == 'TRANSLATION_INCOMPLETE':
            return {'status': 'TRANSLATION_INCOMPLETE',
                    'translation_status': job.get('translation_status') or {}}
        if job and job.get("status") == "lỗi":
            raise RuntimeError(job.get("note") or "Pipeline thất bại.")
        if job and job.get('muted_voice_lines') and not job.get('result_status'):
            with _LOCK:
                job['result_status'] = 'complete_with_warnings'
        if job and job.get('result_status') == 'complete_with_warnings':
            return {'status': 'complete_with_warnings',
                    'translation_status': job.get('translation_status') or {},
                    'muted_voice_lines': job.get('muted_voice_lines') or []}
        if job and job.get('result_status') == 'TTS_PACING_REQUIRED':
            return {'status': 'TTS_PACING_REQUIRED', 'tts_overflow': job.get('tts_overflow') or {}}
        if job and job.get("status") == "lỗi":
            raise RuntimeError(job.get("note") or "Pipeline thất bại.")
    except InterruptedError:
        with _LOCK:
            job = _find(job_id)
            if job:
                job.update(status='đã huỷ', note='Đã huỷ theo yêu cầu.')
        raise
    except Exception as exc:
        with _LOCK:
            job = _find(job_id)
            if job:
                job.update(status="lỗi", note=str(exc)[:200])
        _log(f"Pipeline không hoàn tất: {exc}", "err")
        raise
    finally:
        # Config loading, path creation and project initialization can fail
        # before the processing loop's own try/finally is entered.
        with _LOCK:
            STATE["running"] = False
            project = PROJECTS.get(job_id)
            if project:
                try:
                    _save_project_state(project)
                except Exception:
                    pass  # _save_project_state logs the persistence failure


def _resolve_measured_pacing_config(tts_settings: Dict, project_options: Dict):
    """Freeze the UI/file policy before media preparation or any provider call."""
    if not bool(project_options.get('measured_tts_budget',
                                    tts_settings.get('measured_tts_budget', False))):
        return None, []
    from pacing.config import PacingConfig
    effective = dict(tts_settings, **project_options)
    effective['pacing'] = dict(tts_settings.get('pacing', {}),
                               **project_options.get('pacing', {}))
    adaptations = []
    policy = PacingConfig.from_runtime(effective, adaptations=adaptations)
    return policy, adaptations


def _run_pipeline(job_id: int, steps: List[str], reset_translation: bool = False,
                  retry_translation_cue_id: Optional[int] = None,
                  repair_tts_pacing: bool = False):
    if type(repair_tts_pacing) is not bool or (repair_tts_pacing and (
            steps != ['tts'] or reset_translation or retry_translation_cue_id is not None)):
        raise ValueError('Tự rút gọn chỉ chạy dựng giọng, không xóa dịch hoặc thử lại cue.')
    init_started = time.monotonic()
    from .. import asr as asr_mod, translate as tr_mod, tts as tts_mod, video as vid_mod

    job = _find(job_id)
    pr = get_project(job_id)
    if not job or not pr:
        with _LOCK:
            STATE["running"] = False
        if job:
            _log("Chưa có file video — hãy đợi tải xong trước khi lồng tiếng.", "err")
        raise RuntimeError("Không chạy được pipeline: thiếu job hoặc dự án video.")

    cfg = _load_cfg()
    a, tr, tc, vo = cfg.get("asr", {}), dict(cfg.get("translation", {})), \
        cfg.get("tts", {}), cfg.get("video", {})
    pacing_config, pacing_adaptations = _resolve_measured_pacing_config(
        tc, pr.get('options', {}))
    if pacing_adaptations:
        _log('PACING LEGACY CONFIG ADAPTATION ' + json.dumps(
            pacing_adaptations, sort_keys=True, ensure_ascii=False), 'info')
    asr_mod.set_caption_options(a)

    span = None
    refresh_project_clocks(pr, log_fn=_log)
    span = _active_media_span(pr)
    if retry_translation_cue_id is not None:
        if reset_translation or steps != ['translate']:
            raise ValueError('Thử lại một cue chỉ chạy dịch và không xóa cache.')
        local_retry_id = _translation_retry_local_id(pr, span, retry_translation_cue_id)
        tr.update(semantic_retry_cue_ids=[local_retry_id], semantic_manual_retry=True,
                  semantic_glossary_prepass=False, semantic_translation=True,
                  reuse_existing=False, keep_source_timing=True)
    stem, raw_stem = _run_stem_for_project(pr, span)
    speechmap.clear_active()
    effective_duration = float(span["duration"])
    out_dir = os.path.join(HERE, "output", stem)
    tmp_dir = os.path.join(out_dir, "_tmp")
    os.makedirs(os.path.join(tmp_dir, "clips"), exist_ok=True)
    from ..asr.nonspeech import bind_source
    review_context = bind_source(tmp_dir, pr['video'],
                                {'start':round(span['start'],3),'end':round(span['end'],3)} if span['enabled'] else {})
    audio_wav = os.path.join(tmp_dir, "audio16k.wav")
    src_srt = os.path.join(out_dir, f"{stem}.src.srt")
    asr_srt = os.path.join(out_dir, f"{stem}.asr.srt")
    vi_srt = os.path.join(out_dir, f"{stem}.vi.srt")
    cache_path = os.path.join(out_dir, f"{stem}.translate_cache.json")
    measured_budget_enabled = bool(pr.get('options', {}).get('measured_tts_budget', tc.get('measured_tts_budget', False)))
    if measured_budget_enabled:
        pr['options']['measured_tts_budget'] = True
        pr['options'].setdefault('pacing_acceptance', tc.get('pacing_acceptance', True))
        pr['options'].setdefault('tts_mastering', tc.get('tts_mastering', True))
    if pacing_config is not None:
        tr.update(semantic_context_cues=3,semantic_batch_cues=pacing_config.rewrite_batch_size,
                  semantic_batch_max_cues=40,pacing_config=pacing_config.to_dict())
        pr['options'].setdefault('speed_target',pacing_config.speed_target)
        pr['options'].setdefault('tts_mastering',True)
    process_log = os.path.join(out_dir, f"{stem}.quy_trinh.log")
    if start_process_log(process_log):
        _log(f"Nhật ký quy trình được lưu vào: {process_log}", "info")
    if pacing_config is not None:
        if pacing_adaptations:
            _log('PACING LEGACY CONFIG ADAPTATION ' + json.dumps(
                pacing_adaptations, sort_keys=True, ensure_ascii=False), 'info')
        _log('PACING CONFIG '+json.dumps(pacing_config.to_dict(),sort_keys=True,ensure_ascii=False),'info')
    _log(f"STAGE chuẩn bị/import/đồng hồ: {time.monotonic() - init_started:.2f}s", "info")
    previous_tts_fallback={}
    prior_translation_path=os.path.join(out_dir,f'{stem}.tts_previous_translation.json')
    prior_span_rows=_project_rows_for_span(pr,span)
    previous_tts_fallback.update(_verified_previous_translations(prior_span_rows,prior_translation_path))
    if reset_translation:
        if 'translate' not in steps:
            raise ValueError('Dịch lại từ đầu cần có bước translate.')
        previous_tts_fallback.update({str(i):str(row['vi']) for i,row in enumerate(prior_span_rows,1)
            if isinstance(row.get('vi'),str) and row['vi'].strip() and not row.get('translation_warning')})
        from ..translate.semantic import atomic_json as _write_prior
        _write_prior(prior_translation_path,dict(rows=[dict(id=i,start=row['start'],end=row['end'],
            src=row.get('src',''),vi=previous_tts_fallback[str(i)]) for i,row in enumerate(prior_span_rows,1)
            if str(i) in previous_tts_fallback]))
        removed = _reset_translation_artifacts(out_dir, stem, cache_path, pr, span)
        tr['reuse_existing'] = False
        _log(f"Dịch lại từ đầu: đã xóa {len(removed)} file cache/glossary dịch.", "warn")
    if stem != raw_stem:
        _log(f"Tên output đã được chuẩn hóa để Windows tạo thư mục được: {stem}", "info")
    if span.get("enabled"):
        _log(
            f"Cắt video: giữ từ {_fmt_span_time(span['start'])} "
            f"đến {_fmt_span_time(span['end'])} "
            f"({effective_duration / 60:.1f} phút).",
            "info",
        )
    if effective_duration >= 2 * 3600:
        _log("Video dài: ghi cứng phụ đề/làm mờ/xoá logo sẽ render lại toàn bộ hình. "
             "Nhanh nhất là tắt hardsub/blur/delogo và xuất SRT rời; khi chỉ thay "
             "audio, backend MP4Box sẽ copy video.", "info")

    total = len(steps)
    done = 0
    src_lang = a.get("source_language") or "auto"

    def bump(step_name, pct_in_step=0.0):
        _progress(pct=(done + pct_in_step) / max(1, total) * 100,
                  step=step_name, sub=done + 1)

    def _log_stage(name: str, t0: float) -> None:
        dt = time.monotonic() - t0
        _log(f"STAGE {name}: {dt:.2f}s ({dt / 60:.2f} phút)", "info")

    auto_retranslate = bool(tr.get("auto_retranslate", True)) and retry_translation_cue_id is None

    def _dich_nhom_segments(target_segs: List[Segment],
                            cache_path: str = None) -> None:
        """Dịch (tại chỗ) một nhóm segment bằng đúng provider đang cấu hình.

        Dùng cho cả bước Dịch chính lẫn việc tự dịch lại các dòng mà lô
        trước trả thiếu (còn nguyên tiếng Trung).
        """
        provider = str(tr.get("provider", "browser")).lower()
        name_hint = tr_mod.build_name_hint(
            tr.get("male_lead_name", ""),
            tr.get("female_lead_name", ""))
        film_hint = tr_mod.build_film_hint(raw_stem or stem)
        if provider == "browser":
            _call_filtered(
                tr_mod.translate_via_browser, target_segs,
                os.path.join(HERE, tr.get("browser_profile",
                                          "browser_profile")),
                _kw={
                    "channel": tr.get("browser_channel", "msedge"),
                    "chunk_size": tr.get("chunk_size", 25),
                    "wait_reply": tr.get("wait_reply", 120),
                    "cache_path": cache_path,
                    "source_lang": src_lang if src_lang != "auto" else None,
                    "reset_every": tr.get("reset_every"),
                    "chars_per_sec": tr.get("chars_per_sec"),
                    "name_hint": name_hint,
                    "film_hint": film_hint,
                    "shorten_long_lines_enabled": tr.get("shorten_long_lines"),
                    "translation_cfg": tr,
                    # các tham số của bản cũ - tự bỏ nếu không còn
                    "mode": tr.get("browser_mode"),
                    "debug_port": tr.get("debug_port"),
                    "use_real_profile": tr.get("use_real_profile"),
                    "out_dir": out_dir,
                })
        else:
            api_key, model, api_base_url, api_timeout = \
                _translation_api_params(tr, provider)
            _call_filtered(
                tr_mod.translate_segments, target_segs,
                _kw={
                    "api_key": api_key,
                    "model": model,
                    "provider": provider,
                    "api_base_url": api_base_url,
                    "api_timeout": api_timeout,
                    "chunk_size": tr.get("chunk_size", 40),
                    "cache_path": cache_path,
                    "chars_per_sec": tr.get("chars_per_sec"),
                    "name_hint": name_hint,
                    "film_hint": film_hint,
                    "shorten_long_lines_enabled": tr.get("shorten_long_lines"),
                    "translation_cfg": tr,
                })

    def _chan_tieng_trung(stage_name: str, segs: List[Segment],
                          local_rows: List[Dict],
                          raise_on_fail: bool = True, *, check_numbers: bool = True) -> bool:
        """Chốt chặn tiếng Trung, có tự dịch lại (translation.auto_retranslate)."""
        _assert_translation_warning_ratio(local_rows, tr)
        return _tu_dich_lai_dong_tieng_trung(
            stage_name, segs, local_rows,
            lambda target: _dich_nhom_segments(target, cache_path),
            enabled=auto_retranslate, raise_on_fail=raise_on_fail, log=_log,
            attempts=int(tr.get('semantic_repair_attempts', 2)),
            check_numbers=check_numbers)

    leftover_after_translate = False
    try:
        with _LOCK:
            STATE["running"] = True
            STATE["cancel"] = False
            job["status"] = "dang chay"

        # ---------------- 1. ASR ----------------
        if "asr" in steps:
            bump("Nhận dạng phụ đề gốc")
            t_asr = time.monotonic()
            keep_zh = srt_utils.keep_source_timing(tr)
            from ..asr.common import source_reuse_path
            reuse_path = source_reuse_path(a, keep_zh, asr_srt, src_srt)
            if review_context.get('require_asr'):
                reuse_path = ''
            reused_src = bool(reuse_path)
            if reused_src:
                _log(f"Dùng lại phụ đề gốc: {reuse_path}", "ok")
                _bao_dam_ban_do_thoai(asr_mod, out_dir, stem, pr, span,
                                      effective_duration)
                segs = srt_utils.load_srt_file(reuse_path)
                lang = (a.get("source_language")
                        or asr_mod.guess_language(segs) or "auto")
                from ..asr.artifacts import reused_caption_source
                raw_segments, review = reused_caption_source(tmp_dir, segs)
                _log(f"Giữ nguyên {len(segs)} dòng và mốc phụ đề đã nhận dạng; "
                     "không đưa bản đã chia dòng qua bộ chia mốc lần nữa.", "ok")
                if a.get("filter_hallucinations", True):
                    segs, removed = asr_mod.drop_hallucinations(segs)
                    if removed:
                        _log(f"Đã bỏ {len(removed)} dòng nghi là câu BỊA trong "
                             "file cũ.", "warn")
                from ..asr.pipeline import withheld_vad_gaps
                from ..asr.screen_pack import ensure_complete
                audio_for_vad = audio_wav
                if not os.path.isfile(audio_for_vad):
                    flac = os.path.join(tmp_dir, "audio16k.flac")
                    if os.path.isfile(flac):
                        audio_for_vad = flac
                vad_dur = 0.0
                if os.path.isfile(audio_for_vad):
                    try:
                        vad_dur = float(ffprobe_duration(audio_for_vad) or 0.0)
                    except InterruptedError:
                        raise
                    except Exception:
                        vad_dur = 0.0
                if vad_dur <= 0:
                    vad_dur = float(effective_duration or 0.0)
                _, vad_review = withheld_vad_gaps(
                    audio_for_vad if os.path.isfile(audio_for_vad) else "",
                    segs, vad_dur,
                    float(a.get("speech_gap_seconds") or 1.2),
                    float(a.get("speech_silence_db") or -42.0),
                    stitch=False)
                review += vad_review
                if a.get("corrections"):
                    nfix = asr_mod.apply_corrections(segs, a["corrections"])
                    if nfix:
                        _log(f"Đã sửa {nfix} dòng theo bảng asr.corrections.", "ok")
                ensure_complete(segs, raw_segments, tmp_dir, review=review)
                srt_utils.save_srt_file(src_srt, segs)
            else:
                _log("Tách audio...", "step")
                t_audio = time.monotonic()
                audio_wav = _call_filtered(vid_mod.ensure_audio, pr["video"], audio_wav,
                                           _kw={
                                               "loudnorm": a.get("loudnorm", True),
                                               "reuse_existing": not review_context.get('require_asr', False),
                                               "trim_start": span["start"] if span.get("enabled") else 0.0,
                                               "trim_duration": effective_duration if span.get("enabled") else None,
                                           })
                _log_stage('audio', t_audio)
                # Audio has its own stage. Count only recognition/import and
                # source quality checks below; otherwise a fresh run reports
                # extraction twice while a reused source does not.
                t_asr = time.monotonic()
                if current_cancel_event().is_set():
                    raise InterruptedError
                _log(f"Nhận dạng (backend={a.get('backend','paraformer')})...", "step")
                asr_kwargs = _asr_transcribe_kwargs(a)
                asr_kwargs.update(video_path=pr['video'],
                                  video_offset=span['start'] if span.get('enabled') else 0.)
                segs, lang = _call_filtered(asr_mod.transcribe, audio_wav, _kw=asr_kwargs)
                srt_utils.save_srt_file(asr_srt, segs)
                srt_utils.save_srt_file(src_srt, segs)
                sm = speechmap.get_active()
                if sm is not None:
                    path = speechmap.default_path(out_dir, stem)
                    sm.save(path)
                    speechmap.set_active(sm, path)
            local_rows = _rows_from_segments(segs, "src")
            tmp_pr = {"segments": local_rows}
            if keep_zh:
                _log("Giữ nhịp SRT Trung: 1 câu gốc = 1 câu Việt, cùng start/end.", "ok")
            else:
                delta = _prepare_project_src_for_translation(tmp_pr, tr)
                if delta:
                    local_rows = tmp_pr["segments"]
                    segs = _segments_from_rows(local_rows, use_vi=False)
                    srt_utils.save_srt_file(src_srt, segs)
                    _log(f"Đã chuẩn bị câu gốc để dịch theo ý nghĩa: "
                         f"{len(segs) - delta} -> {len(segs)} dòng.", "ok")
            clock = _keo_dong_ho_hinh(
                pr, segs, span, out_dir, stem, audio_wav, reset=not reused_src)
            if clock.get("applied"):
                _ghi_moc_sau_keo(local_rows, segs)
                srt_utils.save_srt_file(src_srt, segs)
            _sync_project_rows_for_span(pr, span, local_rows)
            from .review import review_for_job, project_review_to_job
            committed_review = review_for_job(job, pr, base_dir=HERE)
            with _LOCK:
                project_review_to_job(job, committed_review)
            bump_rev(job_id)
            src_lang = lang or src_lang
            done += 1
            _log_stage("asr", t_asr)

        # ---------------- 2. Dịch ----------------
        if "translate" in steps:
            bump("Dịch sang tiếng Việt")
            t_tr = time.monotonic()
            _bao_dam_ban_do_thoai(asr_mod, out_dir, stem, pr, span,
                                  effective_duration)
            local_rows = _project_rows_for_span(pr, span)
            segs = _segments_from_rows(local_rows, use_vi=False)
            if not segs and os.path.exists(src_srt):
                _log(f"Nạp lại phụ đề gốc từ file có sẵn: {src_srt}", "ok")
                local_rows = _load_local_rows_from_srt(src_srt)
                _sync_project_rows_for_span(pr, span, local_rows)
                segs = _segments_from_rows(local_rows, use_vi=False)
                src_lang = a.get("source_language") or asr_mod.guess_language(segs) or src_lang
            if not segs:
                raise RuntimeError("Chưa có phụ đề gốc - hãy chạy Nhận dạng trước.")
            if measured_budget_enabled:
                from ..tts.pacing import measured_profile, translation_budgets
                from ..translate.resume import load_glossary, artifact_paths
                from ..translate.semantic import atomic_json
                opts = pr['options']
                voice = opts.get('narrator_voice', tc.get('narrator_voice', 'BV421_vivn_streaming'))
                cap = pacing_config.speed_cap
                profile = measured_profile(_segments_from_rows(local_rows), os.path.join(tmp_dir,'clips'),
                    engine=str(opts.get('engine',tc.get('engine','capcut'))).lower(), voice=voice,
                    base_rate=opts.get('base_rate',tc.get('base_rate','-5%')),
                    pitch=opts.get('narrator_pitch',tc.get('narrator_pitch','+0Hz')),
                    capcut_options=tc.get('capcut_options'),cfg=tr,
                    recalibrate=bool(opts.get('tts_recalibrate',False)))
                pacing_config = pacing_config.with_calibration(profile)
                tr['pacing_config'] = pacing_config.to_dict()
                budgets = translation_budgets(_segments_from_rows(local_rows),profile,cap,
                    cfg=dict(tr,tts_pacing_overrides=opts.get('tts_pacing_overrides', [])),
                    overhang=pacing_config.max_borrow,
                    gap=pacing_config.min_gap_guard,total=effective_duration,
                    speed_target=pacing_config.speed_target)
                opts['tts_recalibrate'] = False
                tr.update(tts_voice_profile=profile,tts_cue_budgets=budgets,measured_tts_budget=True,
                    tts_verified_fallback_ids=[int(i) for i in previous_tts_fallback],
                    tts_required_glossary=load_glossary(artifact_paths(cache_path)['glossary'],tr),
                    tts_translation_fallback=dict({str(i):str(row.get('vi') or '') for i,row in enumerate(local_rows,1)},
                                                  **previous_tts_fallback))
                opts['measured_tts_budget'] = True
                budget_report = dict(config=pacing_config.to_dict(),config_fingerprint=pacing_config.fingerprint(),
                    profile=profile,speed_limit=cap,speed_target=pacing_config.speed_target,cues=budgets)
                atomic_json(os.path.join(out_dir,f'{stem}.tts_budget.json'),budget_report)
                atomic_json(os.path.join(out_dir,'budget_plan.json'),budget_report)
                _log(f'Ngân sách trước dịch: đo {profile["samples"]} clip, {profile["syl_per_sec"]:.3f} âm tiết/s ở 1.0x; trần {cap:.2f}x.','info')
            tmp_pr = {"segments": local_rows}
            if srt_utils.keep_source_timing(tr):
                _log("Giữ nhịp SRT Trung: không gộp câu trước khi dịch.", "ok")
            else:
                delta = _prepare_project_src_for_translation(tmp_pr, tr)
                if delta:
                    local_rows = tmp_pr["segments"]
                    segs = _segments_from_rows(local_rows, use_vi=False)
                    srt_utils.save_srt_file(src_srt, segs)
                    _log(f"Đã chuẩn bị câu gốc để dịch theo ý nghĩa trước khi dịch: "
                         f"{len(segs) - delta} -> {len(segs)} dòng.", "ok")
            clock = _keo_dong_ho_hinh(
                pr, segs, span, out_dir, stem, audio_wav, reset=False)
            if clock.get("applied"):
                _ghi_moc_sau_keo(local_rows, segs)
                srt_utils.save_srt_file(src_srt, segs)
                _sync_project_rows_for_span(pr, span, local_rows)
            reused_translation = False
            _checkpoint_human_translation_rows(local_rows, cache_path)
            split_vi = bool(tr.get("split_translated_on_punctuation", False))
            translation_identity = _translation_run_identity(tr)
            previous_identity = pr.get('options', {}).get('last_translation_identity')
            if previous_identity is not None and previous_identity != translation_identity:
                _log('Model mới chỉ áp dụng cho cue chưa có; giữ bản đã đạt/người sửa.', 'info')
            # Cache theo nội dung giữ bản đã đạt qua lần khởi động và đổi model.
            resume_semantic = tr.get('semantic_translation', True)
            same_identity = previous_identity is None or previous_identity == translation_identity
            if tr.get("reuse_existing") and same_identity and not resume_semantic and os.path.exists(vi_srt):
                from ..translate.reuse import reuse_translated_cues
                vi_segments = load_vi_srt_file(vi_srt)
                restore_metadata(vi_segments, cache_path)
                old_n, new_n = len(vi_segments), len(segs)
                ok, dirty_idx, copied, repaired = reuse_translated_cues(
                    segs, vi_segments, local_rows)
                if ok:
                    if old_n == new_n:
                        sync_cue_text(segs, cache_path)
                    else:
                        _log(f"Khớp bản dịch cũ theo đồng hồ: giữ {copied}/{new_n} dòng "
                             f"(file cũ {old_n} dòng, gốc mới {new_n}). "
                             "Không dịch lại cả phim vì lệch số dòng.", "ok")
                    if dirty_idx:
                        sample = ", ".join(str(segs[i].index) for i in dirty_idx[:8])
                        more = "" if len(dirty_idx) <= 8 else f", ... +{len(dirty_idx) - 8}"
                        _log(f"Bản dịch cũ còn tiếng Trung ở dòng {sample}{more} "
                             "-> chỉ dịch lại các dòng đó, không dịch cả phim.", "warn")
                    elif repaired:
                        _log(f"Đã vá {repaired} từ Trung còn sót trong bản dịch cũ; "
                             f"dùng lại {vi_srt}.", "ok")
                    elif old_n == new_n:
                        _log(f"Dùng lại bản dịch: {vi_srt}", "ok")
                    # Reuse reports CJK residue only. Validate blank text and
                    # numbers while translations still match source cues.
                    _chan_tieng_trung("lưu bản dịch", segs, local_rows,
                                      raise_on_fail=False)
                    reused_translation = True
                else:
                    _log(f"Bản dịch cũ có {old_n} dòng, phụ đề gốc có {new_n} dòng "
                         "và đồng hồ không khớp -> dịch lại để tránh dùng timestamp "
                         "đã bị lệch.", "warn")
            if reused_translation:
                tmp_pr = {"segments": local_rows}
                polished = _polish_project_vi(tmp_pr, tr)
                if polished is not None:
                    _log(f"Da chia lai sub Viet theo y cau: {len(_segments_from_rows(tmp_pr['segments'], use_vi=True))} dong.", "ok")
                if split_vi:
                    added = _split_project_vi_on_punctuation(tmp_pr)
                    if added:
                        _log(f"Da tach sub Viet theo dau cau: +{added} dong.", "ok")
                n_clean = _finalize_project_vi(tmp_pr, tr)
                if n_clean:
                    _log(f"Đã làm sạch {n_clean} dòng SRT Việt lần cuối "
                         "(đủ nhịp đọc, giữ mốc).", "ok")
                local_rows = tmp_pr["segments"]
                _sync_project_rows_for_span(pr, span, local_rows)
                save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                done += 1
                bump_rev(job_id)
                _log_stage("translate", t_tr)
            else:
                prefetcher = None
                p_opt = pr.get('options', {})
                if (measured_budget_enabled and "tts" in steps
                        and str(p_opt.get('engine') or tc.get('engine') or '').lower() == 'capcut'
                        and tc.get('prefetch_during_translation', True)):
                    # Tạo giọng CapCut cho cụm đã dịch xong trong lúc dịch phần còn lại.
                    try:
                        from ..tts.prefetch import TTSPrefetcher
                        prefetcher = TTSPrefetcher(
                            segs, tr, cache_path, os.path.join(tmp_dir, 'clips'),
                            base_rate=p_opt.get('base_rate', tc.get('base_rate', '+0%')),
                            capcut_options=tc.get('capcut_options'),
                            narrator={'voice': p_opt.get('narrator_voice', tc.get('narrator_voice')),
                                      'pitch': p_opt.get('narrator_pitch', tc.get('narrator_pitch', '+0Hz'))},
                            voice_mode=str(p_opt.get('voice_mode', tc.get('voice_mode', 'narrator'))),
                            concurrency=int(tc.get('prefetch_concurrency', 6))).start()
                        _log('Tạo giọng song song với bước dịch (cụm nào dịch xong là đọc luôn).', 'info')
                    except Exception as exc:
                        prefetcher = None
                        _log(f'Bỏ qua tạo giọng song song: {str(exc)[:120]}', 'warn')
                try:
                    _translate_with_source_retry(
                        segs, lambda rows: _dich_nhom_segments(rows, cache_path),
                        lambda exc: _log(f"Còn lô dịch thiếu ({exc}); nối tiếp cache từ phụ đề gốc, "
                                         "chỉ yêu cầu các câu chưa đạt.", "warn"))
                except BaseException:
                    if prefetcher is not None:
                        prefetcher.cancel()
                    raise
                if prefetcher is not None:
                    prefetcher.finish(timeout=600)
                for row, s in zip(local_rows, segs):
                    row["vi"] = s.text
                    copy_metadata(s, row)
                # Kiểm tra khi các dòng còn khớp 1-1 với nguồn. Câu chưa đạt
                # giữ phần đã dịch và dừng phục hồi trước khi lưu hoặc dựng giọng.
                _chan_tieng_trung("lưu bản dịch", segs, local_rows,
                                  raise_on_fail=False)
                tmp_pr = {"segments": local_rows}
                polished = _polish_project_vi(tmp_pr, tr)
                if polished is not None:
                    _log(f"Da chia lai sub Viet theo y cau: {len(_segments_from_rows(tmp_pr['segments'], use_vi=True))} dong.", "ok")
                if split_vi:
                    added = _split_project_vi_on_punctuation(tmp_pr)
                    if added:
                        _log(f"Da tach sub Viet theo dau cau: +{added} dong.", "ok")
                n_clean = _finalize_project_vi(tmp_pr, tr)
                if n_clean:
                    _log(f"Đã làm sạch {n_clean} dòng SRT Việt lần cuối "
                         "(đủ nhịp đọc, giữ mốc).", "ok")
                local_rows = tmp_pr["segments"]
                _sync_project_rows_for_span(pr, span, local_rows)
                bump_rev(job_id)
                save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                done += 1
                _log_stage("translate", t_tr)
            from ..translate.cjk_residue import leftover_cjk_indices as _leftover_vi
            translated_rows = _segments_from_rows(local_rows, use_vi=True)
            leftover_after_translate = bool(
                [i for i in _leftover_vi(translated_rows) if not _translation_warning_accepted(dict(
                    vi=translated_rows[i].text, translation_warning=translated_rows[i].translation_warning))])
            if not leftover_after_translate:
                _mark_translation_complete(pr, span, len(local_rows))
                pr.setdefault('options', {})['last_translation_identity'] = translation_identity
                translation_report = pr['options']['last_translation_status']
                _log(_translation_summary_text(translation_report),
                     'warn' if translation_report.get('warning_cues') else 'ok')
                with _LOCK:
                    if translation_report.get('warning_cues'):
                        job['translation_status'] = translation_report
                        job['result_status'] = 'complete_with_warnings'
                    else:
                        job.pop('translation_status', None)
                        job.pop('result_status', None)
                _save_project_state(pr)

        # ---------------- 3. Lồng tiếng ----------------
        dub_wav = os.path.join(tmp_dir, "dub.wav")
        sync_report = None
        if "tts" in steps:
            _assert_translation_complete(pr, span)
            bump("Dựng track giọng đọc")
            with _LOCK:
                job.pop("tts_overflow", None)
                if job.get("result_status") == "TTS_PACING_REQUIRED":
                    job.pop("result_status", None)
            t_tts = time.monotonic()
            _bao_dam_ban_do_thoai(asr_mod, out_dir, stem, pr, span,
                                  effective_duration)
            local_rows = _project_rows_for_span(pr, span)
            segs = _segments_from_rows(local_rows, use_vi=True)
            if not segs and os.path.exists(src_srt):
                _log("Nạp lại phụ đề/bản dịch từ output cũ để dựng giọng.", "ok")
                local_rows = _load_local_rows_from_srt(src_srt, vi_srt)
                _sync_project_rows_for_span(pr, span, local_rows)
                segs = _segments_from_rows(local_rows, use_vi=True)
            if not segs:
                raise RuntimeError("Chưa có phụ đề - hãy chạy Nhận dạng/Dịch trước.")
            _gan_metadata_dich(segs, local_rows, cache_path)
            opt = pr["options"]
            if measured_budget_enabled:
                opt.update(fit_full_text=True,natural_pacing=False,lock_av=True,sync_mode='strict',trim_overflow=False)
                tr['measured_tts_budget'] = True
                if 'tts_voice_profile' not in tr:
                    from ..tts.pacing import measured_profile
                    tr['tts_voice_profile'] = measured_profile(segs,os.path.join(tmp_dir,'clips'),
                        engine=str(opt.get('engine',tc.get('engine','capcut'))).lower(),
                        voice=opt.get('narrator_voice',tc.get('narrator_voice','BV421_vivn_streaming')),
                        pitch=opt.get('narrator_pitch',tc.get('narrator_pitch','+0Hz')),
                        base_rate=opt.get('base_rate',tc.get('base_rate','-5%')),capcut_options=tc.get('capcut_options'),cfg=tr,
                        recalibrate=bool(opt.get('tts_recalibrate',False)))
                    opt['tts_recalibrate'] = False
                pacing_config = pacing_config.with_calibration(tr['tts_voice_profile'])
                tr['pacing_config'] = pacing_config.to_dict()
            original_repair_options = dict(opt)
            if repair_tts_pacing:
                # This explicit action checks every newly worded clip without
                # allowing a legacy cut-tail mode to bypass the repair gate.
                # Switching to full-text fitting must retain the effective cap
                # of the mode that produced the pacing failure, including its
                # stricter natural-reading ceiling on subsequent rebuilds.
                was_full_text = bool(opt.get('fit_full_text', tc.get('fit_full_text', False)))
                was_natural = bool(opt.get('natural_pacing', tc.get('natural_pacing', True)))
                if was_natural and not was_full_text:
                    opt['max_speed'] = max(1.0, min(1.4,
                        float(opt.get('max_speed', tc.get('max_speed', 1.4))),
                        float(opt.get('natural_max_speed', tc.get('natural_max_speed', 1.4)))))
                opt['fit_full_text'] = True
            tmp_pr = {"segments": local_rows}
            preserve_tts_text = bool(opt.get("fit_full_text", tc.get("fit_full_text", False)))
            polished = None if preserve_tts_text else _polish_project_vi(tmp_pr, tr)
            if polished is not None:
                local_rows = tmp_pr["segments"]
                _log(f"Da chia lai sub Viet theo y cau truoc TTS: {len(_segments_from_rows(local_rows, use_vi=True))} dong.", "ok")
                _sync_project_rows_for_span(pr, span, local_rows)
                save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                bump_rev(job_id)
                segs = _segments_from_rows(local_rows, use_vi=True)
            if not preserve_tts_text and bool(tr.get("split_translated_on_punctuation", False)):
                tmp_pr = {"segments": local_rows}
                added = _split_project_vi_on_punctuation(tmp_pr)
                if added:
                    local_rows = tmp_pr["segments"]
                    _log(f"Da tach sub Viet theo dau cau truoc TTS: +{added} dong.", "ok")
                    _sync_project_rows_for_span(pr, span, local_rows)
                    save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                    bump_rev(job_id)
                    segs = _segments_from_rows(local_rows, use_vi=True)
            tmp_pr = {"segments": local_rows}
            n_clean = 0 if preserve_tts_text else _finalize_project_vi(tmp_pr, tr)
            if n_clean:
                local_rows = tmp_pr["segments"]
                _log(f"Đã làm sạch {n_clean} dòng SRT Việt lần cuối "
                     "(đủ nhịp đọc, giữ mốc).", "ok")
                _sync_project_rows_for_span(pr, span, local_rows)
                save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                bump_rev(job_id)
                segs = _segments_from_rows(local_rows, use_vi=True)
            if _chan_tieng_trung("dựng giọng đọc", segs, local_rows, check_numbers=False):
                _sync_project_rows_for_span(pr, span, local_rows)
                save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                bump_rev(job_id)
                segs = _segments_from_rows(local_rows, use_vi=True)
            clock = _keo_dong_ho_hinh(
                pr, segs, span, out_dir, stem, audio_wav, reset=False)
            if clock.get("applied"):
                _ghi_moc_sau_keo(local_rows, segs)
                _sync_project_rows_for_span(pr, span, local_rows)
                save_vi_srt_file(vi_srt, segs, cfg=tr)
                bump_rev(job_id)
            # Giữ clip theo nội dung/giọng; thay mốc hoặc trần fit không cần
            # gọi lại dịch vụ tổng hợp giọng cho lời không đổi.
            clips_dir = os.path.join(tmp_dir, "clips")
            os.makedirs(clips_dir, exist_ok=True)
            # Đọc engine từ GUI trước, fallback về config.yaml
            tts_engine = opt.get("engine") or tc.get("engine") or "edge"
            tts_voice = opt.get("narrator_voice", tc.get("narrator_voice",
                                                         "vi-VN-NamMinhNeural"))
            tts_pitch = opt.get("narrator_pitch", tc.get("narrator_pitch", "+0Hz"))
            tts_rate = opt.get("base_rate", tc.get("base_rate", "+0%"))
            tts_max_speed = min(1.4, float(opt.get("max_speed", tc.get("max_speed", 1.4))))
            tts_fit_full_text = bool(opt.get("fit_full_text", tc.get("fit_full_text", False)))
            tts_natural_pacing = bool(opt.get("natural_pacing", tc.get("natural_pacing", True))) and not tts_fit_full_text
            tts_natural_max_speed = min(1.4, float(opt.get("natural_max_speed", tc.get("natural_max_speed", 1.4))))
            effective_max_speed = min(tts_max_speed, tts_natural_max_speed) if tts_natural_pacing else tts_max_speed
            if not measured_budget_enabled:
                tr_mod.log_reading_pressure(segs, tr.get("chars_per_sec", 15.0) or 15.0,
                    max_speed=effective_max_speed, natural_pacing=tts_natural_pacing, fit_full_text=tts_fit_full_text)
            tts_min_gap = float(opt.get("min_gap", tc.get("min_gap", 0.08)))
            tts_max_overhang = float(opt.get(
                "max_overhang_seconds",
                tc.get("max_overhang_seconds", 0.75)) or 0.0)
            tts_sync_offset = float(opt.get("sync_offset_seconds",
                                            tc.get("sync_offset_seconds", 0.0)) or 0.0)
            opt.setdefault("lock_av", True)
            tts_sync_mode = resolve_sync_mode(opt, tc)
            try:
                tts_max_start_drift = max(0.0, float(opt.get(
                    "max_start_drift_seconds",
                    tc.get("max_start_drift_seconds", MAX_START_DRIFT_SECONDS))
                    or MAX_START_DRIFT_SECONDS))
            except (TypeError, ValueError):
                tts_max_start_drift = MAX_START_DRIFT_SECONDS
            tts_trim_overflow = opt.get("trim_overflow", tc.get("trim_overflow", True))
            tts_voice_mode = opt.get("voice_mode", tc.get("voice_mode", "narrator"))
            if opt.get("separate_vocals", True):
                try:
                    import torch
                    from ..utils import resolve_keep_original_db
                    if torch.cuda.is_available() and resolve_keep_original_db(opt) is not None:
                        from ..audio_separation import start_job
                        start_job(pr["video"], tmp_dir)
                        _log("Đang tách giọng gốc để giữ nhạc nền (chạy song song với giọng đọc).", "info")
                except Exception as exc:
                    _log(f"Bỏ qua tách nhạc nền: {str(exc)[:120]}", "warn")
            if str(tts_voice_mode).lower() == "gender":
                from ..asr.gender import set_active_audio
                gender_audio = next((p for p in (audio_wav, os.path.join(tmp_dir, "audio16k.flac"))
                                     if p and os.path.exists(p)), None)
                set_active_audio(gender_audio)
            if pacing_config is not None:
                tts_max_speed = effective_max_speed = pacing_config.speed_cap
                tts_natural_max_speed = pacing_config.speed_cap
                tts_min_gap, tts_max_overhang = pacing_config.min_gap_guard, pacing_config.max_borrow
                tts_max_start_drift = pacing_config.lock_av_tolerance
            if str(tts_engine).lower() == "edge":
                norm = tts_mod.normalize_edge_narrator(
                    {"voice": tts_voice, "pitch": tts_pitch})
                tts_voice, tts_pitch = norm["voice"], norm["pitch"]
            _log(f"TTS: engine={tts_engine}, voice={tts_voice}, "
                 f"pitch={tts_pitch}, rate={tts_rate}, "
                 f"mode={tts_voice_mode}, speed≤{effective_max_speed:.2f}x, "
                 f"gap={tts_min_gap}, overhang={tts_max_overhang}, "
                 f"sync={tts_sync_mode}, lock_av={opt.get('lock_av', True)}",
                 "info")
            tts_kwargs = {
                    "total_duration": effective_duration,
                    "semantic_cfg": tr if (tr.get("sentence_captions", True) or tc.get("semantic_groups", tr.get("semantic_translation", True))) else None,
                    "natural_pacing": tts_natural_pacing,
                    "natural_max_speed": tts_natural_max_speed,
                    "fit_full_text": tts_fit_full_text,
                    "engine": tts_engine,
                    "voice_mode": tts_voice_mode,
                    "narrator": {"voice": tts_voice, "pitch": tts_pitch},
                    "base_rate": tts_rate,
                    "max_speed": tts_max_speed,
                    "min_gap": tts_min_gap,
                    "max_overhang": tts_max_overhang,
                    "sync_offset_seconds": tts_sync_offset,
                    "sync_mode": tts_sync_mode,
                    "lock_av": opt.get("lock_av", True),
                    "max_start_drift": tts_max_start_drift,
                    "trim_overflow": tts_trim_overflow,
                    "concurrency": tc.get("concurrency", 14),
                    "fail_report_path": os.path.join(out_dir,
                                                     f"{stem}.tts_loi.txt"),
                    "recover_drift": tc.get("recover_drift"),
                    "trim": tc.get("trim_silence", True),
                    "vieneu_voice": opt.get("narrator_voice") if tts_engine == "vieneu" else tc.get("vieneu_voice"),
                    "vieneu_voices": tc.get("vieneu_voices"),
                    "vieneu_options": tc.get("vieneu_options"),
                    "capcut_options": tc.get("capcut_options"),
                    "fpt_options": {"api_key": tc.get("fpt_api_key", ""), "voice": tts_voice},
                    "elevenlabs_options": {
                        "api_key": tc.get("elevenlabs_api_key", ""),
                        "voice": tts_voice,
                        "model": tc.get("elevenlabs_model", "eleven_multilingual_v2"),
                    },
                    **_tts_retry_kwargs(tc),
                }
            if pacing_config is not None:
                from ..tts.pacing_adapter import measured_tts_kwargs
                tts_kwargs = measured_tts_kwargs(tts_kwargs,pacing_config)
            from ..tts.timeline import NaturalPacingRequired
            try:
                if measured_budget_enabled:
                    from .tts_batch_repair import build_with_batch_rescue
                    def save_batch_pacing():
                        for key in ('last_tts_signature','last_sync_check'):
                            opt.pop(key,None)
                        _save_project_state(pr)
                        bump_rev(job_id)
                    clips, starts, places = build_with_batch_rescue(local_rows,segs,clips_dir,tts_kwargs,tr,
                        cache_path,os.path.join(out_dir,f'{stem}.ttsoverflow.json'),opt,
                        commit=save_batch_pacing,log=_log)
                    # Muted overrides persist in the project, so a resumed run still
                    # reports the lines that only keep their subtitle.
                    # Only overrides that really produced a silent unit count.
                    muted_lines=[]
                    try:
                        with open(os.path.join(out_dir,f'{stem}.tts_placements.json'),encoding='utf-8') as fh:
                            silent={tuple(u.get('cue_ids') or ()) for u in json.load(fh).get('units',[])
                                    if not u.get('audio_path')}
                        muted_lines=[dict(cue_ids=o.get('cue_ids'),text=o.get('original_text',''))
                                     for o in opt.get('tts_pacing_overrides',[])
                                     if o.get('muted_fallback') and tuple(o.get('cue_ids') or ()) in silent]
                    except (OSError,ValueError):
                        muted_lines=[]
                    if muted_lines:
                        with _LOCK:
                            # Flag shown to the user only after the export succeeds.
                            job['muted_voice_lines']=muted_lines
                else:
                    clips, starts, places = _call_filtered(
                        tts_mod.build_voice_track, segs, clips_dir, _kw=tts_kwargs)
            except NaturalPacingRequired as exc:
                if not repair_tts_pacing or measured_budget_enabled:
                    raise
                from .tts_repair import repair_voice_track
                from ..translate.semantic import atomic_json
                backup_path = os.path.join(tmp_dir, 'tts_pacing',
                    f'original-{time.time_ns()}.json')
                atomic_json(backup_path, dict(segments=local_rows, options=original_repair_options))
                from ..translate.resume import CueCheckpoint, artifact_paths
                rewrite_checkpoint = CueCheckpoint(artifact_paths(cache_path)['cues'], {})
                def commit_rewrite(result):
                    for key in ('last_tts_signature', 'last_sync_check', 'last_tts_pacing_status'):
                        opt.pop(key, None)
                    _checkpoint_human_translation_rows(local_rows, cache_path,
                        cue_ids=set(result['cue_ids']), checkpoint=rewrite_checkpoint)
                    _sync_project_rows_for_span(pr, span, local_rows)
                    save_vi_srt_file(vi_srt, _segments_from_rows(local_rows, use_vi=True), cfg=tr)
                    _mark_translation_complete(pr, span, len(local_rows))
                    bump_rev(job_id)
                    _save_project_state(pr)
                def repair_log(message, level):
                    if message.startswith('Rút gọn và đo giọng:'):
                        _progress(step='Rút gọn và đo lại giọng', detail=message)
                    _log(message, level)
                result = repair_voice_track(local_rows, exc.report, clips_dir, tts_kwargs, tr,
                    cache_path, os.path.join(out_dir, f'{stem}.tts_rewrite.json'),
                    commit=commit_rewrite, log=repair_log)
                if not result.accepted:
                    _log(f'Chưa có đề xuất vừa khung và giữ đủ nghĩa; {len(result.rejected)} '
                         'cụm giữ nguyên để xem lại. Chi tiết trong tts_rewrite.json.', 'warn')
                    raise
                _log(f'Đã rút gọn và đo đạt {len(result.accepted)} cụm; '
                     'dựng lại toàn bộ track để kiểm tra nhịp và khớp hình.', 'ok')
                segs = _segments_from_rows(local_rows, use_vi=True)
                clips, starts, places = _call_filtered(
                    tts_mod.build_voice_track, segs, clips_dir, _kw=tts_kwargs)
            _log(f"Chống đè thoại: {summarize(places)}", "ok")
            for row, s in zip(local_rows, segs):
                copy_metadata(s, row)
                row["placed"] = s.placed_start
                row["speed"] = s.speed
                row["voice_dur"] = s.voice_duration
                row["start"] = round(float(s.start), 3)
                row["end"] = round(float(s.end), 3)
                if row["end"] <= row["start"]:
                    row["end"] = round(row["start"] + 0.04, 3)
            _sync_project_rows_for_span(pr, span, local_rows)
            save_vi_srt_file(vi_srt, segs, cfg=tr,
                             use_placed=pacing_config is not None or not tts_fit_full_text)
            bump_rev(job_id)
            vc = [c for c in clips if c]
            vs = [s for c, s in zip(clips, starts) if c]
            if not vc:
                raise RuntimeError(
                    "TTS không tạo được clip giọng Việt nào. Đã dừng trước khi xuất "
                    "video để tránh tạo file chỉ còn tiếng gốc + phụ đề. Xem file "
                    f"{stem}.tts_loi.txt trong thư mục output."
                )
            dub_wav = vid_mod.assemble_timeline_audio(
                vc, vs, effective_duration, dub_wav,
                mode=vo.get("audio_mix_mode", "auto"),
                chunk_seconds=vo.get("audio_mix_chunk_seconds", 120))
            dub_eq = str(opt.get("voice_eq") or tc.get("voice_eq") or "none").strip().lower()
            if dub_eq and dub_eq != "none":
                dub_wav = tts_mod.apply_voice_eq(dub_wav, dub_wav, dub_eq)
                _log(f"Đã áp dụng hiệu ứng phòng thu Voice EQ ({dub_eq}) cho track lồng tiếng.", "ok")
            native_dur = None
            try:
                native_dur = float(ffprobe_duration(dub_wav) or 0.0)
            except InterruptedError:
                raise
            except Exception:
                native_dur = None
            dub_wav = vid_mod.lock_audio_to_picture_duration(
                dub_wav, effective_duration)
            if pacing_config is not None:
                from ..tts.pacing_adapter import validate_manifest
                validate_manifest(out_dir,stem,local_rows,pacing_config,effective_duration,dub_wav,
                    glossary_path=str(Path(cache_path).with_name(stem+'.glossary.json')))
            opt["last_tts_signature"] = _tts_input_signature(
                local_rows, opt, tc, tr, effective_duration)
            opt.pop("last_tts_pacing_status", None)
            _save_project_state(pr)
            sync_report = _kiem_tra_khop_hinh(
                vid_mod, pr, span, segs, dub_wav, out_dir, stem,
                effective_duration, job_id, places,
                native_dub_duration=native_dur)
            done += 1
            _log_stage("tts", t_tts)
            overflow_path = os.path.join(out_dir, f"{stem}.tts_overflow.json")
            if os.path.exists(overflow_path):
                try:
                    with open(overflow_path, encoding="utf-8") as fh:
                        overflow = json.load(fh)
                    with _LOCK:
                        job["tts_overflow"] = dict(overflow, source_offset=float(span.get("start") or 0.0))
                except (OSError, ValueError):
                    pass

        if "sync_check" in steps and sync_report is None:
            bump("Kiểm tra khớp hình")
            t_sync = time.monotonic()
            local_rows = _project_rows_for_span(pr, span)
            segs = _segments_from_rows(local_rows, use_vi=True)
            if not segs and os.path.exists(vi_srt):
                local_rows = _load_local_rows_from_srt(src_srt, vi_srt)
                segs = _segments_from_rows(local_rows, use_vi=True)
            dub_wav = _find_existing_dub_audio(tmp_dir) or dub_wav
            native_dur = None
            if dub_wav and os.path.exists(dub_wav):
                from ..video.process import _audio_beside_picture
                orig = _audio_beside_picture(dub_wav)
                probe = orig or dub_wav
                try:
                    native_dur = float(ffprobe_duration(probe) or 0.0)
                except InterruptedError:
                    raise
                except Exception:
                    native_dur = None
                dub_wav = vid_mod.lock_audio_to_picture_duration(
                    dub_wav, effective_duration)
            sync_report = _kiem_tra_khop_hinh(
                vid_mod, pr, span, segs, dub_wav, out_dir, stem,
                effective_duration, job_id, None,
                native_dub_duration=native_dur)
            done += 1
            _log_stage("sync_check", t_sync)

        # ---------------- 4. Xuất video ----------------
        if "render" in steps:
            _assert_translation_complete(pr, span)
            opt = pr["options"]
            report = sync_report or opt.get("last_sync_check") or {}
            bump("Xuất video")
            t_render = time.monotonic()
            _bao_dam_ban_do_thoai(asr_mod, out_dir, stem, pr, span,
                                  effective_duration)
            opt = pr["options"]
            local_rows = _project_rows_for_span(pr, span)
            segs = _segments_from_rows(local_rows, use_vi=True)
            if not segs and os.path.exists(src_srt):
                _log("Nạp lại phụ đề/bản dịch từ output cũ để xuất video.", "ok")
                local_rows = _load_local_rows_from_srt(src_srt, vi_srt)
                _sync_project_rows_for_span(pr, span, local_rows)
                segs = _segments_from_rows(local_rows, use_vi=True)
            _gan_metadata_dich(segs, local_rows, cache_path)
            # Render must be a read-only consumer of the exact text that made
            # dub.wav. Repairing/reflowing/retranslating here would silently
            # mux old speech with new subtitles. All text mutation belongs
            # before or during TTS.
            from ..translate.cjk_residue import leftover_cjk_indices
            dirty = [i for i in leftover_cjk_indices(segs) if not _translation_warning_accepted(dict(
                vi=segs[i].text, translation_warning=segs[i].translation_warning))]
            if dirty:
                sample = ", ".join(str(segs[i].index) for i in dirty[:8])
                raise RuntimeError(
                    f"Bản dịch còn tiếng Trung ở dòng {sample}. "
                    "Hãy chạy lại Dịch và Dựng giọng đọc trước khi xuất video."
                )
            _assert_render_ready(
                local_rows, opt, tc, tr, effective_duration, report)
            if pacing_config is not None:
                from ..tts.pacing_adapter import validate_manifest
                if pacing_config.syl_per_sec_p50 is None:
                    profile=json.loads(Path(tmp_dir,'calibration.json').read_text(encoding='utf-8'))
                    pacing_config=pacing_config.with_calibration(profile)
                validate_manifest(out_dir,stem,local_rows,pacing_config,effective_duration,dub_wav,
                    glossary_path=str(Path(out_dir,stem+'.glossary.json')))
            if measured_budget_enabled and opt.get('pacing_acceptance') and not span.get('enabled'):
                from .acceptance import acceptance_preflight
                acceptance_preflight(pr, job, out_dir, stem, local_rows, cache_path)
            clock = _keo_dong_ho_hinh(
                pr, segs, span, out_dir, stem, audio_wav, reset=False)
            if clock.get("applied"):
                raise RuntimeError(
                    "Đồng hồ phụ đề vừa thay đổi sau lần dựng giọng gần nhất. "
                    "Hãy dựng lại giọng đọc để audio và hình dùng cùng timestamp."
                )
            use_placed = pacing_config is not None or not bool(opt.get("fit_full_text", tc.get("fit_full_text", False)))
            ass_path = None
            if opt.get("hardsub") and segs:
                ass_path = os.path.join(tmp_dir, f"{stem}.ass")
                overlays.save_ass(ass_path, display_clauses(segs, tr, use_placed=use_placed), pr["w"], pr["h"],
                                  pr.get("sub_style"), use_placed=use_placed)
            if opt.get("export_srt") and segs:
                save_vi_srt_file(vi_srt, segs, cfg=tr, use_placed=use_placed)

            dub_wav = _find_existing_dub_audio(tmp_dir) or dub_wav
            if dub_wav and os.path.exists(dub_wav):
                dub_wav = vid_mod.lock_audio_to_picture_duration(
                    dub_wav, effective_duration)
            else:
                dub_wav = None
            if dub_wav is None and segs:
                raise RuntimeError(
                    "Chưa có track giọng Việt. Hãy chạy 'Dựng giọng đọc' "
                    "thành công trước khi xuất video."
                )
            final = os.path.join(out_dir, f"{stem}.vietsub_dub.mp4")
            work_pr = _render_project_for_span(pr, span)
            if opt.get("render_chunked"):
                render_with_layers_chunked(work_pr, dub_wav, final, ass_path,
                                          display_clauses(segs, tr, use_placed=use_placed), tmp_dir,
                                          use_placed=use_placed)
            else:
                render_with_layers(
                    work_pr, dub_wav, final, ass_path,
                    clip_duration=effective_duration if span.get("enabled") else None,
                    validate_full_source=not span.get("enabled"),
                )
            with _LOCK:
                job["output"] = final
            _log(f"Đã xuất: {final}", "ok")
            from ..youtube_pack.dub_scenes import attach_dub_thumbnails, want_dub_thumbnail
            if want_dub_thumbnail(opt, cfg):
                bump("Cắt cảnh làm thumbnail")
                pack = attach_dub_thumbnails(
                    pr.get("video") or job.get("path") or "",
                    segments=segs,
                    out_dir=out_dir,
                    duration=effective_duration,
                    title=os.path.splitext(os.path.basename(job.get("path") or stem))[0],
                    opt=opt,
                    cfg=cfg,
                    logger=_log,
                    fallback_video=final,
                    cancel_event=current_cancel_event(),
                )
                if pack.get("thumbnail_path"):
                    with _LOCK:
                        job["thumbnail"] = pack["thumbnail_path"]
                        job["thumbnail_caption"] = pack.get("caption_path") or ""
            done += 1
            _log_stage("render", t_render)
            if measured_budget_enabled and opt.get('pacing_acceptance',False) and not span.get('enabled'):
                from .acceptance import export_acceptance
                bump('Nghiệm thu thành phẩm')
                t_acceptance=time.monotonic()
                acceptance=export_acceptance(pr,job,out_dir,stem,dub_wav,final,local_rows,cache_path,_log)
                job['acceptance_report']=os.path.join(out_dir,'acceptance_report.json')
                job['delivery_output']=acceptance['delivery_video']
                _log_stage('acceptance',t_acceptance)

        if leftover_after_translate and "tts" not in steps:
            with _LOCK:
                job["status"] = "chờ"
                job["note"] = (
                    "Bản dịch còn tiếng Trung — hãy dựng giọng đọc để tự dịch lại."
                )
            _log(job["note"], "warn")
            return

        _progress(pct=100, step="Hoàn tất", detail="")
        with _LOCK:
            job["status"] = "xong"
        _log("HOÀN TẤT.", "ok")

    except InterruptedError:
        with _LOCK:
            job["status"] = "đã huỷ"
        _log("Đã huỷ theo yêu cầu.", "warn")
        raise
    except Exception as e:
        from ..tts.timeline import NaturalPacingRequired
        from ..translate.cache import TranslationIncomplete
        translation_report = None
        if isinstance(e, TranslationIncomplete):
            if getattr(e, 'original_source_segments', None):
                translation_report = _store_translation_incomplete(pr, span, local_rows, e)
            else:
                translation_report = _refresh_translation_status(pr)
            bump_rev(job_id)
        with _LOCK:
            from ..asr.screen_pack import CaptionReviewRequired
            review_like = isinstance(e, (CaptionReviewRequired, SyncCheckFailed, NaturalPacingRequired,
                                        TranslationIncomplete))
            job["status"] = "cần kiểm tra" if review_like else "lỗi"
            if isinstance(e, CaptionReviewRequired):
                job["result_status"] = "REVIEW_REQUIRED"
                job["review_dir"] = getattr(e, 'review_dir', '')
                job["working_source"] = getattr(e, 'source_srt', '')
                job["review_gaps"] = list(getattr(e, 'gaps', None) or [])
            elif isinstance(e, SyncCheckFailed):
                job["result_status"] = "SYNC_CHECK_FAILED"
                job["last_sync_check"] = getattr(e, "report", None) or {}
            elif isinstance(e, NaturalPacingRequired):
                job["result_status"] = "TTS_PACING_REQUIRED"
                job["tts_overflow"] = dict(e.report, source_offset=float(span.get("start") or 0.0))
                from .projects import _tts_review_signature
                pr.setdefault("options", {})["last_tts_pacing_status"] = dict(
                    status="TTS_PACING_REQUIRED", report=job["tts_overflow"],
                    source_offset=float(span.get("start") or 0.0),
                    review_signature=_tts_review_signature(pr, span))
            elif isinstance(e, TranslationIncomplete):
                job['result_status'] = 'TRANSLATION_INCOMPLETE'
                report = translation_report or {}
                job['translation_status'] = {key: report.get(key) for key in (
                    'status', 'total_cues', 'completed_cues', 'accepted_cues',
                    'warning_cues', 'missing_cue_ids', 'retry_exhausted')}
            job["note"] = str(e)[:200]
        if isinstance(e, CaptionReviewRequired):
            _log(f"CẦN KIỂM TRA: {e}", "warn")
        elif isinstance(e, SyncCheckFailed):
            _log(f"CẦN KIỂM TRA KHỚP HÌNH — không xuất video: {e}", "warn")
        elif isinstance(e, NaturalPacingRequired):
            _save_project_state(pr)
            _log(f"CẦN SỬA NHỊP ĐỌC: {e}", "warn")
        elif isinstance(e, TranslationIncomplete):
            report = translation_report or {}
            if report.get('warning_cues') and not report.get('missing_cue_ids'):
                _log(_translation_summary_text(report), 'warn')
            else:
                _log(f"Đã giữ {report.get('completed_cues', 0)}/{report.get('total_cues', 0)} câu đạt; "
                     f"còn {len(report.get('missing_cue_ids') or ())} câu cần dịch. "
                     "Sửa lời Việt hoặc bấm Thử lại cue này cho từng câu; chưa dựng giọng/xuất video.", "warn")
        else:
            _log(f"LỖI: {e}", "err")
            _log(traceback.format_exc()[-800:], "err")
    finally:
        with _LOCK:
            STATE["running"] = False
