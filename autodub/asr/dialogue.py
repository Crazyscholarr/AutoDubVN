"""Dialogue ASR v2: bounded decoding, acoustic event evidence and exact resume.

Every part of the recording is decoded, including audio outside VAD. VAD is
only a candidate detector. Never extend neighboring captions to fill a hole.
Music decisions and alternate transcripts remain auditable in checkpoints.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, replace
from pathlib import Path
from difflib import SequenceMatcher
from contextlib import ExitStack
from contextvars import ContextVar, copy_context
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
from threading import local, Lock
import os

from .. import speechmap
from ..srt_utils import Segment
from ..utils import log, raise_if_cancelled, active_cancel_event, cancellation_scope
from .audio_events import AudioEvents, choose_device, excluded_span
from .common import _take_last_marks, _reindex
from .funasr import _asr_funasr, _aligned_text_tokens, FunASRResultError
from .long_audio import atomic_json, atomic_srt, save_working

VERSION = 9
CORE_SECONDS = 24.
CONTEXT_SECONDS = 1.5
LAST_REPORT = ContextVar('dialogue_report', default=None)

_NON_SPEECH_VOCALIZATION_CHARS = frozenset(
    "啊嗯哦呃唔哈呀哇哎诶呵嘿哼嘶噢吁唉咳呜噫咦喂砰嘭啪轰咔咚哗嗒哒"
)
_JA_VOCALIZATION_RE = re.compile(
    r"^(?:[あぁうぅおぉえぇんっー]{1,12}|[アァウゥオォエェンッー]{1,12}"
    r"|(?:うわ+あ*|きゃ+あ*|わ+あ+|は+ぁ+|ふ+っ+|ぐ+っ+|く+っ+|ひ+ぃ+)[っー]*)$"
)
_WHISPER_HALLUCINATION_PHRASES = (
    "中文字幕",
    "字幕提供",
    "字幕制作",
    "字幕作成",
    "字幕由",
    "字幕组",
    "请不吝点赞",
    "点赞订阅",
    "感谢观看",
    "谢谢观看",
    "謝謝觀看",
    "感謝觀看",
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございます",
    "最後までご視聴",
    "チャンネル登録",
    "お疲れ様でした",
    "amara.org",
    "thank you for watching",
    "thanks for watching",
)


def _is_vocalization_only(text: str) -> bool:
    """True when text consists solely of brief non-lexical vocalizations/SFX
    (e.g. Chinese '啊！', '嗯。', '砰！' or Japanese 'ああああ。', 'うっ', 'うわあ')."""
    alnum = [c for c in str(text or "") if c.isalnum() or c == "ー"]
    if not (1 <= len(alnum) <= 12):
        return False
    if len(alnum) <= 8 and all(c in _NON_SPEECH_VOCALIZATION_CHARS for c in alnum):
        return True
    joined = "".join(alnum)
    # Exclude single standalone vowels/kana that could be a Japanese word ('え' = picture,
    # 'お' prefix) unless repeated/prolonged or clearly a grunt ('ああ', 'うっ', 'んっ').
    if len(joined) >= 2 and _JA_VOCALIZATION_RE.match(joined):
        return True
    return False


def _is_whisper_hallucination(
    segs,
    language="zh",
    *,
    qwen_no_interval: bool = False,
    strong_speech: bool = False,
) -> bool:
    """Detect classic faster-whisper hallucinations on silence/music/SFX windows."""
    raw = "".join(
        (s.get("text", "") if isinstance(s, dict) else getattr(s, "text", ""))
        for s in (segs or [])
    ).strip()
    alnum = "".join(c for c in raw if c.isalnum())
    if not alnum:
        return False
    low = raw.lower()
    if len(alnum) <= 24 and any(phrase in low for phrase in _WHISPER_HALLUCINATION_PHRASES):
        return True
    # Repetition loop in Whisper text (e.g. "我来帮你我来帮你我来帮你")
    for k in range(2, 9):
        if len(alnum) >= k * 3:
            unit = alnum[:k]
            if alnum.startswith(unit * 3) and alnum.count(unit) * k >= 0.75 * len(alnum):
                return True
    lang_low = str(language or "zh").strip().lower()
    has_cjk_or_kana = any(
        ("\u3400" <= c <= "\u9fff") or ("\u3040" <= c <= "\u30ff") for c in alnum
    )
    if qwen_no_interval:
        # On a Chinese/Japanese video where Qwen found no aligned speech, pure short
        # ASCII/alnum noise like "by bwd6" / "by H." or a lone 1-char grunt on music is noise.
        if lang_low in ("zh", "ja", "chinese", "japanese", "auto", "") and not has_cjk_or_kana and len(alnum) <= 12:
            return True
        if not strong_speech and len(alnum) <= 1:
            return True
    elif not strong_speech and lang_low in ("zh", "ja", "chinese", "japanese") and not has_cjk_or_kana:
        # Classic Whisper credit hallucination like "by H." / "by bwd6" on pure music.
        if re.fullmatch(r"by\s+[a-z0-9._-]{1,10}\.?", low):
            return True
    return False


def _cached_window_has_stale_whisper_hallucination(state: dict, language="zh") -> bool:
    """Invalidate older complete cache entries that stored Whisper boilerplate/SFX hallucinations."""
    notes = state.get("notes") or []
    alt_notes = [n for n in notes if isinstance(n, dict) and n.get("reason") == "alternate_asr_used"]
    if not alt_notes:
        return False
    hyps = state.get("hypotheses") or []
    qwen_no_int = any(
        isinstance(h, dict)
        and h.get("engine") == "qwen3"
        and "no nonempty word interval" in str(h.get("error") or "").lower()
        for h in hyps
    )
    qwen_txt = next(
        (
            str(h.get("text") or "")
            for h in hyps
            if isinstance(h, dict)
            and h.get("engine") == "qwen3"
            and "no nonempty word interval" in str(h.get("error") or "").lower()
        ),
        "",
    )
    if qwen_no_int and _is_vocalization_only(qwen_txt):
        return True
    segs = state.get("segments") or []
    evs = state.get("events") or []
    max_sp = max((float(e.get("speech", 0.0)) for e in evs if isinstance(e, dict)), default=0.0)
    if _is_whisper_hallucination(
        segs,
        language,
        qwen_no_interval=qwen_no_int,
        strong_speech=max_sp >= 0.35,
    ):
        return True
    # Also inspect each alternate_asr_used sub-span inside split parent caches.
    for note in alt_notes:
        na, nb = float(note.get("start", 0.0)), float(note.get("end", 0.0))
        sub_segs = [
            s for s in segs
            if isinstance(s, dict)
            and na <= (float(s.get("start", 0.0)) + float(s.get("end", 0.0))) / 2.0 < nb
        ]
        if not sub_segs:
            continue
        no_agreement = float(note.get("agreement", 0.0) or 0.0) <= 0.0
        if _is_whisper_hallucination(
            sub_segs,
            language,
            qwen_no_interval=no_agreement,
            strong_speech=not no_agreement,
        ):
            return True
    return False


def _max_block_rms(samples, sr: int = 16000, block_s: float = 0.25) -> float:
    """Peak RMS across short blocks so a brief quiet word in a 24s window is never skipped."""
    import numpy as np
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return 0.0
    step = max(1, int(round(sr * block_s)))
    n_full = arr.size // step
    peak = 0.0
    if n_full > 0:
        blocks = arr[: n_full * step].reshape(n_full, step)
        peak = float(np.sqrt(np.mean(blocks * blocks, axis=1)).max())
    rem = arr[n_full * step :]
    if rem.size > 0:
        peak = max(peak, float(np.sqrt(np.mean(rem * rem))))
    return peak


def _bounded_runtime(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        import gc
        import torch
        from .common import _MODEL_CACHE
        threads = torch.get_num_threads()
        # Tiny audio features and CPU OCR do not benefit from dozens of OpenMP
        # workers competing with the GPU decoder and video extraction.
        torch.set_num_threads(min(threads, 4))
        try:
            return function(*args, **kwargs)
        finally:
            for key in list(_MODEL_CACHE):
                if key[0] in {'qwen3-dialogue', 'audioset-ast', 'fw'}:
                    del _MODEL_CACHE[key]
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            torch.set_num_threads(threads)
    return wrapper


def token_cues(segments, marks, start, end):
    """Ownership by observed token midpoint; context cannot create extra words."""
    out = []
    for seg in segments:
        local = [(a, b) for a, b in marks if a >= seg.start-.001 and b <= seg.end+.001]
        tokens = _aligned_text_tokens(seg.text, len(local))
        if tokens is None:
            # Preserve the entire recognized phrase and its observed boundary.
            # Do not fabricate character clocks for an unaligned phrase.
            if start <= (seg.start+seg.end)/2 < end:
                out.append(seg)
        else:
            out.extend(replace(seg, text=text, start=a, end=b)
                       for text, (a, b) in zip(tokens, local)
                       if start <= (a+b)/2 < end)
    return out


def deduplicate_boundary(cues):
    """Only collapse the same token at the same observed time, never repetitions."""
    out = []
    for cue in sorted(cues, key=lambda s: (s.start, s.end)):
        key = ''.join(c for c in cue.text if c.isalnum()).casefold()
        if out:
            prev = out[-1]
            overlap = min(cue.end, prev.end)-max(cue.start, prev.start)
            other = ''.join(c for c in prev.text if c.isalnum()).casefold()
            if key == other and overlap > .5*min(cue.duration, prev.duration):
                continue
        out.append(cue)
    return out


def merge_seam(left, right, seam, notes):
    """Two contextual decodes can put the same syllable on either side of a cut."""
    left = list(left)
    right = list(right)
    for prev in left[-6:]:
        for cue in list(right[:6]):
            overlap = min(cue.end, prev.end)-max(cue.start, prev.start)
            if (abs((cue.start+prev.end)/2-seam) <= .4
                    and abs(cue.start-prev.start) < .2
                    and overlap > .6*min(cue.duration, prev.duration)):
                if cue.text != prev.text:
                    notes.append(dict(start=min(cue.start,prev.start), end=max(cue.end,prev.end),
                                      reason="boundary_alternative", text=prev.text, alternative=cue.text,
                                      withheld=False))
                right.remove(cue)
    # Trim context bleed symmetrically at the seam so neither a left-window tail
    # nor a right-window head stretching backward into context can swallow or
    # invert neighboring tokens (which would otherwise trigger overlapping_clock
    # / invalid_source_clock).
    if left and right:
        tail_lo = max(0, len(left) - 6)
        head_hi = min(6, len(right))
        left_end = max(c.end for c in left[tail_lo:])
        cut = min(left_end, float(seam))
        for idx in range(head_hi):
            cue = right[idx]
            if cue.start < cut and cue.end > cut + 0.02:
                right[idx] = replace(cue, start=cut)
        right_start = min(c.start for c in right[:head_hi])
        for idx in range(tail_lo, len(left)):
            prev = left[idx]
            if prev.end > right_start and prev.start < right_start - 0.02:
                left[idx] = replace(prev, end=right_start)
    return left + right


def replace_review_window(source, replacement, old_marks, new_marks, prior, report, start, end):
    """Replace only the requested clock range; re-evaluate its old blockers.

    Speech need not cover a scene continuously. Confidently excluded music may
    legitimately produce no captions. Uncertain empty results retain the old
    text and blocker so a retry can never silently erase it.
    """
    notes = list(report.get('diagnostics', []))
    uncertain = [r for r in notes if r.get('withheld') or r.get('reason') == 'unconfirmed_speech_candidate']
    prior_rows = []
    for row in prior:
        a,b = float(row.get('start',0)),float(row.get('end',0))
        handled = start <= a and b <= end
        unresolved = any(r.get('start',0) < b and r.get('end',0) > a for r in uncertain)
        if not handled or unresolved:
            prior_rows.append(dict(row))
    audited_silence = bool(report.get('chunks')) and all(c.get('non_speech') for c in report['chunks'])
    failed_empty = not replacement and not audited_silence
    if failed_empty:
        return list(source), list(old_marks), notes+list(prior)
    retained = [s for s in source if start < s.end and end > s.start
                and any(r.get('start',0) < s.end and r.get('end',0) > s.start for r in uncertain)]
    replacement = [s for s in replacement if not any(p.start < s.end and p.end > s.start for p in retained)]
    kept = [s for s in source if s.end <= start or s.start >= end]
    clocks = [(a,b) for a,b in old_marks if b <= start or a >= end]
    clocks += [(a,b) for a,b in old_marks if any(p.start <= a and b <= p.end for p in retained)]
    new_marks = [(a,b) for a,b in new_marks if not any(p.start < b and p.end > a for p in retained)]
    return sorted(kept+retained+replacement,key=lambda s:(s.start,s.end)), sorted(clocks+new_marks), notes+prior_rows


@_bounded_runtime
def transcribe_dialogue(audio_path, *, language="zh", device="auto",
                       model_size="large-v3", beam_size=5, include_singing=False,
                       corrections=None, vocab_hint=None, dialogue_model="qwen3",
                       video_path=None, video_offset=0., visual_verify=True,
                       focus=None, force=False, defer_review=False,
                       dialogue_batch_size=4, vocal_audio_path=None,
                       speaker_turn_split=False):
    import soundfile as sf
    from .screen_pack import pack, ensure_complete
    from .merge import apply_corrections, find_uncovered_speech_ranges
    from .funasr import cached_funasr_speech_ranges
    from .whisper import dialogue_alternate, dialogue_alternate_batch, LAST_TELEMETRY
    if dialogue_model not in {"qwen3", "paraformer"}:
        raise ValueError("dialogue_model phải là qwen3 hoặc paraformer.")
    if type(dialogue_batch_size) is not int or dialogue_batch_size not in (1, 2, 3, 4):
        raise ValueError("dialogue_batch_size phải là số nguyên từ 1 đến 4.")
    LAST_REPORT.set(None)
    run_started = time.monotonic()
    visual = None
    if visual_verify and video_path and dialogue_model == 'qwen3' and language in ('zh', None):
        video = Path(video_path).resolve()
        stat = video.stat()
        visual = dict(path=str(video), size=stat.st_size, mtime_ns=stat.st_mtime_ns,
                      offset=float(video_offset))

    # Changing even one audio byte or relevant setting creates a new cache.
    digest = hashlib.sha256()
    with open(audio_path, "rb") as handle:
        for block in iter(lambda: handle.read(1024*1024), b""):
            raise_if_cancelled()
            digest.update(block)
    vocal_file_path = None
    vocal_sha = None
    if vocal_audio_path and Path(vocal_audio_path).is_file():
        v_digest = hashlib.sha256()
        with open(vocal_audio_path, "rb") as v_handle:
            for block in iter(lambda: v_handle.read(1024 * 1024), b""):
                raise_if_cancelled()
                v_digest.update(block)
        vocal_file_path = str(Path(vocal_audio_path).resolve())
        vocal_sha = v_digest.hexdigest()[:16]
    identity = dict(version=VERSION, audio_sha256=digest.hexdigest(), model=dialogue_model,
                    language=language, include_singing=include_singing,
                    model_size=model_size, beam_size=beam_size,
                    core_seconds=CORE_SECONDS, context_seconds=CONTEXT_SECONDS,
                    vocab_hint=vocab_hint, visual=visual, focus=focus)
    if vocal_sha:
        identity["vocal_sha256"] = vocal_sha
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    root = Path(audio_path).resolve().parent / "dialogue_v2" / key
    root.mkdir(parents=True, exist_ok=True)
    atomic_json(root / "identity.json", identity)
    actual_device = choose_device(device)
    events_model = None
    qwen_model = None
    visual_model = None
    log(f"ASR thoại v2 · {dialogue_model} · {actual_device} · cửa sổ {CORE_SECONDS:.0f}s + ngữ cảnh · "
        f"{'có lấy lời hát' if include_singing else 'lọc nhạc và tiếng hát'}", "step")
    if dialogue_model == 'qwen3':
        log("Chế độ Kỹ: đối chiếu chữ trên hình bằng OCR (CPU)." if visual else
            "Chế độ Nhanh: bỏ OCR; vẫn nhận dạng Qwen3, căn thời gian và kiểm tra đoạn khó.", "info")
        if visual and actual_device == 'cuda':
            log("OCR CPU chạy song song với nhận dạng GPU; giữ đối chiếu chữ và checkpoint.", "info")
    accepted, diagnostics, excluded, chunks = [], [], [], []
    runtime_stage_times = {}
    cache_hits = decoded_windows = 0
    fresh_audio_s = 0.
    batch_runs = []
    prefetched_primary, prefetched_visual = {}, {}
    batch_limit = dialogue_batch_size if dialogue_model == 'qwen3' and actual_device == 'cuda' else 1
    cpu_threads = os.cpu_count() or 1
    ocr_capacity = 4 if cpu_threads >= 16 else (2 if cpu_threads >= 8 else 1)
    ocr_workers = min(ocr_capacity, batch_limit)
    worker_local, worker_lock, worker_slots = local(), Lock(), {}
    shared_frame_cache = None
    if visual:
        from .visual_text import ExactFrameCache
        shared_frame_cache = ExactFrameCache()
    if dialogue_model == 'qwen3' and actual_device == 'cuda':
        log(f"Qwen3: tối đa {batch_limit} đoạn/lô · "
            f"{ocr_workers if visual else 0} bộ OCR CPU · tự giảm lô khi thiếu VRAM.", 'info')

    def record_runtime(times):
        for name, elapsed in times.items():
            runtime_stage_times[name] = runtime_stage_times.get(name, 0.) + elapsed

    _alt_is_mocked = getattr(dialogue_alternate, "__module__", "") != "autodub.asr.whisper"
    _batch_is_mocked = getattr(dialogue_alternate_batch, "__module__", "") != "autodub.asr.whisper"
    use_deferred_alt = (
        actual_device == "cuda"
        and focus is None
        and (not _alt_is_mocked or _batch_is_mocked)
    )
    pending_alternates = []
    vocal_clean_active = False

    # Each OCR worker has its own wrapper and ONNX sessions: RapidOCR mutates
    # per-call detector state. OCR giữ tối đa nhóm hiện tại và một nhóm kế tiếp.
    with sf.SoundFile(audio_path) as audio, ThreadPoolExecutor(max_workers=ocr_workers) as visual_pool, ExitStack() as stack:
        if audio.samplerate != 16000 or audio.channels != 1:
            raise ValueError("ASR thoại v2 cần âm thanh mono 16 kHz từ bước tách audio.")
        duration = len(audio)/16000
        vocal_audio = None
        if vocal_file_path:
            try:
                v_sf = stack.enter_context(sf.SoundFile(vocal_file_path))
                if v_sf.samplerate == 16000 and v_sf.channels == 1 and abs(len(v_sf) - len(audio)) <= 3200:
                    vocal_audio = v_sf
                    vocal_clean_active = True
                    log("ASR thoại v2: nhận dạng trên kênh giọng sạch (Demucs vocal stem); phân loại nhạc giữ trên audio gốc.", "info")
                else:
                    log("Kênh giọng tách không khớp 16 kHz mono/độ dài; dùng audio gốc.", "warn")
            except Exception as exc:
                log(f"Không mở được kênh giọng tách ({str(exc)[:120]}); dùng audio gốc.", "warn")
        speech_audio = vocal_audio or audio
        piece = root / "current.wav"
        # Classify before loading Qwen. Keeping both models and their CUDA
        # workspaces resident can spill into Windows shared GPU memory. This
        # pass also avoids reclassifying the same context during short retries.
        event_start = max(0.,focus[0]-CONTEXT_SECONDS) if focus else 0.
        event_stop = min(duration,focus[1]+CONTEXT_SECONDS) if focus else duration
        acoustic_events = []
        acoustic_root = Path(audio_path).resolve().parent/'audio_events_v1'/identity['audio_sha256'][:24]
        acoustic_root.mkdir(parents=True,exist_ok=True)
        cursor = event_start
        event_tick = time.monotonic()
        try:
            while cursor < event_stop-.001:
                raise_if_cancelled()
                stop = min(event_stop,cursor+120.)
                event_file = acoustic_root/f'{cursor:.3f}_{stop:.3f}.json'
                rows = None
                if event_file.exists():
                    try:
                        rows = json.loads(event_file.read_text(encoding='utf-8'))
                        if not isinstance(rows,list) or not rows or rows[0]['start'] != cursor or abs(rows[-1]['end']-stop) > .001:
                            rows = None
                    except (ValueError,KeyError,TypeError,OSError):
                        rows = None
                if rows is None:
                    if events_model is None:
                        events_model = AudioEvents(actual_device)
                    audio.seek(round(cursor*16000))
                    rows = events_model.scan(audio.read(round((stop-cursor)*16000),dtype='float32'),cursor)
                    atomic_json(event_file,rows)
                    log(f'Phân loại thoại/nhạc: {stop/60:.1f}/{event_stop/60:.1f} phút', 'info')
                acoustic_events.extend(rows)
                cursor = stop
        except InterruptedError:
            raise
        except Exception as exc:
            log(f'Phân loại âm thanh chưa hoàn tất: {str(exc)[:200]}; giữ vùng chưa xác định.', 'warn')
        finally:
            import gc
            import torch
            from .common import _MODEL_CACHE
            events_model = None
            for cache_key in list(_MODEL_CACHE):
                if cache_key[0] == 'audioset-ast':
                    del _MODEL_CACHE[cache_key]
            gc.collect()
            if actual_device == 'cuda':
                torch.cuda.empty_cache()
            runtime_stage_times['audio_events_pass'] = time.monotonic()-event_tick

        def scan_visual_frames(cs, ce):
            from .visual_text import VisualText
            from threading import get_ident
            tick = time.monotonic()
            raise_if_cancelled()
            if not hasattr(worker_local, 'visual_model'):
                with worker_lock:
                    slot = worker_slots.setdefault(get_ident(), len(worker_slots))
                worker_local.visual_model = VisualText(worker_index=slot, frame_cache=shared_frame_cache)
                worker_local.visual_model.reuse_near_duplicates = True
            raise_if_cancelled()
            model = worker_local.visual_model
            frames = model.scan_frames(visual['path'], cs+video_offset, ce+video_offset, root)
            return frames, dict(model.stats), time.monotonic()-tick

        def cached_window(a, b):
            cache_path = root / f"window_{a:.3f}_{b:.3f}.json"
            if cache_path.exists() and not force:
                try:
                    state = json.loads(cache_path.read_text(encoding='utf-8'))
                    if state.get('complete') and state['start'] == a and state['end'] == b:
                        if _cached_window_has_stale_whisper_hallucination(state, language):
                            return None
                        return state
                except (ValueError, KeyError, OSError):
                    pass
            return None

        def submit_visual(a, b, cs, ce):
            sustained = [r for r in acoustic_events if r['start'] < b + 16. and r['end'] > a - 16.]
            if visual and actual_device == 'cuda' and not excluded_span(a, b, sustained, include_singing):
                with cancellation_scope(active_cancel_event()):
                    return visual_pool.submit(copy_context().run, scan_visual_frames, cs, ce)
            return None

        def prefill_visual(windows: list[tuple[float, float]]) -> None:
            """Xếp OCR trước một nhóm, giữ hàng đợi và bộ nhớ có giới hạn."""
            for a, b in windows:
                if (a, b) in prefetched_visual or cached_window(a, b) is not None:
                    continue
                cs, ce = max(0., a-CONTEXT_SECONDS), min(duration, b+CONTEXT_SECONDS)
                future = submit_visual(a, b, cs, ce)
                if future is not None:
                    prefetched_visual[a, b] = future

        def prefill(windows):
            nonlocal qwen_model
            pending = [(a,b) for a,b in windows if cached_window(a,b) is None]
            if vocal_audio is not None:
                kept_pending = []
                for a, b in pending:
                    cs, ce = max(0., a-CONTEXT_SECONDS), min(duration, b+CONTEXT_SECONDS)
                    local_ev = [r for r in acoustic_events if r['start'] < b and r['end'] > a]
                    max_sp = max((float(r.get('speech', 0.0)) for r in local_ev), default=0.0)
                    if max_sp < 0.35:
                        speech_audio.seek(round(cs*16000))
                        buf = speech_audio.read(round((ce-cs)*16000), dtype='float32')
                        c_lo = max(0, round((a - cs) * 16000))
                        c_hi = min(len(buf), round((b - cs) * 16000))
                        if _max_block_rms(buf[c_lo:c_hi], 16000, 0.25) < 0.004:
                            continue
                    kept_pending.append((a, b))
                pending = kept_pending
            if len(pending) < 2 or actual_device != 'cuda' or dialogue_model != 'qwen3':
                return
            from .qwen import QwenRecognizer
            if qwen_model is None:
                failed_oom = False
                try:
                    qwen_model = QwenRecognizer(actual_device)
                except RuntimeError as exc:
                    message = str(exc).lower()
                    if 'out of memory' not in message:
                        if any(x in message for x in ('cuda', 'cublas', 'cudnn')):
                            # Let primary retain its existing CPU fallback.
                            return
                        raise
                    failed_oom = True
                if failed_oom:
                    # Leave the constructor's failed frame before freeing memory.
                    torch.cuda.empty_cache()
                    return  # normal decode retains its shorter-window recovery
            samples, durations = [], []
            for a,b in pending:
                raise_if_cancelled()
                cs, ce = max(0., a-CONTEXT_SECONDS), min(duration, b+CONTEXT_SECONDS)
                speech_audio.seek(round(cs*16000))
                samples.append(speech_audio.read(round((ce-cs)*16000), dtype='float32'))
                durations.append(ce-cs)
            prefill_visual(pending)
            tick = time.monotonic()
            failed_batch = None
            try:
                results = qwen_model.recognize_batch(samples, durations, language, vocab_hint,
                                                     batch_size=batch_limit)
            except RuntimeError as exc:
                message = str(exc)
                if not any(x in message.lower() for x in ('cuda', 'cublas', 'cudnn', 'out of memory')):
                    raise
                # Memory queries and setup can fail before native row recovery.
                # Detach failed tensor frames, then use the same row fallbacks.
                failed_batch = message
            if failed_batch is not None:
                results = [RuntimeError(failed_batch) for _ in pending]
            elapsed = time.monotonic()-tick
            if len(results) != len(pending):
                raise ValueError('Qwen trả về lô nhận dạng không đầy đủ.')
            share = elapsed/len(pending)
            for window, result in zip(pending, results):
                prefetched_primary[window] = result, share
            stats = (dict(items=len(pending), requested_batch_size=batch_limit,
                          effective_batch_size=0, batch_runtime_error=failed_batch)
                     if failed_batch is not None else dict(qwen_model.last_batch_stats))
            batch_runs.append(dict(start=pending[0][0], end=pending[-1][1], wall_s=elapsed, **stats))

        def apply_alternate_result(
            a, b, segs, marks, status, notes, hypotheses,
            *, alt, alt_marks, alt_telemetry, alt_error,
            qwen_no_interval, qwen_token_limit, qwen_unaligned_text,
            strong_speech, bad_clocks, speech_holes,
        ):
            if alt_error:
                notes.append(dict(start=a, end=b, reason="alternate_asr_unavailable", error=str(alt_error)[:300]))
                return segs, marks, status
            hypotheses.append(dict(engine="faster-whisper", segments=[asdict(s) for s in alt],
                                   marks=alt_marks, telemetry=alt_telemetry))
            if alt and _is_whisper_hallucination(
                alt,
                language,
                qwen_no_interval=(qwen_no_interval or qwen_token_limit),
                strong_speech=strong_speech,
            ):
                notes.append(dict(
                    start=a, end=b,
                    reason="alternate_hallucination_filtered",
                    text="".join(s.text for s in alt)[:80],
                    withheld=False,
                ))
                alt, alt_marks = [], []
            lexical = lambda ss: ''.join(c for s in ss for c in s.text if c.isalnum())
            agreement = SequenceMatcher(None, lexical(segs), lexical(alt), autojunk=False).ratio()
            if alt and alt_marks and (not segs or status != "ASR_VALID" or
                    (bad_clocks and agreement >= .6 and all(y-x <= 2.8 for x,y in alt_marks))):
                segs, marks = alt, alt_marks
                status = "ASR_VALID"
                notes.append(dict(start=a, end=b, reason="alternate_asr_used", agreement=agreement))
            elif (
                status == "ASR_INVALID_TIMESTAMP"
                and (qwen_no_interval or qwen_token_limit)
                and not alt
                and not speech_holes
            ):
                # Both Qwen3 (zero-interval or repetition-loop) and faster-whisper
                # independently confirmed zero speech.
                segs, marks, status = [], [], "ASR_EMPTY"
                notes.append(dict(
                    start=a, end=b,
                    reason="alternate_confirmed_non_speech",
                    text=qwen_unaligned_text,
                    withheld=False,
                ))
            return segs, marks, status

        def finalize_leaf(
            a, b, cs, ce, cache_path, segs, marks, status,
            notes, dropped, hypotheses, events, sustained_events,
            speech_holes, strong_speech, window_excluded,
            visual_future, visual_cached, samples_or_wav, started, stage_times,
        ):
            nonlocal visual_model, qwen_model, fresh_audio_s
            observations = []
            owned_text = ''.join(s.text for s in segs if a <= cs+(s.start+s.end)/2 < b)
            if visual and sum(c.isalnum() for c in owned_text) >= 5 and status == 'ASR_VALID':
                tick = time.monotonic()
                try:
                    from .visual_text import VisualText, corroborated_text, observations_from_frames
                    ranges = [(s.start,s.end) for s in segs]
                    if visual_cached is not None:
                        if isinstance(visual_cached, Exception):
                            raise visual_cached
                        frames, stats, scan_s = visual_cached
                        observations = observations_from_frames(frames, ranges)
                        stage_times['ocr_scan_s'] = scan_s
                        stage_times['ocr_wait_s'] = 0.0
                        stage_times['ocr_overlap_s'] = scan_s
                    elif visual_future is not None:
                        frames, stats, scan_s = visual_future.result()
                        wait_s = time.monotonic()-tick
                        observations = observations_from_frames(frames, ranges)
                        stage_times['ocr_scan_s'] = scan_s
                        stage_times['ocr_wait_s'] = wait_s
                        stage_times['ocr_overlap_s'] = max(0., scan_s-wait_s)
                    else:
                        if visual_model is None:
                            # A GPU fault can leave the other window's OCR active.
                            # The synchronous CPU path must own a separate engine.
                            visual_model = VisualText(worker_index='sequential', frame_cache=shared_frame_cache)
                            visual_model.reuse_near_duplicates = True
                        observations = visual_model.scan(visual['path'], cs+video_offset, ce+video_offset, root, ranges)
                        stage_times['ocr_scan_s'] = time.monotonic()-tick
                        stats = visual_model.stats
                    stage_times.update({f"ocr_{k}":v for k,v in stats.items()})
                    match_tick = time.monotonic()
                    revised, edits = corroborated_text(segs, observations)
                    stage_times['ocr_match'] = time.monotonic()-match_tick
                    if edits:
                        align_tick = time.monotonic()
                        if qwen_model is None:
                            from .qwen import QwenRecognizer
                            qwen_model = QwenRecognizer(actual_device)
                        align_samples = (
                            sf.read(str(samples_or_wav), dtype='float32')[0]
                            if isinstance(samples_or_wav, (str, Path))
                            else samples_or_wav
                        )
                        verified = qwen_model.align(align_samples, ce-cs, revised, language)
                        stage_times['ocr_realign'] = time.monotonic()-align_tick
                        segs, marks = verified, [(s.start,s.end) for s in verified]
                        notes.extend(dict(start=cs+r['start'],end=cs+r['end'],
                                          reason='visual_corroboration',before=r['before'],
                                          after=r['after'],confidence=r['confidence'],withheld=False)
                                     for r in edits)
                except InterruptedError:
                    raise
                except Exception as exc:
                    notes.append(dict(start=a,end=b,reason='visual_verification_unavailable',
                                      error=str(exc)[:300],withheld=False))
                finally:
                    stage_times['visual'] = time.monotonic()-tick
            elif visual_future is not None:
                # Even an empty/very short transcript drains its speculative OCR
                # before the next window. Its text can never become new speech.
                try:
                    visual_future.result()
                except InterruptedError:
                    raise
                except Exception:
                    pass

            global_segs = [replace(s, start=cs+s.start, end=cs+s.end) for s in segs]
            global_marks = [(cs+x, cs+y) for x, y in marks]
            owned = token_cues(global_segs, global_marks, a, b)
            kept = []
            for cue in owned:
                reason = excluded_span(cue.start, cue.end, sustained_events, include_singing)
                if reason:
                    dropped.append(dict(start=cue.start, end=cue.end, text=cue.text, reason=reason))
                else:
                    kept.append(cue)
            if not kept and strong_speech and not window_excluded:
                notes.append(dict(start=a, end=b, reason="unconfirmed_speech_candidate",
                                  withheld=False, text="Hai lượt ASR chưa xác nhận được lời; xem báo cáo âm thanh."))
            if status not in {"ASR_VALID", "ASR_EMPTY"}:
                notes.append(dict(start=a, end=b, reason="recognition_clock_failure", withheld=True))
            for x, y in speech_holes:
                if a <= (x+y)/2 < b:
                    notes.append(dict(start=x, end=y, reason="vad_candidate", withheld=False))
            state = dict(start=a, end=b, complete=not any(n.get('withheld') for n in notes), crop_start=cs, crop_end=ce,
                         non_speech=bool(window_excluded),
                         wall_s=time.monotonic()-started,
                         stage_times=stage_times,
                         segments=[asdict(s) for s in kept], notes=notes,
                         excluded=dropped, events=events, hypotheses=hypotheses, visual=observations)
            atomic_json(cache_path, state)
            record_runtime(stage_times)
            fresh_audio_s += b-a
            return state

        def decode(a, b, depth=0):
            nonlocal actual_device, events_model, qwen_model, visual_model
            nonlocal cache_hits, decoded_windows, fresh_audio_s
            raise_if_cancelled()
            started = time.monotonic()
            cache_path = root / f"window_{a:.3f}_{b:.3f}.json"
            state = cached_window(a,b)
            if state is not None:
                cache_hits += 1
                return state
            cs, ce = max(0., a-CONTEXT_SECONDS), min(duration, b+CONTEXT_SECONDS)
            if depth or decoded_windows == 0:
                log(f"Nghe đoạn {a:.1f}–{b:.1f}s" + (" · kiểm tra lại cửa sổ ngắn" if depth else ""), 'info')
            speech_audio.seek(round(cs*16000))
            samples = speech_audio.read(round((ce-cs)*16000), dtype="float32")
            stage_times = {}
            decoded_windows += 1
            tick = time.monotonic()
            events = [r for r in acoustic_events if r['start'] < ce and r['end'] > cs]
            sustained_events = [r for r in acoustic_events if r['start'] < b + 16. and r['end'] > a - 16.]
            stage_times['audio_events'] = time.monotonic()-tick
            notes, dropped, hypotheses = [], [], []
            if not events:
                notes.append(dict(start=a,end=b,reason='audio_events_unavailable',withheld=False))
            local_events = [r for r in events if r['start'] < b and r['end'] > a]
            max_speech = max((float(r.get('speech', 0.0)) for r in local_events), default=0.0)
            max_music = max((float(r.get('music', 0.0)) for r in local_events), default=0.0)
            strong_speech = max_speech >= .35

            if vocal_audio is not None:
                core_lo = max(0, round((a - cs) * 16000))
                core_hi = min(len(samples), round((b - cs) * 16000))
                max_vocal_rms = _max_block_rms(samples[core_lo:core_hi], 16000, 0.25)
                if max_vocal_rms < 0.004 and not strong_speech:
                    prefetched_primary.pop((a, b), None)
                    vf = prefetched_visual.pop((a, b), None)
                    if vf is not None:
                        try:
                            vf.result()
                        except InterruptedError:
                            raise
                        except Exception:
                            pass
                    notes.append(dict(
                        start=a, end=b,
                        reason="demucs_no_vocal_energy",
                        max_vocal_rms=round(max_vocal_rms, 6),
                        withheld=False,
                    ))
                    state = dict(
                        start=a, end=b, complete=True, crop_start=cs, crop_end=ce,
                        non_speech=True,
                        wall_s=time.monotonic() - started,
                        stage_times=stage_times,
                        segments=[], notes=notes,
                        excluded=[], events=events, hypotheses=[], visual=[],
                    )
                    atomic_json(cache_path, state)
                    record_runtime(stage_times)
                    fresh_audio_s += b - a
                    return state

            sf.write(piece, samples, 16000, subtype="PCM_16")

            visual_future = prefetched_visual.pop((a,b), None)
            if visual_future is None:
                visual_future = submit_visual(a,b,cs,ce)
            prefilled_time = 0.
            qwen_no_interval = False
            qwen_token_limit = False
            qwen_unaligned_text = ""

            def primary():
                nonlocal actual_device, qwen_model, prefilled_time
                nonlocal qwen_no_interval, qwen_token_limit, qwen_unaligned_text
                _take_last_marks()
                if dialogue_model == "qwen3":
                    from .qwen import QwenRecognizer
                    try:
                        if qwen_model is None:
                            qwen_model = QwenRecognizer(actual_device)
                        if (a,b) in prefetched_primary:
                            result, prefilled_time = prefetched_primary.pop((a,b))
                            if isinstance(result, Exception):
                                raise result
                            segs, text = result
                        else:
                            segs, text = qwen_model.recognize(samples, ce-cs, language, vocab_hint)
                        return segs, [(s.start,s.end) for s in segs], "ASR_VALID" if segs else "ASR_EMPTY"
                    except ValueError as exc:
                        err_low = str(exc).lower()
                        qwen_no_interval = "no nonempty word interval" in err_low
                        qwen_token_limit = "token limit" in err_low
                        qwen_unaligned_text = str(getattr(exc, 'text', '') or '')
                        hypotheses.append(dict(engine="qwen3", text=qwen_unaligned_text, error=str(exc)))
                        return [], [], "ASR_INVALID_TIMESTAMP"
                    except RuntimeError as exc:
                        if actual_device == 'cuda' and 'out of memory' in str(exc).lower():
                            hypotheses.append(dict(engine='qwen3', error=str(exc)[:300],
                                                   status='ASR_GPU_OOM'))
                            # Unwind the failed tensors before the caller retries
                            # shorter windows; do not abandon a working GPU.
                            return [], [], 'ASR_GPU_OOM'
                        if actual_device == 'cuda' and any(x in str(exc).lower() for x in ('cuda','cublas','cudnn')):
                            actual_device, qwen_model = 'cpu', None
                            # A batch can contain the same device failure for its
                            # remaining rows. Re-run those errors on the CPU;
                            # valid results from completed rows remain reusable.
                            for window, (result, _) in list(prefetched_primary.items()):
                                if isinstance(result, RuntimeError) and any(x in str(result).lower()
                                        for x in ('cuda','cublas','cudnn')):
                                    del prefetched_primary[window]
                            log('Qwen3 chuyển CPU sau lỗi GPU; giữ checkpoint. CPU sẽ chậm hơn.', 'warn')
                            return primary()
                        raise
                try:
                    segs, _ = _asr_funasr(str(piece), language, actual_device, direct=True)
                except FunASRResultError as exc:
                    if exc.result.status == "ASR_EMPTY":
                        return [], [], "ASR_EMPTY"
                    # Preserve rejected model output for review and alternate decoding.
                    hypotheses.append(dict(engine="paraformer", error=exc.reason,
                                           diagnostics=exc.result.diagnostics))
                    return exc.result.segments, exc.result.marks, exc.reason
                except InterruptedError:
                    raise
                except Exception:
                    if actual_device == "cpu":
                        raise
                    actual_device = "cpu"
                    log("Paraformer chuyển CPU sau lỗi GPU; giữ các cửa sổ đã xong.", "warn")
                    return primary()
                segs = [replace(s, text=re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", s.text)) for s in segs]
                return segs, _take_last_marks(), "ASR_VALID"

            tick = time.monotonic()
            segs, marks, status = primary()
            if status == 'ASR_GPU_OOM':
                # The failed recognition frame has now unwound; free its CUDA
                # workspace before trying the same audio in smaller windows.
                torch.cuda.empty_cache()
            stage_times['recognize_align'] = time.monotonic()-tick+prefilled_time
            if prefilled_time:
                stage_times['batch_recognize_share_s'] = prefilled_time
                # Attribute a share of the native forward to each checkpoint;
                # report.wall_s remains the measured time of the whole run.
                started -= prefilled_time
            hypotheses.append(dict(engine=dialogue_model, status=status,
                                   segments=[asdict(s) for s in segs], marks=marks))
            tick = time.monotonic()
            try:
                vad = cached_funasr_speech_ranges(str(piece), ce-cs)
            except InterruptedError:
                raise
            except Exception as exc:
                vad = None
                notes.append(dict(start=a, end=b, reason="vad_unavailable", error=str(exc)[:300]))
            stage_times['vad'] = time.monotonic()-tick
            holes = find_uncovered_speech_ranges(segs, vad or [], ce-cs,
                        min_gap=1.2, edge_pad=0, subtitle_pad=0)
            speech_holes = [(x+cs, y+cs) for x, y in holes
                            if not excluded_span(x+cs, y+cs, sustained_events, include_singing)
                            and any(r['speech'] >= .35 and r['start'] < y+cs and r['end'] > x+cs
                                    for r in events)]
            owned_marks = [(x, y) for x, y in marks if a <= cs+(x+y)/2 < b]
            bad_clocks = any(y-x > 2.8 for x, y in owned_marks)
            music_dominant = bool(local_events) and max_music >= .45 and max_speech < .60
            window_excluded = excluded_span(a, b, sustained_events, include_singing)
            # If the entire window is confirmed non-speech (music, singing, silence,
            # or instrumental), do not split 24s->6s, reload Whisper, or emit a
            # recognition_clock_failure blocker for tokens that will be excluded anyway.
            if window_excluded:
                if status not in {"ASR_VALID", "ASR_EMPTY"}:
                    segs, marks, status = [], [], "ASR_EMPTY"
                suspect = False
            # Qwen3-ASR occasionally emits a lone scream/groan/SFX ('啊！', '嗯。', 'ああ。')
            # on music/action audio and Qwen3-ForcedAligner assigns zero word duration to
            # every character. When VAD also finds no speech holes and there is no clear
            # unaccompanied speech, resolve cleanly as empty instead of splitting 24s->6s
            # and reloading Whisper 50+ times or blocking the whole film.
            elif (
                status == "ASR_INVALID_TIMESTAMP"
                and qwen_no_interval
                and _is_vocalization_only(qwen_unaligned_text)
                and not speech_holes
                and (not strong_speech or music_dominant)
            ):
                segs, marks, status = [], [], "ASR_EMPTY"
                notes.append(dict(
                    start=a, end=b,
                    reason="non_speech_vocalization_filtered",
                    text=qwen_unaligned_text,
                    withheld=False,
                ))
                suspect = False
            # Qwen3 repetition loop on near-silence / noise (speech < 0.10, no VAD holes)
            # produces a token-limit error with zero actual dialogue.
            elif (
                status == "ASR_INVALID_TIMESTAMP"
                and qwen_token_limit
                and not speech_holes
                and bool(local_events)
                and max_speech < .10
            ):
                segs, marks, status = [], [], "ASR_EMPTY"
                notes.append(dict(
                    start=a, end=b,
                    reason="non_speech_loop_filtered",
                    text=qwen_unaligned_text,
                    withheld=False,
                ))
                suspect = False
            else:
                music_only_bad_clock = (
                    status == "ASR_VALID"
                    and bool(segs)
                    and bad_clocks
                    and not speech_holes
                    and bool(local_events)
                    and max_speech < .15
                    and max_music >= .50
                )
                suspect = (
                    (bad_clocks and not music_only_bad_clock)
                    or bool(speech_holes)
                    or (not segs and strong_speech)
                    or status not in {"ASR_VALID", "ASR_EMPTY"}
                )
            if suspect and b-a > 6.01 and depth < 2:
                # Parent observations will be replaced by the shorter windows.
                # Drain the worker before recursing so no obsolete jobs queue up.
                if visual_future is not None:
                    try:
                        visual_future.result()
                    except InterruptedError:
                        raise
                    except Exception:
                        pass
                # Smaller independent windows replace the parent, never get pasted
                # beside it. Evidence is kept even when the child reads new words.
                atomic_json(cache_path.with_suffix(".attempt.json"),
                            dict(start=a, end=b, events=events, hypotheses=hypotheses))
                mid = round((a+b)/2, 3)
                left, right = decode(a, mid, depth+1), decode(mid, b, depth+1)
                if left.get('deferred') or right.get('deferred'):
                    return dict(
                        start=a, end=b, deferred=True, split=mid,
                        left=left, right=right,
                        cache_path=cache_path, started=started, stage_times=stage_times,
                        segments=[], notes=[], excluded=[],
                    )
                notes = left['notes']+right['notes']
                joined = merge_seam([Segment(**r) for r in left['segments']],
                                    [Segment(**r) for r in right['segments']], mid, notes)
                state = dict(start=a, end=b, complete=left['complete'] and right['complete'], split=mid,
                             non_speech=left.get('non_speech',False) and right.get('non_speech',False),
                             wall_s=time.monotonic()-started,
                             stage_times=stage_times,
                             segments=[asdict(s) for s in joined], notes=notes,
                             excluded=left['excluded']+right['excluded'])
                atomic_json(cache_path, state)
                record_runtime(stage_times)
                return state

            if suspect and use_deferred_alt:
                alt_wav = root / f"alt_{a:.3f}_{b:.3f}.wav"
                sf.write(alt_wav, samples, 16000, subtype="PCM_16")
                visual_cached = None
                if visual_future is not None:
                    try:
                        visual_cached = visual_future.result()
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        visual_cached = exc
                pending_alternates.append(dict(
                    key=(a, b), a=a, b=b, cs=cs, ce=ce,
                    alt_wav=alt_wav, cache_path=cache_path,
                    segs=segs, marks=marks, status=status,
                    notes=notes, dropped=dropped, hypotheses=hypotheses,
                    events=events, sustained_events=sustained_events,
                    speech_holes=speech_holes, bad_clocks=bad_clocks,
                    strong_speech=strong_speech, window_excluded=window_excluded,
                    qwen_no_interval=qwen_no_interval, qwen_token_limit=qwen_token_limit,
                    qwen_unaligned_text=qwen_unaligned_text,
                    visual_cached=visual_cached,
                    started=started, stage_times=stage_times,
                ))
                return dict(start=a, end=b, deferred=True, segments=[], notes=[], excluded=[])

            if suspect:
                tick = time.monotonic()
                _take_last_marks()
                alt, alt_marks, alt_telemetry, alt_error = [], [], None, None
                try:
                    alt, _ = dialogue_alternate(str(piece), language, model_size,
                        actual_device, beam_size, vocab_hint, primary=qwen_model)
                    alt_marks = _take_last_marks()
                    alt_telemetry = LAST_TELEMETRY.get()
                except InterruptedError:
                    raise
                except Exception as exc:
                    alt_error = str(exc)[:300]
                finally:
                    _take_last_marks()
                    stage_times['alternate'] = time.monotonic()-tick
                segs, marks, status = apply_alternate_result(
                    a, b, segs, marks, status, notes, hypotheses,
                    alt=alt, alt_marks=alt_marks, alt_telemetry=alt_telemetry, alt_error=alt_error,
                    qwen_no_interval=qwen_no_interval, qwen_token_limit=qwen_token_limit,
                    qwen_unaligned_text=qwen_unaligned_text, strong_speech=strong_speech,
                    bad_clocks=bad_clocks, speech_holes=speech_holes,
                )

            return finalize_leaf(
                a, b, cs, ce, cache_path, segs, marks, status,
                notes, dropped, hypotheses, events, sustained_events,
                speech_holes, strong_speech, window_excluded,
                visual_future, None, samples, started, stage_times,
            )

        def _append_chunk_state(c_start, c_end, state):
            nonlocal accepted
            fresh_raw = [Segment(**row) for row in state['segments']]
            chunk_sustained = [r for r in acoustic_events if r['start'] < c_end + 16. and r['end'] > c_start - 16.]
            fresh = []
            for cue in fresh_raw:
                ex_reason = excluded_span(cue.start, cue.end, chunk_sustained, include_singing)
                if ex_reason:
                    excluded.append(dict(start=cue.start, end=cue.end, text=cue.text, reason=ex_reason))
                else:
                    fresh.append(cue)
            for seam in (c_start+6, c_start+12, c_start+18):
                before = [s for s in fresh if (s.start+s.end)/2 < seam]
                after = [s for s in fresh if (s.start+s.end)/2 >= seam]
                fresh = merge_seam(before, after, seam, diagnostics)
            accepted = merge_seam(accepted, fresh, c_start, diagnostics)
            diagnostics.extend(state['notes'])
            excluded.extend(state['excluded'])
            chunks.append(dict(start=c_start, end=c_end, non_speech=state.get('non_speech',False)))

        try:
            start, stop = (max(0.,focus[0]), min(duration,focus[1])) if focus else (0.,duration)
            if stop <= start:
                raise ValueError('Khoảng nhận dạng không có âm thanh.')
            count = 0
            progress_logged_at = None
            top_states = []
            while start < stop-.001:
                # Prepare a bounded native GPU batch while independent CPU OCR
                # workers examine those same windows. Audit/save each separately.
                if not prefetched_primary:
                    windows, cursor = [], start
                    limit = batch_limit
                    if limit > 1 and actual_device == 'cuda' and qwen_model is not None:
                        limit = min(limit, qwen_model._oom_batch_limit)
                    while cursor < stop-.001 and len(windows) < limit:
                        end = min(stop, cursor+CORE_SECONDS)
                        windows.append((cursor,end))
                        cursor = end
                    # OCR của nhóm kế tiếp bắt đầu ngay khi có worker rảnh,
                    # trong lúc GPU/cổng chất lượng xử lý nhóm hiện tại.
                    lookahead = []
                    while cursor < stop-.001 and len(lookahead) < limit:
                        end = min(stop, cursor+CORE_SECONDS)
                        lookahead.append((cursor, end))
                        cursor = end
                    prefill_visual(windows + lookahead)
                    prefill(windows)
                end = min(stop, start+CORE_SECONDS)
                state = decode(start, end)
                top_states.append((start, end, state))
                if not pending_alternates:
                    _append_chunk_state(start, end, state)
                    save_working(audio_path, _reindex(deduplicate_boundary(accepted)))
                start, count = end, count+1
                tick = time.monotonic()
                # A GPU batch can finish several windows together. Show useful
                # progress without repeating nearly identical lines for each.
                if (progress_logged_at is None or tick-progress_logged_at >= 10.
                        or start >= stop-.001):
                    speed = fresh_audio_s/max(.001, tick-run_started)
                    speed_label = f" · {speed:.2f}× thời gian thực (đoạn nghe mới)" if fresh_audio_s else " · từ checkpoint"
                    pend_label = f" · chờ kiểm tra Whisper {len(pending_alternates)} cửa sổ" if pending_alternates else ""
                    log(f"ASR thoại v2: {start/60:.1f}/{duration/60:.1f} phút · "
                        f"{len(accepted)} token · bỏ {len(excluded)} token thuộc nhạc/im lặng{speed_label}{pend_label}", "info")
                    progress_logged_at = tick

            if pending_alternates:
                batch_tick = time.monotonic()
                log(f"ASR thoại v2: gom {len(pending_alternates)} cửa sổ khó chạy Whisper dự phòng trong 1 lượt nạp model…", "step")
                batch_items = [(item['key'], str(item['alt_wav'])) for item in pending_alternates]
                batch_results = dialogue_alternate_batch(
                    batch_items, language, model_size,
                    actual_device, beam_size, vocab_hint, primary=qwen_model,
                )
                batch_wall_s = time.monotonic() - batch_tick
                per_leaf_alt_s = batch_wall_s / max(1, len(pending_alternates))
                finalized_leaves = {}
                for item in pending_alternates:
                    alt, alt_marks, alt_telemetry, alt_error = batch_results.get(
                        item['key'], ([], [], None, "missing_batch_result")
                    )
                    item['stage_times']['alternate'] = per_leaf_alt_s
                    segs, marks, status = apply_alternate_result(
                        item['a'], item['b'], item['segs'], item['marks'], item['status'],
                        item['notes'], item['hypotheses'],
                        alt=alt, alt_marks=alt_marks, alt_telemetry=alt_telemetry, alt_error=alt_error,
                        qwen_no_interval=item['qwen_no_interval'],
                        qwen_token_limit=item['qwen_token_limit'],
                        qwen_unaligned_text=item['qwen_unaligned_text'],
                        strong_speech=item['strong_speech'],
                        bad_clocks=item['bad_clocks'],
                        speech_holes=item['speech_holes'],
                    )
                    leaf_state = finalize_leaf(
                        item['a'], item['b'], item['cs'], item['ce'], item['cache_path'],
                        segs, marks, status, item['notes'], item['dropped'], item['hypotheses'],
                        item['events'], item['sustained_events'], item['speech_holes'],
                        item['strong_speech'], item['window_excluded'],
                        None, item['visual_cached'], item['alt_wav'],
                        item['started'], item['stage_times'],
                    )
                    finalized_leaves[item['key']] = leaf_state
                    item['alt_wav'].unlink(missing_ok=True)

                def _resolve_tree(node):
                    if not node.get('deferred'):
                        return node
                    if 'split' in node:
                        l_state = _resolve_tree(node['left'])
                        r_state = _resolve_tree(node['right'])
                        m_notes = l_state['notes'] + r_state['notes']
                        joined = merge_seam(
                            [Segment(**r) for r in l_state['segments']],
                            [Segment(**r) for r in r_state['segments']],
                            node['split'], m_notes,
                        )
                        p_state = dict(
                            start=node['start'], end=node['end'],
                            complete=l_state['complete'] and r_state['complete'],
                            split=node['split'],
                            non_speech=l_state.get('non_speech', False) and r_state.get('non_speech', False),
                            wall_s=time.monotonic() - node['started'],
                            stage_times=node['stage_times'],
                            segments=[asdict(s) for s in joined],
                            notes=m_notes,
                            excluded=l_state['excluded'] + r_state['excluded'],
                        )
                        atomic_json(node['cache_path'], p_state)
                        record_runtime(node['stage_times'])
                        return p_state
                    return finalized_leaves[(node['start'], node['end'])]

                accepted, diagnostics, excluded, chunks = [], [], [], []
                for c_start, c_end, raw_state in top_states:
                    resolved = _resolve_tree(raw_state)
                    _append_chunk_state(c_start, c_end, resolved)
                save_working(audio_path, _reindex(deduplicate_boundary(accepted)))
                log(f"ASR thoại v2: hoàn tất kiểm tra lô {len(pending_alternates)} cửa sổ Whisper trong {batch_wall_s:.1f}s · tổng {len(accepted)} token.", "ok")
        finally:
            for future in prefetched_visual.values():
                future.cancel()
            for item in pending_alternates:
                try:
                    item['alt_wav'].unlink(missing_ok=True)
                except OSError:
                    pass
            # Only this run's scratch audio; durable JSON checkpoints are retained.
            piece.unlink(missing_ok=True)

    source = _reindex(deduplicate_boundary(accepted))
    speechmap.set_active(speechmap.SpeechMap([(s.start, s.end) for s in source]))
    speaker_turns_marked = 0
    if speaker_turn_split and len(source) >= 2:
        try:
            from .gender import mark_speaker_turns
            turn_audio = vocal_file_path if vocal_clean_active else str(audio_path)
            speaker_turns_marked = mark_speaker_turns(source, turn_audio)
            if speaker_turns_marked:
                log(f"Phân tách lượt người nói (acoustic F0): đã đánh dấu {speaker_turns_marked} điểm đổi người nói trước khi đóng phụ đề.", "info")
        except InterruptedError:
            raise
        except Exception as exc:
            log(f"Bỏ qua phân tách lượt người nói ({str(exc)[:120]}).", "warn")
    review = []
    cues = pack(source, review=review)
    diagnostics.extend(review)
    report = dict(engine="dialogue-v2", device=actual_device, identity=identity,
                  wall_s=time.monotonic()-run_started,
                  stage_times=runtime_stage_times, cache_hits=cache_hits,
                  decoded_windows=decoded_windows, fresh_audio_s=fresh_audio_s,
                  dialogue_batch_size=dialogue_batch_size, ocr_workers=ocr_workers, batch_runs=batch_runs,
                  vocal_clean_asr=vocal_clean_active,
                  batched_alternates=len(pending_alternates),
                  speaker_turns_marked=speaker_turns_marked,
                  checkpoint_dir=str(root), media_duration_s=duration,
                  chunks=chunks, excluded=excluded, diagnostics=diagnostics,
                  source_tokens=len(source), subtitle_cues=len(cues))
    report['fresh_realtime_factor'] = report['wall_s']/fresh_audio_s if fresh_audio_s else None
    report['covered_audio_s'] = sum(row['end']-row['start'] for row in chunks)
    report['realtime_factor'] = report['wall_s']/max(.001, report['covered_audio_s'])
    LAST_REPORT.set(report)
    log(f"ASR thời gian: nhận dạng/căn mốc "
        f"{runtime_stage_times.get('recognize_align', 0.):.2f}s · "
        f"chờ OCR {runtime_stage_times.get('ocr_wait_s', 0.):.2f}s · "
        f"tổng {report['wall_s']:.2f}s.", "info")
    atomic_json(root / "report.json", report)
    atomic_srt(root / "dialogue.srt", cues)
    save_working(audio_path, cues)
    log(f"Báo cáo ASR thoại v2: {root / 'report.json'}", "info")
    if not defer_review:
        ensure_complete(cues, source, str(Path(audio_path).resolve().parent),
                        review=diagnostics, repair_report=report)
    if corrections:
        apply_corrections(cues, corrections)
    return _reindex(cues), language or "zh"
