"""Apply only source-validated rewrites whose new audio fits a measured slot."""
from __future__ import annotations

import math
import hashlib
import json
import re
import shutil
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from ..srt_utils import Segment
from ..translate.measured_rewrite import RewriteRejected, propose_measured_rewrite
from ..tts.timeline import NaturalPacingRequired
from ..utils import active_cancel_event, cancellation_scope, raise_if_cancelled


@dataclass(frozen=True)
class PacingRepairResult:
    accepted: tuple[dict, ...]
    rejected: tuple[dict, ...]


_PRONOUNS = re.compile(r'\b(?:chúng tôi|chúng ta|chúng mình|các ngươi|các người|'
                      r'bọn họ|bọn hắn|bọn chúng|tôi|ta|mình|ngươi|ngài|hắn|nàng|'
                      r'họ|nó|chúng|con|y)\b', re.I)


_REPAIR_RESUME_VERSION = 1


def _input_fingerprint(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def _repair_resume_settings(tts_kwargs, translation_cfg, glossary, *, provider, model, base, timeout):
    """Bind retry results to effective settings without persisting credentials."""
    return dict(version=_REPAIR_RESUME_VERSION, settings_fingerprint=_input_fingerprint(dict(
        tts=tts_kwargs, translation=translation_cfg, glossary=glossary,
        provider=provider, model=model, base=base, timeout=timeout)))


def _repair_input(rows, clip, settings):
    """Persist the exact immutable phrase input of a completed rejection."""
    if settings is None:
        return None
    ids = clip.get('cue_ids') or [clip.get('index')]
    if (not isinstance(ids, (list, tuple)) or not ids
            or any(type(i) is not int or not 1 <= i <= len(rows) for i in ids)
            or list(ids) != list(range(ids[0], ids[-1] + 1))):
        return None
    try:
        selected = [rows[i-1] for i in ids]
        source = [[i, float(row['start']), float(row['end']), str(row.get('src') or '')]
                  for i, row in zip(ids, selected)]
        before = [[i, str(row.get('vi') or '')] for i, row in zip(ids, selected)]
        values = {key: clip[key] for key in ('natural_s', 'slot_s', 'speed_limit')}
        if (_proposal_fingerprint(source, before) is None
                or ' '.join(' '.join(text for _, text in before).split()) !=
                   ' '.join(str(clip.get('text') or '').split())
                or abs(source[0][1] - float(clip['start'])) > .002
                or abs(source[-1][2] - float(clip['end'])) > .002
                or any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) or value <= 0 for value in values.values())
                or values['speed_limit'] < 1):
            return None
        context = lambda lo, hi: [[i+1, float(row['start']), float(row['end']),
                                  str(row.get('src') or '')]
                                 for i, row in enumerate(rows[lo:hi], lo)]
        metadata = [{key: row.get(key) for key in ('translation_author', 'translation_edited',
                     'translation_warning', 'semantic_group', 'hard_boundary', 'speaker', 'scene', 'chapter')}
                    for row in selected]
        return dict(source_cues=source, before=before, measurements=values, cue_metadata=metadata,
                    context_before=context(max(0, ids[0]-3), ids[0]-1),
                    context_after=context(ids[-1], ids[-1]+2), settings=settings)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _completed_rejection_records(previous):
    """A fresh completed run ends the interrupted lineage; legacy records skip."""
    if not isinstance(previous, dict) or previous.get('status') not in {'failed', 'cancelled'}:
        return []
    entries = [previous]
    history = previous.get('history')
    if isinstance(history, list):
        for entry in reversed(history):
            if not isinstance(entry, dict) or entry.get('status') not in {'failed', 'cancelled'}:
                break
            entries.append(entry)
    records = []
    for entry in entries:
        for record in entry.get('rejected') or []:
            if (not isinstance(record, dict) or record.get('completed') is not True
                    or not isinstance(record.get('repair_input'), dict)
                    or not isinstance(record.get('reason'), str) or not record['reason']):
                continue
            try:
                if record.get('input_fingerprint') == _input_fingerprint(record['repair_input']):
                    records.append(record)
            except (TypeError, ValueError):
                continue
    return records


