"""Measured speech budgets and immutable, voice-only phrase replacements.

Source subtitle clocks are never edited here. A replacement is usable only
while every source/translation cue in its fingerprint remains unchanged.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path


# Keep the legacy import surface while counting and budgeting in one place.
from pacing.budget import (  # noqa: F401 - re-exported for legacy callers
    SYLLABLE_COUNTER_VERSION, _read_integer, max_syllables, percentile,
    spoken_text, syllables,
)


def budget_seconds(start, end, next_start=None, *, overhang=.75, gap=.08, total=None):
    values = [start, end, overhang, gap] + ([next_start] if next_start is not None else [])
    if any(not math.isfinite(float(x)) for x in values) or end < start or overhang < 0 or gap < 0:
        raise ValueError('Mốc/ngân sách thời gian không hợp lệ.')
    stop = end + overhang
    if next_start is not None:
        # Even an explicitly borrowed inter-cue gap retains a 4 ms guard.
        # atempo's measured acceptance tolerance must never enter the next cue.
        stop = min(stop, max(start, next_start - max(gap,.004)))
    if total is not None:
        stop = min(stop, float(total))
    return max(0., stop - start)


def unit_gap(unit, default=.08):
    value = unit.get('gap_after',default) if isinstance(unit,dict) else getattr(unit,'tts_gap_after',default)
    try:
        value=float(value)
        return min(default,value) if math.isfinite(value) and value>=0 else default
    except (TypeError,ValueError):
        return default


def cue_fingerprint(cues, *, version=2):
    if version not in (1, 2):
        raise ValueError('Phiên bản fingerprint TTS không được hỗ trợ.')
    cues = list(cues)
    rows = [[s.index, round(s.start, 6), round(s.end, 6), s.text,
             s.source_text, s.speaker, s.scene, s.chapter, s.hard_boundary] for s in cues]
    if version == 2:
        for row, cue in zip(rows, cues):
            row.append(cue.semantic_group)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def packed_source_tail(left, right, config=None):
    """A delayed subtitle fragment that completes an unfinished source word."""
    from pacing.timeline import packed_source_tail as source_tail
    return source_tail(left, right, config)


def speech_units(cues, cfg=None):
    from ..semantic import groups
    plain = dict(cfg or {})
    overrides = plain.pop('tts_pacing_overrides', [])
    for s in cues:
        s.speech_group = s.voice = None
    if plain.get('pacing_config'):
        from pacing.config import PacingConfig
        from pacing.timeline import group_sentences
        from pacing.models import Cue
        timeline = group_sentences([Cue.from_object(s) for s in cues],
                                  PacingConfig.from_mapping(plain['pacing_config']))
        positions = {s.index:i for i,s in enumerate(cues)}
        spans = [(positions[g.cue_ids[0]],positions[g.cue_ids[-1]]+1) for g in timeline]
    else:
        spans = list(groups(cues, plain, speech=True))
    valid = {}
    indexes = {s.index: i for i, s in enumerate(cues)}
    occupied = set()
    for entry in overrides:
        ids = entry.get('cue_ids', [])
        positions = [indexes[x] for x in ids if x in indexes]
        if not positions or len(positions) != len(ids):
            continue
        lo, hi = positions[0], positions[-1] + 1
        if positions != list(range(lo, hi)) or occupied.intersection(positions):
            continue
        # Legacy hashes did not protect validated sentence ownership. Upgrade
        # them only through the explicit migration tool with verified snapshots.
        if (entry.get('fingerprint_version') not in (None, 2)
                or entry.get('fingerprint') != cue_fingerprint(cues[lo:hi])):
            continue
        text = entry.get('text_vi')
        if not isinstance(text, str) or not text.strip():
            continue
        occupied.update(positions)
        valid[lo] = (hi, text.strip(), entry)
    # Overrides can join existing units or protect a rewritten unit against
    # punctuation changes; other units retain their original grouping.
    edges = {0, len(cues)}
    for lo, hi in spans:
        edges.update((lo, hi))
    for lo, (hi, _, _entry) in valid.items():
        edges = {i for i in edges if not lo < i < hi}
        edges.update((lo, hi))
    ordered = sorted(edges)
    spans = list(zip(ordered, ordered[1:]))
    units = [replace(cues[lo], end=max(s.end for s in cues[lo:hi]) if plain.get('pacing_config') else cues[hi-1].end,
                     text=valid[lo][1] if lo in valid else ' '.join(s.text.strip() for s in cues[lo:hi]),
                     audio_path=None, placed_start=None, voice_duration=None)
             for lo, hi in spans]
    for (lo,_),unit in zip(spans,units):
        if lo in valid and 'gap_after' in valid[lo][2]:
            unit.tts_gap_after=valid[lo][2]['gap_after']
    return spans, units


def measured_profile(cues, clips_dir, *, engine, voice, base_rate, capcut_options=None, cfg=None,
                     recalibrate=False, sample_count=180, pitch='+0Hz'):
    """Calibrate only from content/voice/rate matched unaccelerated recordings."""
    from .timeline import build_voice_track
    from .capcut import _capcut_content_key, _capcut_cached_clips, _capcut_rate
    from pacing.calibration import profile_from_recordings, save_profile
    options = dict(capcut_options or {})
    identity = hashlib.sha256(json.dumps([engine, voice, base_rate, pitch, options, SYLLABLE_COUNTER_VERSION],
                                        sort_keys=True, default=str).encode()).hexdigest()
    from ..utils import ffprobe_duration
    from ..video.process import trim_silence
    sample_count = max(150,min(200,int(sample_count)))
    path = Path(clips_dir).parent / 'calibration.json'
    shared_dir = None
    try:
        import os as _os
        repo_root = Path(__file__).resolve().parents[2]
        if not _os.environ.get('PYTEST_CURRENT_TEST'):
            Path(clips_dir).resolve().relative_to(repo_root)
            shared_dir = repo_root / 'data' / 'voice_calibration' / identity[:16]
    except Exception:
        shared_dir = None
    recalibrate = recalibrate or bool((cfg or {}).get('tts_recalibrate'))
    cached = None
    probe_paths = [path] + ([shared_dir / 'calibration.json'] if shared_dir is not None else [])
    for cand_path in probe_paths:
        try:
            profile = json.loads(cand_path.read_text(encoding='utf-8'))
            evidence = profile['recordings']
            unchanged = all(Path(r['path']).stat().st_size == r['size'] and
                            Path(r['path']).stat().st_mtime_ns == r['mtime_ns'] for r in evidence)
            if (not recalibrate and unchanged and profile.get('version') == 3 and profile['identity'] == identity
                    and profile.get('counter_version') == SYLLABLE_COUNTER_VERSION
                    and profile['syl_per_sec'] > 0 and 150 <= profile['samples'] <= 200
                    and len(evidence) == profile['samples']):
                cached = profile
                break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    if cached is not None:
        # Evidence/statistic failures after a cache identity matches are real
        # failures, not permission to suppress them or silently use a fixed rate.
        independent = profile_from_recordings(cached['recordings'],voice=voice,rate=base_rate,pitch=pitch)
        for name in ('syl_per_sec', 'syl_per_sec_p10', 'syl_per_sec_p50', 'syl_per_sec_p90', 'syl_per_sec_mean'):
            measured = independent.syl_per_sec_p50 if name == 'syl_per_sec' else getattr(independent,name)
            if name not in cached or not math.isclose(float(cached[name]), measured, rel_tol=1e-9, abs_tol=1e-9):
                raise ValueError(f'Calibration cache {name} disagrees with its recording evidence.')
        save_profile(independent,path.parent)
        (path.parent/'pacing_calibration.json').write_text(independent.to_json(),encoding='utf-8')
        if not path.is_file():
            # Shared per-voice cache hit on a new project: the GUI acceptance
            # step reads the project's own calibration.json.
            text = json.dumps(cached, ensure_ascii=False, indent=2)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
            (path.parent/'tts_voice_profile.json').write_text(text, encoding='utf-8')
        return cached
    _, units = speech_units(cues, cfg)
    samples = []
    if engine == 'capcut':
        rate = str(options.get('rate') or _capcut_rate(base_rate))
        speed = int(options.get('speed', round(float(rate)*10)))
        cached = _capcut_cached_clips(str(clips_dir))
        normalized = {}
        for sidecar in Path(clips_dir).glob('trim_cache_*.wav.json'):
            try:
                data = json.loads(sidecar.read_text(encoding='utf-8'))
                source = Path(data['identity']['source'])
                stat = source.stat()
                wav = Path(str(sidecar)[:-5])
                ws = wav.stat()
                if (stat.st_size == data['identity']['size'] and stat.st_mtime_ns == data['identity']['mtime_ns']
                        and ws.st_size == data['size'] and ws.st_mtime_ns == data['mtime_ns']):
                    normalized[str(source).casefold()] = str(wav)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        pairs, seen = [], set()
        for unit in units:
            n = syllables(unit.text)
            if n < 6:
                continue
            key = _capcut_content_key(unit.text, voice, rate, speed,
                                     options.get('kuwacom_api_url') or options.get('api_url'), options.get('device_json'))
            raw = cached.get(key)
            if raw and key not in seen:
                seen.add(key)
                pairs.append((n, normalized.get(str(Path(raw)).casefold(), raw)))
        # Spread samples over the entire film rather than sampling its opening.
        if len(pairs) > sample_count:
            pairs = [pairs[round(i*(len(pairs)-1)/(sample_count-1))] for i in range(sample_count)]
        calibration_dir = Path(clips_dir).parent/'tts_calibration'
        calibration_dir.mkdir(parents=True,exist_ok=True)
        def probe_pair(pair):
            n, raw = pair
            if str(raw).casefold() not in {p.casefold() for p in normalized.values()}:
                st = Path(raw).stat()
                key = hashlib.sha256(f'{raw}|{st.st_size}|{st.st_mtime_ns}'.encode()).hexdigest()[:20]
                trimmed = calibration_dir/f'edges_{key}.wav'
                raw = str(trimmed) if trimmed.exists() else trim_silence(raw,str(trimmed))
            return n, raw, ffprobe_duration(raw)
        with ThreadPoolExecutor(max_workers=8) as pool:
            measured = list(pool.map(probe_pair,pairs))
        samples = [(n,d,p) for n,p,d in measured if math.isfinite(d) and d > 0 and 1 < n/d < 12]
    if len(samples) < 150:
        from ..srt_utils import Segment
        texts = ['Hôm nay chúng ta cùng tìm hiểu câu chuyện này.',
                 'Xin hãy giữ nguyên tên người và các con số.',
                 'Người nói cần kết thúc trước khi câu tiếp theo bắt đầu.',
                 'Tất cả lời thoại phải bám đúng thời gian của hình ảnh.',
                 'Chúng ta sẽ đo âm thanh thật để tính ngân sách đọc.']
        pool = [u.text for u in units if 6 <= syllables(u.text) <= 30 and not re.search(r'[\u3400-\u9fff]',u.text)]
        pool += [text+f' Đây là mẫu thứ {_read_integer(i+1)}.' for i in range(sample_count)
                 for text in [texts[i%len(texts)]]]
        picked = list(dict.fromkeys(pool))[:sample_count-len(samples)]
        probes = [Segment(i+1, i*60., i*60.+59., text) for i, text in enumerate(picked)]
        from ..audio_fast import probe_duration as _fast_dur
        probe_dir = (shared_dir / 'clips') if shared_dir is not None else (Path(clips_dir).parent/'tts_calibration')
        probe_dir.mkdir(parents=True, exist_ok=True)
        files, _, _ = build_voice_track(probes, str(probe_dir),
            total_duration=len(probes)*60., engine=engine, narrator={'voice':voice, 'pitch':pitch},
            base_rate=base_rate, max_speed=1., fit_full_text=True, semantic_cfg=None,
            capcut_options=options, concurrency=10, min_gap=0., max_overhang=0.,measurement_only=True)
        samples += [(syllables(p.text),(_fast_dur(f) or ffprobe_duration(f)),f) for p,f in zip(probes,files) if f]
    if len(samples) < 150:
        raise RuntimeError('Chưa đo được đủ clip của giọng để tính ngân sách dịch.')
    # A conservative measured rate limits translation; actual synthesis remains
    # the acceptance criterion, especially for numbers and short utterances.
    samples = samples[:sample_count]
    rates = [n/d for n,d,_ in samples]
    recordings = [dict(path=str(Path(p).resolve()),syllables=n,duration_sec=d,
                       size=Path(p).stat().st_size,mtime_ns=Path(p).stat().st_mtime_ns) for n,d,p in samples]
    independent = profile_from_recordings(recordings,voice=voice,rate=base_rate,pitch=pitch)
    profile = dict(version=3,identity=identity,engine=engine,voice=voice,base_rate=base_rate,pitch=pitch,
                   syl_per_sec=percentile(rates,.5),syl_per_sec_mean=statistics.mean(rates),
                   syl_per_sec_p10=percentile(rates,.1),syl_per_sec_p50=percentile(rates,.5),
                   syl_per_sec_p90=percentile(rates,.9),speed=1.,samples=len(samples),
                   measurement='ffprobe; unaccelerated recordings; silence trimmed at both edges',
                   counter_version=SYLLABLE_COUNTER_VERSION,recordings=recordings,
                   measured_syllables=sum(n for n,_,_ in samples),measured_seconds=sum(d for _,d,_ in samples))
    path.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding='utf-8')
    (path.parent/'tts_voice_profile.json').write_text(json.dumps(profile,ensure_ascii=False,indent=2),encoding='utf-8')
    if shared_dir is not None:
        try:
            shared_dir.mkdir(parents=True, exist_ok=True)
            (shared_dir/'calibration.json').write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError:
            pass
    # The reusable profile carries the same real recording evidence.
    save_profile(independent,path.parent)
    (path.parent/'pacing_calibration.json').write_text(independent.to_json(),encoding='utf-8')
    return profile


def translation_budgets(cues, profile, cap, *, cfg=None, overhang=.75, gap=.08, total=None,
                        speed_target=None):
    if (cfg or {}).get('pacing_config'):
        from pacing.config import PacingConfig
        from pacing.models import Cue
        from pacing.timeline import group_sentences
        from pacing.budget import budget_group
        config = PacingConfig.from_mapping(cfg['pacing_config']).with_calibration(profile)
        timeline = group_sentences([Cue.from_object(s) for s in cues],config,total_duration=total)
        budgets = {}
        for group in timeline:
            item = budget_group(group,config,total_duration=total,speed_target=speed_target or config.speed_target)
            for fragment in item.fragments:
                budgets[str(fragment.cue_id)] = dict(budget_sec=fragment.budget_seconds,
                    slot_effective=fragment.budget_seconds,max_syllables=fragment.max_syllables,
                    target_syllables=fragment.target_syllables,tts_group_id=int(group.group_id),
                    group_budget_sec=item.slot_effective,group_slot_effective=item.slot_effective,
                    group_max_syllables=item.max_syllables,group_cue_ids=list(group.cue_ids),
                    borrow_within_group=fragment.target_syllables is None,speed_target=item.speed_target,
                    borrowed_sec=item.borrowable,exempt_shortening=fragment.exempt_shortening)
        return budgets
    spans, units = speech_units(cues, cfg)
    budgets = {}
    for i, ((lo, hi), unit) in enumerate(zip(spans, units)):
        budget = budget_seconds(unit.start, unit.end, units[i+1].start if i+1 < len(units) else None,
                                overhang=overhang, gap=unit_gap(unit,gap), total=total)
        target = min(cap,float(speed_target if speed_target is not None else cap))
        limit = max_syllables(budget, profile.get('syl_per_sec_p50',profile['syl_per_sec']), target)
        weights = [max(.01, s.duration) for s in cues[lo:hi]]
        shares = [limit*w/sum(weights) for w in weights]
        counts = [math.floor(x) for x in shares]
        for j in sorted(range(len(shares)), key=lambda j: shares[j]-counts[j], reverse=True)[:limit-sum(counts)]:
            counts[j] += 1
        for cue, weight, count in zip(cues[lo:hi], weights, counts):
            budgets[str(cue.index)] = dict(budget_sec=round(budget*weight/sum(weights), 6),
                max_syllables=count, target_syllables=count, tts_group_id=unit.index,
                group_budget_sec=round(budget, 6), group_max_syllables=limit,
                group_cue_ids=[s.index for s in cues[lo:hi]], borrow_within_group=count < 1,
                speed_target=target,borrowed_sec=max(0.,budget-max(0.,unit.end-unit.start)),
                borrowed_from='adjacent_silence' if budget > unit.end-unit.start else None,
                exempt_shortening=not re.search(r'[\u3400-\u9fff]',cue.text) and syllables(cue.text)<=2)
    return budgets
