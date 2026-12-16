"""Measured export acceptance and delivery; never edits ASR or speech clocks."""
from __future__ import annotations
import json
import math
from pathlib import Path
import re
import shutil
import sys
import time

from ..translate.semantic import atomic_json
from ..translate.resume import artifact_paths
from ..utils import run


def checkpoint_attempt_statistics(path):
    """Count effective cue records, rather than repeated journal snapshots."""
    from ..translate.content_cache import CueCheckpoint
    records=CueCheckpoint(path,{}).entries.values() if Path(path).exists() else []
    attempts=[int(r.get('attempts',0)) for r in records]
    return dict(records=len(attempts),max_attempts=max(attempts,default=0),
                retry_count=sum(max(0,a-1) for a in attempts))


def _source_rows_by_id(rows):
    """Keep explicit source IDs; legacy rows use their one-based position."""
    by_id={}
    for position,row in enumerate(rows,1):
        if not isinstance(row,dict):raise ValueError('Source cue row must be an object')
        index=row['index'] if 'index' in row else row['id'] if 'id' in row else position
        if type(index) is not int or index<1:raise ValueError('Source cue ID must be a positive integer')
        if 'index' in row and 'id' in row and (type(row['id']) is not int or row['id']!=index):
            raise ValueError('Conflicting source cue index/id')
        if index in by_id:raise ValueError(f'Duplicate source cue ID: {index}')
        if 'start' in row or 'end' in row:
            start,end=row.get('start'),row.get('end')
            if (type(start) not in (int,float) or type(end) not in (int,float)
                    or not math.isfinite(start) or not math.isfinite(end) or not 0<=start<end):
                raise ValueError(f'Invalid source cue clocks: {index}')
        by_id[index]=row
    return by_id


def _extra_cue_args(rows,source_rows):
    from ..video.sync_check import pick_cue_segments
    row_ids={id(row):index for index,row in source_rows.items()}
    return [value for row in pick_cue_segments(rows,8)
            for value in ('--extra-cue-id',str(row_ids[id(row)]))]


def glossary_audit(units,rows,glossary):
    return _glossary_audit(units,_source_rows_by_id(rows),glossary)


def _glossary_audit(units,source_rows,glossary):
    required=0;failures=[];residue=[]
    represented=set()
    def norm(text):return ' '.join(str(text).split()).casefold()
    for u in units:
        ids=u.get('cue_ids')
        if not isinstance(ids,(list,tuple)) or not ids:raise ValueError('Speech group must reference source cue IDs')
        for index in ids:
            if type(index) is not int or index not in source_rows:raise ValueError(f'Unknown source cue ID: {index}')
            if index in represented:raise ValueError(f'Duplicate speech source cue ID: {index}')
            represented.add(index)
        source=' '.join(source_rows[index].get('src','') for index in ids)
        source=re.sub(r'(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])','',source)
        vi=u['text'];clean=vi
        for key,entry in glossary.items():
            if not isinstance(entry,dict) or not isinstance(entry.get('vi'),str):continue
            if key in source:
                required+=1
                if norm(entry['vi']) not in norm(vi):failures.append(dict(id=u['index'],source=key,required=entry['vi'],text=vi))
            if entry.get('vi')==key and entry.get('locked'):
                clean=clean.replace(key,'')
        if re.search(r'[\u3400-\u9fff]',clean):residue.append(dict(id=u['index'],text=vi))
    return dict(required_occurrences=required,correct_occurrences=required-len(failures),
                failures=failures,unknown_source_residue=residue)


def acceptance_preflight(pr,job,folder,stem,rows,cache_path):
    """Reject current content problems before spending time encoding video.

    Reading estimates and previous retry counts are diagnostics. Exact clip
    durations and the manifest validator decide whether the final speech fits.
    """
    root=Path(__file__).resolve().parents[2];folder=Path(folder)
    pacing=json.loads((folder/(stem+'.ttsoverflow.json')).read_text(encoding='utf-8'))
    manifest=json.loads((folder/(stem+'.tts_placements.json')).read_text(encoding='utf-8'))
    from pacing.config import PacingConfig
    policy=PacingConfig.from_mapping(manifest.get('pacing_config'))
    baseline=folder/'ever_overflowed.json'
    if not baseline.exists():
        initial=folder/'initial_measured_overflow.json'
        atomic_json(baseline,json.loads(initial.read_text(encoding='utf-8')) if initial.exists() else dict(clips=[],count=0))
    prior=json.loads(baseline.read_text(encoding='utf-8'))
    profile=json.loads((folder/'_tmp/calibration.json').read_text(encoding='utf-8'))
    paths=artifact_paths(cache_path)
    glossary=json.loads(paths['glossary'].read_text(encoding='utf-8')) if paths['glossary'].exists() else {}
    source_rows=_source_rows_by_id(rows)
    terms=_glossary_audit(manifest['units'],source_rows,glossary)
    review=json.loads(paths['review'].read_text(encoding='utf-8')) if paths['review'].exists() else {}
    from .review import review_for_job
    gate=review_for_job(job,pr,base_dir=str(root))
    attempt_stats=checkpoint_attempt_statistics(paths['cues'])
    failures=[]
    if not 150<=profile.get('samples',0)<=200:failures.append('Calibration sample count')
    if pacing.get('overflow_after')!=0:failures.append('Remaining overflow')
    if terms['failures'] or terms['unknown_source_residue']:failures.append('Glossary/source residue')
    if review.get('warning_cues') or review.get('unresolved_cue_ids'):failures.append('Unresolved translation warnings')
    if gate.get('effective_blockers') or not gate.get('can_continue_tts'):failures.append('ASR quality gate')
    report_path=folder/'acceptance_report.json'
    if failures:
        atomic_json(report_path,dict(passed=False,failures=failures,glossary=terms,translation_review=review))
        raise RuntimeError('Nghiệm thu chưa đạt: '+', '.join(failures))
    return dict(pacing=pacing,manifest=manifest,policy=policy,baseline=baseline,prior=prior,
                profile=profile,source_rows=source_rows,terms=terms,review=review,
                gate=gate,attempt_stats=attempt_stats)