def _proposal_fingerprint(source_cues, after):
    """Exact cue identity and proposed words, excluding measurements/settings."""
    if (not isinstance(source_cues, (list, tuple)) or not source_cues
            or not isinstance(after, (list, tuple)) or len(source_cues) != len(after)):
        return None
    source_identity, text_identity = [], []
    for source, text in zip(source_cues, after):
        if (not isinstance(source, (list, tuple)) or len(source) != 4
                or not isinstance(text, (list, tuple)) or len(text) != 2):
            return None
        cue_id, start, end, chinese = source
        if (type(cue_id) is not int or cue_id < 1 or type(text[0]) is not int
                or text[0] != cue_id or not isinstance(chinese, str) or not chinese.strip()
                or not isinstance(text[1], str) or not text[1].strip()
                or any(isinstance(value, bool) or not isinstance(value, (int, float))
                       or not math.isfinite(value) for value in (start, end))
                or not 0 <= start < end):
            return None
        source_identity.append((cue_id, start, end, chinese))
        text_identity.append((cue_id, text[1]))
    if len({source[0] for source in source_identity}) != len(source_identity):
        return None
    return tuple(source_identity), tuple(text_identity)


def _rejected_proposal_fingerprints(audit):
    """Only explicit semantic restorations prove these exact words unsafe."""
    result = set()
    if not isinstance(audit, dict):
        return result
    history = audit.get('history')
    entries = [audit] + ([entry for entry in history if isinstance(entry, dict)]
                        if isinstance(history, (list, tuple)) else [])
    for entry in entries:
        for field in ('restored_after_semantic_audit',):
            records = entry.get(field)
            if not isinstance(records, (list, tuple)):
                continue
            for record in records:
                if isinstance(record, dict):
                    fingerprint = _proposal_fingerprint(record.get('source_cues'), record.get('after'))
                    if fingerprint is not None:
                        result.add(fingerprint)
    return result


def _feedback_natural_s(report, proposal):
    """Only an unambiguous natural measurement of these exact words may retry."""
    if not isinstance(report, dict) or report.get('phase') not in {'planning', 'measured'}:
        return None
    clips = report.get('clips')
    if not isinstance(clips, list) or len(clips) != 1 or not isinstance(clips[0], dict):
        return None
    clip = clips[0]
    natural = clip.get('natural_s')
    if (isinstance(natural, bool) or not isinstance(natural, (int, float))
            or not math.isfinite(natural) or natural <= 0
            or natural / proposal.speed_limit <= proposal.slot_s + .003):
        return None
    if ('text' in clip and ' '.join(str(clip['text']).split()) != ' '.join(proposal.text_vi.split())):
        return None
    for field, expected in (('slot_s', proposal.slot_s), ('speed_limit', proposal.speed_limit)):
        value = clip.get(field, expected)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or abs(value - expected) > .003):
            return None
    return float(natural)


