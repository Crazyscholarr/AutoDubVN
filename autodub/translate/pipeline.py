from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Dict, List, Optional

from .api import _api_call
from .cache import ChunkCache, TranslationIncomplete
from .const import essay_hit_count, looks_like_document_vi
from .parse import (
    _bad_line_summary, _cjk_line_numbers, _clean_vi_lines, _contains_cjk,
    _parse_json_lines, char_budget, shorten_long_lines, spoken_header,
)
from ..srt_utils import Segment, normalize_vi_subtitle_text
from ..utils import log, raise_if_cancelled


_BACKUP_API_ORDER = ("custom_api", "intern", "nvidia", "openrouter", "gemini")


class _HedgedAsk:
    """Send to the primary API; if it is unusually slow or fails, race a backup.

    The first successful answer wins. A slow/hung primary request finishes in
    a daemon thread instead of blocking the whole translation run.
    """

    MIN_DELAY, MAX_DELAY, FIRST_DELAY = 20.0, 60.0, 40.0

    def __init__(self, primary, backup, label=''):
        import threading
        from collections import deque
        self.primary, self.backup, self.label = primary, backup, label
        self._latencies = deque(maxlen=24)
        self._lock = threading.Lock()
        self.hedged = 0
        self.backup_wins = 0

    def delay(self):
        with self._lock:
            if len(self._latencies) < 3:
                return self.FIRST_DELAY
            ordered = sorted(self._latencies)
            median = ordered[len(ordered) // 2]
        return max(self.MIN_DELAY, min(self.MAX_DELAY, 3.0 * median))

    def __call__(self, prompt):
        import queue
        import threading
        import time
        results = queue.Queue()

        def run(name, fn):
            started = time.monotonic()
            try:
                results.put((name, True, fn(prompt), time.monotonic() - started))
            except BaseException as exc:  # noqa: BLE001 - reported to the caller
                results.put((name, False, exc, time.monotonic() - started))

        def launch_backup():
            self.hedged += 1
            threading.Thread(target=run, args=('backup', self.backup), daemon=True).start()

        threading.Thread(target=run, args=('primary', self.primary), daemon=True).start()
        pending, launched, errors = 1, False, []
        wait_for = self.delay()
        deadline = time.monotonic() + wait_for
        while True:
            raise_if_cancelled()
            timeout = 0.5 if launched else max(0.05, min(0.5, deadline - time.monotonic()))
            try:
                name, ok, value, elapsed = results.get(timeout=timeout)
            except queue.Empty:
                if not launched and time.monotonic() >= deadline:
                    launched, pending = True, pending + 1
                    log(f'Lô dịch chậm hơn {wait_for:.0f}s; gửi song song API dự phòng ({self.label}).', 'info')
                    launch_backup()
                continue
            pending -= 1
            if ok:
                if name == 'primary':
                    with self._lock:
                        self._latencies.append(elapsed)
                else:
                    self.backup_wins += 1
                return value
            if isinstance(value, InterruptedError):
                raise value
            errors.append(value)
            if not launched:
                launched, pending = True, pending + 1
                launch_backup()
                continue
            if pending <= 0:
                raise errors[0]


def _pick_backup_api_provider(cfg: Dict, current_provider: str) -> Optional[tuple]:
    """Chọn một API dự phòng KHÁC provider hiện tại có cấu hình API key hợp lệ."""
    from ..providers import api_params_for_provider

    cur = str(current_provider or "").strip().lower()
    explicit = str(cfg.get("fallback_api_provider") or "").strip().lower()
    candidates = []
    if explicit and explicit not in ("browser", "none", "off"):
        candidates.append(explicit)
    for name in _BACKUP_API_ORDER:
        if name not in candidates:
            candidates.append(name)

    excluded = {str(x).strip().lower() for x in (cfg.get("_api_exclude") or ())}
    usable = []
    for prov in candidates:
        if prov == cur or prov in excluded:
            continue
        key, model, base_url, timeout = api_params_for_provider(cfg, prov)
        if key:
            usable.append((prov, key, model, base_url, timeout))
    if not usable:
        return None
    # A configured key is not proof of a working API (daily free quota, a
    # local router that is switched off...). Pick the first backup that
    # answers a tiny request; fall back to the configured order otherwise.
    for option in usable:
        if _api_healthy(*option):
            return option
    return usable[0]


_HEALTH_CACHE: Dict[tuple, tuple] = {}


def _all_cached(segments, cache_path) -> bool:
    """Every cue already has an accepted answer: no API (or health probe) needed."""
    if not cache_path or not segments:
        return False
    try:
        from .content_cache import CueCheckpoint
        from .resume import artifact_paths
        path = artifact_paths(cache_path)["cues"]
        if not Path(path).exists():
            return False
        checkpoint = CueCheckpoint(path, {})
        return all((checkpoint.get(cue) or {}).get("status") == "ok" for cue in segments)
    except Exception:  # noqa: BLE001 - optimisation only
        return False


def _api_healthy(prov, key, model, base_url, timeout) -> bool:
    import os
    import time
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    ident = (prov, model, base_url)
    cached = _HEALTH_CACHE.get(ident)
    if cached and time.monotonic() - cached[1] < 600:
        return cached[0]
    try:
        _api_call('Trả đúng JSON {"ok":true}', key, model, 0.0, prov, base_url, 20,
                  api_retries=1, allow_model_fallback=False)
        ok = True
    except Exception as exc:  # noqa: BLE001 - only a health signal
        ok = False
        log(f"API {prov}/{model} đang không dùng được ({str(exc)[:90]}).", "warn")
    _HEALTH_CACHE[ident] = (ok, time.monotonic())
    return ok


def _recover_with_backup_api(
    segments: List[Segment],
    original: List[Segment],
    cfg: Dict,
    backup: tuple,
    *,
    cache_path: Optional[str],
    failure: Optional[Exception],
    params: Dict,
) -> List[Segment]:
    """Cứu riêng các cue lỗi/cảnh báo bằng API dự phòng, hoàn toàn không mở trình duyệt."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from .browser_fallback import _apply_saved, _record_ready
    from .content_cache import CueCheckpoint
    from .resume import artifact_paths, load_glossary

    if cache_path is None:
        with TemporaryDirectory(prefix="autodub-api-fallback-") as directory:
            return _recover_with_backup_api(
                segments, original, cfg, backup,
                cache_path=str(Path(directory) / "movie.translate_cache.json"),
                failure=failure, params=params,
            )

    checkpoint = CueCheckpoint(artifact_paths(cache_path)["cues"], {})
    glossary = load_glossary(artifact_paths(cache_path)["glossary"], cfg)
    ready = {c.index: _record_ready(c, checkpoint.get(c) or {}, glossary, cfg) for c in original}
    failed_ids = set(getattr(failure, "unresolved_cue_ids", ()) or ())
    failed_ids.update(c.index for c in segments if c.translation_warning)
    if failure is not None and not failed_ids:
        failed_ids.update(c.index for c, src in zip(segments, original) if c.text == src.text)

    targets, accepted = [], []
    for source, translated in zip(original, segments):
        record = checkpoint.get(source) or {}
        if record.get("human") or record.get("edited_by") == "human":
            continue
        if source.index in failed_ids or record.get("status") in {"failed", "warning"}:
            targets.append(source.index)
        elif not ready[source.index] and translated.text != source.text and not translated.translation_warning:
            accepted.append((source, dict(
                record, status="ok", text_vi=translated.text, warning="",
                semantic_group=translated.semantic_group,
                allowed_source_names=translated.allowed_source_names,
            )))
    if accepted:
        checkpoint.save(accepted)
    if not targets:
        if failure is not None:
            raise failure
        return segments

    prov, b_key, b_model, b_url, b_timeout = backup
    raise_if_cancelled()
    log(
        f"API chính còn {len(targets)} câu lỗi/cảnh báo; tự cứu qua API dự phòng "
        f"({prov}/{b_model}), không mở trình duyệt.",
        "info",
    )
    backup_cfg = copy.deepcopy(cfg)
    backup_cfg.update(
        provider=prov,
        semantic_translation=True,
        browser_fallback_on_error=False,
        # Hedge the backup itself with a third provider (never the primary
        # that already failed): a rate-limited backup no longer stalls a film.
        api_fallback_on_error=True,
        _api_exclude=[str(params.get("provider") or ""), prov],
        semantic_retry_cue_ids=targets,
        semantic_manual_retry=True,
        semantic_glossary_prepass=False,
        semantic_workers=min(2, max(1, int(cfg.get("semantic_workers") or 2))),
        semantic_run_attempts=2,
    )
    pending = copy.deepcopy(original)
    backup_params = dict(
        params,
        segments=pending,
        api_key=b_key,
        model=b_model,
        provider=prov,
        api_base_url=b_url,
        api_timeout=b_timeout,
        cache_path=cache_path,
        translation_cfg=backup_cfg,
    )
    try:
        _translate_segments_api(**backup_params)
    except Exception as exc:
        log(f"API dự phòng ({prov}) chưa cứu hết được ({exc}).", "warn")
        _apply_saved(segments, original, pending, cache_path)
        if isinstance(exc, TranslationIncomplete) and exc.unresolved_cue_ids:
            # The backup already fixed most cues; give the few left one more
            # pass on a different healthy provider, then report only what is
            # really left (not the primary's stale, much longer list).
            if not cfg.get("_backup_second_pass"):
                retry_cfg = dict(cfg, _backup_second_pass=True,
                                 _api_exclude=list(cfg.get("_api_exclude") or ()) + [
                                     str(params.get("provider") or ""), prov])
                second = _pick_backup_api_provider(retry_cfg, prov)
                if second is not None:
                    return _recover_with_backup_api(segments, original, retry_cfg, second,
                                                    cache_path=cache_path, failure=exc, params=params)
            raise exc
        if failure is not None:
            raise failure
        return segments
    _apply_saved(segments, original, pending, cache_path)
    return segments


def translate_segments(
    segments: List[Segment], api_key: str, model: str = "gemini-3.6-flash",
    provider: str = "gemini", api_base_url: Optional[str] = None,
    chunk_size: int = 40, temperature: float = 0.35, context_lines: int = 3,
    cache_path: Optional[str] = None, chars_per_sec: float = 0.0,
    name_hint: str = "", film_hint: str = "", api_timeout: int = 420,
    shorten_long_lines_enabled: bool = True, translation_cfg: Optional[Dict] = None,
) -> List[Segment]:
    """Dịch hoàn toàn qua API; tự cứu câu lỗi bằng API dự phòng (không mở web trừ khi bật browser_fallback)."""
    params = dict(locals())
    cfg = dict(translation_cfg or {})
    use_browser_fallback = cfg.get("browser_fallback_on_error") is True
    use_api_fallback = (
        not use_browser_fallback
        and cfg.get("api_fallback_on_error", True) is True
        and str(provider or "").strip().lower() != "browser"
    )
    backup = _pick_backup_api_provider(cfg, provider) if use_api_fallback and not _all_cached(segments, cache_path) else None
    if backup is not None and not _api_healthy(str(provider or "").lower(), api_key, model, api_base_url, api_timeout):
        # The configured API is down (e.g. local router switched off): run the
        # whole film on the healthy backup instead of waiting for every
        # request to time out before hedging.
        log(f"API chính {provider}/{model} không phản hồi; dịch cả phim bằng {backup[0]}/{backup[2]}.", "warn")
        dead = str(provider or "")
        provider, api_key, model, api_base_url, api_timeout = backup
        params.update(provider=provider, api_key=api_key, model=model,
                      api_base_url=api_base_url, api_timeout=api_timeout)
        cfg["_api_exclude"] = list(cfg.get("_api_exclude") or ()) + [dead]
        backup = _pick_backup_api_provider(cfg, provider)
        params["translation_cfg"] = cfg
    if not use_browser_fallback and backup is None:
        return _translate_segments_api(**params)
    # Both providers share cue checkpoints from the first request, even for
    # old configurations that used chunk translation.
    if use_browser_fallback:
        cfg["semantic_translation"] = True
        if cfg.get("pacing_config"):
            cfg["measured_tts_budget"] = True
            if not cfg.get("tts_cue_budgets"):
                from pacing.budget import translation_budgets
                if not cfg.get("tts_voice_profile"):
                    raise ValueError("Pacing cần calibration giọng trước lượt dịch đầu tiên.")
                cfg["tts_cue_budgets"] = translation_budgets(segments, cfg["tts_voice_profile"],
                    cfg=cfg, total=cfg.get("tts_video_duration"))
    params["translation_cfg"] = cfg
    original = copy.deepcopy(segments)
    failure = None
    try:
        result = _translate_segments_api(**params)
    except (TranslationIncomplete, RuntimeError, ValueError) as exc:
        if isinstance(exc, ValueError) and not str(exc).startswith("Chưa có "):
            raise
        failure = exc
        result = segments
    raise_if_cancelled()
    if failure is None and not any(c.translation_warning for c in result):
        return result
    if use_browser_fallback:
        from .browser_fallback import recover_with_browser
        return recover_with_browser(segments, original, cfg, cache_path=cache_path,
            failure=failure, film_hint=film_hint, name_hint=name_hint,
            chars_per_sec=chars_per_sec, shorten_long_lines_enabled=shorten_long_lines_enabled)
    return _recover_with_backup_api(
        segments, original, cfg, backup,
        cache_path=cache_path, failure=failure, params=params,
    )


def _vi_from_api_raw(raw: str, expected: int) -> tuple:
    """Parse JSON dịch. Trả (dòng sạch, keep từng index nếu còn lẫn chữ Hán)."""
    vi = _parse_json_lines(raw, expected)
    if vi is None:
        return None, {}
    vi = _clean_vi_lines(vi)
    bad = _cjk_line_numbers(vi)
    if not bad:
        return vi, {}
    keep = {k: t for k, t in enumerate(vi) if t and not _contains_cjk(t)}
    return None, keep


def _translate_segments_api(
    segments: List[Segment],
    api_key: str,
    model: str = "gemini-3.6-flash",
    provider: str = "gemini",
    api_base_url: Optional[str] = None,
    chunk_size: int = 40,
    temperature: float = 0.35,
    context_lines: int = 3,
    cache_path: Optional[str] = None,
    chars_per_sec: float = 0.0,
    name_hint: str = "",
    film_hint: str = "",
    api_timeout: int = 420,
    shorten_long_lines_enabled: bool = True,
    translation_cfg: Optional[Dict] = None,
) -> List[Segment]:
    """Dịch tại chỗ: gán segment.text = bản tiếng Việt. Trả lại chính list đó."""
    provider_key = str(provider or "gemini").lower()
    if not api_key:
        if provider_key == "openrouter":
            name = "OpenRouter API key (sk-or-v1-..., tạo tại openrouter.ai)"
        elif provider_key == "custom_api":
            name = "Custom/Local API key"
        elif provider_key == "intern":
            name = "Intern Discovery API key"
        elif provider_key == "xkiro":
            name = "Xkiro API key"
        elif provider_key.startswith("tokenrouter"):
            name = "TOKENROUTER_API_KEY"
        elif provider_key == "nvidia":
            name = "NVIDIA API key (nvapi-..., tạo free tại build.nvidia.com)"
        elif provider_key == "zenmux":
            name = "ZenMux API key (tạo tại zenmux.ai)"
        elif provider_key == "zai":
            name = "Z.AI API key (tạo tại z.ai/manage-apikey)"
        elif provider_key == "tokenharbor":
            name = "TokenHarbor API key (thk_live_..., tạo tại tokenharbor.ai)"
        else:
            name = "GEMINI_API_KEY"
        raise ValueError(f"Chưa có {name}. Điền key trong GUI/config.yaml hoặc chọn chế độ browser.")
    from ..semantic import enabled
    if enabled(translation_cfg) or (translation_cfg or {}).get('pacing_config'):
        # Constrained pacing requires cue-local retry/checkpoint semantics from
        # the first request, including when an older UI disables sentence mode.
        cfg = dict(translation_cfg or {})
        if cfg.get('pacing_config'):
            cfg['measured_tts_budget'] = True
            if not cfg.get('tts_cue_budgets'):
                from pacing.budget import translation_budgets
                profile = cfg.get('tts_voice_profile')
                if not profile:
                    raise ValueError('Pacing cần calibration giọng trước lượt dịch đầu tiên.')
                cfg['tts_cue_budgets'] = translation_budgets(segments, profile, cfg=cfg,
                    total=cfg.get('tts_video_duration'))
        from .semantic import translate_semantic
        primary_ask = lambda prompt: _api_call(prompt, api_key, model, temperature,
                                               provider, api_base_url, api_timeout, api_retries=1,
                                               allow_model_fallback=False)
        ask = primary_ask
        tcfg = translation_cfg or {}
        if (tcfg.get('api_fallback_on_error', True) is True and tcfg.get('api_hedge', True) is not False
                and not _all_cached(segments, cache_path)):
            backup = _pick_backup_api_provider(tcfg, provider)
            if backup is not None:
                b_prov, b_key, b_model, b_url, b_timeout = backup
                ask = _HedgedAsk(primary_ask, lambda prompt: _api_call(
                    prompt, b_key, b_model, temperature, b_prov, b_url, b_timeout,
                    api_retries=1, allow_model_fallback=False), label=f'{b_prov}/{b_model}')
        return translate_semantic(
            segments, ask,
            cfg if cfg.get('pacing_config') else translation_cfg, cache_path=cache_path,
            identity=[provider, model, api_base_url, temperature],
            film_hint=film_hint, name_hint=name_hint)
    chunk_size = max(1, int(chunk_size or 40))
    if provider_key == "tokenrouter" and chunk_size > 20:
        log(f"TokenRouter free de timeout voi lo lon; giam chunk_size {chunk_size} -> 20 dong/luot.", "warn")
        chunk_size = 20
    log(f"Dich qua API provider={provider_key}, model='{model}', chunk_size={chunk_size}.", "info")
    lock = spoken_header(film_hint, name_hint)
    escape_note = (
        "QUAN TRONG voi TokenRouter: Tra ve JSON hop le va moi ky tu khong thuoc ASCII "
        "trong ban dich tieng Viet phai viet bang escape JSON \\\\uXXXX "
        "(vi du: \"Xin ch\\\\u00e0o\"). Khong de ky tu co dau truc tiep trong output.\n\n"
        if provider_key == "tokenrouter" else ""
    )

    cache = ChunkCache(cache_path)
    n = len(segments)
    total_chunks = max(1, (n + chunk_size - 1) // chunk_size)
    done = 0
    long_lines = 0                 # số dòng vẫn dài hơn nhịp lồng tiếng sau rút gọn
    prev_context: List[str] = []   # vài dòng dịch trước đó để giữ mạch

    for i in range(0, n, chunk_size):
        chunk = segments[i:i + chunk_size]
        src_lines = []
        for s in chunk:
            spk = f"[{s.speaker}] " if s.speaker else ""
            src_lines.append(f"{spk}{s.text}")

        ckey = ChunkCache.key(i, src_lines)
        vi = cache.get(ckey)
        if vi is not None:
            cleaned_vi = _clean_vi_lines(vi)
            if cleaned_vi != vi:
                cache.put(ckey, cleaned_vi)
            vi = cleaned_vi
            bad = _cjk_line_numbers(vi)
            if bad:
                log(f"Cache lô {i//chunk_size+1}/{total_chunks} còn tiếng Trung "
                    f"ở dòng {_bad_line_summary(bad)} -> bỏ cache và dịch lại.", "warn")
                cache.discard(ckey)
                vi = None

        if vi is None or len(vi) != len(chunk):
            log(f"(api:{provider_key}) lo {i//chunk_size+1}/{total_chunks} - dang goi {model}...", "info")
            ctx = ""
            if prev_context:
                ctx = ("Ngữ cảnh (các câu tiếng Việt VỪA dịch trước đó, để giữ mạch & "
                       "xưng hô nhất quán):\n- " + "\n- ".join(prev_context[-context_lines:]) + "\n\n")

            cps = max(0.0, float(chars_per_sec or 0.0))
            budget_note = ""
            payload = src_lines
            if cps > 0:
                budget_note = (
                    " Moi dong co truong max_chars: day la GIOI HAN THAT ve so "
                    "ky tu, vi giong doc chi co dung bay nhieu thoi gian. Dong "
                    "nao dai hon se bi doc voi roi cat cut giua chung. Hay viet "
                    "gon, khau ngu, bo tu dem va trang tu thua; van giu nguyen "
                    "ten rieng, con so, chu-vi va quan he nhan vat. Chi vuot "
                    "gioi han khi khong con cach nao dien dat du nghia.\n"
                )
                payload = [
                    {"text": line, "max_chars": char_budget(seg, cps)}
                    for line, seg in zip(src_lines, chunk)
                ]

            from ..vi_reflow import prompt_group_hint
            group_note = prompt_group_hint(chunk)
            prompt = (
                lock +
                ctx +
                escape_note +
                f"Dịch thành THOẠI LỒNG TIẾNG tiếng Việt {len(src_lines)} dòng "
                f"phụ đề dưới đây. Mỗi phần tử JSON = một nhịp đọc trên màn hình, "
                f"không viết thành đoạn văn hay bài báo. "
                f"Trả về JSON array gồm ĐÚNG {len(src_lines)} chuỗi, cùng thứ tự. "
                "Không dùng dấu ba chấm (... hoặc …); nếu câu bị cắt mảnh thì "
                "dịch cả câu Việt tự nhiên rồi chia vào từng phần tử, ngắt ở "
                "dấu phẩy/mệnh đề, không ngắt '... tôi' / 'đã...', không lặp chữ.\n"
                + group_note + "\n"
                + budget_note + "\n"
                + json.dumps(payload, ensure_ascii=False)
            )

            raw = _api_call(prompt, api_key, model, temperature, provider,
                            api_base_url, api_timeout)
            vi, keep = _vi_from_api_raw(raw, len(chunk))
            if vi is None and keep:
                bad = [n + 1 for n in range(len(chunk)) if n not in keep]
                log(f"Lô {i//chunk_size+1}: API trả còn tiếng Trung ở dòng "
                    f"{_bad_line_summary(bad)} -> giữ dòng sạch, dịch lại "
                    "đúng các dòng đó.", "warn")
            elif vi is None:
                # Cả lô còn Hán/không parse: gọi lại CẢ LÔ, prompt gọn (mảng
                # chuỗi, không object max_chars) vì NIM hay echo đúng field text.
                log(f"Lô {i//chunk_size+1}: lô đầu chưa sạch, dịch lại cả lô một lần...", "warn")
                retry_prompt = (
                    lock + ctx + escape_note +
                    f"Dịch thành THOẠI LỒNG TIẾNG ĐÚNG {len(src_lines)} dòng phụ đề. "
                    "Trả về JSON array gồm đúng số chuỗi tiếng Việt, cùng thứ tự. "
                    "CẤM trả lại chữ Hán/Trung; cấm chép nguyên văn nguồn; "
                    "cấm viết thành đoạn văn. Tên riêng phiên âm chữ Latin.\n"
                    + json.dumps(src_lines, ensure_ascii=False)
                )
                raw = _api_call(retry_prompt, api_key, model, temperature, provider,
                                api_base_url, api_timeout)
                vi, keep = _vi_from_api_raw(raw, len(chunk))
                if vi is None and keep:
                    bad = [n + 1 for n in range(len(chunk)) if n not in keep]
                    log(f"Lô {i//chunk_size+1}: API trả còn tiếng Trung ở dòng "
                        f"{_bad_line_summary(bad)} -> giữ dòng sạch, dịch lại "
                        "đúng các dòng đó.", "warn")

            if vi is None:
                # Thử lại từng dòng để không vỡ số lượng
                if not keep:
                    log(f"Lô {i//chunk_size+1}: số dòng không khớp, dịch lại từng câu...", "warn")
                vi = []
                for line_no, s in enumerate(chunk, 1):
                    if line_no - 1 in keep:
                        vi.append(keep[line_no - 1])
                        continue
                    translated = ""
                    last_one = ""
                    for retry in range(3):
                        if retry == 0:
                            ask = (
                                lock + escape_note +
                                "Dịch 1 dòng phụ đề sau thành THOẠI LỒNG TIẾNG tiếng Việt, "
                                "khẩu ngữ nghe được, câu liền mạch, không dùng dấu ba chấm "
                                "(... hoặc …), không viết như bài báo. "
                                "BẮT BUỘC trả về JSON array có đúng 1 chuỗi tiếng Việt. "
                                "Kết quả KHÔNG được chứa chữ Hán/Trung; tên riêng phải "
                                "phiên âm hoặc Việt hoá bằng chữ Latin. Nếu nguồn chỉ là "
                                "tiếng đệm/tiếng cười như 嗯, 嘿嘿 thì chuyển thành cách "
                                "nói/ngắt tiếng Việt tự nhiên.\nNguồn: "
                                + json.dumps([s.text], ensure_ascii=False)
                            )
                        else:
                            ask = (
                                lock + escape_note +
                                "Lần trước bạn trả chữ Hán hoặc không đúng JSON. "
                                "Chỉ dịch thành thoại tiếng Việt, JSON array đúng 1 chuỗi, "
                                "không chữ Hán, không chép nguồn, không viết bài báo.\nNguồn: "
                                + json.dumps([s.text], ensure_ascii=False)
                            )
                        r = _api_call(
                            ask, api_key, model, temperature, provider,
                            api_base_url, api_timeout)
                        one = _parse_json_lines(r, 1)
                        last_one = normalize_vi_subtitle_text(one[0] if one else "")
                        if last_one and not _contains_cjk(last_one):
                            translated = last_one
                            break
                        log(f"Lô {i//chunk_size+1}, dòng {line_no}: bản dịch vẫn còn "
                            "tiếng Trung, thử lại...", "warn")
                    if not translated:
                        sample = (last_one or s.text or "")[:80]
                        raise RuntimeError(
                            f"Lô {i//chunk_size+1}, dòng {line_no} vẫn chưa dịch sang "
                            f"tiếng Việt sạch sau khi thử lại: {sample}")
                    vi.append(translated)

            if vi and looks_like_document_vi(vi):
                log(f"Lô {i//chunk_size+1}: nghi dịch kiểu văn bản/bài báo "
                    "-> hỏi lại 1 lần theo thoại lồng tiếng.", "warn")
                retry_spoken = (
                    lock + ctx + escape_note +
                    "Bản vừa rồi bị dịch kiểu VĂN BẢN/bài báo. Làm lại thành "
                    "THOẠI LỒNG TIẾNG: khẩu ngữ, mỗi phần tử JSON một nhịp đọc, "
                    "không nối nghị luận. "
                    f"Trả về JSON array ĐÚNG {len(src_lines)} chuỗi, cùng thứ tự.\n"
                    + json.dumps(payload, ensure_ascii=False)
                )
                try:
                    raw2 = _api_call(retry_spoken, api_key, model, temperature,
                                     provider, api_base_url, api_timeout)
                    vi2, _keep2 = _vi_from_api_raw(raw2, len(chunk))
                    if vi2 and (not looks_like_document_vi(vi2)
                                or essay_hit_count(vi2) < essay_hit_count(vi)):
                        vi = vi2
                except Exception as e:
                    log(f"Không hỏi lại được lô văn bản ({e}) — giữ bản vừa có.",
                        "warn")

            # Mốc độ dài trong prompt chỉ là gợi ý và model thường vượt. Đo trên
            # 4 video thật: đặt 15 ký tự/giây nhưng bản dịch ra 21-23. Ép lại ở
            # đây, trước khi ghi cache, để lần chạy sau không dùng lại bản dài.
            if shorten_long_lines_enabled and cps > 0 and vi:
                got = {k + 1: t for k, t in enumerate(vi)}
                still = shorten_long_lines(
                    chunk, got, cps,
                    lambda prompt: _api_call(prompt, api_key, model, temperature,
                                             provider, api_base_url, api_timeout),
                    label=f"Lô {i//chunk_size+1}/{total_chunks}: ")
                vi = [got.get(k + 1, vi[k]) for k in range(len(vi))]
                long_lines += still

            cache.put(ckey, vi)

        for s, t in zip(chunk, vi):
            if t:
                s.text = normalize_vi_subtitle_text(t)
        prev_context.extend([t for t in vi if t])
        del prev_context[:-8]        # chỉ dùng vài dòng cuối làm ngữ cảnh
        done += len(chunk)
        log(f"Đã dịch {done}/{n} dòng", "info")

    log("Dịch xong.", "ok")
    if long_lines:
        log(f"Còn {long_lines}/{n} dòng dài hơn thời lượng cho phép - bước lồng "
            "tiếng sẽ tự tăng tốc đọc để bù.", "warn")
    if translation_cfg is not None:
        from ..vi_cues import finalize_spoken_vi_cues

        def _ask(prompt: str) -> str:
            return _api_call(prompt, api_key, model, temperature, provider,
                             api_base_url, api_timeout)

        try:
            n_clean = finalize_spoken_vi_cues(segments, translation_cfg, _ask)
            if n_clean:
                log(f"Đã chia lại {n_clean} dòng SRT Việt theo ngữ pháp "
                    "(giữ mốc).", "ok")
        except InterruptedError:
            raise
        except Exception as exc:
            log(f"Chia lại SRT Việt lỗi ({exc}); giữ bản dịch 1-1.", "warn")
    return segments
