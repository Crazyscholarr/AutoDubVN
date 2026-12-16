"""Server adapter for the shared ASR review authority; job flags are projections."""
import os
from pathlib import Path
from ..asr.nonspeech import (bind_source,effective_review,load_latest_review,source_context,_read_json,
                            load_non_speech,decision_signature)
from .helpers import _path_under


def review_for_job(job, project=None, base_dir=None):
    from . import helpers
    from .projects import _active_media_span,_run_stem_for_project
    base=os.path.abspath(os.path.join(base_dir or helpers.HERE,'output'))
    root=str(job.get('review_dir') or '')
    if not (root and os.path.isdir(root) and Path(root).name.startswith('caption-review-')
            and _path_under(base,root)):
        root=''
    anchor=None
    context={}
    pointer_mismatch=False
    if project and project.get('video') and os.path.isfile(project['video']):
        span=_active_media_span(project)
        stem,_=_run_stem_for_project(project,span)
        anchor=Path(base)/stem/'_tmp'
        context=bind_source(anchor,project['video'],
                            {'start':round(span['start'],3),'end':round(span['end'],3)} if span['enabled'] else {})
        if root and not _path_under(str(anchor),root):
            # A reused job/changed trim must not read another source's review.
            pointer_mismatch=True
            root=''
    elif root:
        anchor=Path(root).parent
        context=source_context(anchor)
    if anchor is None:
        # A legacy job with no readable artifact must remain reviewable, not bypass the gate.
        from ..asr.review import review_state
        rows=[dict(r,withheld=True) for r in job.get('review_gaps',[]) if isinstance(r,dict)] or ([dict(reason='review_artifact_missing',start=0,end=.001,withheld=True)]
              if job.get('result_status')=='REVIEW_REQUIRED' else [])
        return dict(review_state(rows),review_dir='',anchor=None,video_offset=0.)
    saved=load_latest_review(anchor)
    fallback=saved.get('rows')
    if not isinstance(fallback,list):
        fallback=[dict(r,withheld=True) for r in job.get('review_gaps',[]) if isinstance(r,dict)]
        if not fallback and job.get('result_status')=='REVIEW_REQUIRED':
            fallback=[dict(reason='review_artifact_missing',start=0,end=.001,withheld=True)]
    if context.get('require_asr'):
        root=''
        rows=[dict(reason='source_changed',start=0,end=.001,withheld=True)]
    elif isinstance(saved.get('rows'),list):
        # The durable snapshot is authoritative, including an empty result.
        # A stale job pointer may reference an empty directory left by a crash.
        rows=saved['rows']
        candidate=str(saved.get('review_dir') or '')
        root=(candidate if candidate and os.path.isdir(candidate)
              and Path(candidate).name.startswith('caption-review-')
              and _path_under(str(anchor),candidate) else '')
    elif pointer_mismatch:
        rows=[dict(reason='source_changed',start=0,end=.001,withheld=True)]
    else:
        if not root:
            candidate=str(saved.get('review_dir') or '')
            if candidate and os.path.isdir(candidate) and _path_under(str(anchor),candidate):
                root=candidate
        if root:
            rows=_read_json(Path(root)/'unresolved.json',None)
            if isinstance(rows,list):
                rows=[dict(r,withheld=True) for r in rows if isinstance(r,dict)]
            # Preserve raw diagnostics, including the resolved ones, when available.
            raw=_read_json(Path(root)/'review.json',None)
            if isinstance(raw,list):
                rows=raw
            if not isinstance(rows,list):
                rows=fallback
        else:
            rows=fallback
        if rows is None:
            rows=([dict(reason='review_artifact_missing',start=0,end=.001,withheld=True)]
                  if job.get('result_status')=='REVIEW_REQUIRED' else [])
    state=effective_review(anchor,rows)
    prepared=bool(saved.get('prepared') and root and
                  saved.get('decision_signature')==decision_signature(load_non_speech(anchor)) and
                  os.path.normcase(os.path.abspath(root))==
                  os.path.normcase(os.path.abspath(saved.get('review_dir') or '.')))
    # Diagnostics/decisions use clip-local clocks. Playback uses original video
    # time; derive the offset from the same bound source as the decisions.
    source_span = (context.get('identity') or {}).get('span') or {}
    video_offset = float(source_span.get('start') or 0.)
    return dict(state,review_dir=root,anchor=str(anchor),prepared=prepared,
                video_offset=video_offset)