def repair_measured_overflows(rows, report, ask, measure, *, glossary=None,
                              workers=3, max_attempts=1, measurement_attempts=1,
                              commit=None, reject=None, log=None,
                              input_settings=None, completed_rejections=()):
    """Measure isolated proposals; commit accepted cue-local edits on this thread.

    ``measure(proposal, clip)`` must synthesize the proposed words without tail
    cutting and return the actual duration at or below the reported speed cap.
    A second measurement stage may rewrite the last audited proposal using its
    newly measured natural duration. Each stage has at most two semantic
    attempts; at most two stages means eight provider calls per phrase. The
    final full-track build still checks grouping, placement and sync.
    """
    if report.get('phase', 'planning') not in {'planning', 'measured'}:
        raise ValueError('Lỗi xử lý audio cần sửa trước khi rút gọn lời.')
    if type(max_attempts) is not int or not 1 <= max_attempts <= 2:
        raise ValueError('max_attempts phải từ 1 đến 2.')
    if type(measurement_attempts) is not int or not 1 <= measurement_attempts <= 2:
        raise ValueError('measurement_attempts phải từ 1 đến 2.')
    snapshot = [dict(row) for row in rows]
    accepted, rejected, pending = [], [], []
    completed_by_input = {record['input_fingerprint']: record for record in completed_rejections}
    total = len(report.get('clips') or [])
    last_rejection_progress = 0.
    preparing = True
    def record_rejection(failure):
        nonlocal last_rejection_progress
        rejected.append(failure)
        if reject:
            reject(failure)
        # Reused holds still checkpoint individually. Report progress only
        # after that durable callback, including a slow resume preflight.
        now = time.monotonic()
        if preparing and log and (len(rejected) <= 3 or now - last_rejection_progress >= 10.):
            log(f'Rút gọn và đo giọng: {len(rejected)}/{total} cụm; '
                f'{len(accepted)} vừa khung, {len(rejected)} giữ để xem lại.', 'info')
            last_rejection_progress = now
        if log and (len(rejected) <= 3 or len(rejected) % 50 == 0):
            reason = ' '.join(str(failure.get('reason') or '').split())[:240]
            log(f'Giữ cue {failure.get("cue_ids")}: {reason}', 'info')
    seen = set()
    for clip in report.get('clips', ()):
        ids = clip.get('cue_ids') or [clip.get('index')]
        ids = tuple(ids)
        reason = ''
        if (not ids or any(type(i) is not int or not 1 <= i <= len(rows) for i in ids)
                or ids != tuple(range(ids[0], ids[-1] + 1)) or seen.intersection(ids)):
            reason = 'Báo cáo không có ánh xạ cue liên tiếp, duy nhất.'
        else:
            selected = [snapshot[i - 1] for i in ids]
            text = ' '.join(str(row.get('vi') or '').strip() for row in selected)
            if (' '.join(text.split()) != ' '.join(str(clip.get('text') or '').split())
                    or abs(float(selected[0]['start']) - float(clip['start'])) > .002
                    or abs(float(selected[-1]['end']) - float(clip['end'])) > .002):
                reason = 'Lời hoặc mốc đã đổi sau lần đo; cần dựng lại giọng.'
            elif any(row.get('translation_edited') or row.get('translation_author') == 'human'
                     for row in selected):
                reason = 'Giữ lời người sửa; xem lại cụm này trong trình sửa cue.'
        seen.update(i for i in ids if type(i) is int)
        repair_input = _repair_input(snapshot, clip, input_settings)
        input_stamp = (dict(repair_input=repair_input,
                            input_fingerprint=_input_fingerprint(repair_input), completed=True)
                       if repair_input is not None else {})
        if reason:
            record_rejection(dict(cue_ids=list(ids), reason=reason, provider_calls=0, **input_stamp))
        elif input_stamp.get('input_fingerprint') in completed_by_input:
            old = completed_by_input[input_stamp['input_fingerprint']]
            record_rejection(dict(old, cue_ids=list(ids), reused=True, provider_calls=0,
                                  previous_provider_calls=old.get('previous_provider_calls',
                                                                  old.get('provider_calls', 0)), **input_stamp))
        else:
            pending.append((ids, dict(clip), input_stamp))

    def attempt(item):
        ids, clip, input_stamp = item
        raise_if_cancelled()
        cues = [Segment(i, float(snapshot[i-1]['start']), float(snapshot[i-1]['end']),
                        str(snapshot[i-1].get('src') or '')) for i in ids]
        original = {i: str(snapshot[i-1].get('vi') or '') for i in ids}
        current = dict(original)
        original_natural = float(clip['natural_s'])
        natural = original_natural
        clocks = tuple((c.index, c.start, c.end, c.text) for c in cues)
        calls, stages = 0, []
        def failure(reason, **details):
            return None, dict(cue_ids=list(ids), reason=reason, provider_calls=calls,
                              measurement_rounds=len(stages), measurement_history=stages,
                              **input_stamp, **details)
        context = lambda lo, hi: [Segment(i+1, float(row['start']), float(row['end']),
                                         str(row.get('src') or ''))
                                 for i, row in enumerate(snapshot[lo:hi], lo)]
        for stage in range(1, measurement_attempts + 1):
            raise_if_cancelled()
            try:
                proposal = propose_measured_rewrite(
                    cues, current, ask, natural_s=natural,
                    slot_s=float(clip['slot_s']), speed_limit=float(clip['speed_limit']),
                    glossary=glossary, context_before=context(max(0, ids[0]-3), ids[0]-1),
                    context_after=context(ids[-1], ids[-1]+2), max_attempts=max_attempts)
            except RewriteRejected as exc:
                calls += exc.provider_calls
                return failure('; '.join(exc.errors))
            calls += proposal.provider_calls
            if proposal.source_cues != clocks or tuple(i for i, _ in proposal.cues) != ids:
                return failure('Đề xuất đổi ID/mốc/lời nguồn; giữ lời cũ.')
            if any(Counter(word.casefold() for word in _PRONOUNS.findall(original[i])) !=
                   Counter(word.casefold() for word in _PRONOUNS.findall(text)) for i, text in proposal.cues):
                return failure('Đề xuất đổi chủ thể/xưng hô; giữ lời cũ.')
            if not proposal.changed:
                return failure('Không có cách diễn đạt ngắn hơn đã được kiểm tra.')
            raise_if_cancelled()
            observation = dict(round=stage, before=list(current.items()), after=proposal.cues,
                               natural_s=natural, provider_calls=proposal.provider_calls)
            stages.append(observation)
            try:
                measured = float(measure(proposal, clip))
            except RewriteRejected as exc:
                # Group boundary checks can reject an already audited proposal
                # without making more provider calls. Do not count it twice.
                return failure('; '.join(exc.errors))
            except NaturalPacingRequired as exc:
                observation['overflow_report'] = exc.report
                next_natural = _feedback_natural_s(exc.report, proposal)
                if stage == measurement_attempts or next_natural is None:
                    return failure('Giọng mới chưa vừa khung; giữ lời cũ.', report=exc.report)
                current, natural = dict(proposal.cues), next_natural
                continue
            if not math.isfinite(measured) or not 0 < measured <= proposal.slot_s + .003:
                return failure('Giọng mới vẫn dài hơn khung; giữ lời cũ.',
                               measured_s=measured, slot_s=proposal.slot_s)
            observation['measured_s'] = measured
            return dict(cue_ids=list(ids), source_cues=proposal.source_cues,
                        before=[(i, original[i]) for i in ids], after=proposal.cues,
                        natural_s=original_natural, measured_s=measured,
                        slot_s=proposal.slot_s, speed_limit=proposal.speed_limit,
                        provider_calls=calls, measurement_rounds=len(stages),
                        measurement_history=stages), None

    preparing = False
    workers = max(1, min(3, int(workers)))
    cancellation_event = active_cancel_event()
    def scoped_attempt(item):
        with cancellation_scope(cancellation_event):
            return attempt(item)
    pool = ThreadPoolExecutor(max_workers=workers)
    futures = []
    try:
        # Keep only a bounded number of requests in flight so cancellation does
        # not leave hundreds of queued provider calls behind.
        iterator = iter(pending)
        for _ in range(min(workers, len(pending))):
            futures.append(pool.submit(scoped_attempt, next(iterator)))
        completed = len(rejected)
        if completed and log:
            log(f'Rút gọn và đo giọng: {completed}/{total} cụm; '
                f'{len(accepted)} vừa khung, {len(rejected)} giữ để xem lại.', 'info')
        while futures:
            raise_if_cancelled()
            future = next(as_completed(futures))
            futures.remove(future)
            result, failure = future.result()
            raise_if_cancelled()
            if failure:
                record_rejection(failure)
            if result:
                # Match the exact input again before applying an asynchronous
                # result. Source/clocks and unrelated translations stay intact.
                for i, start, end, source in result['source_cues']:
                    row = rows[i-1]
                    if row.get('translation_edited') or row.get('translation_author') == 'human':
                        raise RuntimeError('Cue vừa được người sửa; chưa áp dụng đề xuất.')
                    if (float(row['start']), float(row['end']), str(row.get('src') or ''),
                            str(row.get('vi') or '')) != (start, end, source, dict(result['before'])[i]):
                        raise RuntimeError('Cue đã đổi trong lúc rút gọn; chưa áp dụng đề xuất.')
                for i, text in result['after']:
                    row = rows[i-1]
                    row.update(vi=text, translation_author='codex', translation_edited=False,
                               translation_warning='', tts_rewrite=dict(
                                   before=dict(result['before'])[i], measured_s=result['measured_s'],
                                   slot_s=result['slot_s'], speed_limit=result['speed_limit']))
                    for key in ('placed', 'voice_dur', 'speed', 'speech_group'):
                        row.pop(key, None)
                accepted.append(result)
                if commit:
                    commit(result)
            completed += 1
            if log:
                log(f'Rút gọn và đo giọng: {completed}/{total} cụm; '
                    f'{len(accepted)} vừa khung, {len(rejected)} giữ để xem lại.', 'info')
            item = next(iterator, None)
            if item is not None:
                futures.append(pool.submit(scoped_attempt, item))
    finally:
        for future in futures:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
    return PacingRepairResult(tuple(accepted), tuple(rejected))


