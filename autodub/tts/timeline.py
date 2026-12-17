"""Gán giọng, timeline phụ đề và xếp lịch chống đè thoại."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import time
import threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional, Tuple

from ..asr import is_speakable
from ..srt_utils import Segment
from ..timeline import Placement, auto_fit, fit_segments_strict, resolve_sync_mode
from ..utils import ffprobe_duration, log, active_cancel_event
from ..video import change_speed, trim_silence
from . import vieneu as _vieneu
from .capcut import (
    _capcut_catalog_path,
    _load_capcut_client,
    _load_capcut_voice_status,
    _synth_all_capcut,
)
from .edge import _synth_all
from .fpt import FPT_DEFAULT_VOICE, _synth_all_fpt, list_fpt_voices
from .elevenlabs import (
    ELEVENLABS_DEFAULT_VOICE,
    _synth_all_elevenlabs,
    list_elevenlabs_voices,
)
from .presets import CAPCUT_VOICE_NICHE
from .vieneu import (
    _load_vieneu_model,
    _synth_all_vieneu,
    _vieneu_preset_voices,
)
from .common import (
    CAPCUT_DEFAULT_VOICE,
    VOICE_PRESETS,
    _clean_partial,
    _format_ts,
    normalize_edge_narrator,
    _raise_if_cancelled,
)

class NaturalPacingRequired(RuntimeError):
    """Speech is intact, but needs review before fitting within the speed limit."""

    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def _clip_duration(path: str) -> float:
    """Đọc thời lượng trực tiếp trong tiến trình (WAV/PyAV); lỗi mới gọi ffprobe."""
    from ..audio_fast import probe_duration
    fast = probe_duration(path)
    if fast is not None:
        return fast
    return ffprobe_duration(path)


_tempo_probe_lock = threading.RLock()
_tempo_cache_locks: dict[str, threading.RLock] = {}


def probe_tempo_clip(raw_path: str, speed: float, workdir: str, *,
                     raw_duration: float | None = None,
                     cut_tolerance: float = .05) -> tuple[str, float]:
    """Measure a complete, exact-factor atempo clip; never fit or cut its tail.

    Cache entries are bound to source stat and factor, and every reuse probes
    the actual WAV. A damaged cache is regenerated; a failed transform raises
    instead of substituting the original recording as a successful tempo clip.
    """
    speed = float(speed)
    tolerance = float(cut_tolerance)
    if not math.isfinite(speed) or speed < 1 or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError('Invalid tempo probe factor or duration tolerance')
    _raise_if_cancelled(active_cancel_event())
    source = os.path.abspath(raw_path)
    source_stat = os.stat(source)
    natural = _clip_duration(source)
    if not math.isfinite(natural) or natural <= 0:
        raise ValueError('Tempo source has no finite positive measured duration')
    if raw_duration is not None and (not math.isfinite(float(raw_duration))
            or abs(float(raw_duration) - natural) > 1e-6):
        raise ValueError('Tempo source differs from its natural duration identity')
    if speed == 1.:
        return source, natural
    identity = dict(source=os.path.normcase(source), size=source_stat.st_size,
        mtime_ns=source_stat.st_mtime_ns, factor=speed, algorithm='complete-atempo-exact-v1')
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    cache_dir = os.path.abspath(workdir)
    os.makedirs(cache_dir, exist_ok=True)
    output = os.path.join(cache_dir, 'tempo_cache_' + digest + '.wav')
    metadata = output + '.json'

    def measured_output():
        duration = _clip_duration(output)
        if not math.isfinite(duration) or duration <= 0 or abs(natural / speed - duration) > tolerance + 1e-9:
            raise ValueError('Complete tempo clip fails measured duration integrity')
        return duration

    # Duplicate utterances can share the same source clip. Serialize the small
    # cache transaction so two probes never replace each other's partial file.
    with _tempo_probe_lock:
        cache_lock = _tempo_cache_locks.setdefault(output, threading.RLock())
    with cache_lock:
        try:
            with open(metadata, encoding='utf-8') as handle:
                saved = json.load(handle)
            if not isinstance(saved, dict):
                raise ValueError('Malformed tempo cache metadata')
            stat = os.stat(output)
            if (saved.get('identity') == identity and saved.get('size') == stat.st_size
                    and saved.get('mtime_ns') == stat.st_mtime_ns):
                return output, measured_output()
        except (OSError, ValueError, TypeError):
            pass
        change_speed(source, output, speed, max_duration=None)
        duration = measured_output()
        stat = os.stat(output)
        with open(metadata + '.tmp', 'w', encoding='utf-8') as handle:
            json.dump(dict(identity=identity, size=stat.st_size,
                mtime_ns=stat.st_mtime_ns), handle, sort_keys=True)
        os.replace(metadata + '.tmp', metadata)
        return output, duration


_VOICE_WORDS = (("tianmei", "ngọt ngào"), ("jieshuo", "thuyết minh"), ("yangguang", "tươi sáng"),
                ("wenrou", "dịu dàng"), ("qingxin", "trong trẻo"), ("chenwen", "trầm ổn"),
                ("cixing", "trầm ấm"), ("huopo", "năng động"))


def friendly_voice_label(display_name, voice_id: str) -> str:
    """Readable voice name; replace placeholder/test labels from the SDK catalog."""
    label = " ".join(str(display_name or "").split())
    folded = label.casefold()
    if label and not any(bad in folded for bad in ("test", "quên tên", "unknown", "untitled")):
        return label
    vid = str(voice_id or "").casefold()
    gender = "Nữ" if "female" in vid or "_nv" in vid else "Nam" if "male" in vid else "Giọng"
    traits = [vi for key, vi in _VOICE_WORDS if key in vid]
    return " ".join([gender, *traits]) if traits else (label or str(voice_id))


def list_voices(engine: str = "edge", cfg: Optional[dict] = None) -> List[dict]:
    """Danh sách giọng CÓ THẬT của engine, để giao diện hiện đúng.

    Trả [{"id": ..., "name": ...}]. Không bao giờ ném lỗi - hỏng thì trả danh
    sách rỗng kèm ghi log, giao diện tự hiểu.
    """
    eng = (engine or "edge").lower()
    if eng == "fpt":
        return list_fpt_voices()
    if eng == "elevenlabs":
        tc = (cfg or {}).get("tts") if isinstance((cfg or {}).get("tts"), dict) else {}
        return list_elevenlabs_voices(
            api_key=str(tc.get("elevenlabs_api_key") or ""),
            custom_voice_id=str(tc.get("elevenlabs_custom_voice_id") or ""),
        )
    if eng == "capcut":
        # Voice.json là catalog tĩnh; không cần khởi tạo thiết bị/API chỉ để
        # hiện dropdown. Nhờ vậy mọi giọng vẫn hiện và nghe thử được kể cả khi
        # phiên CapCut chưa tạo client thành công ở lần nạp giao diện đầu tiên.
        try:
            catalog = _capcut_catalog_path()
            if catalog:
                with open(catalog, "r", encoding="utf-8") as f:
                    rows = json.load(f)
                statuses = _load_capcut_voice_status()
                seen, out = set(), []
                for row in rows if isinstance(rows, list) else []:
                    lang = str(row.get("lang") or row.get("lan") or "").lower()
                    voice_id = str(row.get("voice_type") or "").strip()
                    if lang not in {"vi", "vi-vn"} or not voice_id or voice_id in seen:
                        continue
                    # Đây là id của Microsoft Edge TTS, không phải speaker hợp lệ
                    # của endpoint CapCut. Voice.json của vài bản SDK trộn cả hai
                    # loại; đưa chúng vào dàn nhân vật sẽ trả err_code 40402004.
                    folded_id = voice_id.casefold()
                    if folded_id.startswith("vi-") and folded_id.endswith("neural"):
                        continue
                    seen.add(voice_id)
                    label = friendly_voice_label(row.get("display_name"), voice_id)
                    niche = CAPCUT_VOICE_NICHE.get(voice_id)
                    if niche and niche[1] and niche[1].casefold() not in label.casefold():
                        label = f"{label} · {niche[1]}"
                    state = statuses.get(voice_id) if isinstance(statuses.get(voice_id), dict) else {}
                    out.append({"id": voice_id, "name": label,
                                "ref": str(row.get("resource_id") or ""),
                                "status": state.get("status", "unknown"),
                                "status_error": state.get("error", ""),
                                "_rank": niche[0] if niche else 50})
                if out:
                    out.sort(key=lambda item: (item.get("_rank", 50), item["name"]))
                    for item in out:
                        item.pop("_rank", None)
                    # Show the raw speaker id only where two voices share a name.
                    counts = {}
                    for item in out:
                        counts[item["name"]] = counts.get(item["name"], 0) + 1
                    for item in out:
                        if counts[item["name"]] > 1:
                            item["name"] = f"{item['name']} ({item['id']})"
                    return out
            client = _load_capcut_client()
            voices = client.list_voices(lang="vi-VN", catalog_path=catalog)
            return [{"id": v.voice_type, "name": f"{v.display_name} ({v.voice_type})",
                     "ref": v.resource_id} for v in voices]
        except Exception as e:
            log(f"Chua lay duoc danh sach giong CapCut: {str(e)[:160]}", "warn")
            return []

    if eng == "vieneu":
        out = []
        try:
            model = _load_vieneu_model()
            for item in model.list_preset_voices():
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    label, vid = item[0], item[1]
                else:
                    label = vid = str(item)
                out.append({"id": str(vid), "name": str(label),
                            "ref": str(vid)})
        except Exception as e:
            log(f"Chưa lấy được danh sách giọng VieNeu: {str(e)[:160]}", "warn")
        return out

    ten = {"vi-VN-NamMinhNeural": "Nam Minh (nam)",
           "vi-VN-HoaiMyNeural": "Hoài My (nữ)"}
    seen, out = set(), []
    for i, p in enumerate(VOICE_PRESETS):
        key = f"{p['voice']}|{p['pitch']}"
        if key in seen:
            continue
        seen.add(key)
        base = ten.get(p["voice"], p["voice"])
        pitch = p["pitch"]
        extra = ("" if pitch in ("+0Hz", "0Hz")
                 else " · trầm sâu (truyện ma)" if pitch == "-12Hz"
                 else " · ấm nhẹ (đêm khuya)" if pitch == "-6Hz"
                 else " · trẻ hơn" if pitch.startswith("+") else " · trầm hơn")
        out.append({"id": key, "name": base + extra})
    return out


CAPCUT_MALE_VOICE = "BV075_streaming"        # Thanh Niên Tự Tin
EDGE_MALE_VOICE, EDGE_FEMALE_VOICE = "vi-VN-NamMinhNeural", "vi-VN-HoaiMyNeural"


def _assign_gender_voices(segments, narrator, engine, vieneu_voice=None) -> None:
    """seg.speaker = 'male'/'female' (autodub.asr.gender) -> giọng nam/nữ riêng.

    Giọng chính người dùng chọn được giữ cho đúng giới của nó; giới còn lại
    dùng giọng mặc định khác giới. Câu chưa có nhãn dùng giọng chính.
    """
    narrator = dict(narrator or {})
    main = narrator.get("voice")
    female_v = narrator.get("female_voice")
    male_v = narrator.get("male_voice")
    genders = [s.speaker if s.speaker in ("male", "female") else None for s in segments]
    if not any(genders):
        from ..asr.gender import labels_for
        stats = labels_for(segments)
        if stats and stats.get("labels"):
            genders = stats["labels"]
            if stats.get("mode") == "multi" and len(segments) >= 5:
                log(f"Nhiều giọng theo nhân vật: {stats['male']} cụm giọng nam, "
                    f"{stats['female']} cụm giọng nữ.", "ok")
            elif stats.get("mode") == "single" and len(segments) >= 5:
                log("Một người kể chính; giữ một giọng cho cả video.", "info")

    def pick(g, male, female, default):
        return male if g == "male" else female if g == "female" else default

    if engine == "capcut":
        main = main or CAPCUT_DEFAULT_VOICE
        folded = str(main).casefold()
        main_is_male = ("male" in folded and "female" not in folded) or main in {
            "BV075_streaming", "BV560_streaming"}
        female_v = female_v or (CAPCUT_DEFAULT_VOICE if main_is_male else main)
        male_v = male_v or (main if main_is_male else CAPCUT_MALE_VOICE)
        for s, g in zip(segments, genders):
            s.voice = pick(g, male_v, female_v, main)
        return
    if engine == "fpt":
        main = main or FPT_DEFAULT_VOICE
        female_v = female_v or ("banmai" if main in {"minhquang", "leminh", "giahuy"} else main)
        male_v = male_v or (main if main in {"minhquang", "leminh", "giahuy"} else "minhquang")
        for s, g in zip(segments, genders):
            s.voice = pick(g, male_v, female_v, main)
        return
    if engine == "elevenlabs":
        main = main or ELEVENLABS_DEFAULT_VOICE
        female_v = female_v or "EXAVITQu4vr4xnSDxMaL"
        male_v = male_v or ELEVENLABS_DEFAULT_VOICE
        for s, g in zip(segments, genders):
            s.voice = pick(g, male_v, female_v, main)
        return
    if engine == "vieneu":
        for s in segments:
            s.voice = vieneu_voice or ""
        return
    base = normalize_edge_narrator(narrator)
    main_is_male = base["voice"] == EDGE_MALE_VOICE
    male_v = male_v or (base["voice"] if main_is_male else EDGE_MALE_VOICE)
    female_v = female_v or (EDGE_FEMALE_VOICE if main_is_male else base["voice"])
    for s, g in zip(segments, genders):
        s.voice = f"{pick(g, male_v, female_v, base['voice'])}|{base['pitch']}"


def assign_voices(segments: List[Segment], mode: str = "narrator",
                  narrator: Optional[dict] = None, engine: str = "edge",
                  vieneu_voice: Optional[str] = None,
                  vieneu_voices: Optional[List[str]] = None) -> None:
    """Gán preset giọng cho từng segment (ghi vào seg.voice).

    engine="edge"   -> seg.voice = 'voice|pitch' (SSML edge-tts).
    engine="vieneu" -> seg.voice = tên giọng dựng sẵn của VieNeu-TTS (chuỗi
                       rỗng "" = dùng giọng mặc định của model).
    """
    engine = (engine or "edge").strip().lower()
    if mode == "gender":
        _assign_gender_voices(segments, narrator, engine, vieneu_voice)
        return
    if engine == "capcut":
        presets = [v["id"] for v in list_voices("capcut")] or [CAPCUT_DEFAULT_VOICE]
        default_v = ((narrator or {}).get("voice") or CAPCUT_DEFAULT_VOICE)
        if default_v not in presets:
            presets = [default_v] + presets
        speakers = [s.speaker for s in segments if s.speaker]
        if mode == "per-speaker" and speakers and presets:
            uniq = sorted(set(speakers))
            mapping = {spk: presets[i % len(presets)] for i, spk in enumerate(uniq)}
            for s in segments:
                s.voice = mapping.get(s.speaker, default_v) or CAPCUT_DEFAULT_VOICE
        elif mode == "alternate" and presets:
            for i, s in enumerate(segments):
                s.voice = presets[i % len(presets)] or CAPCUT_DEFAULT_VOICE
        else:
            for s in segments:
                s.voice = default_v or CAPCUT_DEFAULT_VOICE
        return

    if engine in {"fpt", "elevenlabs"}:
        default_v = ((narrator or {}).get("voice") or
                     (FPT_DEFAULT_VOICE if engine == "fpt" else ELEVENLABS_DEFAULT_VOICE))
        presets = [v["id"] for v in list_voices(engine)] or [default_v]
        if default_v not in presets:
            presets = [default_v] + presets
        speakers = [s.speaker for s in segments if s.speaker]
        if mode == "per-speaker" and speakers and presets:
            uniq = sorted(set(speakers))
            mapping = {spk: presets[i % len(presets)] for i, spk in enumerate(uniq)}
            for s in segments:
                s.voice = mapping.get(s.speaker, default_v) or default_v
        elif mode == "alternate" and presets:
            for i, s in enumerate(segments):
                s.voice = presets[i % len(presets)] or default_v
        else:
            for s in segments:
                s.voice = default_v
        return

    if engine == "vieneu":
        presets = vieneu_voices or _vieneu_preset_voices()
        default_v = vieneu_voice or (presets[0] if presets else None)
        speakers = [s.speaker for s in segments if s.speaker]
        if mode == "per-speaker" and speakers and presets:
            uniq = sorted(set(speakers))
            mapping = {spk: presets[i % len(presets)] for i, spk in enumerate(uniq)}
            for s in segments:
                s.voice = mapping.get(s.speaker, default_v) or ""
        elif mode == "alternate" and presets:
            for i, s in enumerate(segments):
                s.voice = presets[i % len(presets)] or ""
        else:
            for s in segments:
                s.voice = default_v or ""
        return

    narrator = normalize_edge_narrator(narrator)

    def tag(p):
        n = normalize_edge_narrator(p)
        return f"{n['voice']}|{n['pitch']}"

    speakers = [s.speaker for s in segments if s.speaker]
    if mode == "per-speaker" and speakers:
        uniq = sorted(set(speakers))
        mapping = {spk: VOICE_PRESETS[i % len(VOICE_PRESETS)] for i, spk in enumerate(uniq)}
        for s in segments:
            s.voice = tag(mapping.get(s.speaker, narrator))
    elif mode == "alternate":
        # Luân phiên nam/nữ theo lượt (khi không có diarization)
        for i, s in enumerate(segments):
            s.voice = tag(VOICE_PRESETS[i % 2])
    else:  # narrator
        for s in segments:
            s.voice = tag(narrator)


def build_narration_timeline(texts: List[str], durations: List[float],
                             metadata: Optional[List[dict]] = None) -> List[dict]:
    """Cộng dồn độ dài các đoạn TTS đã nối thành mốc thời gian tuyệt đối.

    Thuần logic để test được: trả [{"start","end","text"}] theo giây.
    """
    out: List[dict] = []
    cursor = 0.0
    for i, (text, dur) in enumerate(zip(texts, durations)):
        end = cursor + max(0.05, float(dur or 0.0))
        cleaned = (text or "").strip()
        if cleaned:
            item = {"start": round(cursor, 3), "end": round(end, 3),
                    "text": cleaned}
            if metadata and i < len(metadata):
                item.update({k: v for k, v in metadata[i].items() if v is not None})
            out.append(item)
        cursor = end
    return out


def build_voice_track(
    segments: List[Segment],
    workdir: str,
    total_duration: float,
    engine: str = "edge",
    voice_mode: str = "narrator",
    narrator: Optional[dict] = None,
    base_rate: str = "+0%",
    max_speed: float = 1.4,
    min_gap: float = 0.08,
    concurrency: int = 8,
    max_retries: int = 4,
    retry_base_delay: float = 1.2,
    fail_report_path: Optional[str] = None,
    recover_drift: bool = True,
    vieneu_voice: Optional[str] = None,
    vieneu_voices: Optional[List[str]] = None,
    vieneu_options: Optional[dict] = None,
    capcut_options: Optional[dict] = None,
    fpt_options: Optional[dict] = None,
    elevenlabs_options: Optional[dict] = None,
    trim: bool = True,
    sync_offset_seconds: float = 0.0,
    sync_mode: str = "strict",
    trim_overflow: bool = True,
    max_overhang: float = 0.75,
    lock_av: Optional[bool] = None,
    max_start_drift: float = 5.0,
    semantic_cfg: Optional[dict] = None,
    natural_pacing: bool = False,
    natural_max_speed: float = 1.1,
    fit_full_text: bool = False,
    pacing_config=None,
    measurement_only: bool = False,
) -> Tuple[List[Optional[str]], List[float], List[Placement]]:
    """Tổng hợp giọng cho toàn bộ + xếp lịch chống đè.

    engine: "edge" (mặc định, edge-tts) | "vieneu" (VieNeu-TTS local, cần
            pip install vieneu - xem docstring đầu file).
    Trả về (danh sách clip cuối, danh sách mốc đặt, danh sách Placement).
    Thiếu giọng hoặc audio hỏng sẽ dừng trước khi ghép; giữ các clip hợp lệ
    để chạy tiếp và ghi rõ dòng cần tạo lại trong fail_report_path.
    measurement_only chỉ gắn nhãn log của phép đo clip gốc riêng; không đổi
    scheduling, tốc độ, gap hoặc chính sách của lần chạy phim.
    """
    cancel_event = active_cancel_event()
    _raise_if_cancelled(cancel_event)
    if pacing_config is None and semantic_cfg and semantic_cfg.get('pacing_config'):
        from pacing.config import PacingConfig
        pacing_config = PacingConfig.from_mapping(semantic_cfg['pacing_config'])
    pacing_plan = None
    probed_tempo_clips = {}
    configured_speed_cap = max_speed
    if pacing_config is not None:
        # One immutable policy owns every build and repair in this run.
        if (abs(float(max_speed)-pacing_config.speed_cap)>1e-9
                or abs(float(min_gap)-pacing_config.min_gap_guard)>1e-9
                or abs(float(max_overhang)-pacing_config.max_borrow)>1e-9):
            raise ValueError('PacingConfig differs from TTS speed/gap/overhang arguments.')
        configured_speed_cap = pacing_config.speed_cap
        max_speed = pacing_config.speed_soft_max
        fit_full_text, natural_pacing = True, False
        trim_overflow, lock_av, sync_mode = False, True, 'strict'
        log('PACING CONFIG '+json.dumps(pacing_config.to_dict(),sort_keys=True,ensure_ascii=False),'info')
    timing_epsilon = 0.0 if pacing_config is not None else .003
    os.makedirs(workdir, exist_ok=True)
    overflow_path = None
    if fail_report_path:
        report_root, _ext = os.path.splitext(fail_report_path)
        if report_root.endswith(".tts_loi"):
            overflow_path = report_root[:-8] + ".tts_overflow.json"
        else:
            overflow_path = report_root + ".tts_overflow.json"

    overflow_report = {}
    cue_ids_by_unit: dict[int, list[int]] = {}

    def save_overflow(rows, phase="planning"):
        for row in rows:
            row.setdefault("cue_ids", cue_ids_by_unit.get(row.get("index"), [row.get("index")]))
        overflow_report.clear()
        overflow_report.update(count=len(rows), clips=rows,
                               natural_pacing=bool(natural_pacing), fit_full_text=bool(fit_full_text),
                               speed_limit=configured_speed_cap, speed_soft_max=max_speed, phase=phase)
        if semantic_cfg and semantic_cfg.get('measured_tts_budget'):
            from .pacing import budget_seconds, unit_gap
            overflow_report['units'] = [dict(index=s.index,
                cue_ids=cue_ids_by_unit.get(s.index, [s.index]), start=s.start, end=s.end,
                text=s.text, natural_s=nat[i], audio_path=raw_clips[i],gap_after=unit_gap(s,min_gap),
                slot_s=slot_plan[i].final_dur if pacing_plan is not None else budget_seconds(
                    s.start, s.end, segments[i+1].start if i+1 < len(segments) else None,
                    overhang=max_overhang, gap=unit_gap(s,min_gap), total=total_duration),
                **(dict(measured_s=real_dur_map.get(i, 0.), measured_speed=placements[i].speed)
                   if phase == 'measured' else {}))
                for i, s in enumerate(segments)]
        if overflow_path:
            try:
                with open(overflow_path + ".tmp", "w", encoding="utf-8") as fh:
                    json.dump(overflow_report, fh, ensure_ascii=False, indent=2)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(overflow_path + ".tmp", overflow_path)
                log(f"Đã ghi {len(rows)} cụm lời dài hơn khung: {overflow_path}", "info")
            except OSError as exc:
                log(f"Không ghi được danh sách lời dài hơn khung: {exc}", "warn")

    def pacing_error(count):
        report_hint = f" Xem {overflow_path}." if overflow_path else ""
        if fit_full_text:
            if overflow_report.get("phase") == "transform":
                errors = "; ".join(str(row.get("error", ""))
                    for row in overflow_report.get("clips", [])[:3])
                return NaturalPacingRequired(f"Đổi tốc độ thất bại ở {count} clip: {errors}. "
                    "Đã giữ clip nguồn và toàn bộ lời; chưa ghép giọng. "
                    f"Hãy kiểm tra lỗi xử lý audio rồi dựng lại.{report_hint}", dict(overflow_report))
            measured = " sau khi đo audio thực" if overflow_report.get("phase") == "measured" else ""
            return NaturalPacingRequired(f"Có {count} cụm lời chưa vừa khung{measured} "
                f"với trần tốc độ {configured_speed_cap:.2f}x (trần mềm {max_speed:.2f}x). Đã giữ clip nguồn, toàn bộ lời và mốc; "
                "không vượt trần, cắt đuôi hoặc ghép tiếng sai mốc. "
                f"Cần rà lại lời hoặc mốc của các cụm này.{report_hint}", dict(overflow_report))
        return NaturalPacingRequired(f"Có {count} cụm lời dài hơn khung thời gian ở tốc độ đọc tự nhiên "
            f"(tối đa {max_speed:.2f}x). Dừng trước khi ghép để giữ nguyên lời, không cắt đuôi "
            f"hoặc ép giọng đọc nhanh. Hãy rút gọn các câu này hoặc điều chỉnh mốc thoại.{report_hint}",
            dict(overflow_report))

    if fit_full_text:
        try:
            max_speed = float(max_speed)
        except (TypeError, ValueError):
            raise ValueError("Trần tốc độ giữ nguyên lời phải là số hợp lệ.") from None
        if not math.isfinite(max_speed) or max_speed < 1.0:
            raise ValueError("Trần tốc độ giữ nguyên lời phải là số hữu hạn từ 1.0 trở lên.")
        natural_pacing = False
        sync_mode, lock_av, trim_overflow = "strict", True, False
    elif natural_pacing:
        try:
            natural_limit = float(natural_max_speed)
            supplied_limit = float(max_speed)
        except (TypeError, ValueError):
            raise ValueError("Trần tốc độ đọc tự nhiên phải là số hợp lệ.") from None
        if not math.isfinite(natural_limit) or not math.isfinite(supplied_limit):
            raise ValueError("Trần tốc độ đọc tự nhiên phải là số hữu hạn.")
        max_speed = max(1.0, min(supplied_limit, natural_limit))
        sync_mode, lock_av = "strict", True
    engine = (engine or "edge").strip().lower()
    _vieneu._VIENEU_KWARGS = dict(vieneu_options or {})
    if semantic_cfg is not None:
        display = segments
        for cue in display:
            cue.speech_group = None
            # This function owns automatic voice assignment. Cached tags
            # from an earlier alternate run must not divide the new clauses
            # when the user selects a single narrator.
            cue.voice = None
        from .pacing import speech_units
        speech_spans, segments = speech_units(display, semantic_cfg)
        cue_ids_by_unit.update({unit.index: [cue.index for cue in display[lo:hi]]
            for (lo, hi), unit in zip(speech_spans, segments)})
        assign_voices(segments, voice_mode, narrator, engine=engine,
                     vieneu_voice=vieneu_voice, vieneu_voices=vieneu_voices)
        for (lo, hi), unit in zip(speech_spans, segments):
            for cue in display[lo:hi]:
                cue.voice = unit.voice
        for cue in display:
            cue.placed_start = None
            cue.voice_duration = None
            cue.audio_path = None
            cue.speed = 1.0
        # Group audio occupies the group's source interval. Display clocks are
        # stamped from the fitted clip after synthesis so on-screen captions
        # follow spoken Vietnamese, not leftover Chinese screen-pack gaps.
        # Sentence grouping still locks its start to the source clock. Retain
        # the configured allowance to borrow nearby silence before the next
        # voice; removing it forces otherwise natural clips to accelerate/cut.
        sync_mode, lock_av = "strict", True
        log(f"TTS theo {len(segments)} cụm câu; giữ {len(display)} cue hiển thị.", "info")
    else:
        assign_voices(segments, voice_mode, narrator, engine=engine,
                     vieneu_voice=vieneu_voice, vieneu_voices=vieneu_voices)

    if engine == "vieneu":
        engine_label = "VieNeu-TTS"
        raw_clips = _synth_all_vieneu(segments, workdir,
                                      max_retries=max(2, max_retries // 2))
    elif engine == "capcut":
        engine_label = "CapCut TTS"
        capcut_opts = dict(capcut_options or {})
        capcut_opts.setdefault(
            "fallback_voice", narrator.get("voice") or CAPCUT_DEFAULT_VOICE)
        raw_clips = _synth_all_capcut(
            segments, workdir, base_rate, concurrency,
            max_retries=max(2, max_retries // 2),
            capcut_options=capcut_opts)
    elif engine == "fpt":
        engine_label = "FPT.AI TTS"
        raw_clips = _synth_all_fpt(
            segments, workdir, base_rate, concurrency,
            max_retries=max(2, max_retries // 2),
            fpt_options=fpt_options)
    elif engine == "elevenlabs":
        engine_label = "ElevenLabs TTS"
        raw_clips = _synth_all_elevenlabs(
            segments, workdir, base_rate, concurrency,
            max_retries=max(2, max_retries // 2),
            elevenlabs_options=elevenlabs_options)
    else:
        engine_label = "edge-tts"
        log(f"Tổng hợp giọng cho {len(segments)} dòng (edge-tts, {concurrency} luồng)...", "step")
        raw_clips = asyncio.run(_synth_all(segments, workdir, base_rate, concurrency,
                                           max_retries=max_retries,
                                           retry_base_delay=retry_base_delay))

    # Every speakable unit must have a clip. A sampled sync check cannot prove
    # that a long video's unsampled dialogue is present, so stop before mixing.
    def stop_missing_speech(failed, reason="không tổng hợp được giọng sau khi đã thử lại"):
        log(f"{len(failed)}/{len(segments)} dòng {reason} "
            "-> dừng trước ghép giọng/xuất video.", "warn")
        lines = [f"[{_format_ts(s.start)} --> {_format_ts(s.end)}] (dòng {s.index}) {s.text}"
                for s in failed]
        for l in lines[:10]:
            log(f"  · {l}", "warn")
        if len(lines) > 10:
            log(f"  · ... và {len(lines) - 10} dòng khác (xem đầy đủ trong báo cáo).", "warn")
        if fail_report_path:
            try:
                with open(fail_report_path, "w", encoding="utf-8") as f:
                    f.write(f"Các dòng {reason} ({engine_label}):\n\n")
                    f.write("\n".join(lines) + "\n")
                log(f"Đã ghi danh sách dòng lỗi: {fail_report_path}", "info")
            except OSError as e:
                log(f"Không ghi được báo cáo lỗi TTS: {e}", "warn")
        preview_ids = ', '.join(str(s.index) for s in failed[:12])
        if len(failed) > 12:
            preview_ids += f', ... +{len(failed)-12}'
        report_note = f" Xem báo cáo: {fail_report_path}." if fail_report_path else ''
        raise RuntimeError(
            f"TTS còn thiếu giọng cho {len(failed)}/{len(segments)} câu "
            f"(ID {preview_ids}); chưa ghép giọng hoặc xuất video.{report_note} "
            "Hãy chạy lại Dựng giọng đọc; các clip hợp lệ vẫn được giữ."
        )

    raw_clips = list(raw_clips[:len(segments)])
    raw_clips.extend([None] * (len(segments) - len(raw_clips)))
    failed = [s for s, p in zip(segments, raw_clips) if is_speakable(s.text) and not p]
    if failed:
        stop_missing_speech(failed)

    # Cắt khoảng lặng thừa hai đầu mỗi câu + đo độ dài tự nhiên. Trước đây chỗ
    # này là 4 LƯỢT tiến trình con TUẦN TỰ cho mỗi clip (đo trước, cắt, đo sau,
    # đo nat) - với 500-1000 dòng thoại, riêng tiền spawn process đã tốn nhiều
    # phút. Giờ gom về MỘT việc/clip (cắt + đo một lần) chạy song song 8 luồng;
    # tổng "trước/sau" để log được cộng ngay trong từng việc.
    nat: List[float] = [0.0] * len(raw_clips)
    synthesized_clips = list(raw_clips)
    source_durations = {}
    todo_do = [(i, p) for i, p in enumerate(raw_clips) if p]
    if todo_do:
        t_do = time.time()
        normal_locks = {os.path.abspath(p): threading.Lock() for _, p in todo_do}
        normalization_hits: set[str] = set()

        def _trim_va_do(i: int, p: str):
            with normal_locks[os.path.abspath(p)]:
                return _trim_va_do_locked(i, p)

        def _trim_va_do_locked(i: int, p: str):
            _raise_if_cancelled(cancel_event)
            identity = None
            cached_output = None
            if trim:
                try:
                    stat = os.stat(p)
                    identity = dict(source=os.path.abspath(p), size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                                    algorithm="silenceremove-peak--45-pad-.06-v1")
                    key = hashlib.sha1(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
                    cached_output = os.path.join(workdir, f"trim_cache_{key}.wav")
                    with open(cached_output + ".json", encoding="utf-8") as handle:
                        saved = json.load(handle)
                    output_stat = os.stat(cached_output)
                    duration = _clip_duration(cached_output)
                    if (saved.get("identity") == identity and saved.get("size") == output_stat.st_size
                            and saved.get("mtime_ns") == output_stat.st_mtime_ns and math.isfinite(duration) and duration > 0):
                        normalization_hits.add(os.path.abspath(p))
                        return i, cached_output, float(saved["before_s"]), duration
                except (OSError, ValueError, TypeError, KeyError):
                    pass
            truoc = _clip_duration(p) if trim else 0.0
            if trim and (not math.isfinite(truoc) or truoc <= 0.0):
                return i, p, truoc, truoc
            if trim:
                t_out = cached_output or os.path.join(workdir, f"trim_{i:05d}.wav")
                p = trim_silence(p, t_out)
            sau = _clip_duration(p)
            if trim and identity and p == cached_output and math.isfinite(sau) and sau > 0:
                try:
                    output_stat = os.stat(p)
                    saved = dict(identity=identity, before_s=truoc, size=output_stat.st_size,
                                 mtime_ns=output_stat.st_mtime_ns)
                    with open(p + ".json.tmp", "w", encoding="utf-8") as handle:
                        json.dump(saved, handle, ensure_ascii=False)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(p + ".json.tmp", p + ".json")
                except OSError as exc:
                    log(f"Không ghi được cache chuẩn hóa clip: {exc}", "warn")
            return i, p, truoc, sau

        before = after = 0.0
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_trim_va_do, i, p) for i, p in todo_do]
            for completed, fut in enumerate(as_completed(futs), 1):
                i, p, truoc, sau = fut.result()
                raw_clips[i] = p
                nat[i] = max(0.0, sau)
                source_durations[i] = truoc if trim else sau
                before += truoc
                after += sau
                if completed % 500 == 0:
                    log(f"Chuẩn hóa clip TTS: {completed}/{len(todo_do)}; giữ cache clip đã xử lý.", "info")
        if trim and before > after > 0:
            log(f"Cắt khoảng lặng thừa: {before:.0f}s -> {after:.0f}s "
                f"(tiết kiệm {before - after:.0f}s)", "ok")
        log(f"Chuẩn hoá + đo {len(todo_do)} clip trong {time.time() - t_do:.1f}s "
            f"(song song 8 luồng; dùng lại {len(normalization_hits)} clip đã chuẩn hóa).", "dim")

    invalid = [i for i, seg in enumerate(segments) if is_speakable(seg.text)
               and (not math.isfinite(nat[i]) or nat[i] <= 0.0)]
    if invalid:
        for i in invalid:
            # Remove only proven invalid files. A valid original survives if
            # silence trimming produced an empty clip, so retry needs no API.
            if raw_clips[i] != synthesized_clips[i]:
                _clean_partial(raw_clips[i])
            duration = source_durations[i]
            if not math.isfinite(duration) or duration <= 0.0:
                _clean_partial(synthesized_clips[i])
        stop_missing_speech([segments[i] for i in invalid], "có file giọng hỏng hoặc rỗng")

    # Xếp lịch chống đè + TÌM TỐC ĐỘ NỀN đủ để không trôi (chia đều cho mọi câu
    # thay vì để câu 1.0x câu 1.6x nghe giật cục mà vẫn trôi).
    try:
        sync_offset_seconds = float(sync_offset_seconds or 0.0)
    except (TypeError, ValueError):
        sync_offset_seconds = 0.0
    starts = [min(max(0.0, s.start + sync_offset_seconds), max(0.0, total_duration))
              for s in segments]
    ends = [min(max(start + 0.01, s.end + sync_offset_seconds),
                max(start + 0.01, total_duration))
            for start, s in zip(starts, segments)]
    if abs(sync_offset_seconds) >= 0.001:
        direction = "trễ" if sync_offset_seconds > 0 else "sớm"
        log(f"Đồng bộ voice/sub: cho chạy {direction} {abs(sync_offset_seconds):.2f}s.", "info")
    sync_opts = {"sync_mode": sync_mode}
    if lock_av is not None:
        sync_opts["lock_av"] = lock_av
    sync_mode = resolve_sync_mode(sync_opts)
    try:
        max_overhang = max(0.0, float(max_overhang))
    except (TypeError, ValueError):
        max_overhang = 0.0
    try:
        max_start_drift = max(0.0, float(max_start_drift))
    except (TypeError, ValueError):
        max_start_drift = 5.0
    strict_sync = sync_mode == "strict"
    planning_gap, planning_overhang = min_gap, max_overhang
    if pacing_config is None and semantic_cfg and semantic_cfg.get('measured_tts_budget'):
        # Compatibility callers pre-clip their slots here. The independent
        # policy computes capacity only after choosing guarded actual starts.
        from .pacing import budget_seconds, unit_gap
        ends = [start+budget_seconds(start,end,starts[i+1] if i+1<len(starts) else None,
            overhang=max_overhang,gap=unit_gap(segments[i],min_gap),total=total_duration)
            for i,(start,end) in enumerate(zip(starts,ends))]
        planning_gap, planning_overhang = 0., 0.
    if pacing_config is not None:
        from pacing.models import Cue
        from pacing.planner import guarded_capacity, plan, rescue_speed_ceilings, tempo_measurement_key
        pacing_cues = tuple(Cue(index=s.index,start=s.start,end=s.end,text=s.text,
            source_text=s.source_text or '',speaker=s.speaker,hard_boundary=True) for s in segments)
        pacing_plan = plan(pacing_cues,dict(zip((s.index for s in segments),nat)),pacing_config,
            video_duration=total_duration,allow_grouping=False)
        tempo_durations = {}
        if pacing_plan.manual_review:
            # Probe failed clips and their immediate guards before rewriting.
            # A complete atempo rendition may fit where raw/factor predicts a
            # few extra milliseconds. The original raw measurements stay intact.
            targets = set()
            for pos, unit in enumerate(pacing_plan.placements):
                if unit.manual_reason:
                    targets.update(range(max(0, pos - 1), min(len(segments), pos + 2)))
            for pos in sorted(targets):
                unit = pacing_plan.placements[pos]
                if unit.raw_duration is None or raw_clips[pos] is None:
                    continue
                for factor in dict.fromkeys((pacing_config.speed_target,
                        *rescue_speed_ceilings(pacing_config))):
                    key = tempo_measurement_key(unit, factor)
                    try:
                        output, measured = probe_tempo_clip(raw_clips[pos], factor, workdir,
                            raw_duration=nat[pos], cut_tolerance=pacing_config.cut_tolerance)
                        tempo_durations[key] = measured
                        probed_tempo_clips[(pos, factor)] = output
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        tempo_durations[key] = None
                        log(f'Không đo được clip đầy đủ ở {factor:.2f}x cho dòng {unit.index}: {exc}', 'warn')
            pacing_plan = plan(pacing_cues,dict(zip((s.index for s in segments),nat)),pacing_config,
                video_duration=total_duration,allow_grouping=False,tempo_durations=tempo_durations)
        # No guessed duration is used to authorize output. Measure atempo below.
        # The actual planned next start owns the guard. Pre-clipping to the
        # original next start would discard time restored by a permitted late
        # placement and make a valid joint plan fail after real atempo probing.
        slot_plan = [Placement(s.index,u.start,1.,d,guarded_capacity(u,
            pacing_plan.placements[i+1].start if i+1<len(segments) else None,
            pacing_config,total_duration),u.start-s.start,False)
            for i,(s,u,d) in enumerate(zip(segments,pacing_plan.placements,nat))]
        overflow = [dict(index=u.index,start=u.original_start,end=u.original_end,text=u.text,
            natural_s=u.raw_duration,slot_s=slot_plan[i].final_dur,
            required_speed=float(u.raw_duration or 0)/max(.000001,slot_plan[i].final_dur),
            speed=u.speed,speed_limit=configured_speed_cap,reason=u.manual_reason,
            cut_s=max(0.,float(u.raw_duration or 0)/max_speed-slot_plan[i].final_dur))
            for i,u in enumerate(pacing_plan.placements) if u.manual_reason]
        if overflow:
            save_overflow(overflow)
            from pacing.report import write_report
            write_report(pacing_plan,Path(workdir).parent.parent/'pacing_report')
            raise pacing_error(len(overflow))
        placements = [Placement(s.index,u.start,u.speed,d,float(u.expected_duration),u.start-s.start,False)
                      for s,u,d in zip(segments,pacing_plan.placements,nat)]
        from dataclasses import asdict
        for round_row in pacing_plan.rounds:
            log('PACING ROUND '+json.dumps(asdict(round_row),ensure_ascii=False),'info')
    elif strict_sync:
        if fit_full_text:
            # Đo slot trước, chỉ tăng tốc câu thiếu thời gian trong trần cứng.
            # Câu vẫn dài ở trần phải được rà lại trước khi xử lý/ghép audio.
            slot_plan = fit_segments_strict(starts, nat, max_speed=1.0, min_gap=planning_gap,
                total_duration=total_duration, trim_overflow=True, ends=ends, max_overhang=planning_overhang)
            overflow = [dict(index=seg.index, start=seg.start, end=seg.end, text=seg.text,
                natural_s=duration, slot_s=plan.final_dur,
                required_speed=duration / max(.01, plan.final_dur), speed=max_speed,
                speed_limit=max_speed, reason="speed_limit",
                cut_s=max(0.0, duration / max_speed - plan.final_dur))
                for seg, duration, plan in zip(segments, nat, slot_plan)
                # Use the same 3 ms audio quantization tolerance as the
                # measured check, while still enforcing the exact speed cap.
                if duration / max_speed > plan.final_dur + .003]
            if overflow:
                save_overflow(overflow)
                raise pacing_error(len(overflow))
        placements = fit_segments_strict(
            starts, nat, max_speed=max_speed, min_gap=planning_gap,
            total_duration=total_duration, trim_overflow=True if natural_pacing else trim_overflow,
            ends=ends, max_overhang=planning_overhang)
        if fit_full_text:
            # The fitter rounds speed to four decimals. Clamp its metadata too
            # so every actual transform respects the caller's exact limit.
            for pl, duration in zip(placements, nat):
                pl.speed = min(max_speed, pl.speed)
                pl.final_dur = duration / pl.speed
            accelerated = sum(p.speed > 1.001 for p in placements)
            fastest = max((p.speed for p in placements), default=1.0)
            if measurement_only:
                log(f"Đo clip TTS gốc {fastest:.2f}x phục vụ calibration/đề xuất rút gọn; "
                    "đây là phép đo riêng, không phải vòng pacing phim và không đổi "
                    "max_speed/gap/mượn của lần chạy phim.", "info")
            else:
                log(f"Giữ nguyên lời và mốc: tăng tốc riêng {accelerated}/{len(placements)} cụm, "
                    f"nhanh nhất {fastest:.2f}x, trần {max_speed:.2f}x; không cắt lời.", "info")
        trimmed_count = sum(1 for p in placements if p.trimmed)
        if not measurement_only:
            log("Khóa cứng lời thoại với hình: mỗi câu bám đúng mốc start gốc, "
                f"giữ ít nhất đến end gốc và chỉ được tràn tối đa {max_overhang:.2f}s "
                "vào khoảng im lặng; không dồn lệch sang câu sau trên phim dài.",
                "info")
        over = [p for p, e in zip(placements, ends)
                if p.placed_end > e + max_overhang + 0.05]
        if over:
            log(f"Còn {len(over)}/{len(placements)} clip đọc quá phụ đề của nó "
                "(bản dịch quá dài so với slot). Giảm translate.chars_per_sec "
                "hoặc tăng tts.max_speed.", "warn")
        if trimmed_count:
            if not natural_pacing:
                log(f"Sync strict phải cắt đuôi {trimmed_count}/{len(placements)} clip "
                    "vì bản đọc vẫn dài hơn slot dù đã tăng tốc. Muốn ít cắt hơn: "
                    "rút gọn bản dịch hoặc tăng tts.max_speed.", "warn")
            overflow = []
            for seg, pl, natural in zip(segments, placements, nat):
                if not pl.trimmed:
                    continue
                overflow.append({
                    "index": getattr(seg, "index", None),
                    "start": round(float(getattr(seg, "start", 0.0) or 0.0), 3),
                    "end": round(float(getattr(seg, "end", 0.0) or 0.0), 3),
                    "text": (getattr(seg, "text", "") or "")[:240],
                    "natural_s": round(float(natural or 0.0), 3),
                    "slot_s": round(float(pl.final_dur or 0.0), 3),
                    "cut_s": round(max(0.0, float(natural or 0.0) / float(pl.speed or 1.0)
                                       - float(pl.final_dur or 0.0)), 3),
                    "speed": round(float(pl.speed or 1.0), 3),
                })
            save_overflow(overflow)
            if natural_pacing:
                raise pacing_error(len(overflow))
    else:
        placements, base = auto_fit(starts, nat, max_speed=max_speed, min_gap=min_gap,
                                    total_duration=total_duration,
                                    recover_drift=recover_drift,
                                    max_start_drift=max_start_drift)
        if base > 1.001:
            log(f"Giọng đọc dài hơn thời lượng video -> nói nhanh đều {base:.2f}x "
                "cho khớp hình (thay vì tăng tốc giật cục từng câu).", "info")
        log(f"Cascade: trần lệch start so với hình {max_start_drift:.1f}s "
            "(không để trôi cộng dồn hết phim).", "info")
    worst = max((p.drift for p in placements), default=0.0)
    if worst > 3.0:
        log(f"CẢNH BÁO: vẫn trễ tới {worst:.1f}s so với hình. Bản dịch còn dài "
            "quá so với thoại gốc - có thể tăng tts.max_speed nhẹ hoặc giảm "
            "tts.sync_offset_seconds nếu đang đặt trễ quá nhiều.", "warn")

    # Áp tăng tốc cho clip nào cần — SONG SONG (ThreadPoolExecutor) để nhanh hơn
    final_clips: List[Optional[str]] = list(raw_clips)  # copy, sẽ ghi đè chỗ cần
    placed_starts: List[float] = []
    speed_jobs = []  # (index_in_list, clip_path, output_path, speed, seg_index)
    for idx, (seg, clip, pl) in enumerate(zip(segments, raw_clips, placements)):
        seg.placed_start = pl.placed_start
        seg.speed = pl.speed
        seg.voice_duration = pl.final_dur if clip else None
        placed_starts.append(pl.placed_start)
        if clip is not None and (pl.speed > (1.+1e-12 if pacing_config is not None else 1.001) or pl.trimmed):
            probed = probed_tempo_clips.get((idx, pl.speed))
            if probed is not None and not pl.trimmed:
                final_clips[idx] = probed
                continue
            fout = os.path.join(workdir, f"final_{pl.index:05d}.wav")
            limit = pl.final_dur if pl.trimmed else None
            speed_jobs.append((idx, clip, fout, pl.speed, pl.index, limit))

    if speed_jobs:
        t_speed = time.time()
        log(f"Đổi tốc độ {len(speed_jobs)} clip (song song, tối đa 4 luồng)...", "step")
        done_count = 0
        speed_failures = []

        def _do_speed(job):
            idx, clip, fout, speed, seg_idx, limit = job
            try:
                _raise_if_cancelled(cancel_event)
                if pacing_config is not None and limit is None:
                    output, _ = probe_tempo_clip(clip, speed, workdir,
                        raw_duration=nat[idx], cut_tolerance=pacing_config.cut_tolerance)
                    return idx, output, None
                change_speed(clip, fout, speed, max_duration=limit)
                return idx, fout, None
            except InterruptedError:
                raise
            except Exception as e:
                return idx, clip, e  # giữ bản gốc nếu lỗi

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(_do_speed, j): j for j in speed_jobs}
            for fut in as_completed(futures):
                idx, result_path, err = fut.result()
                final_clips[idx] = result_path
                if err:
                    j = futures[fut]
                    log(f"Không tăng tốc được dòng {j[4]}: {err}", "warn")
                    speed_failures.append(dict(index=segments[idx].index,
                        start=segments[idx].start, end=segments[idx].end,
                        text=segments[idx].text, natural_s=nat[idx],
                        slot_s=slot_plan[idx].final_dur if fit_full_text else placements[idx].final_dur,
                        speed=placements[idx].speed, reason="transform_error", error=str(err)))
                done_count += 1
                if done_count % 100 == 0 or done_count == len(speed_jobs):
                    log(f"  ...đổi tốc độ {done_count}/{len(speed_jobs)} clip", "info")

        log(f"Đổi tốc độ xong trong {time.time() - t_speed:.1f}s.", "ok")
        if fit_full_text and speed_failures:
            save_overflow(speed_failures, phase="transform")
            raise pacing_error(len(speed_failures))

    # Đo LẠI độ dài THẬT của từng clip sau khi đổi tốc độ/cắt đuôi.
    # Trước đây seg.voice_duration giữ nguyên pl.final_dur (độ dài DỰ KIẾN) đặt
    # từ trước khi chạy ffmpeg. Nếu change_speed lỗi, nhánh except giữ lại clip
    # GỐC (dài hơn, chưa tăng tốc) nhưng SRT vẫn được ghi theo độ dài dự kiến
    # -> phụ đề ghi lại ngắn hơn giọng thật, nghe như thoại chạy trước hình.
    # (Đo song song - đây từng là một lượt ffprobe tuần tự nữa cho mỗi dòng.)
    _raise_if_cancelled(cancel_event)
    # Unchanged (or failed-to-transform) clips already have an exact measurement.
    real_dur_map = {idx: nat[idx] for idx, clip in enumerate(final_clips)
                    if clip and clip == raw_clips[idx]}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(_clip_duration, clip): idx
                for idx, clip in enumerate(final_clips)
                if clip and idx not in real_dur_map}
        for fut in as_completed(futs):
            real_dur_map[futs[fut]] = fut.result()

    invalid = [idx for idx, seg in enumerate(segments) if is_speakable(seg.text)
               and (not math.isfinite(real_dur_map.get(idx, 0.0))
                    or real_dur_map.get(idx, 0.0) <= 0.0)]
    if invalid:
        for idx in invalid:
            _clean_partial(final_clips[idx])
        stop_missing_speech([segments[idx] for idx in invalid],
                            "có file giọng hỏng hoặc rỗng sau xử lý")

    if pacing_plan is not None:
        # Feed complete rendered measurements back into the same bounded
        # planner. Moving a sentence into free silence takes precedence over
        # accelerating again to compensate for atempo quantization.
        from dataclasses import replace
        original_overflow = pacing_plan.overflow_before
        for i, unit in enumerate(pacing_plan.placements):
            if i not in real_dur_map:
                continue  # muted fallback unit: no clip to measure
            tempo_durations[tempo_measurement_key(unit, placements[i].speed)] = real_dur_map[i]
            probed_tempo_clips[(i, placements[i].speed)] = final_clips[i]
        for feedback_round in range(pacing_config.max_rounds + 1):
            candidate = plan(pacing_cues, dict(zip((s.index for s in segments), nat)), pacing_config,
                video_duration=total_duration, allow_grouping=False, tempo_durations=tempo_durations)
            if not candidate.manual_review:
                pacing_plan = replace(candidate, overflow_before=original_overflow)
                for i, (seg, unit) in enumerate(zip(segments, candidate.placements)):
                    if raw_clips[i] is None:
                        output = None
                    else:
                        output = raw_clips[i] if unit.speed == 1. else probed_tempo_clips[(i, unit.speed)]
                    final_clips[i] = output
                    real_dur_map[i] = _clip_duration(output) if output else 0.0
                    placements[i] = Placement(seg.index, unit.start, unit.speed, nat[i],
                        real_dur_map[i], unit.start-seg.start, False)
                    slot_plan[i] = Placement(seg.index, unit.start, 1., nat[i], guarded_capacity(unit,
                        candidate.placements[i+1].start if i+1<len(segments) else None,
                        pacing_config, total_duration), unit.start-seg.start, False)
                    seg.placed_start = unit.start
                    seg.speed = unit.speed
                    placed_starts[i] = unit.start
                log(f'Pacing audio thực đạt sau {feedback_round} lượt căn lại; giữ nguyên toàn bộ lời.', 'ok')
                break
            if feedback_round == pacing_config.max_rounds:
                save_overflow([dict(index=u.index, start=u.original_start, end=u.original_end,
                    text=u.text, natural_s=u.raw_duration, reason=u.manual_reason,
                    speed_limit=max_speed) for u in candidate.manual_review], phase='measured')
                raise pacing_error(len(candidate.manual_review))
            targets = set()
            for i, unit in enumerate(candidate.placements):
                if unit.manual_reason:
                    targets.update(range(max(0, i-1), min(len(segments), i+2)))
            jobs = []
            for i in sorted(targets):
                unit = candidate.placements[i]
                # Include a small corrective probe, but only use its actual
                # measured factor and duration if the rebuilt plan accepts it.
                slot = guarded_capacity(unit,
                    candidate.placements[i+1].start if i+1<len(segments) else None,
                    pacing_config, total_duration)
                correction = min(max_speed, max(1., placements[i].speed *
                    real_dur_map[i] / max(.01, slot) * 1.015))
                for factor in dict.fromkeys((pacing_config.speed_target, correction,
                        *rescue_speed_ceilings(pacing_config))):
                    key = tempo_measurement_key(unit, factor)
                    if key not in tempo_durations:
                        jobs.append((i, factor, key))
            def probe_feedback(job):
                i, factor, key = job
                _raise_if_cancelled(cancel_event)
                try:
                    output, measured = probe_tempo_clip(raw_clips[i], factor, workdir,
                        raw_duration=nat[i], cut_tolerance=pacing_config.cut_tolerance)
                    return i, factor, key, output, measured
                except InterruptedError:
                    raise
                except Exception as exc:
                    log(f'Không đo được clip dòng {segments[i].index} ở {factor:.3f}x: {exc}', 'warn')
                    return i, factor, key, None, None
            with ThreadPoolExecutor(max_workers=4) as pool:
                for i, factor, key, output, measured in pool.map(probe_feedback, jobs):
                    tempo_durations[key] = measured
                    if output is not None:
                        probed_tempo_clips[(i, factor)] = output

    if fit_full_text and pacing_plan is None:
        # atempo có sai số theo khung âm thanh. Đo lại và tăng tốc thêm từ
        # clip gốc trong trần cứng nếu còn dư; tuyệt đối không cắt đuôi.
        for _ in range(3):
            pending = [i for i, clip in enumerate(final_clips) if clip and
                       real_dur_map.get(i, 0.0) > slot_plan[i].final_dur + timing_epsilon and
                       placements[i].speed < max_speed - 1e-12]
            if not pending:
                break
            def refit(i):
                _raise_if_cancelled(cancel_event)
                pl = placements[i]
                slot = max(.01, slot_plan[i].final_dur)
                speed = min(max_speed, pl.speed * (real_dur_map[i] / slot) * 1.015)
                output = os.path.join(workdir, f"refit_{i:05d}.wav")
                try:
                    change_speed(raw_clips[i], output, speed, max_duration=None)
                    measured = _clip_duration(output)
                    if not math.isfinite(measured) or measured <= 0:
                        raise RuntimeError(f"Clip {segments[i].index} rỗng sau đổi tốc độ; giữ clip nguồn.")
                    return i, output, measured, speed, None
                except InterruptedError:
                    raise
                except Exception as exc:
                    return i, None, None, speed, exc
            refit_failures = []
            with ThreadPoolExecutor(max_workers=4) as pool:
                for i, output, measured, speed, error in pool.map(refit, pending):
                    if error:
                        refit_failures.append(dict(index=segments[i].index, start=segments[i].start,
                            end=segments[i].end, text=segments[i].text, natural_s=nat[i],
                            measured_s=real_dur_map[i], slot_s=slot_plan[i].final_dur,
                            speed=speed, reason="transform_error", error=str(error)))
                        continue
                    final_clips[i], real_dur_map[i] = output, measured
                    placements[i].speed = segments[i].speed = speed
                    placements[i].final_dur = measured
            if refit_failures:
                save_overflow(refit_failures, phase="transform")
                raise pacing_error(len(refit_failures))
        remaining = [i for i, clip in enumerate(final_clips) if clip and
                     real_dur_map.get(i, 0.0) > slot_plan[i].final_dur + timing_epsilon]
        if remaining:
            save_overflow([dict(index=segments[i].index, start=segments[i].start, end=segments[i].end,
                text=segments[i].text, natural_s=nat[i], measured_s=real_dur_map[i],
                slot_s=slot_plan[i].final_dur, speed=placements[i].speed,
                speed_limit=max_speed, required_speed=placements[i].speed * real_dur_map[i] /
                    max(.01, slot_plan[i].final_dur), reason="speed_limit",
                cut_s=real_dur_map[i]-slot_plan[i].final_dur) for i in remaining], phase="measured")
            raise pacing_error(len(remaining))

    if natural_pacing:
        actual_overflow = []
        for idx, (seg, clip, pl) in enumerate(zip(segments, final_clips, placements)):
            # WAV/rounded fitter clocks allow milliseconds of quantization,
            # not an audible tail extending into the next spoken sentence.
            if clip and real_dur_map.get(idx, 0.0) > pl.final_dur + .003:
                actual_overflow.append(dict(index=seg.index, start=round(seg.start, 3),
                    end=round(seg.end, 3), text=(seg.text or '')[:240],
                    natural_s=round(nat[idx], 3), measured_s=round(real_dur_map[idx], 3),
                    slot_s=round(pl.final_dur, 3), speed=round(pl.speed, 3),
                    cut_s=round(real_dur_map[idx] - pl.final_dur, 3)))
        if actual_overflow:
            # A failed atempo job retains its original clip. Never let that
            # fallback overrun the safe plan or silently truncate spoken words.
            save_overflow(actual_overflow, phase="measured")
            raise pacing_error(len(actual_overflow))

    strict_guarded = 0
    for idx, (seg, clip, pl) in enumerate(zip(segments, final_clips, placements)):
        seg.audio_path = clip
        if clip:
            real_dur = real_dur_map.get(idx, 0.0)
            # Strict là một cam kết về timeline, kể cả khi lần atempo phía
            # trên lỗi và nhánh fallback giữ lại clip tự nhiên.  Nếu chỉ đo
            # lại rồi chấp nhận clip dài, giọng có thể tiếp tục hàng chục giây
            # sau hình tương ứng.  Áp trần dự kiến lần cuối trước khi mixer đọc.
            if (strict_sync and trim_overflow and not natural_pacing and pl.final_dur > 0.01
                    and real_dur > pl.final_dur + 0.03):
                guarded = os.path.join(workdir, f"guard_{pl.index:05d}.wav")
                try:
                    change_speed(clip, guarded, 1.0,
                                 max_duration=pl.final_dur)
                    guarded_dur = ffprobe_duration(guarded)
                    if guarded_dur > 0.01:
                        final_clips[idx] = guarded
                        clip = guarded
                        real_dur = guarded_dur
                        seg.audio_path = guarded
                        pl.trimmed = True
                        pl.final_dur = min(pl.final_dur, guarded_dur)
                        strict_guarded += 1
                except InterruptedError:
                    raise
                except Exception as e:
                    log(f"Không áp được trần strict cho dòng {seg.index}: {e}",
                        "warn")
            if real_dur > 0.01:
                seg.voice_duration = real_dur

    if strict_guarded:
        log(f"Đã áp lại trần strict cho {strict_guarded} clip có thời lượng thực "
            "dài hơn kế hoạch; không cho thoại kéo dài quá hình.", "warn")

    if semantic_cfg is not None and not fit_full_text:
        from ..semantic import stamp_display_cues_to_speech
        n = stamp_display_cues_to_speech(display, segments, semantic_cfg, spans=speech_spans)
        if n:
            log(f"Đã gắn mốc phụ đề theo giọng đọc: {n} cue / {len(segments)} cụm.", "ok")
    elif semantic_cfg is not None:
        # Mốc cue nguồn/Việt bất biến. Chỉ gắn đường dẫn và số đo giọng;
        # nguồn được đọc thành cụm nhưng không đánh lại start/end phụ đề.
        from dataclasses import replace
        from ..semantic import stamp_display_cues_to_speech
        spoken = [replace(cue) for cue in display]
        stamp_display_cues_to_speech(spoken, segments, semantic_cfg, spans=speech_spans)
        for cue, fitted in zip(display, spoken):
            cue.speed = fitted.speed
            cue.placed_start, cue.voice_duration = fitted.placed_start, fitted.voice_duration
            cue.speech_group = fitted.speech_group
        for (lo, hi), unit in zip(speech_spans, segments):
            for cue in display[lo:hi]:
                cue.audio_path = unit.audio_path
        log(f"Đã giữ nguyên {len(display)} mốc cue nguồn/Việt sau dựng giọng.", "ok")

    if pacing_plan is not None:
        from dataclasses import replace
        from pacing.validator import validate_plan
        measured_plan = replace(pacing_plan,placements=tuple(replace(u,speed=pl.speed,
            expected_duration=nat[i]/pl.speed,measured_duration=real_dur_map[i])
            for i,(u,pl) in enumerate(zip(pacing_plan.placements,placements))),
            rounds=tuple(replace(r,observed_max_speed=max((p.speed for p in placements),default=1.))
                         for r in pacing_plan.rounds))
        validation = validate_plan(measured_plan,check_measurements=False)
        if not validation.passed:
            raise RuntimeError('Pacing invariant failure: '+ '; '.join(
                f'{v.invariant}: {v.message}' for v in validation.violations))
        log('PACING MEASURED ROUND '+json.dumps(asdict(measured_plan.rounds[-1]),ensure_ascii=False),'info')

    if overflow_path and fit_full_text and semantic_cfg and semantic_cfg.get('measured_tts_budget'):
        from .pacing import budget_seconds, unit_gap
        manifest = dict(speed_limit=max_speed, speed_cap=configured_speed_cap,
            pacing_config=pacing_config.to_dict() if pacing_config else None,
            pacing_rounds=[asdict(row) for row in measured_plan.rounds] if pacing_plan else [],
            overflow_before=pacing_plan.overflow_before if pacing_plan else 0,
            count=len(segments), units=[dict(
            index=s.index, cue_ids=cue_ids_by_unit.get(s.index, [s.index]),
            source_start=s.start, source_end=s.end, start=pl.placed_start,
            end=pl.placed_start+real_dur_map.get(i, 0.), natural_s=nat[i],
            duration=real_dur_map.get(i, 0.), speed=pl.speed, trimmed=pl.trimmed,
            text=s.text, audio_path=final_clips[i],gap_after=unit_gap(s,min_gap),
            rescue_steps=list(pacing_plan.placements[i].rescue_steps) if pacing_plan else [],
            borrowed_before_seconds=pacing_plan.placements[i].borrowed_before_seconds if pacing_plan else 0.,
            budget_sec=slot_plan[i].final_dur if pacing_plan else budget_seconds(s.start, s.end,
                segments[i+1].start if i+1 < len(segments) else None,
                overhang=max_overhang, gap=unit_gap(s,min_gap), total=total_duration))
            for i, (s, pl) in enumerate(zip(segments, placements))])
        Path(overflow_path.replace('.tts_overflow.json', '.tts_placements.json')).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    if overflow_path and not any(pl.trimmed for pl in placements):
        try:
            os.remove(overflow_path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log(f"Không xoá được báo cáo lời tràn cũ: {exc}", "warn")

    return final_clips, placed_starts, placements
