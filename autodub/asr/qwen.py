"""Native Transformers Qwen3 ASR + forced aligner; no remote Python code.

Upstream: https://huggingface.co/Qwen/Qwen3-ASR-1.7B-hf (Apache-2.0).
Transcription and alignment are separate models: alignment never verifies text.
"""
from __future__ import annotations

import importlib.util
import math
import re
from contextlib import contextmanager
from os import PathLike

from ..srt_utils import Segment
from ..utils import log, raise_if_cancelled
from .common import _MODEL_CACHE, cached_pretrained

ASR_MODEL = "Qwen/Qwen3-ASR-1.7B-hf"
ALIGN_MODEL = "Qwen/Qwen3-ForcedAligner-0.6B-hf"
MAX_NEW_TOKENS = 512


def _batch_values(value, size, name):
    """Broadcast scalar hints, but never silently truncate per-row hints."""
    if isinstance(value, (list, tuple)):
        if len(value) != size:
            raise ValueError(f"Qwen {name} count must match audio count.")
        return list(value)
    return [value] * size


def _detach_error(error):
    # Failed generation/aligner frames own their GPU workspaces. Returning an
    # exception with its traceback would keep those tensors alive across retries.
    error.__traceback__ = None
    error.__cause__ = None
    error.__context__ = None
    return error


def cuda_memory_snapshot(torch):
    """Soft allocation budget: physical free plus this process's reusable cache.

    Cached segments already belong to PyTorch and can serve its next forward.
    Exclude active/pending blocks and non-releasable split blocks. Unknown or
    invalid allocator accounting contributes zero; other apps' caches never
    enter this calculation. Fragmentation/races still require OOM recovery.
    """
    free, _ = torch.cuda.mem_get_info()
    reusable = 0
    reader = getattr(torch.cuda, 'memory_stats', None)
    if callable(reader):
        try:
            stats = reader()
            values = [stats[name] for name in ('reserved_bytes.all.current',
                'allocated_bytes.all.current', 'active_bytes.all.current',
                'inactive_split_bytes.all.current')]
            if all(type(value) is int and value >= 0 for value in values):
                reserved, allocated, active, split = values
                reusable = max(0, reserved - max(allocated, active) - split)
        except InterruptedError:
            raise
        except Exception:
            pass
    return dict(free_bytes=free, cached_bytes=reusable, budget_bytes=free + reusable)


def trim_cuda_cache(torch, reserve_bytes=1536 * 1024**2):
    """Keep reusable allocator blocks warm; return the resulting memory budget."""
    if torch.cuda.is_available():
        snapshot = cuda_memory_snapshot(torch)
        # CUDA library workspaces can allocate outside PyTorch's allocator.
        # Keep a small physical floor even when our cached blocks are plentiful.
        if snapshot['budget_bytes'] < reserve_bytes or snapshot['free_bytes'] < 256 * 1024**2:
            torch.cuda.empty_cache()
            snapshot = cuda_memory_snapshot(torch)
        return snapshot
    return None


def _audio_input(audio):
    # Transformers supports arrays directly; do not turn an ndarray into its
    # string representation (which the processor would treat as a file path).
    return str(audio) if isinstance(audio, PathLike) else audio


_JA_ALIGN_RE = re.compile(
    r"[\u4E00-\u9FFF\u3400-\u4DBF\u3005]"
    r"|[\u30A0-\u30FF\u30FC]+"
    r"|[\u3040-\u309F]{1,3}"
    r"|[^\W\u4E00-\u9FFF\u3400-\u4DBF\u3005\u30A0-\u30FF\u30FC\u3040-\u309F_]+"
)


def _aligner_transcript_and_lang(text: str, language):
    """Map transcript + language for Qwen3-ForcedAligner without crashing when
    optional Japanese (nagisa) or Korean (soynlp) tokenizers are absent."""
    raw_lang = "zh" if language in (None, "auto") else str(language)
    low = raw_lang.strip().lower()
    if low in ("ja", "japanese") and importlib.util.find_spec("nagisa") is None:
        parts = _JA_ALIGN_RE.findall(text or "")
        return (" ".join(parts) if parts else text, "English")
    if low in ("ko", "korean") and importlib.util.find_spec("soynlp") is None:
        return (text, "English")
    return (text, raw_lang)


