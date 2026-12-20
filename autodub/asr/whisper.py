"""Backend faster-whisper và WhisperX."""
from __future__ import annotations

from typing import List, Optional, Tuple
import time
from contextvars import ContextVar
from contextlib import nullcontext

from ..srt_utils import Segment
from ..utils import log, raise_if_cancelled
from .common import _MODEL_CACHE, _set_last_marks

LAST_TELEMETRY = ContextVar('whisper_telemetry', default=None)
_LOAD_COUNTS = {}
# large-v3 fp16 needs ~3.2 GB plus decode workspace; keep a safety margin.
_CORESIDENT_FREE_BYTES = int(6.5 * 1024**3)


def dialogue_alternate(audio_path, language, model_size, device, beam_size,
                       initial_prompt=None, primary=None):
    """Use the GPU for difficult windows without co-resident model families.

    Qwen's weights stay in host RAM during the alternate pass. Releasing the
    alternate before restoring Qwen prevents Windows shared-VRAM slowdowns.
    """
    import gc
    import torch
    use_gpu = device == 'cuda' and torch.cuda.is_available()
    if use_gpu:
        _, total = torch.cuda.mem_get_info()
        use_gpu = total >= 8 * 1024**3
    if not use_gpu:
        return _asr_faster_whisper(audio_path, language, model_size, 'cpu',
                                   'int8', beam_size, initial_prompt)
    key = ('fw', model_size, 'cuda', 'float16')
    free, _ = torch.cuda.mem_get_info()
    # Fast path: when VRAM comfortably holds both model families, keep the
    # alternate decoder resident beside Qwen. A long film with many difficult
    # windows then loads large-v3 once instead of once per window and never
    # shuttles Qwen weights to host RAM. transcribe_dialogue releases it.
    if key in _MODEL_CACHE or free >= _CORESIDENT_FREE_BYTES:
        try:
            return _asr_faster_whisper(audio_path, language, model_size, 'cuda',
                                       'float16', beam_size, initial_prompt)
        except RuntimeError as exc:
            if not any(token in str(exc).lower() for token in
                       ('cuda', 'cublas', 'cudnn', 'out of memory')):
                raise
            _MODEL_CACHE.pop(key, None)
            gc.collect()
            torch.cuda.empty_cache()
            log('Whisper dự phòng thiếu VRAM khi chạy song song; chuyển sang chế độ nhường GPU.', 'warn')
    failure = None
    result = None
    with primary.suspend_gpu() if primary is not None else nullcontext():
        try:
            result = _asr_faster_whisper(audio_path, language, model_size, 'cuda',
                                       'float16', beam_size, initial_prompt)
        except RuntimeError as exc:
            if not any(token in str(exc).lower() for token in
                       ('cuda', 'cublas', 'cudnn', 'out of memory')):
                raise
            failure = str(exc)
        finally:
            # Do not retain a large alternate GPU model for the entire video.
            _MODEL_CACHE.pop(('fw', model_size, 'cuda', 'float16'), None)
            gc.collect()
            torch.cuda.empty_cache()
    if failure is not None:
        raise_if_cancelled()
        log(f'Whisper dự phòng chuyển CPU sau lỗi GPU: {failure[:180]}', 'warn')
        return _asr_faster_whisper(audio_path, language, model_size, 'cpu',
                                   'int8', beam_size, initial_prompt)
    return result


def dialogue_alternate_batch(items, language, model_size, device, beam_size,
                             initial_prompt=None, primary=None):
    """Run faster-whisper over many suspect windows with a SINGLE GPU load/unload.

    Suspends Qwen once, loads faster-whisper large-v3 once, decodes every window
    in *items* (sequence of ``(key, audio_path)``), releases faster-whisper once,
    and returns ``dict[key -> (segs, marks, telemetry, error_str_or_None)]``.
    """
    import gc
    import torch
    from .common import _take_last_marks

    items = list(items or ())
    if not items:
        return {}
    use_gpu = device == 'cuda' and torch.cuda.is_available()
    if use_gpu:
        _, total = torch.cuda.mem_get_info()
        use_gpu = total >= 8 * 1024**3
    results = {}

    def _run_all(run_dev, run_ctype):
        for key, path in items:
            raise_if_cancelled()
            _take_last_marks()
            try:
                segs, _lang = _asr_faster_whisper(
                    str(path), language, model_size, run_dev, run_ctype, beam_size, initial_prompt
                )
                marks = _take_last_marks()
                results[key] = (segs, marks, LAST_TELEMETRY.get(), None)
            except InterruptedError:
                raise
            except RuntimeError as exc:
                if run_dev == 'cuda' and any(
                    tok in str(exc).lower() for tok in ('cuda', 'cublas', 'cudnn', 'out of memory')
                ):
                    raise
                results[key] = ([], [], LAST_TELEMETRY.get(), str(exc)[:300])
            except Exception as exc:
                results[key] = ([], [], LAST_TELEMETRY.get(), str(exc)[:300])

    if not use_gpu:
        _run_all('cpu', 'int8')
        return results

    fw_key = ('fw', model_size, 'cuda', 'float16')
    free, _ = torch.cuda.mem_get_info()
    if fw_key in _MODEL_CACHE or free >= _CORESIDENT_FREE_BYTES:
        try:
            _run_all('cuda', 'float16')
            return results
        except RuntimeError:
            _MODEL_CACHE.pop(fw_key, None)
            gc.collect()
            torch.cuda.empty_cache()
            results.clear()

    gpu_failure = None
    with primary.suspend_gpu() if primary is not None else nullcontext():
        try:
            _run_all('cuda', 'float16')
        except RuntimeError as exc:
            gpu_failure = str(exc)
        finally:
            _MODEL_CACHE.pop(fw_key, None)
            gc.collect()
            torch.cuda.empty_cache()

    if gpu_failure is not None:
        raise_if_cancelled()
        log(f'Whisper dự phòng theo lô chuyển CPU sau lỗi GPU: {gpu_failure[:180]}', 'warn')
        remaining = [(k, p) for k, p in items if k not in results]
        if remaining:
            items = remaining
            _run_all('cpu', 'int8')
    return results


