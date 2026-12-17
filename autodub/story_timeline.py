"""Lập lịch cảnh bám sát 100% lời đọc (từ giây 00:00 đến giây cuối cùng).

Thay vì ép cứng 6 cảnh rồi lặp vòng clip 1 ở phút thứ 50, module này:
1. Ưu tiên đọc mốc phụ đề SRT thật từ TTS để cắt cảnh đúng ranh giới câu nói.
2. Khi chưa có audio/SRT, tự chia toàn bộ kịch bản theo tốc độ đọc tiếng Việt
   thực tế (~138 từ/phút) theo đúng nhịp người dùng chọn (8s / 16s / 24s / 45s
   hoặc tự động bám full truyện).
3. Khi ghép vào video cuối, co giãn từng cảnh theo đúng thời lượng audio thật
   để cảnh k luôn xuất hiện đúng lúc giọng đọc nói tới đoạn k — tuyệt đối không
   nhảy vòng về cảnh 1.
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

WORDS_PER_MINUTE_VI = 138.0
MIN_SCENE_SECONDS = 4.0
DEFAULT_MAX_SCENES = 300

FLOW_PACING_MODES: Dict[str, Dict[str, Any]] = {
    "auto_full": {
        "id": "auto_full",
        "label": "Tự động bám FULL lời đọc (tự chia cảnh theo độ dài truyện)",
        "seconds": 0.0,
    },
    "full_8s": {
        "id": "full_8s",
        "label": "Siêu sát từng câu (~8s/cảnh · 100% Video AI không lặp)",
        "seconds": 8.0,
    },
    "full_16s": {
        "id": "full_16s",
        "label": "Bám FULL lời · Cân bằng (~16s/cảnh)",
        "seconds": 16.0,
    },
    "full_24s": {
        "id": "full_24s",
        "label": "Bám FULL lời · Truyện dài (~24s/cảnh)",
        "seconds": 24.0,
    },
    "full_45s": {
        "id": "full_45s",
        "label": "Bám FULL lời · Audio dài 60–90p (~45s/cảnh)",
        "seconds": 45.0,
    },
    "fixed": {
        "id": "fixed",
        "label": "Số cảnh cố định (vẫn chia kín từ đầu tới cuối, không lặp vòng)",
        "seconds": 0.0,
    },
}


def count_words(text: str) -> int:
    return len(re.findall(r"\S+", str(text or "").strip()))


def estimate_narration_duration(text: str, words_per_minute: float = WORDS_PER_MINUTE_VI) -> float:
    """Ước lượng thời lượng đọc tiếng Việt (giây) từ toàn văn kịch bản."""
    words = count_words(text)
    if words <= 0:
        return 48.0
    wpm = max(80.0, min(220.0, float(words_per_minute or WORDS_PER_MINUTE_VI)))
    return max(8.0, round(words * 60.0 / wpm, 2))


def format_mmss(seconds: float) -> str:
    sec = max(0, int(round(float(seconds or 0.0))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def choose_seconds_per_scene(
    total_duration: float,
    pacing_mode: str = "auto_full",
    seconds_per_scene: float = 0.0,
    fixed_count: int = 0,
    max_scenes: int = DEFAULT_MAX_SCENES,
) -> Tuple[int, float]:
    """Tính (so_canh, giay_moi_canh) bám kín 100% thời lượng lời đọc."""
    dur = max(8.0, float(total_duration or 48.0))
    mode = str(pacing_mode or "auto_full").strip().lower()
    cap = max(1, min(600, int(max_scenes or DEFAULT_MAX_SCENES)))

    if mode == "fixed" and int(fixed_count or 0) > 0:
        n = max(1, min(cap, int(fixed_count)))
        return n, round(dur / n, 3)

    target_sec = float(seconds_per_scene or 0.0)
    if target_sec <= 0.0:
        meta = FLOW_PACING_MODES.get(mode)
        if meta and float(meta.get("seconds") or 0.0) > 0.0:
            target_sec = float(meta["seconds"])

    if target_sec <= 0.0:
        # Chế độ auto_full: tự điều chỉnh nhịp đổi cảnh hợp lý theo độ dài truyện
        if dur <= 180.0:
            target_sec = 8.0       # <= 3 phút: mỗi 8 giây 1 cảnh Flow mới hoàn toàn
        elif dur <= 720.0:
            target_sec = 12.0      # 3-12 phút: 15-60 cảnh sát nhịp
        elif dur <= 1800.0:
            target_sec = 20.0      # 12-30 phút: 36-90 cảnh
        elif dur <= 3600.0:
            target_sec = 32.0      # 30-60 phút: 56-112 cảnh
        else:
            target_sec = 45.0      # 60-95+ phút: ~80-130 cảnh bám kín từ đầu tới cuối

    target_sec = max(MIN_SCENE_SECONDS, target_sec)
    n = max(1, int(math.ceil(dur / target_sec)))
    if n > cap:
        n = cap
        target_sec = round(dur / n, 3)
    return n, round(dur / n, 3)


def _split_script_units(script_text: str) -> List[str]:
    """Tách kịch bản thành các câu/đoạn tự nhiên (giữ nguyên thứ tự đọc)."""
    raw = str(script_text or "").strip()
    if not raw:
        return []
    units: List[str] = []
    for para in re.split(r"\n+", raw):
        para = " ".join(para.split()).strip()
        if not para:
            continue
        # Bỏ dòng tiêu đề kỹ thuật thuần gạch ngang
        if re.fullmatch(r"[-=_*#•·\s]{3,}", para):
            continue
        # Tách câu nhẹ khi đoạn quá dài (> 220 ký tự) để bám mốc thời gian mịn hơn
        if len(para) <= 220:
            units.append(para)
        else:
            sents = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", para) if s.strip()]
            units.extend(sents or [para])
    return units


def _extract_srt_tuples(srt_segments: Sequence[Any]) -> List[Tuple[float, float, str]]:
    out: List[Tuple[float, float, str]] = []
    for seg in srt_segments or []:
        if isinstance(seg, dict):
            st = float(seg.get("start", 0.0) or 0.0)
            en = float(seg.get("end", st) or st)
            tx = str(seg.get("text") or "").strip()
        else:
            st = float(getattr(seg, "start", 0.0) or 0.0)
            en = float(getattr(seg, "end", st) or st)
            tx = str(getattr(seg, "text", "") or "").strip()
        if en > st and tx:
            out.append((st, en, tx))
    return out


def plan_narration_scenes(
    script_text: str,
    *,
    audio_duration: float = 0.0,
    srt_segments: Optional[Sequence[Any]] = None,
    pacing_mode: str = "auto_full",
    seconds_per_scene: float = 0.0,
    fixed_count: int = 0,
    max_scenes: int = DEFAULT_MAX_SCENES,
) -> List[Dict[str, Any]]:
    """Chia TOÀN BỘ lời đọc thành N cảnh liên tục có mốc ``start_sec -> end_sec`` & đoạn lời thật.

    Mọi cảnh đều liên tiếp không khoảng trống, phủ 100% từ 0.0s tới cuối audio.
    """
    srt_rows = _extract_srt_tuples(srt_segments or [])
    if srt_rows:
        total_dur = max(float(audio_duration or 0.0), srt_rows[-1][1])
    elif float(audio_duration or 0.0) > 0.5:
        total_dur = float(audio_duration)
    else:
        total_dur = estimate_narration_duration(script_text)

    n_scenes, avg_sec = choose_seconds_per_scene(
        total_dur,
        pacing_mode=pacing_mode,
        seconds_per_scene=seconds_per_scene,
        fixed_count=fixed_count,
        max_scenes=max_scenes,
    )

    scenes: List[Dict[str, Any]] = []

    if srt_rows:
        # Cắt cảnh khớp ranh giới câu nói SRT thật
        seg_idx = 0
        total_segs = len(srt_rows)
        cursor_start = 0.0
        for i in range(n_scenes):
            is_last = i == n_scenes - 1
            ideal_end = total_dur if is_last else min(total_dur, (i + 1) * (total_dur / n_scenes))
            texts: List[str] = []
            if is_last:
                while seg_idx < total_segs:
                    texts.append(srt_rows[seg_idx][2])
                    seg_idx += 1
                scene_end = total_dur
            else:
                picked_end = ideal_end
                while seg_idx < total_segs:
                    s_st, s_en, s_tx = srt_rows[seg_idx]
                    # Gom ít nhất 1 câu nếu câu đó nằm trong khoảng cảnh hiện tại
                    if not texts or s_en <= ideal_end + min(3.5, avg_sec * 0.35):
                        texts.append(s_tx)
                        picked_end = s_en
                        seg_idx += 1
                        if picked_end >= ideal_end - 0.8:
                            break
                    else:
                        break
                scene_end = max(cursor_start + 1.0, min(total_dur, picked_end))
                # Bảo đảm còn đủ thời lượng tối thiểu cho các cảnh sau
                remaining_slots = n_scenes - 1 - i
                max_allowed = total_dur - remaining_slots * 1.5
                if scene_end > max_allowed:
                    scene_end = max(cursor_start + 1.0, max_allowed)
            narration = " ".join(texts).strip()
            scenes.append({
                "index": i + 1,
                "start_sec": round(cursor_start, 3),
                "end_sec": round(scene_end, 3),
                "target_duration": round(max(1.0, scene_end - cursor_start), 3),
                "time_label": f"{format_mmss(cursor_start)}–{format_mmss(scene_end)}",
                "narration": narration[:700],
            })
            cursor_start = scene_end
        return scenes

    # Không có SRT: chia theo trọng số số từ thật của từng câu/đoạn trong toàn kịch bản
    units = _split_script_units(script_text)
    if not units:
        step = total_dur / n_scenes
        for i in range(n_scenes):
            st = round(i * step, 3)
            en = round(total_dur if i == n_scenes - 1 else (i + 1) * step, 3)
            scenes.append({
                "index": i + 1,
                "start_sec": st,
                "end_sec": en,
                "target_duration": round(max(1.0, en - st), 3),
                "time_label": f"{format_mmss(st)}–{format_mmss(en)}",
                "narration": "",
            })
        return scenes

    weights = [max(1, count_words(u)) for u in units]
    total_w = float(sum(weights))
    unit_times: List[Tuple[float, float, str]] = []
    acc = 0.0
    for u, w in zip(units, weights):
        st = total_dur * (acc / total_w)
        acc += w
        en = total_dur * (acc / total_w)
        unit_times.append((st, en, u))

    u_idx = 0
    total_u = len(unit_times)
    cursor_start = 0.0
    for i in range(n_scenes):
        is_last = i == n_scenes - 1
        ideal_end = total_dur if is_last else (i + 1) * (total_dur / n_scenes)
        texts = []
        if is_last:
            while u_idx < total_u:
                texts.append(unit_times[u_idx][2])
                u_idx += 1
            scene_end = total_dur
        else:
            picked_end = ideal_end
            while u_idx < total_u:
                u_st, u_en, u_tx = unit_times[u_idx]
                if not texts or u_en <= ideal_end + avg_sec * 0.35:
                    texts.append(u_tx)
                    picked_end = u_en
                    u_idx += 1
                    if picked_end >= ideal_end - 0.5:
                        break
                else:
                    break
            scene_end = max(cursor_start + 1.0, min(total_dur, picked_end))
            remaining_slots = n_scenes - 1 - i
            max_allowed = total_dur - remaining_slots * 1.5
            if scene_end > max_allowed:
                scene_end = max(cursor_start + 1.0, max_allowed)
        narration = " ".join(texts).strip()
        scenes.append({
            "index": i + 1,
            "start_sec": round(cursor_start, 3),
            "end_sec": round(scene_end, 3),
            "target_duration": round(max(1.0, scene_end - cursor_start), 3),
            "time_label": f"{format_mmss(cursor_start)}–{format_mmss(scene_end)}",
            "narration": narration[:700],
        })
        cursor_start = scene_end
    return scenes


def scale_scene_durations(
    scenes: Sequence[Dict[str, Any]],
    actual_audio_duration: float,
) -> List[float]:
    """Chuẩn hoá thời lượng từng cảnh để tổng khớp chính xác tới mili giây với audio thật."""
    rows = list(scenes or [])
    if not rows:
        return []
    total = max(0.5, float(actual_audio_duration or 0.0))
    raw_weights: List[float] = []
    for s in rows:
        d = float(s.get("target_duration") or 0.0)
        if d <= 0.0:
            st = float(s.get("start_sec") or 0.0)
            en = float(s.get("end_sec") or 0.0)
            d = max(0.0, en - st)
        raw_weights.append(d if d > 0.1 else 1.0)
    sum_w = sum(raw_weights)
    if sum_w <= 0.0:
        step = round(total / len(rows), 3)
        out = [step] * len(rows)
        out[-1] = round(max(0.1, total - step * (len(rows) - 1)), 3)
        return out
    out = [max(0.2, round(total * (w / sum_w), 3)) for w in raw_weights]
    diff = round(total - sum(out), 3)
    out[-1] = round(max(0.2, out[-1] + diff), 3)
    return out