def _is_prompt_echo(text: str, prompt: str) -> bool:
    """Detect Qwen3-ASR echoing comma-separated vocab_hint items on silent/SFX audio."""
    t = (text or "").strip()
    p = (prompt or "").strip()
    if not t or not p:
        return False
    terms = [x.strip() for x in re.split(r"[,，、;\n]+", p) if len(x.strip()) >= 2]
    if len(terms) < 2:
        return False
    matched_chars = 0
    hits = 0
    for term in terms:
        if term in t:
            hits += 1
            matched_chars += len(term)
    if hits < 2:
        return False
    t_alnum = sum(1 for c in t if c.isalnum())
    return t_alnum > 0 and (matched_chars / t_alnum) >= 0.55


def _has_token_repetition_loop(tokens, *, max_period: int = 6) -> bool:
    """Detect degenerate Qwen3-ASR token loops (e.g. '啊！' repeated 12+ times on SFX/music)."""
    n = len(tokens)
    if n < 24:
        return False
    for period in range(1, max_period + 1):
        repeats = max(6, 24 // period)
        need = period * repeats
        if n < need:
            continue
        tail = tokens[-need:]
        unit = tail[-period:]
        if all(tail[i] == unit[i % period] for i in range(need)):
            return True
    return False


class AlignmentError(ValueError):
    def __init__(self, text, cause):
        self.text = text
        super().__init__(str(cause))


def aligned_segments(text, timestamps, duration):
    """Match words/characters losslessly, retaining punctuation with each token."""
    lexical = lambda s: ''.join(c.casefold() for c in s if c.isalnum())
    expected = lexical(text)
    observed = ''.join(lexical(row['text']) for row in timestamps)
    if expected != observed:
        raise ValueError("Qwen alignment did not preserve the recognized words.")
    out, cursor, previous_end, pending = [], 0, 0., ""
    for row in timestamps:
        word = lexical(row['text'])
        if not word:
            continue
        begin = cursor
        collected = ''
        while cursor < len(text) and collected != word:
            collected += lexical(text[cursor])
            cursor += 1
        while cursor < len(text) and not text[cursor].isalnum():
            cursor += 1
        a, b = float(row['start_time']), float(row['end_time'])
        if (not math.isfinite(a) or not math.isfinite(b) or a < -.05
                or b > duration+.1 or b < a or a < previous_end-.05):
            raise ValueError(f"Qwen returned invalid alignment: {a}-{b}.")
        body = text[begin:cursor]
        if b == a:
            # Quantized aligner outputs can give adjacent characters the same
            # boundary. Keep the text in a shared observed word interval.
            pending += body
            continue
        a, b = max(0., a, previous_end), min(duration, b)
        if b <= a:
            raise ValueError("Qwen returned an empty aligned token.")
        out.append(Segment(0, a, b, pending + body))
        pending = ""
        previous_end = b
    if pending:
        if not out:
            raise ValueError("Qwen returned no nonempty word interval.")
        out[-1].text += pending
    return out


class QwenRecognizer:
    def __init__(self, device="cuda"):
        import torch
        from transformers import AutoProcessor, Qwen3ASRForConditionalGeneration, Qwen3ASRForTokenClassification
        key = ("qwen3-dialogue", device)
        cached = _MODEL_CACHE.get(key)
        dtype = (torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16) \
            if device == "cuda" else torch.float32
        if cached is None:
            log("Nạp Qwen3-ASR 1.7B và Qwen3 ForcedAligner 0.6B…", "info")
            processor = cached_pretrained(AutoProcessor, ASR_MODEL)
            model = cached_pretrained(Qwen3ASRForConditionalGeneration,
                ASR_MODEL, dtype=dtype, attn_implementation="sdpa", use_safetensors=True).to(device).eval()
            align_processor = cached_pretrained(AutoProcessor, ALIGN_MODEL)
            aligner = cached_pretrained(Qwen3ASRForTokenClassification,
                ALIGN_MODEL, dtype=dtype, attn_implementation="sdpa", use_safetensors=True).to(device).eval()
            cached = processor, model, align_processor, aligner
            _MODEL_CACHE[key] = cached
        self.processor, self.model, self.align_processor, self.aligner = cached
        self.torch = torch
        self.preferred_batch_size = 4
        self.effective_batch_size = 1
        self._oom_batch_limit = 4
        self.last_batch_stats = {}

    @contextmanager
    def suspend_gpu(self):
        """Give a difficult window's alternate decoder the whole GPU budget.

        Keep Qwen weights in host RAM so restoring them does not reload either
        checkpoint. The caller must release its alternate GPU model first.
        """
        device = self.model.device
        moved = []
        try:
            if device.type == 'cuda':
                for model in (self.model, self.aligner):
                    model.to('cpu')
                    moved.append(model)
                self.torch.cuda.empty_cache()
            yield
        finally:
            # Runs on cancellation and decoder failure as well.
            if moved:
                self.torch.cuda.empty_cache()
                for model in moved:
                    model.to(device)

    def _is_oom(self, error):
        oom_type = getattr(self.torch.cuda, "OutOfMemoryError", ())
        return isinstance(error, oom_type) or (
            isinstance(error, RuntimeError) and "out of memory" in str(error).lower())

    def _memory_batch_size(self, requested):
        if self.model.device.type != "cuda":
            selected = 1
        else:
            # Count our reusable workspace, not only CUDA's physical free bytes:
            # a warm large batch must not throttle its own subsequent batches.
            snapshot = trim_cuda_cache(self.torch)
            budget = snapshot['budget_bytes'] if snapshot is not None else 0
            memory_limit = 1 if budget < 2 * 1024**3 else (2 if budget < 4 * 1024**3 else 4)
            selected = min(requested, memory_limit)
        self.effective_batch_size = selected
        self.last_batch_stats["effective_batch_size"] = max(
            selected, self.last_batch_stats.get("effective_batch_size", 0))
        return selected

    def _bounded_batches(self, rows, requested, operation, stage):
        """Retry only the failed rows, after their allocating frame unwinds."""
        out, cursor = [], 0
        local_limit = min(requested, getattr(self, "_oom_batch_limit", 4))
        while cursor < len(rows):
            raise_if_cancelled()
            size = self._memory_batch_size(local_limit)
            batch = rows[cursor:cursor + size]
            failure, oom = None, False
            self.last_batch_stats[stage] += 1
            try:
                results = operation(batch)
                if len(results) != len(batch):
                    raise ValueError(f"Qwen {stage} returned an incomplete batch.")
            except InterruptedError:
                raise
            except Exception as error:
                oom = self._is_oom(error)
                failure = _detach_error(error)
            # Do not retry inside the exception handler: its active traceback
            # can otherwise retain the failed model's tensors during empty_cache.
            if failure is not None:
                if oom:
                    self.last_batch_stats["oom_fallbacks"] += 1
                    self._oom_batch_limit = max(1, len(batch) // 2)
                    self.preferred_batch_size = min(
                        getattr(self, "preferred_batch_size", 2), self._oom_batch_limit)
                    if self.model.device.type == "cuda":
                        self.torch.cuda.empty_cache()
                else:
                    self.last_batch_stats["isolated_failures"] += 1
                if len(batch) > 1:
                    local_limit = max(1, len(batch) // 2)
                    continue
                # Keep singleton OOM as RuntimeError for the dialogue window's
                # existing shorter-window retry; do not switch models or devices.
                out.append(failure)
            else:
                out.extend(results)
            cursor += len(batch)
        return out

    def recognize_batch(self, audio_inputs, durations, language="zh", prompt=None, *, batch_size=4):
        """Return ordered ``(segments, text)`` tuples or exceptions per input.

        Native processor/model batches keep the same greedy Qwen3 model. Each
        transcript is aligned separately: batched BF16 alignment can change
        timestamp argmaxes even when the recognized text is identical. ASR
        batches are bounded to four rows and reduce under memory pressure/OOM.
        Cancellation propagates. Language/prompt can be scalar or matching lists.
        """
        audio_inputs, durations = list(audio_inputs), list(durations)
        if len(audio_inputs) != len(durations):
            raise ValueError("Qwen duration count must match audio count.")
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise ValueError("Qwen batch_size must be a positive integer.")
        size = len(audio_inputs)
        languages = _batch_values(language, size, "language")
        prompts = _batch_values(prompt, size, "prompt")
        durations = [float(duration) for duration in durations]
        if any(not math.isfinite(duration) or duration < 0 for duration in durations):
            raise ValueError("Qwen durations must be finite and nonnegative.")
        requested = min(batch_size, 4)
        self.preferred_batch_size = min(requested, getattr(self, "_oom_batch_limit", 4))
        self.last_batch_stats = dict(items=size, requested_batch_size=requested,
            effective_batch_size=0, transcription_batches=0, alignment_batches=0,
            alignment_batch_size=1,
            oom_fallbacks=0, isolated_failures=0)
        raise_if_cancelled()
        rows = list(zip(audio_inputs, durations, languages, prompts))
        parsed = self._bounded_batches(rows, requested, self._transcribe_native, "transcription_batches")
        out, alignment_rows, positions = [], [], []
        for index, (row, result) in enumerate(zip(rows, parsed)):
            if isinstance(result, Exception):
                out.append(result)
                continue
            text, detected = result
            out.append(([], text))
            if text:
                alignment_language = detected if row[2] in (None, "auto") else row[2]
                alignment_rows.append((row[0], row[1], text, alignment_language))
                positions.append(index)
        aligned = self._bounded_batches(alignment_rows, 1,
            self._align_native, "alignment_batches")
        for position, row, result in zip(positions, alignment_rows, aligned):
            if isinstance(result, Exception):
                if not isinstance(result, (AlignmentError, RuntimeError)):
                    result = AlignmentError(row[2], result)
                out[position] = result
            else:
                out[position] = (result, row[2])
        raise_if_cancelled()
        return out

    def _eos_ids(self):
        generation_config = getattr(self.model, "generation_config", None)
        eos = getattr(generation_config, "eos_token_id", None)
        if eos is None:
            eos = getattr(getattr(self.model, "config", None), "eos_token_id", None)
        if eos is None:
            eos = getattr(getattr(self.processor, "tokenizer", None), "eos_token_id", None)
        return set(eos if isinstance(eos, (list, tuple)) else [eos]) - {None}

    def _transcribe_native(self, rows):
        from transformers import StoppingCriteria, StoppingCriteriaList

        eos_ids = self._eos_ids()
        inputs = self.processor.apply_transcription_request(
            audio=[_audio_input(row[0]) for row in rows],
            language=[None if row[2] == "auto" else row[2] for row in rows],
            prompt=[row[3] or "" for row in rows]).to(self.model.device, self.model.dtype)
        prompt_len = int(inputs["input_ids"].shape[1])

        class Cancel(StoppingCriteria):
            def __call__(self, input_ids, scores, **kwargs):
                raise_if_cancelled()
                gen_len = int(input_ids.shape[1]) - prompt_len
                if gen_len >= 32 and (gen_len % 8 == 0):
                    tail_slice = input_ids[:, prompt_len:].tolist()
                    any_loop = False
                    all_done_or_loop = True
                    for row_toks in tail_slice:
                        if eos_ids and any(t in eos_ids for t in row_toks):
                            continue
                        if _has_token_repetition_loop(row_toks):
                            any_loop = True
                        else:
                            all_done_or_loop = False
                            break
                    if any_loop and all_done_or_loop:
                        return True
                return False

        raise_if_cancelled()
        with self.torch.inference_mode():
            output = self.model.generate(**inputs, max_new_tokens=MAX_NEW_TOKENS, do_sample=False,
                stopping_criteria=StoppingCriteriaList([Cancel()]))
        # Move only the small generated token lists to the host, then release all
        # ASR tensors before allocating the forced aligner's workspace.
        generated_rows = output[:, prompt_len:].tolist()
        del output, inputs
        if len(generated_rows) != len(rows):
            raise ValueError("Qwen transcription returned an incomplete batch.")
        out = []
        for tokens in generated_rows:
            raise_if_cancelled()
            # HF pads rows that already emitted EOS until the longest row ends.
            # A shared width of 512 does not mean every row reached its cap.
            has_eos = any(token in eos_ids for token in tokens)
            if not has_eos and (len(tokens) >= MAX_NEW_TOKENS or _has_token_repetition_loop(tokens)):
                out.append(ValueError("Qwen transcription reached its token limit; retry a shorter window."))
                continue
            try:
                parsed = self.processor.decode([tokens], return_format="parsed")[0]
                text_out = parsed['transcription'].strip()
                if _is_prompt_echo(text_out, rows[len(out)][3] if len(out) < len(rows) else ""):
                    text_out = ""
                out.append((text_out, parsed.get('language') or 'Chinese'))
            except InterruptedError:
                raise
            except Exception as error:
                if self._is_oom(error):
                    raise
                out.append(_detach_error(error))
        return out

    def _align_native(self, rows):
        raise_if_cancelled()
        pairs = [_aligner_transcript_and_lang(row[2], row[3]) for row in rows]
        inputs, words = self.align_processor.prepare_forced_aligner_inputs(
            audio=[_audio_input(row[0]) for row in rows],
            transcript=[p[0] for p in pairs],
            language=[p[1] for p in pairs])
        inputs = inputs.to(self.aligner.device, self.aligner.dtype)
        with self.torch.inference_mode():
            # Alignment is one full forward. Retaining every layer's KV cache
            # only duplicates tensors that no subsequent step will consume.
            output = self.aligner(**inputs, use_cache=False)
        out = []
        for index, row in enumerate(rows):
            raise_if_cancelled()
            try:
                # Decode independently: malformed timestamps for one sample
                # must not discard the valid words in the other batch rows.
                timestamps = self.align_processor.decode_forced_alignment(
                    logits=output.logits[index:index + 1], input_ids=inputs["input_ids"][index:index + 1],
                    word_lists=[words[index]], timestamp_token_id=self.aligner.config.timestamp_token_id)[0]
                out.append(aligned_segments(row[2], timestamps, row[1]))
            except InterruptedError:
                raise
            except Exception as error:
                if self._is_oom(error):
                    raise
                error = _detach_error(error)
                out.append(error if isinstance(error, RuntimeError) else AlignmentError(row[2], error))
        return out

    def recognize(self, audio_path, duration, language="zh", prompt=None):
        from transformers import StoppingCriteria, StoppingCriteriaList

        eos_ids = self._eos_ids()
        raise_if_cancelled()
        inputs = self.processor.apply_transcription_request(
            audio=_audio_input(audio_path), language=None if language == "auto" else language,
            prompt=prompt or "").to(self.model.device, self.model.dtype)
        prompt_len = int(inputs["input_ids"].shape[1])

        class Cancel(StoppingCriteria):
            def __call__(self, input_ids, scores, **kwargs):
                raise_if_cancelled()
                gen_len = int(input_ids.shape[1]) - prompt_len
                if gen_len >= 32 and (gen_len % 8 == 0):
                    row_toks = input_ids[0, prompt_len:].tolist()
                    if not (eos_ids and any(t in eos_ids for t in row_toks)) and _has_token_repetition_loop(row_toks):
                        return True
                return False

        with self.torch.inference_mode():
            output = self.model.generate(**inputs, max_new_tokens=512, do_sample=False,
                                         stopping_criteria=StoppingCriteriaList([Cancel()]))
        generated = output[:, prompt_len:]
        gen_toks = generated[0].tolist()
        has_eos = any(t in eos_ids for t in gen_toks)
        if not has_eos and (generated.shape[1] >= 512 or _has_token_repetition_loop(gen_toks)):
            raise ValueError("Qwen transcription reached its token limit; retry a shorter window.")
        parsed = self.processor.decode(generated, return_format="parsed")[0]
        # Drop generation tensors before allocating the aligner's workspace.
        del output, generated, inputs
        text = parsed['transcription'].strip()
        if not text or _is_prompt_echo(text, prompt or ""):
            return [], ""
        detected = parsed.get('language') or 'Chinese'
        alignment_language = detected if language in (None, 'auto') else language
        if self.model.device.type == 'cuda':
            trim_cuda_cache(self.torch)
        return self.align(audio_path, duration, text, alignment_language), text

    def align(self, audio_path, duration, text, language="zh"):
        raise_if_cancelled()
        a_text, a_lang = _aligner_transcript_and_lang(text, language)
        align_inputs, words = self.align_processor.prepare_forced_aligner_inputs(
            audio=_audio_input(audio_path), transcript=a_text,
            language=a_lang)
        align_inputs = align_inputs.to(self.aligner.device, self.aligner.dtype)
        with self.torch.inference_mode():
            aligned = self.aligner(**align_inputs, use_cache=False)
        timestamps = self.align_processor.decode_forced_alignment(
            logits=aligned.logits, input_ids=align_inputs["input_ids"], word_lists=words,
            timestamp_token_id=self.aligner.config.timestamp_token_id)[0]
        try:
            return aligned_segments(text, timestamps, duration)
        except ValueError as exc:
            raise AlignmentError(text, exc) from exc
