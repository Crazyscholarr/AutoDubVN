"""Application boundary: validate measured clips and the assembled voice track."""
from __future__ import annotations

import json
from pathlib import Path

from pacing.config import PacingConfig
from pacing.models import Cue
from pacing.planner import Placement, PlanResult, RoundLog
from pacing.validator import validate_plan


def measured_tts_kwargs(kwargs, config):
    """Bind GUI and CLI TTS calls to the policy frozen before translation."""
    config = PacingConfig.from_mapping(config)
    return dict(kwargs, pacing_config=config, max_speed=config.speed_cap,
                natural_max_speed=config.speed_cap,
                min_gap=config.min_gap_guard, max_overhang=config.max_borrow,
                max_start_drift=config.lock_av_tolerance, fit_full_text=True,
                natural_pacing=False, lock_av=True, sync_mode='strict', trim_overflow=False)


def validate_manifest(folder, stem, rows, config, video_duration, audio_path, *, glossary_path=None):
    from ..utils import ffprobe_duration
    from .timeline import _clip_duration
    config = PacingConfig.from_mapping(config)
    folder = Path(folder)
    manifest = json.loads((folder/(stem+'.tts_placements.json')).read_text(encoding='utf-8'))
    if manifest.get('pacing_config') != config.to_dict():
        raise RuntimeError('I6: rendered voice policy differs from this run PacingConfig.')
    cues = tuple(Cue(index=int(row.get('index',i)),start=float(row['start']),end=float(row['end']),
        text=str(row.get('vi') or ''),source_text=str(row.get('src') or ''),
        speaker=row.get('speaker'),hard_boundary=bool(row.get('hard_boundary')),
        semantic_group=row.get('semantic_group'),scene=row.get('scene'),chapter=row.get('chapter'),
        allowed_source_names=tuple(row.get('allowed_source_names') or ())) for i,row in enumerate(rows,1))
    cue_map = {cue.index:cue for cue in cues}
    units = tuple(Placement(cue_ids=tuple(u['cue_ids']),text=u['text'],
        source_text=' '.join(cue_map[i].source_text for i in u['cue_ids']),
        original_start=u['source_start'],original_end=u['source_end'],start=u['start'],
        raw_duration=u['natural_s'],speed=u['speed'],expected_duration=(u['natural_s'] or 0.)/u['speed'],
        measured_duration=_clip_duration(u['audio_path']) if u['audio_path'] else None,
        borrowed_seconds=max(0.,u['end']-u['source_end']),
        borrowed_before_seconds=float(u.get('borrowed_before_seconds',0.)),
        tail_cut_s=float(u.get('tail_cut_s',0.)),fade_ms=int(u.get('fade_ms',0)),
        sentence_id=str(u['index']),rescue_steps=tuple(u.get('rescue_steps') or ())) for u in manifest['units'])
    glossary = {}
    if glossary_path and Path(glossary_path).is_file():
        glossary = json.loads(Path(glossary_path).read_text(encoding='utf-8'))
    terms = tuple((source,entry['vi'] if isinstance(entry,dict) else entry)
                  for source,entry in glossary.items()
                  if isinstance(entry,str) or isinstance(entry,dict) and isinstance(entry.get('vi'),str))
    rounds = tuple(RoundLog(**dict(r,
        accepted_rewrites=tuple(r.get('accepted_rewrites') or ()),
        rejected_rewrites=tuple(tuple(item) for item in r.get('rejected_rewrites') or ()),
        invariant_failures=tuple(r.get('invariant_failures') or ()))) for r in manifest.get('pacing_rounds',()))
    result = PlanResult(cues=cues,placements=units,config=config,rounds=rounds,
        video_duration=video_duration,audio_duration=ffprobe_duration(audio_path),glossary=terms,
        overflow_before=int(manifest.get('overflow_before',0)))
    audit = validate_plan(result)
    from pacing.report import write_report
    write_report(result,folder/'pacing_report')
    if not audit.exportable:
        raise RuntimeError('Pacing validation failed: '+'; '.join(
            f'{v.invariant}: {v.message}' for v in audit.violations))
    return audit
