"""Dựng lại giọng bằng cache, giữ lời/mốc và cấm mọi yêu cầu dịch/TTS online."""
from __future__ import annotations

import argparse
import json
import hashlib
import shutil
import sys
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> None:
    """Bản dịch và clip thiếu cache làm nghiệm thu dừng, không gọi dịch vụ."""
    from autodub.server import pipeline, projects, state
    from autodub.server.config_api import _load_cfg
    from autodub.server.helpers import _find_existing_dub_audio
    from autodub.translate import api as translation_api, pipeline as translation_pipeline
    from autodub.tts import capcut

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', required=True, help='ID video, ví dụ BV1kxYN6iEMH')
    parser.add_argument('--render', action='store_true', help='Dựng giọng, kiểm tra và xuất phim bằng cache đã có.')
    args = parser.parse_args()
    video = next((ROOT / 'downloads').glob(f'*{args.video}*.mp4'))
    job = dict(id=1, path=str(video), name=video.name, status='chờ', note='')
    state.STATE.update(queue=[job], selected=1, running=False)
    pr = projects.get_project(1)
    out_dir = Path(projects._project_state_path(pr['video'])).parent
    backup = out_dir/'_tmp'/('cached_run_backup_'+time.strftime('%Y%m%d_%H%M%S'))
    backup.mkdir(parents=True, exist_ok=True)
    for file in out_dir.iterdir():
        if file.is_file() and file.suffix in ('.json', '.jsonl', '.srt'):
            shutil.copy2(file, backup/file.name)
    protected = [file for pattern in ('*.asr*', '*.src.srt') for file in out_dir.glob(pattern) if file.is_file()]
    protected += [file for file in (out_dir/'_tmp').glob('audio16k*') if file.is_file()]
    def fingerprint():
        return {str(file): hashlib.sha256(file.read_bytes()).hexdigest() for file in protected}
    protected_before = fingerprint()
    manifest_path = next(out_dir.glob('*.tts_placements.json'), None)
    prior_units = json.loads(manifest_path.read_text(encoding='utf-8'))['units'] if manifest_path else []
    before = [(r.get('src'), r.get('vi'), r.get('start'), r.get('end')) for r in pr['segments']]
    pr['options']['fit_full_text'] = True
    projects._save_project_state(pr)
    calls = dict(translation=0, tts=0)

    def forbidden_translation(*_args, **_kwargs):
        calls['translation'] += 1
        raise AssertionError('Nghiệm thu cache cấm gọi API dịch.')

    def forbidden_tts(*_args, **_kwargs):
        calls['tts'] += 1
        raise AssertionError('Nghiệm thu cache cấm tạo clip TTS online.')

    started = time.perf_counter()
    with patch.object(translation_api, '_api_call', forbidden_translation), \
            patch.object(translation_pipeline, '_api_call', forbidden_translation), \
            patch.object(capcut, '_synth_one_capcut', forbidden_tts):
        result = pipeline.run_pipeline(1, ['tts', 'sync_check', 'render'] if args.render else ['tts'])
    elapsed = time.perf_counter() - started
    assert job['status'] == 'xong', (job, result)
    assert calls == dict(translation=0, tts=0), calls
    after = [(r.get('src'), r.get('vi'), r.get('start'), r.get('end')) for r in pr['segments']]
    assert before == after, 'Lời hoặc đồng hồ nguồn đã đổi'
    assert protected_before == fingerprint(), 'Cache ASR/audio nguồn đã đổi'
    span = projects._active_media_span(pr)
    rows = projects._project_rows_for_span(pr, span)
    cfg = _load_cfg()
    sync = pr['options']['last_sync_check']
    pipeline._assert_render_ready(rows, pr['options'], cfg.get('tts') or {},
                                  cfg.get('translation') or {}, span['duration'], sync)
    high_speed = []
    seen = set()
    for index, row in enumerate(rows, 1):
        speed = float(row.get('speed') or 1.)
        group = row.get('speech_group') or f'cue:{index}'
        if speed > 2. and group not in seen:
            seen.add(group)
            members = [(i, r) for i, r in enumerate(rows, 1) if r.get('speech_group') == group]
            if not members:
                members = [(index, row)]
            high_speed.append(dict(group=group, cue_ids=[i for i, _ in members], speed=speed,
                                   start=members[0][1]['start'], end=members[-1][1]['end'],
                                   text=' '.join(str(r.get('vi') or '') for _, r in members)))
    evidence = dict(video=video.name, seconds=round(elapsed, 3), api_calls=calls,
                    source_words_and_clocks_unchanged=True, cue_count=len(rows),
                    dub_audio=_find_existing_dub_audio(str(out_dir / '_tmp')),
                    sync_check=sync, render_readiness_passed=True, full_video_rendered=args.render,
                    output=job.get('output'), delivery_output=job.get('delivery_output'),
                    protected_cache_unchanged=True, backup=str(backup),
                    prior_units_above_1_5=sum(u['speed']>1.5 for u in prior_units),
                    units_above_1_5=sum(u['speed']>1.5 for u in json.loads(manifest_path.read_text(encoding='utf-8'))['units'])
                        if manifest_path else None,
                    groups_above_2x=sorted(high_speed, key=lambda row: -row['speed']))
    destination = ROOT / 'docs' / f'optimization_recovery_{args.video}.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in evidence.items() if k != 'groups_above_2x'},
                     ensure_ascii=False, indent=2))
    print(f'Nhóm trên 2x: {len(high_speed)}; bằng chứng: {destination}')


if __name__ == '__main__':
    main()