def repair_voice_track(rows, report, clips_dir, tts_kwargs, translation_cfg,
                       cache_path, audit_path, *, commit=None, log=None, resume_completed=True):
    """Explicit AI action, using the configured provider and current TTS voice."""
    if type(resume_completed) is not bool:
        raise ValueError('resume_completed phải là boolean.')
    from ..translate.api import _api_call
    from ..translate.resume import artifact_paths, load_glossary
    from ..translate.semantic import atomic_json
    from ..tts import build_voice_track
    from ..tts.timeline import _clip_duration
    from .config_api import _translation_api_params
    provider = str(translation_cfg.get('provider') or 'browser').lower()
    if provider == 'browser':
        raise ValueError('Tự rút gọn theo giọng cần nhà cung cấp API trong cấu hình Dịch.')
    if str(tts_kwargs.get('voice_mode') or 'narrator') not in ('narrator', 'gender'):
        raise ValueError('Tự rút gọn theo giọng hiện cần chế độ một giọng kể.')
    key, model, base, timeout = _translation_api_params(translation_cfg, provider)
    glossary = load_glossary(artifact_paths(cache_path)['glossary'], translation_cfg)
    ask = lambda prompt: _api_call(prompt, key, model,
        float(translation_cfg.get('temperature', .2)), provider, base, timeout,
        api_retries=2, allow_model_fallback=False)

    history, rejected_proposals, completed_rejections = [], set(), []
    try:
        previous = json.loads(Path(audit_path).read_text(encoding='utf-8'))
        if isinstance(previous, dict):
            rejected_proposals = _rejected_proposal_fingerprints(previous)
            if resume_completed:
                completed_rejections = _completed_rejection_records(previous)
            history = list(previous.get('history') or [])
            history.append({key: previous.get(key) for key in (
                'accepted', 'rejected', 'restored_after_stricter_validation',
                'restored_after_semantic_audit', 'provider', 'model', 'status', 'version')})
    except (OSError, ValueError, TypeError):
        pass

    def measure(proposal, clip):
        if _proposal_fingerprint(proposal.source_cues, proposal.cues) in rejected_proposals:
            raise RewriteRejected(['Đề xuất này đã bị loại khi kiểm tra nghĩa với đúng cue và mốc nguồn; '
                                   'giữ lời cũ.'], 1, proposal.provider_calls)
        if tts_kwargs.get('semantic_cfg') is not None:
            from ..semantic import groups
            from .projects import _segments_from_rows
            candidates = [dict(row) for row in rows]
            for cue_id, text in proposal.cues:
                candidates[cue_id-1]['vi'] = text
            grouped = _segments_from_rows(candidates, use_vi=True)
            for cue in grouped:
                cue.speech_group = cue.voice = None
            expected = tuple(cue_id for cue_id, _ in proposal.cues)
            if not any(tuple(cue.index for cue in grouped[lo:hi]) == expected
                       for lo, hi in groups(grouped, tts_kwargs['semantic_cfg'], speech=True)):
                raise RewriteRejected(['Đề xuất đổi ranh giới cụm; cần đo lại toàn track.'], 1,
                                      proposal.provider_calls)
        # Separate transform outputs per proposal; content-keyed CapCut raw
        # clips are copied back for the final full-track rebuild to reuse.
        identity = json.dumps(dict(text=proposal.text_vi, settings=tts_kwargs,
                                   cue_ids=[cue_id for cue_id, _ in proposal.cues],
                                   slot_s=proposal.slot_s, speed_limit=proposal.speed_limit),
                              ensure_ascii=False, sort_keys=True, default=str)
        token = hashlib.sha256(identity.encode('utf-8')).hexdigest()[:20]
        work = Path(clips_dir).parent / 'tts_pacing' / token
        kw = dict(tts_kwargs, total_duration=proposal.slot_s, semantic_cfg=None,
                  natural_pacing=False, fit_full_text=True, max_speed=proposal.speed_limit,
                  max_overhang=0., min_gap=0., sync_offset_seconds=0.,
                  trim_overflow=False, lock_av=True, sync_mode='strict', concurrency=1,
                  fail_report_path=str(work / 'measurement.tts_loi.txt'))
        segment = Segment(1, 0., proposal.slot_s, proposal.text_vi)
        clips, _, placements = build_voice_track([segment], str(work), **kw)
        if not clips or not clips[0] or not placements or segment.speed > proposal.speed_limit + 1e-6:
            raise RuntimeError('Không có clip giọng mới hợp lệ để đo.')
        measured = _clip_duration(clips[0])
        if str(kw.get('engine') or '').lower() == 'capcut':
            for raw in work.glob('capcut_*.mp3'):
                destination = Path(clips_dir) / raw.name
                if not destination.exists():
                    shutil.copy2(raw, destination)
        return measured

    semantic_attempts = max(1, min(2, int(translation_cfg.get('tts_rewrite_attempts', 2))))
    input_settings = _repair_resume_settings(tts_kwargs, translation_cfg, glossary,
        provider=provider, model=model, base=base, timeout=timeout)
    audit = dict(version=2, accepted=[], rejected=[], history=history, provider=provider, model=model,
                 measurement_attempts=2, max_semantic_attempts=semantic_attempts,
                 max_provider_calls_per_phrase=2 * 2 * semantic_attempts,
                 max_transport_attempts_per_semantic_call=2,
                 max_transport_attempts_per_phrase=2 * 2 * semantic_attempts * 2,
                 resume_completed=resume_completed, status='running')
    atomic_json(audit_path, audit)
    def checkpoint(result):
        audit['accepted'].append(result)
        atomic_json(audit_path, audit)
        if commit:
            commit(result)
    def rejection_checkpoint(result):
        audit['rejected'].append(result)
        atomic_json(audit_path, audit)
    try:
        result = repair_measured_overflows(rows, report, ask, measure, glossary=glossary,
            workers=1 if str(tts_kwargs.get('engine')).lower() == 'vieneu' else
            translation_cfg.get('semantic_workers', 3), max_attempts=semantic_attempts,
            measurement_attempts=2, commit=checkpoint, reject=rejection_checkpoint, log=log,
            input_settings=input_settings, completed_rejections=completed_rejections)
        audit['status'] = 'complete'
    except BaseException as exc:
        audit['status'] = 'cancelled' if isinstance(exc, InterruptedError) else 'failed'
        raise
    finally:
        atomic_json(audit_path, audit)
    return result
