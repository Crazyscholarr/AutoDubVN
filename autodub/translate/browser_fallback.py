"""Switch failed API cues to Gemini Web without losing successful or human work."""
from __future__ import annotations

import copy
from pathlib import Path
from tempfile import TemporaryDirectory

from ..utils import log, raise_if_cancelled
from .cache import TranslationIncomplete
from .content_cache import CueCheckpoint
from .resume import artifact_paths, load_glossary


def _record_ready(source, record, glossary, cfg):
    if record.get("status") != "ok":
        return False
    from . import semantic
    obj = semantic._translation_object(dict(cues=[[source.index, record.get("text_vi")]]))
    human = bool(record.get("human") or record.get("edited_by") == "human")
    try:
        semantic.translated_validator([source], {source.index:0},
            {} if human else glossary, cfg.get("name_policy","han_viet"),
            allow_source_fallback=False)(obj)
    except (ValueError, TypeError, KeyError):
        return False
    return True


def _apply_saved(segments, original, pending, cache_path):
    saved = CueCheckpoint(artifact_paths(cache_path)["cues"], {})
    for source, dst, candidate in zip(original, segments, pending):
        record = saved.get(source) or {}
        if record.get("status") not in {"ok", "warning"}:
            continue
        if (candidate.index, candidate.start, candidate.end) != (source.index, source.start, source.end):
            raise ValueError("Gemini đã thay đổi ID hoặc mốc cue nguồn.")
        dst.text = record["text_vi"]
        dst.translation_warning = record.get("warning", "") if record["status"] == "warning" else ""
        dst.semantic_group = record.get("semantic_group") or candidate.semantic_group
        dst.allowed_source_names = tuple(record.get("allowed_source_names") or ())


def recover_with_browser(segments, original, cfg, *, cache_path=None, failure=None,
                         film_hint="", name_hint="", chars_per_sec=0.,
                         shorten_long_lines_enabled=True):
    # A temporary checkpoint gives CLI callers the same partial preservation
    # when they did not request a persistent cache.
    if cache_path is None:
        with TemporaryDirectory(prefix="autodub-browser-") as directory:
            return recover_with_browser(segments, original, cfg,
                cache_path=str(Path(directory) / "movie.translate_cache.json"),
                failure=failure, film_hint=film_hint, name_hint=name_hint,
                chars_per_sec=chars_per_sec,
                shorten_long_lines_enabled=shorten_long_lines_enabled)
    checkpoint = CueCheckpoint(artifact_paths(cache_path)["cues"], {})
    glossary = load_glossary(artifact_paths(cache_path)["glossary"], cfg)
    ready = {c.index:_record_ready(c, checkpoint.get(c) or {}, glossary, cfg) for c in original}
    failed_ids = set(getattr(failure, "unresolved_cue_ids", ()) or ())
    failed_ids.update(c.index for c in segments if c.translation_warning)
    if failure is not None and not failed_ids:
        failed_ids.update(c.index for c, src in zip(segments, original)
                          if c.text == src.text)
    requested = set(cfg.get("semantic_retry_cue_ids") or ())
    if requested:
        failed_ids.intersection_update(requested)
    targets, accepted = [], []
    for source, translated in zip(original, segments):
        record = checkpoint.get(source) or {}
        if record.get("human") or record.get("edited_by") == "human":
            continue
        if (ready[source.index] and not requested and not translated.translation_warning
                and (source.index not in failed_ids or not isinstance(failure, TranslationIncomplete))):
            continue
        if source.index in failed_ids or record.get("status") in {"failed", "warning"}:
            if requested and source.index not in requested:
                continue
            if int(record.get("browser_fallback_attempts", 0)) < 2:
                targets.append(source.index)
        elif translated.text != source.text and not translated.translation_warning:
            accepted.append((source, dict(record, status="ok", text_vi=translated.text,
                warning="", semantic_group=translated.semantic_group,
                allowed_source_names=translated.allowed_source_names)))
    if accepted:
        checkpoint.save(accepted)
    if not targets:
        if all(ready.values()) and not requested:
            _apply_saved(segments, original, original, cache_path)
            return segments
        if failure is not None:
            raise failure
        raise TranslationIncomplete(sorted(failed_ids), len(original),
            unresolved_cue_ids=sorted(failed_ids), retry_exhausted=True)
    raise_if_cancelled()
    log(f"API còn {len(targets)} câu lỗi; tự mở Gemini để dịch riêng các câu này.", "warn")
    browser_cfg = copy.deepcopy(cfg)
    browser_cfg.update(provider="browser", semantic_translation=True,
        browser_fallback_on_error=False, semantic_browser_fallback=True,
        semantic_retry_cue_ids=targets, semantic_manual_retry=True,
        semantic_glossary_prepass=False, semantic_workers=1,
        semantic_run_attempts=2, semantic_transport_retries=0)
    # Keep strict pacing budgets and source clocks; only the provider changes.
    pending = copy.deepcopy(original)
    profile = Path(cfg.get("browser_profile") or "browser_profile")
    if not profile.is_absolute():
        profile = Path(__file__).resolve().parents[2] / profile
    from .browser import translate_via_browser
    try:
        translate_via_browser(pending, str(profile),
            channel=cfg.get("browser_channel") or "msedge",
            wait_reply=int(cfg.get("wait_reply") or 120),
            reset_every=int(cfg.get("reset_every") or 10), cache_path=cache_path,
            chars_per_sec=chars_per_sec, film_hint=film_hint, name_hint=name_hint,
            shorten_long_lines_enabled=shorten_long_lines_enabled,
            translation_cfg=browser_cfg)
    except TranslationIncomplete:
        raise
    except RuntimeError as exc:
        saved = CueCheckpoint(artifact_paths(cache_path)["cues"], {})
        remaining = [c.index for c in original
                     if not _record_ready(c, saved.get(c) or {}, glossary, cfg)]
        if not remaining:
            raise
        incomplete = TranslationIncomplete(remaining, len(original),
            unresolved_cue_ids=remaining, retry_exhausted=True)
        incomplete.provider_error = str(exc)
        raise incomplete from exc
    finally:
        # An interrupted browser may already have saved several good answers.
        # Preserve partials for the caller's review UI, but never copy a hole.
        _apply_saved(segments, original, pending, cache_path)
    return segments