def _asr_faster_whisper(audio_path: str, language: Optional[str], model_size: str,
                        device: str, compute_type: str,
                        beam_size: int = 5,
                        initial_prompt: Optional[str] = None) -> Tuple[List[Segment], str]:
    LAST_TELEMETRY.set(None)
    raise_if_cancelled()
    try:
        import torch  # noqa: F401
    except Exception:
        pass
    from faster_whisper import WhisperModel

    key = ("fw", model_size, device, compute_type)
    started = time.monotonic()
    model = _MODEL_CACHE.get(key)
    if model is None:
        log(f"Nạp faster-whisper '{model_size}' ({device}/{compute_type}) ...", "info")
        model = WhisperModel(model_size, device=device, compute_type=compute_type)
        _MODEL_CACHE[key] = model
        _LOAD_COUNTS[key] = _LOAD_COUNTS.get(key,0)+1
    loaded = time.monotonic()

    seg_iter, info = model.transcribe(
        audio_path,
        language=language,
        beam_size=beam_size,
        # Gợi ý từ vựng: tên nhân vật / cách gọi hay gặp. Whisper nghe tiếng
        # Việt rất dễ nhầm danh xưng Hán Việt ("tiểu soái ca" -> "tiểu xoái
        # ta"); mớm sẵn đúng chính tả thì nó bám theo.
        initial_prompt=initial_prompt or None,
        # LƯỚI AN TOÀN mà WhisperX không có: thử lại với temperature cao dần
        temperature=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
        compression_ratio_threshold=2.4,   # bắt vòng lặp lặp chữ
        log_prob_threshold=-1.0,           # bắt đoạn giải mã kém -> thử lại
        no_speech_threshold=0.6,
        condition_on_previous_text=False,  # chống trôi/bịa/nuốt đoạn
        vad_filter=True,
        vad_parameters={
            "threshold": 0.2,              # nhạy hơn mặc định -> ít bỏ sót
            "min_silence_duration_ms": 500,
            "speech_pad_ms": 400,          # ĐỆM THẬT quanh câu nói
        },
        word_timestamps=True,
    )

    segs: List[Segment] = []
    marks: List[Tuple[float, float]] = []
    for s in seg_iter:
        raise_if_cancelled()
        words = getattr(s, "words", None) or []
        start = words[0].start if words else s.start
        end = words[-1].end if words else s.end
        segs.append(Segment(0, float(start), float(end), s.text))
        for w in words:
            try:
                ws, we = float(w.start), float(w.end)
            except (TypeError, ValueError):
                continue
            if we > ws:
                marks.append((ws, we))
    _set_last_marks(marks)
    telemetry = dict(model=model_size, requested_device=device,
                     effective_device=str(getattr(getattr(model,'model',None),'device',device)),
                     compute_type=compute_type, language=language,
                     load_s=loaded-started, inference_s=time.monotonic()-loaded,
                     load_count=_LOAD_COUNTS.get(key,0), segments=len(segs))
    LAST_TELEMETRY.set(telemetry)
    log(f"Whisper telemetry: {telemetry}", 'info')
    return segs, getattr(info, "language", language or "auto")


def _asr_whisperx(audio_path: str, language: Optional[str], model_size: str,
                  device: str, compute_type: str,
                  batch_size: int = 8) -> Tuple[List[Segment], str]:
    import whisperx

    log("WhisperX dễ MẤT ĐOẠN với video dài. Đang ép tham số an toàn "
        "(chunk_size=10, VAD silero). Khuyên dùng backend 'paraformer' "
        "(tiếng Trung) hoặc 'faster-whisper'.", "warn")

    key = ("whisperx", model_size, device, compute_type)
    model = _MODEL_CACHE.get(key)
    if model is None:
        model = whisperx.load_model(
            model_size, device, compute_type=compute_type, language=language,
            vad_method="silero",
            vad_options={"chunk_size": 10, "vad_onset": 0.15, "vad_offset": 0.1},
        )
        _MODEL_CACHE[key] = model

    audio = whisperx.load_audio(audio_path)
    result = model.transcribe(audio, batch_size=batch_size, chunk_size=10)
    lang = result.get("language", language or "auto")
    segs = [Segment(0, float(s["start"]), float(s["end"]), s.get("text", ""))
            for s in result.get("segments", [])]
    return segs, lang