def export_acceptance(pr,job,folder,stem,dub,output,rows,cache_path,log):
    """Run decoded media checks before allowing the job to become complete."""
    root=Path(__file__).resolve().parents[2];folder=Path(folder);output=Path(output)
    started=time.monotonic()
    checked=acceptance_preflight(pr,job,folder,stem,rows,cache_path)
    pacing,manifest,policy,baseline,prior,profile,source_rows,terms,review,gate,attempt_stats=(
        checked[key] for key in ('pacing','manifest','policy','baseline','prior','profile',
                                'source_rows','terms','review','gate','attempt_stats'))
    report_path=folder/'acceptance_report.json'
    log('Nghiệm thu: giải mã 15 mẫu ngẫu nhiên và mọi cụm từng tràn; kiểm đuôi tiếng, mốc và âm lượng...','info')
    extra_args=_extra_cue_args(rows,source_rows)
    mastering_args=['--require-mastering'] if pr.get('options',{}).get('tts_mastering',True) else []
    val_path=folder/'pacing_validation.json'
    prev_mtime=val_path.stat().st_mtime_ns if val_path.is_file() else -1
    try:
        run([sys.executable,'-X','utf8',str(root/'scripts/verify_measured_pacing.py'),
            '--folder',str(folder),'--source',pr['video'],'--output',str(output),'--dub',str(dub),
            '--initial-report',str(baseline),'--expected-duration',str(pr['duration']),
            '--expected-prior-groups',str(len(prior['clips'])),'--samples','15',*mastering_args,*extra_args],timeout=3600)
    except RuntimeError:
        if val_path.is_file() and val_path.stat().st_mtime_ns != prev_mtime:
            media=json.loads(val_path.read_text(encoding='utf-8'))
            if not media.get('passed') and media.get('failures'):
                raise RuntimeError('Nghiệm thu audio/video chưa đạt: '+', '.join(media['failures'])) from None
        raise
    media=json.loads(val_path.read_text(encoding='utf-8'))
    if not media['passed']:raise RuntimeError('Nghiệm thu audio/video chưa đạt: '+', '.join(media['failures']))
    log_path=folder/(stem+'.quy_trinh.log')
    stages={}
    if log_path.exists():
        for stage,value in re.findall(r'STAGE (audio|asr|translate|tts|sync_check|render): ([0-9.]+)s',log_path.read_text(encoding='utf-8')):
            stages[stage]=float(value)
    report=dict(passed=True,failures=[],source=pr['video'],output=str(output),
        source_duration=pr['duration'],speed_target=policy.speed_target,speed_cap=policy.speed_cap,
        speed_soft_max=policy.speed_soft_max,pacing_config=policy.to_dict(),
        overflow_before=pacing['overflow_before'],overflow_after=pacing['overflow_after'],
        all_previously_overflowing_groups=len(prior['clips']),rescued=pacing['rescued'],manual_review=[],
        estimated_reading_sec=pacing['estimated_syllable_sec'],budget_sec=pacing['budget_sec'],
        speed_mean=media['speed_mean'],speed_p95=media['speed_p95'],fraction_at_or_below_115=media['fraction_at_or_below_115'],
        max_speed=media['max_speed_used'],av_delta=media['av_duration_delta'],max_start_drift=media['max_start_drift'],
        calibration=dict(samples=profile['samples'],mean=profile['syl_per_sec_mean'],p10=profile['syl_per_sec_p10'],
            p50=profile['syl_per_sec_p50'],p90=profile['syl_per_sec_p90']),
        glossary=terms,translation_warning_count=0,max_cue_attempts=attempt_stats['max_attempts'],
        retry_count=attempt_stats['retry_count'],translation_checkpoint_records=attempt_stats['records'],quality_gate=dict(source_id=gate.get('source_id'),
            total_issues=gate.get('total_issues'),resolved=gate.get('resolved'),effective_blockers=gate.get('effective_blockers'),
            can_continue_tts=gate.get('can_continue_tts')),stage_seconds=stages,
        validation_seconds=time.monotonic()-started,media_validation=str(folder/'pacing_validation.json'),
        groups_checked=media['groups_checked'],samples_checked=len(media['samples']),random_samples=media['random_samples'],
        true_peak_dbtp=(media['exported_loudness']['input_tp'] if media.get('exported_loudness') else None),
        voice_lufs=(media['mastering']['voice_loudness']['input_i'] if media.get('mastering') else None))
    atomic_json(report_path,report)
    # Complete the canonical report with the measured export evidence. A fixture
    # can then be copied from this file only after both validators have passed.
    canonical_path=folder/'pacing_report.json'
    if canonical_path.is_file():
        canonical=json.loads(canonical_path.read_text(encoding='utf-8'))
        canonical.update(stage_times=stages,semantic_gate_failures=len(review.get('warning_cues') or ()),
            schema_failures=len(review.get('unresolved_cue_ids') or ()),asr_qualitygate='passed',
            media_validation=media,acceptance_report=str(report_path),video_output=str(output),
            batch_rescue=pacing.get('rescued',{}),batch_rewrite_rounds=pacing.get('rewrite_rounds_used',0),
            batch_history=pacing.get('history',[]))
        atomic_json(canonical_path,canonical)
        from pacing.report import report_markdown
        canonical_path.with_suffix('.md').write_text(report_markdown(canonical),encoding='utf-8')
    voice_label=f'{report["voice_lufs"]:.2f}' if report['voice_lufs'] is not None else 'không chuẩn hóa'
    peak_label=f'{report["true_peak_dbtp"]:.2f}' if report['true_peak_dbtp'] is not None else 'chưa đo'
    md=(f'# Nghiệm thu AutoDubVN\n\nVideo: `{Path(pr["video"]).name}`\n\n'
        f'Đạt: {report["groups_checked"]} cụm; tràn {report["overflow_before"]} → 0; không cắt đuôi tiếng.\n\n'
        '| Chỉ số | Kết quả |\n|---|---:|\n'
        f'| Nhịp đọc / quỹ (phút) | {report["estimated_reading_sec"]/60:.2f} / {report["budget_sec"]/60:.2f} |\n'
        f'| Tốc độ trung bình / p95 / tối đa | {report["speed_mean"]:.4f} / {report["speed_p95"]:.4f} / {report["max_speed"]:.4f} |\n'
        f'| Cụm ≤1,15× | {report["fraction_at_or_below_115"]:.2%} |\n'
        f'| Hiệu chuẩn | {profile["samples"]} clip, p50 {profile["syl_per_sec_p50"]:.4f} âm tiết/s |\n'
        f'| Giọng / true peak AAC | {voice_label} LUFS / {peak_label} dBTP |\n'
        f'| Lệch AV / lệch start tối đa | {report["av_delta"]:.6f}s / {report["max_start_drift"]:.6f}s |\n'
        f'| Kiểm audio thực | {report["samples_checked"]} clip, gồm {report["random_samples"]} ngẫu nhiên và mọi cụm từng tràn |\n'
        f'| Glossary | {terms["correct_occurrences"]}/{terms["required_occurrences"]} đúng; chữ nguồn lạ: 0 |\n'
        f'| Retry | {report["retry_count"]}; tối đa {report["max_cue_attempts"]} yêu cầu/cue |\n\n'
        'Không còn cụm cần duyệt tay. Bằng chứng là giải mã waveform và đo ffmpeg, không thay thế nghe đánh giá phát âm.\n\n'
        'Các stage (giây):\n\n'+''.join(f'- {k}: {v:.2f}\n' for k,v in stages.items()))
    (folder/'acceptance_report.md').write_text(md,encoding='utf-8')
    downloads=root/'downloads';delivery=downloads/Path(pr['video']).stem
    if not delivery.resolve().is_relative_to(downloads.resolve()):raise ValueError('Delivery path outside downloads')
    delivery.mkdir(parents=True,exist_ok=True)
    files=[output,folder/(stem+'.vi.srt'),report_path,folder/'acceptance_report.md',folder/'pacing_validation.json',
        folder/'_tmp/calibration.json',folder/'budget_plan.json',folder/(stem+'.ttsoverflow.json'),
        folder/'pacing_report.json',folder/'pacing_report.md']
    for path in files:
        if path.is_file():shutil.copy2(path,delivery/path.name)
    report['delivery_folder']=str(delivery);report['delivery_video']=str(delivery/output.name)
    atomic_json(report_path,report);atomic_json(delivery/'acceptance_report.json',report)
    log(f'Nghiệm thu đạt toàn bộ tiêu chí. Thành phẩm: {delivery}','ok')
    return report