def review_payload(state):
    """The GET and acknowledgement response share the committed review state."""
    fields = ('start', 'end', 'reason', 'issue_id', 'blocking', 'resolution',
              'can_confirm_non_speech')
    root = state['review_dir']
    return dict({k:v for k,v in state.items() if k != 'anchor'},
                ok=True, source_srt=str(Path(root)/'source.srt') if root else '',
                gaps=[{k:r[k] for k in fields} for r in state['items'] if r['requires_review']],
                acked=load_non_speech(state['anchor']) if state['anchor'] else [],
                remaining=[{k:r[k] for k in fields} for r in state['effective_blockers']])


def validate_review_decisions(state, ranges):
    """Reject stale/invalid clicks before writing any part of a batch."""
    from ..asr.nonspeech import _finite_span
    from ..asr.review import RESOLUTIONS
    issues = {r['issue_id']:r for r in state['items'] if r['requires_review']}
    accepted = []
    for row in ranges or []:
        if not isinstance(row, dict):
            raise ValueError('Quyết định kiểm tra phải là một object.')
        span = _finite_span(row.get('start'), row.get('end'))
        if not span:
            raise ValueError('Khoảng xác nhận có mốc thời gian không hợp lệ.')
        if row.get('source_id', state['source_id']) != state['source_id']:
            raise ValueError('Video đã thay đổi. Tải lại danh sách kiểm tra trước khi xác nhận.')
        reason = str(row.get('reason') or 'unresolved_speech_gap')
        identifier = row.get('issue_id')
        issue = issues.get(identifier) if identifier else next(
            (r for r in issues.values() if (r['start'], r['end']) == span
             and r['reason'] == reason), None)
        if not issue or (issue['start'], issue['end']) != span or issue['reason'] != reason:
            raise ValueError('Đoạn kiểm tra đã thay đổi. Tải lại danh sách rồi xác nhận lại.')
        if not issue['can_confirm_non_speech']:
            raise ValueError('Lỗi nguồn hoặc mốc thời gian không thể giải quyết bằng xác nhận tạp âm.')
        resolution = str(row.get('resolution') or 'CONFIRMED_NOISE').upper()
        if resolution not in RESOLUTIONS:
            raise ValueError('Loại quyết định kiểm tra không hợp lệ.')
        accepted.append(dict(row, start=span[0], end=span[1], reason=issue['reason'],
                             issue_id=issue['issue_id'], source_id=state['source_id'],
                             resolution=resolution))
    return accepted


def project_review_to_job(job,state):
    """Keep review UI available after restart, even when all decisions are complete."""
    if state['review_dir']:
        job['review_dir']=state['review_dir']
        job['working_source']=str(Path(state['review_dir'])/'source.srt')
    job['review_gaps']=[dict(start=r['start'],end=r['end'],reason=r['reason'],issue_id=r['issue_id'])
                        for r in state['items'] if r['requires_review']]
    if state['effective_blockers'] or (state['review_dir'] and not state.get('prepared')):
        job['result_status']='REVIEW_REQUIRED'
        job['status']='cần kiểm tra' if state['effective_blockers'] else 'chờ'
        if not state['effective_blockers']:
            job['note']='Đã xác nhận hết đoạn cần kiểm tra. Có thể tiếp tục dịch.'
    elif job.get('result_status') == 'REVIEW_REQUIRED':
        job.pop('result_status', None)
        job['status']='chờ'
        job['note']='Đã áp dụng quyết định kiểm tra phụ đề.'
    job['review_unresolved']=state['unresolved']
