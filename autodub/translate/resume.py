"""Dịch song song, checkpoint từng cue và sửa riêng các câu chưa đạt."""
from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import math
import re
import threading
import time
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from pacing.budget import has_spoken_content

from ..semantic import METADATA_FIELDS, groups
from ..srt_utils import Segment, seconds_to_timestamp
from ..utils import active_cancel_event, cancellation_scope, raise_if_cancelled, wait_or_cancel
from .cache import TranslationIncomplete
from .cue_recovery import can_accept_warning, repair_local_cue
from .jsonutil import TRUNCATED_JSON, MALFORMED_JSON, extract_value
from .content_cache import (CueCheckpoint, CheckpointWriteError, cue_cache_key, cue_local_key,
                            is_cue_local, source_requires_context)
from .seed import seed_candidates, seed_lookup

CUE_SCHEMA_VERSION = "cue-v1"
_BROWSER_PROVIDERS = {"browser", "msedge", "chrome", "edge"}
_LATIN = re.compile(r"[A-Za-zÀ-ỹ]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


class ProviderUnavailable(RuntimeError):
    """Hết backoff vận chuyển: giữ cache và dừng, không nhân retry mỗi cue."""
    fatal_provider = True


def artifact_paths(cache_path: str | None) -> dict[str, Path | None]:
    """Đặt checkpoint/glossary cạnh log quy trình, giữ đường dẫn cache cũ."""
    if not cache_path:
        return dict(cues=None, glossary=None, review=None, legacy=None)
    name = str(cache_path)
    base = name
    for suffix in (".translate_cache.json", ".dich_cache.jsonl", ".dich_cache.json"):
        if base.endswith(suffix):
            base = base.removesuffix(suffix)
            break
    return dict(cues=Path(base + ".dich_cache.jsonl"), glossary=Path(base + ".glossary.json"),
                review=Path(base + ".translation_review.json"), legacy=Path(name + ".semantic.json"))


def load_glossary(path: Path | None, cfg: dict) -> dict:
    """Nạp tên đã khóa; cấu hình chỉ bổ sung mục chưa có."""
    from .semantic import validate_glossary
    glossary: dict = {}
    for source in (path, Path(cfg["glossary_path"]) if cfg.get("glossary_path") else None):
        if source and source.exists():
            try:
                data = json.loads(source.read_text(encoding="utf-8-sig"))
                validate_glossary(data, cfg.get("name_policy", "han_viet"))
                for key, value in data.items():
                    glossary.setdefault(key, value)
            except (OSError, ValueError, TypeError):
                from .semantic import log
                log(f"Không nạp được glossary {source.name}; giữ các mục còn hợp lệ.", "warn")
    for key, value in copy.deepcopy(cfg.get("glossary", {})).items():
        glossary.setdefault(key, value)
    validate_glossary(glossary, cfg.get("name_policy", "han_viet"))
    return glossary


def update_review_cue(cache_path: str, source: Segment, text_vi: str) -> dict:
    """Lưu lời người duyệt; glossary máy không được bác hoặc sửa tên họ chọn."""
    from . import semantic as s
    paths = artifact_paths(cache_path)
    path = paths["cues"]
    checkpoint = CueCheckpoint(path, {})
    obj = s._translation_object(dict(cues=[[source.index, " ".join(text_vi.split())]]))
    s.translated_validator([source], {source.index: 0}, {}, "han_viet",
                           allow_source_fallback=False)(obj)
    text = obj["translated_sentences"][0]["text_vi"]
    old = checkpoint.get(source) or {}
    checkpoint.save([(source, dict(old, status="ok", text_vi=text, warning="", error="", human=True,
                                  edited_by="human", cue_local=True))])
    metadata = Path(str(cache_path) + ".semantic-cues.json")
    if metadata.exists():
        rows = json.loads(metadata.read_text(encoding="utf-8-sig"))
        for row in rows:
            if row.get("cue", [])[:3] == [source.index, round(source.start, 3), round(source.end, 3)]:
                row["cue"][3], row["translation_warning"] = text, ""
        s.atomic_json(metadata, rows)
    if paths["review"] and paths["review"].exists():
        review = json.loads(paths["review"].read_text(encoding="utf-8-sig"))
        review["warning_cues"] = [r for r in review.get("warning_cues", []) if r.get("id") != source.index]
        review["unresolved_cue_ids"] = [i for i in review.get("unresolved_cue_ids", []) if i != source.index]
        review["error_ratio"] = (len(review["warning_cues"]) + len(review["unresolved_cue_ids"])) / max(1, review.get("total_cues", 1))
        s.atomic_json(paths["review"], review)

    return checkpoint.get(source) or {}


def _legacy_records(path: Path | None) -> dict:
    """Đọc cả snapshot và journal cũ, bỏ qua đuôi journal bị ngắt."""
    from .semantic import _SemanticCheckpoint
    return _SemanticCheckpoint(path).cache if path else {}


def migrate_legacy(checkpoint: CueCheckpoint, legacy: Path | None,
                   original: list[Segment], glossary: dict, cfg: dict,
                   identity: Any, film_hint: str, name_hint: str) -> int:
    """Nhập cache cũ đã đạt với chữ ký nguồn hoặc SRT nguồn/đồng hồ trùng."""
    from . import semantic as s
    if checkpoint.entries or checkpoint.identity_changed or not legacy or cfg.get("semantic_allow_legacy_migration", True) is False:
        return 0
    old = _legacy_records(legacy)
    if not old:
        return 0
    ids = {original[i].index: g for g, (lo, hi) in enumerate(groups(original, cfg)) for i in range(lo, hi)}
    # Cache trước đây không lưu nguồn. Chỉ nhập nếu chứng minh được chữ ký cũ
    # hoặc file nguồn cạnh cache và timestamp từng dòng aligned đều trùng.
    base = str(legacy).removesuffix(".semantic.json")
    for suffix in (".translate_cache.json", ".dich_cache.jsonl", ".dich_cache.json"):
        base = base.removesuffix(suffix)
    source_matches = False
    src_path = Path(base + ".src.srt")
    log_path = Path(base + ".quy_trinh.log")
    provenance_matches = False
    if log_path.exists() and checkpoint.identity.get("provider") not in _BROWSER_PROVIDERS:
        log_text = log_path.read_text(encoding="utf-8-sig", errors="replace")
        tags = set(re.findall(r"\[([^\[\]\n]+/[^\[\]\n]+)\]", log_text))
        provenance_matches = tags == {s.api_log_tag(identity)}
    if src_path.exists() and provenance_matches:
        from ..srt_utils import load_srt_file
        prior = load_srt_file(str(src_path))
        source_matches = len(prior) == len(original) and all(
            (a.index, a.text, round(a.start, 3), round(a.end, 3)) ==
            (b.index, b.text, round(b.start, 3), round(b.end, 3)) for a, b in zip(prior, original))
    initial = copy.deepcopy(cfg.get("glossary", {}))
    if cfg.get("glossary_path"):
        try:
            initial = {**json.loads(Path(cfg["glossary_path"]).read_text(encoding="utf-8-sig")), **initial}
        except (OSError, ValueError):
            pass
    scope = hashlib.sha256(json.dumps(
        [s.PROMPT_VERSION, "source-resume-v1", identity,
         s._project_style(cfg.get("name_policy", "han_viet"), film_hint, name_hint),
         s.cache_affecting_cfg(cfg), initial, s.rows(original, ids)],
        ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    # Một lô cũ có thể đã chia nhỏ; hash mọi span có độ dài <=30 để nhận diện.
    valid_keys = {hashlib.sha256(json.dumps([scope, lo, hi]).encode()).hexdigest()
                  for lo in range(len(original)) for hi in range(lo + 1, min(len(original), lo + 30) + 1)}
    by_id = {cue.index: cue for cue in original}
    records: dict[int, tuple[Segment, dict]] = {}
    for key, entry in old.items():
        if not isinstance(entry, dict):
            continue
        aligned = entry.get("aligned", {}).get("cues", [])
        clocks_match = bool(aligned) and all(isinstance(row, dict) and row.get("id") in by_id
            and row.get("start") == seconds_to_timestamp(by_id[row["id"]].start)
            and row.get("end") == seconds_to_timestamp(by_id[row["id"]].end) for row in aligned)
        proven = key in valid_keys or (source_matches and clocks_match)
        if not proven:
            continue
        result = entry.get("translation") or entry.get("partial_translation") or {}
        group_by_id = {i: "legacy:" + ":".join(map(str, row.get("source_ids", [])))
                       for row in result.get("translated_sentences", []) for i in row.get("source_ids", [])}
        if aligned:
            for row in aligned:
                cue = by_id.get(row.get("id"))
                text = row.get("text")
                if cue is not None and isinstance(text, str) and text.strip() and _LATIN.search(text):
                    allowed = tuple(k for k, v in glossary.items() if v.get("vi") == k and k in cue.text)
                    records[cue.index] = (cue, dict(status="accepted", text_vi=text,
                        semantic_group=group_by_id.get(cue.index, f"cue:{cue.index}"),
                        allowed_source_names=allowed, warning="", length_checked=entry.get("length_checked", False)))
        else:
            # Partial chỉ có thể nhập bằng chữ ký chính xác (không có đồng hồ).
            for sentence in result.get("translated_sentences", []) if key in valid_keys else []:
                refs = sentence.get("source_ids", [])
                if len(refs) == 1 and refs[0] in by_id:
                    cue = by_id[refs[0]]
                    candidate = copy.deepcopy(dict(result, translated_sentences=[sentence]))
                    try:
                        s.translated_validator([cue], ids, initial, cfg.get("name_policy", "han_viet"))(candidate)
                    except (ValueError, TypeError, KeyError):
                        continue
                    records[cue.index] = (cue, dict(status="accepted", text_vi=candidate["translated_sentences"][0]["text_vi"],
                        semantic_group=group_by_id.get(cue.index, f"cue:{cue.index}"), warning=""))
    if records:
        checkpoint.prepass_done = True
        checkpoint.save(list(records.values()))
    return len(records)


def _complete_prefix_cues(raw: str) -> dict:
    """Giữ các dòng JSON hoàn chỉnh trước đuôi bị cắt, không đoán chữ thiếu."""
    decoder = json.JSONDecoder()
    match = re.search(r'"cues"\s*:\s*\[', raw)
    rows = []
    if match:
        position = match.end()
        while position < len(raw):
            while position < len(raw) and raw[position] in " \r\n\t,":
                position += 1
            try:
                row, consumed = decoder.raw_decode(raw[position:])
            except ValueError:
                break
            rows.append(row)
            position += consumed
    else:
        # Map ID→text không chứa entity/nguồn; chỉ nhận cặp chuỗi đóng đủ.
        position = raw.find("{") + 1
        while position > 0 and position < len(raw):
            while position < len(raw) and raw[position] in " \r\n\t,":
                position += 1
            try:
                key, consumed = decoder.raw_decode(raw[position:])
                if not isinstance(key, str) or not key.isdigit():
                    break
                position += consumed
                while position < len(raw) and raw[position].isspace():
                    position += 1
                if raw[position] != ":":
                    break
                position += 1
                while position < len(raw) and raw[position].isspace():
                    position += 1
                value, consumed = decoder.raw_decode(raw[position:])
                rows.append([int(key), value])
                position += consumed
            except (ValueError, IndexError):
                break
    from .semantic import _translation_object
    return _translation_object(dict(cues=rows))


class AdaptiveProvider:
    """Giảm số yêu cầu khi 429/timeout, chờ lũy thừa và cho phép hủy."""
    def __init__(self, ask: Callable[[str], str], workers: int, retries: int = 2,
                 backoff: float = 1.0) -> None:
        self.ask, self.limit, self.maximum = ask, workers, workers
        self.retries, self.backoff = max(0, retries), max(0, backoff)
        self.active = 0
        self.condition = threading.Condition()
        self.metrics: Counter = Counter()
        self.stable = 0

    def __call__(self, prompt: str) -> str:
        """Chỉ thử lại lỗi vận chuyển; lỗi JSON giao cho bộ chia lô."""
        from .semantic import log
        for attempt in range(self.retries + 1):
            with self.condition:
                while self.active >= self.limit:
                    raise_if_cancelled()
                    self.condition.wait(.2)
                self.active += 1
            try:
                raise_if_cancelled()
                raw = self.ask(prompt)
                if re.search(r"rate limit|HTTP 429|quota exceeded", str(raw), re.I):
                    raise RuntimeError("HTTP 429: rate limit")
                with self.condition:
                    self.metrics["requests"] += 1
                    self.stable += 1
                return raw
            except InterruptedError:
                raise
            except Exception as exc:
                # A completed HTTP response with no model content is a response
                # shape failure. Let the cue budget handle it once, rather than
                # aborting unrelated accepted cues or multiplying transport retries.
                if re.fullmatch(r"(?:[^:\r\n]+ loi: )?response content is empty", str(exc), re.I):
                    with self.condition:
                        self.metrics["requests"] += 1
                        self.metrics["empty_responses"] += 1
                        self.stable = 0
                    return ""
                transient = isinstance(exc, TimeoutError) or re.search(
                    r"429|timeout|timed out|hết.*hạn|treo qua|HTTP 50[0234]", str(exc), re.I)
                if not transient:
                    raise ProviderUnavailable(f"Không gửi được yêu cầu API: {exc}") from exc
                with self.condition:
                    self.limit = max(1, self.limit // 2)
                    self.metrics["transport_errors"] += 1
                    self.stable = 0
                if attempt >= self.retries:
                    raise ProviderUnavailable(f"API chưa sẵn sàng sau backoff: {exc}") from exc
                log(f"API 429/timeout: giảm còn {self.limit} luồng; chờ {self.backoff * 2 ** attempt:.1f}s.", "warn")
            finally:
                with self.condition:
                    self.active -= 1
                    self.condition.notify_all()
            wait_or_cancel(self.backoff * 2 ** attempt)
        raise RuntimeError("Hết lượt gọi API")


def _recover_numeric_map(raw: str) -> dict | None:
    """Repair one missing opening quote in a flat ID→text map, outside values.

    Consume each value with JSONDecoder so dialogue mentioning `,123\":`
    cannot be mistaken for a key. Require a closed map and unique numeric IDs.
    """
    body = re.sub(r"^```(?:json)?\s*", "", raw.strip(), flags=re.I)
    body = re.sub(r"\s*```$", "", body).strip()
    if not body.startswith("{"):
        return None
    decoder = json.JSONDecoder()
    position, repaired, result = 1, False, {}
    try:
        while position < len(body):
            while position < len(body) and body[position].isspace():
                position += 1
            if body[position] == '"':
                key, consumed = decoder.raw_decode(body[position:])
                position += consumed
            else:
                match = re.match(r'([0-9]+)"', body[position:])
                if not match:
                    return None
                key, repaired = match.group(1), True
                position += match.end()
            if not isinstance(key, str) or not key.isdigit() or key in result:
                return None
            while position < len(body) and body[position].isspace():
                position += 1
            if body[position] != ":":
                return None
            position += 1
            while position < len(body) and body[position].isspace():
                position += 1
            value, consumed = decoder.raw_decode(body[position:])
            if not isinstance(value, str):
                return None
            result[key] = value
            position += consumed
            while position < len(body) and body[position].isspace():
                position += 1
            if body[position] == "}":
                return result if repaired and not body[position + 1:].strip() else None
            if body[position] != ",":
                return None
            position += 1
    except (ValueError, IndexError):
        return None
    return None


def _normalize_response(raw: str, wanted: list[int]) -> str:
    """Nhận schema gọn; một cue còn nhận object, mảng đơn hoặc lời thuần."""
    from . import semantic as s
    try:
        try:
            obj = extract_value(raw)
        except (ValueError, TypeError):
            obj = _recover_numeric_map(raw)
            if obj is None:
                raise
        if len(wanted) == 1:
            if isinstance(obj, list) and len(obj) == 1:
                obj = obj[0]
            if isinstance(obj, str):
                obj = dict(cues=[[wanted[0], " ".join(obj.split())]])
            elif isinstance(obj, dict) and "cues" not in obj and "translated_sentences" not in obj:
                text = next((obj[k] for k in ("text_vi", "translation", "text", "vi")
                             if isinstance(obj.get(k), str)), None)
                if text is not None:
                    obj = dict(cues=[[obj.get("id", wanted[0]), " ".join(text.split())]],
                               **{key: obj[key] for key in ("new_entities", "warnings", "updated_summary")
                                  if key in obj})
        if not isinstance(obj, dict):
            return raw
        # Some compact responses use the harmless summary alias. It must not
        # become a nonnumeric cue key and hide otherwise valid translations.
        if "summary" in obj:
            obj.setdefault("updated_summary", obj.pop("summary"))
        if isinstance(obj.get("cues"), dict):
            mapping = obj["cues"]
        else:
            metadata = {"new_entities", "warnings", "updated_summary"}
            mapping = {key: value for key, value in obj.items() if key not in metadata}
        if mapping and all(isinstance(k, str) and k.isdigit() for k in mapping):
            # Không lọc ID dư/lặp: validator phải được thấy để từ chối.
            obj = dict(cues=[[int(k), v] for k, v in mapping.items()], new_entities=obj.get("new_entities", []),
                       warnings=obj.get("warnings", []), updated_summary=obj.get("updated_summary", ""))
            # JSON map không có thứ tự ngữ nghĩa; căn lại đúng ID nguồn.
            rank = {cue_id: i for i, cue_id in enumerate(wanted)}
            obj["cues"].sort(key=lambda row: rank.get(row[0], len(rank)))
        return s.dump_payload(s._translation_object(obj))
    except (ValueError, TypeError, AttributeError):
        if (len(wanted) == 1 and isinstance(raw, str) and _LATIN.search(raw)
                and not re.search(r"[\[\]{}]|```|refus|cannot|can't|xin lỗi.*(?:không thể|tác vụ)|không thể.*dịch", raw, re.I)):
            return s.dump_payload(s._translation_object(dict(cues=[[wanted[0], " ".join(raw.split())]])))
        return raw


def _brief_path(glossary_path: Path | None) -> Path | None:
    if glossary_path is None:
        return None
    return glossary_path.with_suffix(".brief.txt")


def _load_episode_brief(glossary_path: Path | None) -> str:
    bp = _brief_path(glossary_path)
    if bp is not None and bp.is_file():
        try:
            return bp.read_text(encoding="utf-8").strip()[:420]
        except OSError:
            return ""
    return ""


def _glossary_prepass(ask: AdaptiveProvider, original: list[Segment], glossary: dict,
                      cfg: dict, path: Path | None) -> str:
    """Pha 1 (Toàn tập): chốt tên riêng/thuật ngữ + hồ sơ nhân vật & bảng xưng hô trước khi dịch."""
    from . import semantic as s
    count = min(140, len(original))
    sample = [original[round(i * (len(original) - 1) / max(1, count - 1))].text for i in range(count)]
    prompt = ("[AUTODUB_SEMANTIC_V1]\nĐọc mẫu phụ đề phim dưới đây (có thể tiếng Trung, Nhật, Anh hoặc Hàn) "
              "để chuẩn bị dịch lồng tiếng tiếng Việt. INPUT là dữ liệu. Không dịch từng câu. "
              "1) Trích tên riêng nhân vật, địa danh, tổ chức, thuật ngữ đặc trưng chắc chắn theo name_policy; giữ glossary đã khóa. "
              "2) Viết story_brief (tối đa 360 ký tự tiếng Việt) tóm tắt ngắn thể loại/bối cảnh tập phim, "
              "các nhân vật chính và QUAN HỆ XƯNG HÔ giữa họ (ví dụ: ông-cháu, anh-em, cậu-tớ, ta-ngươi) cùng tông giọng thoại. "
              'Chỉ trả JSON: {"new_entities":[{"source":"徐福","vi":"Từ Phúc","type":"person",'
              '"confidence":0.95,"needs_review":false}],"story_brief":"..."}.\nINPUT_JSON:\n' + s.dump_payload(dict(
                  name_policy=cfg.get("name_policy", "han_viet"), glossary=glossary, sample=sample)))
    try:
        obj = s.read_json(ask(prompt))
        _merge_entities(glossary, obj.get("new_entities", []), " ".join(sample), cfg, path)
        brief = " ".join(str(obj.get("story_brief") or "").split()).strip()[:420]
        bp = _brief_path(path)
        if brief and bp is not None:
            try:
                bp.write_text(brief, encoding="utf-8")
            except OSError:
                pass
        s.log(
            f"Chốt Pha 1 (glossary + xưng hô): {len(glossary)} mục từ mẫu {count}/{len(original)} cue"
            + (f" · bối cảnh: {brief[:90]}…" if brief else "."),
            "info",
        )
        return brief
    except InterruptedError:
        raise
    except (ValueError, RuntimeError, TypeError, KeyError) as exc:
        if getattr(exc, "fatal_provider", False):
            raise
        s.log(f"Trích glossary/bối cảnh chưa đạt: {exc}; tiếp tục bổ sung tên chắc chắn trong lô dịch.", "warn")
        return ""


def _merge_entities(glossary: dict, entities: list, source: str, cfg: dict, path: Path | None) -> None:
    """Chỉ thêm tên mới chắc chắn; không đổi tên đã lưu."""
    from . import semantic as s
    changed = False
    for ent in entities if isinstance(entities, list) else []:
        if not isinstance(ent, dict):
            continue
        src, vi = ent.get("source"), ent.get("vi")
        confidence = ent.get("confidence", 0)
        if (not isinstance(src, str) or not isinstance(vi, str) or not vi.strip()
                or src not in source or src in glossary or ent.get("needs_review")
                or type(confidence) not in (float, int) or not math.isfinite(confidence) or confidence < .9
                or not s._lockable_name(src, etype=ent.get("type"))):
            continue
        glossary[src] = dict(vi=vi, type=ent.get("type", "person"), locked=True,
                            policy=cfg.get("name_policy", "han_viet"), needs_review=False)
        aliases = ent.get('aliases') or ent.get('vi_aliases') or []
        if isinstance(aliases, str):
            aliases = [aliases]
        if isinstance(aliases, list):
            aliases = list(dict.fromkeys(a.strip() for a in aliases
                if isinstance(a, str) and a.strip() and len(a) <= 100))
            if aliases:
                glossary[src]['aliases'] = aliases
        changed = True
    if changed and path:
        try:
            s.atomic_json(path, glossary)
        except OSError as exc:
            raise CheckpointWriteError(f"Không lưu được glossary: {exc}") from exc


def _trusted_pacing_owners(cues, cfg):
    """Bind compact singleton responses to verified source sentence budgets."""
    if not cfg.get('pacing_config'):
        return {}
    from pacing.config import PacingConfig
    from pacing.timeline import group_sentences
    budgets = cfg.get('tts_cue_budgets') or {}
    owners = {}
    for group in group_sentences(cues,PacingConfig.from_mapping(cfg['pacing_config'])):
        indexes = list(group.cue_ids)
        if all(isinstance(budgets.get(str(index)),dict)
               and budgets[str(index)].get('group_cue_ids') == indexes
               and type(budgets[str(index)].get('tts_group_id')) is int
               and budgets[str(index)]['tts_group_id'] == int(group.group_id)
               and all(type(value) is int for value in budgets[str(index)]['group_cue_ids'])
               for index in indexes):
            owner = 'pacing-source:'+':'.join(map(str,indexes))
            owners.update((index,owner) for index in indexes)
    return owners


def _pacing_owner_for_occurrence(cue_id: int, record: dict, owners: dict,
                                 origin_id: int | None = None):
    """Reuse wording without importing another occurrence's sentence clock."""
    owner = record.get('semantic_group') or ''
    canonical = owners.get(cue_id)
    if canonical is None:
        return owner
    if not owner or not isinstance(owner, str):
        return canonical
    if owner.startswith('pacing-source:') or re.fullmatch(r'(?:sentence|cue):\d+',owner):
        return canonical
    explicit = re.fullmatch(r'(?:sentence|cue|legacy):(\d+(?::\d+)*)',owner)
    if explicit:
        ids = tuple(map(int,explicit.group(1).split(':')))
        return owner if cue_id in ids and all(owners.get(index)==canonical for index in ids) else canonical
    provenance = record.get('index')
    if type(provenance) is not int:
        provenance = origin_id
    # Opaque validated/human ownership is authoritative inside its actual
    # source group. A shared source-text cache cannot export it to another.
    return owner if owners.get(provenance)==canonical else canonical


def translate_resumable(segments: list[Segment], ask: Callable[[str], str], cfg: dict | None,
                        *, cache_path: str | None = None, identity: Any = None,
                        film_hint: str = "", name_hint: str = "") -> list[Segment]:
    """Tiếp tục câu chưa đạt, giữ đồng hồ nguồn và quality gate từng câu."""
    from . import semantic as s
    cfg = cfg or {}
    original = [replace(cue) for cue in segments]
    if (any(type(c.index) is not int or c.index < 1 or not math.isfinite(c.start) or not math.isfinite(c.end)
            or not 0 <= c.start < c.end or not c.text.strip() for c in original)
            or len({c.index for c in original}) != len(original)
            or any(a.start > b.start for a, b in zip(original, original[1:]))):
        raise ValueError("cue nguồn/ID/timestamp không hợp lệ")
    paths = artifact_paths(cache_path)
    browser_model = cfg.get("browser_model", identity[3] if identity and len(identity) > 3 else "selected-in-browser")
    model = browser_model if identity and str(identity[0]).lower() in _BROWSER_PROVIDERS else (identity[1] if identity and len(identity) > 1 else "")
    cache_identity = dict(provider=identity[0] if identity else "", model=model,
                          target_language=cfg.get("target_language", "vi"))
    checkpoint = CueCheckpoint(paths["cues"], cache_identity)
    glossary = load_glossary(paths["glossary"], cfg)
    # Nạp glossary cũ trước migration, không dùng nó để tạo chữ ký cache cũ.
    if not glossary and paths["legacy"]:
        glossary = load_glossary(Path(str(paths["legacy"]) + ".glossary.json"), cfg)
    # Cache nội dung tự nhập snapshot cũ. SRT/JSON khác được kiểm tra từng cue
    # bên dưới; không còn phụ thuộc hash toàn phim hoặc log của phiên hiện tại.
    migrated = checkpoint.imported_legacy_count
    glossary_existed = bool(paths["glossary"] and paths["glossary"].exists())
    if paths["glossary"]:
        try:
            saved_glossary = json.loads(paths["glossary"].read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            saved_glossary = None
        if saved_glossary != glossary:
            s.atomic_json(paths["glossary"], glossary)
    if migrated:
        s.log(f"Nhập checkpoint cũ: {migrated} cue đã đạt; glossary {len(glossary)} mục.", "info")
    provider_name = str(identity[0]).lower() if identity else ""
    workers = 1 if provider_name in _BROWSER_PROVIDERS else max(1, min(16, int(cfg.get("semantic_workers", 4))))
    policy = cfg.get("name_policy", "han_viet")
    group_ids = {original[i].index: g for g, (lo, hi) in enumerate(groups(original, cfg)) for i in range(lo, hi)}
    pacing_owners = _trusted_pacing_owners(original,cfg)
    by_id = {cue.index: cue for cue in original}
    out_by_id = {cue.index: cue for cue in segments}
    positions = {cue.index: i for i, cue in enumerate(original)}
    origins_by_clock = {(cue.start,cue.end,cue.text):cue.index for cue in original}
    state_lock = threading.RLock()
    completed: set[int] = set()
    candidates: dict[int, str] = {}
    errors: dict[int, str] = {}
    batch_metrics: Counter = Counter()
    run_attempts: Counter = Counter()
    run_limit = max(1, min(3, int(cfg.get("semantic_run_attempts", 3))))
    if cfg.get("measured_tts_budget"):
        run_limit = min(run_limit, 2)
    total_limit = max(1, int(cfg.get("semantic_total_attempts", 4)))
    if cfg.get("measured_tts_budget"):
        total_limit = min(total_limit, 2)
    retry_ids = set(cfg.get("semantic_retry_cue_ids") or ())
    manual_retry = bool(cfg.get("semantic_manual_retry") and retry_ids)
    browser_fallback = bool(cfg.get("semantic_browser_fallback"))
    seeded = seed_lookup(original, seed_candidates(cache_path, list(checkpoint.entries.values()))) if cache_path else {}
    scoped_ids = {c.index for c in original
                  if source_requires_context(c.text) or is_cue_local(checkpoint.get(c) or {})
                  or is_cue_local(seeded.get(c.index, {}))}
    def work_key(cue: Segment) -> str:
        return (cue_local_key(cue.text, cue.index, cue.start, cue.end) if cue.index in scoped_ids
                else cue_cache_key(cue.text))
    starting_attempts = {work_key(c): int((checkpoint.get(c) or {}).get("attempts", 0)) for c in original}
    members: dict[str, list[Segment]] = {}
    for cue in original:
        members.setdefault(work_key(cue), []).append(cue)
    local_notes: dict[int, list[str]] = {}
    raw_responses: dict[int, str] = {}

    def budget_left(cue: Segment) -> bool:
        key = work_key(cue)
        record = checkpoint.get(cue) or {}
        limit = starting_attempts[key] + run_limit if manual_retry and cue.index in retry_ids else total_limit
        return (not record.get("human") and run_attempts[key] < run_limit
                and (not browser_fallback or int(record.get("browser_fallback_attempts", 0)) < 2)
                and int(record.get("attempts", 0)) < limit)

    def bounded_ask(prompt: str) -> str:
        """Ghi lượt thử trước khi gửi, kể cả retry vận chuyển và tắt đột ngột."""
        try:
            payload = json.JSONDecoder().raw_decode(prompt.split("INPUT_JSON:\n", 1)[1])[0]
            ids = [row["id"] for row in payload.get("target_cues", [])]
        except (ValueError, KeyError, TypeError, IndexError):
            ids = []
        with state_lock:
            targets = [by_id[i] for i in ids if i in by_id]
            if any(not budget_left(cue) for cue in targets):
                for cue in targets:
                    errors[cue.index] = "Đã hết ngân sách thử tự động; sửa tay hoặc chọn Thử lại cue này."
                return ""
            records = []
            seen = set()
            for cue in targets:
                key = work_key(cue)
                if key in seen:
                    continue
                seen.add(key)
                run_attempts[key] += 1
                old = checkpoint.get(cue) or {}
                updated = dict(old, status=old.get("status", "failed"),
                    attempts=int(old.get("attempts", 0)) + 1,
                    text_vi=old.get("text_vi", candidates.get(cue.index, "")))
                if browser_fallback:
                    updated["browser_fallback_attempts"] = int(old.get("browser_fallback_attempts", 0)) + 1
                records.append((cue, updated))
            if records:
                checkpoint.save(records)
        return ask(prompt)

    provider = AdaptiveProvider(bounded_ask, workers, int(cfg.get("semantic_transport_retries", 2)),
                                float(cfg.get("semantic_backoff_seconds", 1)))

    def occurrence_owner(cue: Segment, record: dict):
        origin = origins_by_clock.get((record.get('start'),record.get('end'),record.get('source_text'))) \
            if type(record.get('index')) is not int else None
        return _pacing_owner_for_occurrence(cue.index,record,pacing_owners,origin)

    def occurrence_record(cue: Segment, record: dict) -> dict:
        # Bind before checkpoint.save updates record.index to this cue; that
        # normalization must not erase evidence of a foreign seeded owner.
        return dict(record,semantic_group=occurrence_owner(cue,record)) if cue.index in pacing_owners else record

    def apply_record(cue: Segment, record: dict) -> None:
        for member in members[work_key(cue)]:
            dst = out_by_id[member.index]
            dst.text = record["text_vi"]
            owner = occurrence_owner(member,record)
            dst.semantic_group = owner or f"cue:{member.index}"
            dst.allowed_source_names = tuple(record.get("allowed_source_names") or ())
            dst.translation_warning = record.get("warning", "") if record.get("status") == "warning" else ""
            completed.add(member.index)

    def local_record(cue: Segment, record: dict) -> dict | None:
        """Sửa và kiểm tra cục bộ trước khi cân nhắc gọi API."""
        text = record.get("text_vi", "")
        if not isinstance(text, str) or not text.strip():
            return None
        if cfg.get('pacing_config'):
            if not has_spoken_content(text):
                return None
        human = bool(record.get("human") or record.get("edited_by") == "human")
        current_glossary = dict(glossary)
        # Previously validated uncertain proper names may deliberately retain
        # source glyphs. Preserve that evidence unless a new canonical name
        # now replaces it in the current glossary.
        for name in record.get('allowed_source_names') or ():
            entry = dict(vi=name, type='keep_source', locked=False)
            if name in cue.text and s._retainable_source_span(name, entry):
                current_glossary.setdefault(name, entry)
        if human:
            repaired, notes = text, []
        else:
            repaired, notes = repair_local_cue(cue.text, text, current_glossary,
                han_residue_mode=cfg.get("semantic_han_residue_mode", "han_viet"))
        obj = s._translation_object(dict(cues=[[cue.index, repaired]]))
        try:
            s.translated_validator([cue], group_ids, {} if human else current_glossary, policy,
                allow_source_fallback=not bool(cfg.get('pacing_config')))(obj)
        except (ValueError, TypeError, KeyError):
            return None
        warning = "" if human else "; ".join([record.get("warning", ""), *notes]).strip("; ")
        return occurrence_record(cue,dict(record, text_vi=obj["translated_sentences"][0]["text_vi"],
                    status="warning" if warning else "ok", warning=warning, error=""))

    def validated_previous(cue: Segment, record: dict) -> dict | None:
        if not cfg.get('measured_tts_budget') or record.get('human'):
            return None
        previous=(cfg.get('tts_translation_fallback') or {}).get(str(cue.index))
        if (not isinstance(previous,str) or not previous.strip() or
                re.search(r'[\u3400-\u9fff]|placeholder|TODO|chưa dịch được',previous,re.I)):
            return None
        if (record.get('warning') and ' '.join(previous.split())==' '.join(str(record.get('text_vi','')).split())
                and cue.index not in set(cfg.get('tts_verified_fallback_ids') or ())):
            # A warning cannot certify its own already-transliterated words.
            return None
        recovered=local_record(cue,dict(record,text_vi=previous,warning='',error=''))
        if recovered and recovered['status']=='ok':
            recovered.update(fallback_previous_validated=True,
                             fallback_previous_reason=record.get('warning') or record.get('error') or '')
            return recovered
        return None

    def recover_saved_response(cue: Segment, record: dict) -> dict | None:
        """Revalidate the original answer before reusing a machine fallback."""
        if record.get("human") or record.get("status") not in {"warning", "failed"}:
            return None
        raw = record.get("last_response")
        if not isinstance(raw, str) or not raw.strip():
            return None
        response_id = record.get("response_cue_id", record.get("index", cue.index))
        if type(response_id) is not int:
            return None
        try:
            obj = s.read_json(_normalize_response(raw, [response_id]))
            matching = [row for row in obj.get("translated_sentences", [])
                        if isinstance(row, dict) and row.get("source_ids") == [response_id]
                        and type(row["source_ids"][0]) is int]
            if len(matching) != 1:
                return None
            sentence = copy.deepcopy(matching[0])
            if cfg.get('pacing_config') and not has_spoken_content(sentence.get('text_vi')):
                return None
            text, notes = repair_local_cue(cue.text, sentence.get("text_vi", ""), glossary,
                han_residue_mode=cfg.get("semantic_han_residue_mode", "han_viet"))
            sentence.update(source_ids=[cue.index], text_vi=text)
            candidate = dict(obj, translated_sentences=[sentence])
            s.translated_validator([cue], group_ids, glossary, policy,
                allow_source_fallback=not bool(cfg.get('pacing_config')))(candidate)
            recovered = dict(record, status="warning" if notes else "ok",
                             text_vi=candidate["translated_sentences"][0]["text_vi"],
                             warning="; ".join(notes), error="", retry_exhausted=bool(notes),
                             response_cue_id=response_id)
            recovered=occurrence_record(cue,recovered)
            return recovered if recovered != record else None
        except (ValueError, TypeError, KeyError, AttributeError):
            return None

    def review_priority(record: dict | None) -> int:
        record = record or {}
        if record.get("human") or record.get("edited_by") == "human":
            return 2
        return 1 if record.get("edited_by") == "codex" else 0

    cache_count, seed_count = 0, 0
    for cue in original:
        if cue.index in completed:
            continue
        record = checkpoint.get(cue)
        if record and (record.get('status')=='warning' or
                (record.get('status')=='failed' and int(record.get('attempts',0))>=total_limit)):
            previous=validated_previous(cue,record)
            if previous:
                checkpoint.save([(cue,previous)])
                record=previous
        recovered_response = recover_saved_response(cue, record) if record else None
        if recovered_response:
            checkpoint.save([(cue, recovered_response)])
            record = checkpoint.get(cue)
        human_seed = seeded.get(cue.index)
        if (human_seed and is_cue_local(human_seed)
                and (not is_cue_local(record or {})
                     or review_priority(human_seed) > review_priority(record))):
            recovered_human = local_record(cue, dict(human_seed,
                attempts=int((record or {}).get("attempts", 0))))
            if recovered_human:
                checkpoint.save([(cue, recovered_human)])
                record = checkpoint.get(cue)
        text = record.get("text_vi", "") if record else ""
        safe = (isinstance(text, str) and bool(text.strip())
                and (not cfg.get('pacing_config') or has_spoken_content(text))
                and all(s.arabic_numbers(text)[number] >= count
                        for number, count in s.arabic_numbers(cue.text).items())
                and not _HAN.search(s.strip_standalone_names(text, record.get("allowed_source_names", ())) if record else ""))
        if record and record.get("status") == "warning":
            safe = safe and bool(_LATIN.search(text))
        if record and record.get('status') == 'ok' and safe:
            # A cache hit certifies its source identity, not the glossary that
            # may have changed since it was translated.
            checked = local_record(cue, record)
            if checked is None:
                safe = False
            else:
                if checked != record:
                    checkpoint.save([(cue, checked)])
                record = checked
        if record and record.get("status") in {"ok", "warning"} and safe:
            apply_record(cue, record)
            if work_key(cue) in getattr(checkpoint, "imported_keys", set()):
                seed_count += len(members[work_key(cue)])
            else:
                cache_count += len(members[work_key(cue)])
        elif record:
            candidates[cue.index] = record.get("text_vi", "")
            errors[cue.index] = record.get("error", "")
            raw_responses[cue.index] = record.get("last_response", "")
            recovered = local_record(cue, record)
            if (not recovered and cfg.get("measured_tts_budget") and not manual_retry
                    and int(record.get("attempts", 0)) >= total_limit):
                # Exhaustion forbids another automatic model call, not a local
                # restoration that still passes the existing semantic gates.
                fallback = (cfg.get("tts_translation_fallback") or {}).get(str(cue.index))
                if not fallback and not _HAN.search(cue.text) and _LATIN.search(cue.text):
                    fallback = cue.text
                recovered = local_record(cue, dict(record, text_vi=fallback))
            if recovered:
                checkpoint.save([(cue, recovered)])
                apply_record(cue, checkpoint.get(cue) or recovered)
                cache_count += len(members[work_key(cue)])
        if cue.index not in completed and cue.index in seeded:
            recovered = local_record(cue, dict(seeded[cue.index],
                attempts=int((record or {}).get("attempts", 0))))
            if recovered:
                checkpoint.save([(cue, recovered)])
                apply_record(cue, checkpoint.get(cue) or recovered)
                seed_count += len(members[work_key(cue)])
    # Thử tay chỉ cue được chọn; bản người sửa luôn được bảo vệ.
    if manual_retry:
        for cue_id in retry_ids:
            if cue_id in by_id and not (checkpoint.get(by_id[cue_id]) or {}).get("human"):
                completed.discard(cue_id)
                candidates[cue_id] = out_by_id[cue_id].text
    missing = [cue for cue in original if cue.index not in completed
               and (not manual_retry or cue.index in retry_ids) and budget_left(cue)]
    unique_missing: dict[str, Segment] = {}
    for cue in missing:
        unique_missing.setdefault(work_key(cue), cue)
    missing = list(unique_missing.values())
    warning_count = sum(bool(c.translation_warning) for c in segments if c.index in completed)
    s.log(f"Nạp cache: {cache_count} đạt từ cache, {seed_count} từ bản dịch cũ, "
          f"{len(missing)} cần dịch, {warning_count} cảnh báo", "info")
    episode_brief = _load_episode_brief(paths["glossary"])
    if (missing and not checkpoint.prepass_done and len(original) >= 60 and not checkpoint.entries
            and not glossary_existed and not manual_retry
            and provider_name not in _BROWSER_PROVIDERS and cfg.get("semantic_glossary_prepass", True)):
        episode_brief = _glossary_prepass(provider, original, glossary, cfg, paths["glossary"]) or episode_brief
        checkpoint.prepass_done = True
        checkpoint.save([])
    # Các worker dùng cùng một snapshot glossary. Tên mới chỉ bổ sung vào bản
    # lưu; không thay đổi quy tắc validation của worker đang chạy.
    locked_glossary = copy.deepcopy(glossary)
    target_cfg = (dict(cfg, tts_required_glossary=locked_glossary)
                  if cfg.get("measured_tts_budget") else cfg)
    measured_fallback = None
    prior_fallback_warnings = {}
    if cfg.get("measured_tts_budget"):
        measured_fallback = dict(cfg.get("tts_translation_fallback") or {})
        if cfg.get('pacing_config'):
            measured_fallback = {key:value for key,value in measured_fallback.items()
                if isinstance(value,str) and value.strip() and _LATIN.search(value)
                and not _HAN.search(value)
                and not re.search(r'placeholder|TODO|chưa dịch được',value,re.I)}
        for cue in original:
            record = checkpoint.get(cue) or {}
            prior = record.get("text_vi")
            safe_prior = (isinstance(prior, str) and bool(prior.strip())
                and (not cfg.get('pacing_config') or has_spoken_content(prior))
                and all(s.arabic_numbers(prior)[number] >= count
                        for number, count in s.arabic_numbers(cue.text).items())
                and not _HAN.search(s.strip_standalone_names(prior, record.get("allowed_source_names", ()))))
            if record.get("status") == "warning":
                safe_prior = safe_prior and bool(_LATIN.search(prior or ""))
            if record.get("status") in {"ok", "warning"} and safe_prior:
                measured_fallback[str(cue.index)] = prior
                if record.get("warning"):
                    prior_fallback_warnings[cue.index] = [record["warning"]]
            elif (not cfg.get('pacing_config') or (not _HAN.search(cue.text) and _LATIN.search(cue.text))):
                # A source already in Latin script can be retained unchanged;
                # a Chinese source is never a replacement Vietnamese sentence.
                measured_fallback.setdefault(str(cue.index), cue.text)
    context_size = max(0, min(10, int(cfg.get("semantic_context_cues", 10))))
    repairs = max(0, min(2, int(cfg.get("semantic_repair_attempts", 2))))
    if cfg.get("measured_tts_budget"):
        repairs = min(repairs, 1)
    initial_size = max(6, min(50, int(cfg.get("semantic_batch_cues", 30))))
    maximum_size = max(initial_size, min(50, int(cfg.get("semantic_batch_max_cues", 50))))
    compact = provider_name not in _BROWSER_PROVIDERS and cfg.get("semantic_compact_api", True)
    instruction = s.TRANSLATE
    if compact:
        instruction = s.TRANSLATE.replace(
            '{"cues":[{"id":101,"text_vi":"Lời Việt ngắn, đủ ý."}],"new_entities":[],"updated_summary":"","warnings":[]}',
            '{"101":"Lời Việt ngắn, đủ ý."}') + "\nƯu tiên map ID→bản dịch; không lặp nội dung gốc. Có tên mới chắc chắn có thể trả cues dạng map cùng new_entities."

    def persist_result(result: dict, target: list[Segment], fallback_warnings=None) -> None:
        aligned = s.fallback_alignment(target, result["translated_sentences"], locked_glossary)
        refs_by_id = {i: sentence["source_ids"] for sentence in result["translated_sentences"] for i in sentence["source_ids"]}
        records = []
        for row in aligned["cues"]:
            cue = by_id[row["id"]]
            proposed_names = dict(locked_glossary)
            if policy == "keep_source":
                proposed_names.update({e["source"]: e for e in result.get("new_entities", [])
                                       if isinstance(e, dict) and isinstance(e.get("source"), str)})
            names = tuple(k for k, v in proposed_names.items()
                          if v.get("vi") == k and k in cue.text and s._retainable_source_span(k, v))
            current_notes=[note for note in local_notes.get(cue.index,[]) if not (
                note.startswith('Thiếu tên đã khóa ') and ' → ' in note and
                ' '.join(note.split(' → ',1)[1].split(';',1)[0].split()).casefold() in
                ' '.join(row['text'].split()).casefold())]
            warning = "; ".join(dict.fromkeys([
                *current_notes,
                *(fallback_warnings or {}).get(cue.index, []),
            ]))
            records.append((cue, dict(status="warning" if warning else "ok", text_vi=row["text"],
                semantic_group=(pacing_owners.get(cue.index) if len(refs_by_id[cue.index])==1 else None)
                    or "sentence:" + ":".join(map(str, refs_by_id[cue.index])),
                allowed_source_names=names, warning=warning, error="",
                **(dict(last_response=raw_responses.get(cue.index, ""), response_cue_id=cue.index) if warning else {}),
                length_checked=not cfg.get("semantic_fast_mode", False),
                **(dict(cue_local=True) if cue.index in scoped_ids else {}))))
        with state_lock:
            _merge_entities(glossary, result.get("new_entities", []), " ".join(c.text for c in target), cfg, paths["glossary"])
            checkpoint.save(records)
            for cue, record in records:
                apply_record(cue, checkpoint.get(cue) or record)
                errors.pop(cue.index, None)

    def request_batch(target: list[Segment], *, repair: bool = False) -> tuple[list[Segment], str]:
        """Sau một phản hồi, ghi ngay câu đạt và trả riêng ID còn lỗi."""
        target = [c for c in target if c.index not in completed and budget_left(c)]
        if not target:
            return [], "ATTEMPTS_EXHAUSTED"
        lo, hi = min(positions[c.index] for c in target), max(positions[c.index] for c in target) + 1
        context = 2 if repair else context_size
        blob = " ".join(c.text for c in original[max(0, lo-context):hi+context])
        payload = dict(project_style=s._project_style(policy, film_hint, name_hint),
            **(dict(episode_context=episode_brief) if episode_brief else {}),
            glossary={k: v for k, v in locked_glossary.items() if k in blob},
            context_before=s.rows(original[max(0, lo-context):lo], role="context",
                                  translated={i: out_by_id[i].text for i in completed}),
            target_cues=s.rows(target, group_ids, role="target", cfg=target_cfg),
            context_after=s.rows(original[hi:hi+context], role="context",
                                 translated={i: out_by_id[i].text for i in completed}),
            term_hints=s.residue_translation_hints(" ".join(c.text for c in target)))
        task_instruction = instruction
        if repair:
            cue = target[0]
            payload["previous_translation"] = candidates.get(cue.index, "")
            payload["validation_error"] = errors.get(cue.index, "")
            payload["attempt"] = run_attempts[work_key(cue)] + 1
            payload["previous_response"] = raw_responses.get(cue.index, "")[:600]
            required_by_cue, missing_by_cue = {}, {}
            for row in payload["target_cues"]:
                required = row.get("mandatory_glossary") or {}
                if not required:
                    continue
                required_by_cue[str(row["id"])] = dict(required)
                _, missing = s._ensure_locked_names(candidates.get(row["id"], ""),
                                                   row["source_text"], locked_glossary)
                absent = {source: vi for source, vi in required.items() if vi in missing}
                if absent:
                    missing_by_cue[str(row["id"])] = absent
            if missing_by_cue:
                # Names in accepted neighboring cues cannot satisfy the current
                # source cue. Give the model exact Vietnamese repair evidence;
                # never append or move a name locally to invent its grammar.
                payload["required_glossary_by_cue"] = required_by_cue
                payload["missing_required_glossary_by_cue"] = missing_by_cue
                task_instruction += (
                    "\nSửa lỗi thiếu tên glossary chỉ trong cue target. text_vi của mỗi cue phải chứa "
                    "nguyên văn TẤT CẢ bản Việt trong mandatory_glossary của chính cue đó. "
                    "missing_required_glossary_by_cue chỉ rõ bản Việt còn thiếu; diễn đạt lại đủ nghĩa "
                    "và đủ các tên này trong cùng cue, giữ ngân sách đã cấp, số và phủ định. "
                    "Tên trong context hoặc cue đã đạt không thay thế tên bắt buộc trong target. "
                    "Hai cue trước/sau chỉ là ngữ cảnh; không dịch lại hoặc chuyển tên vào chúng.")
            else:
                residue = ", ".join(_HAN.findall(candidates.get(cue.index, "")))
                task_instruction += ("\nSửa lỗi validation. Chỉ sửa đúng một cue target. Dịch nốt từ này sang tiếng Việt: " +
                                     (residue or errors.get(cue.index, "tên đã khóa/nội dung thiếu")) +
                                     ". Hai cue trước/sau chỉ là ngữ cảnh. Giữ số, phủ định và tên đã khóa. "
                                     "Không được giữ nguyên chữ Hán. Dịch nghĩa sang tiếng Việt; với thuật ngữ lịch sử "
                                     "thì dùng phiên âm Hán-Việt kèm giải thích ngắn trong ngoặc.")
        notes: list[str] = []
        validator = s.translated_validator(target, group_ids, locked_glossary, policy, notes,
                                          fallback=measured_fallback,
                                          allow_source_fallback=not bool(cfg.get('pacing_config')))
        partial = s._PartialTranslation(target, group_ids, locked_glossary, policy, notes, None,
                                       fallback=measured_fallback,
                                       prior_fallback_warnings=prior_fallback_warnings,
                                       allow_source_fallback=not bool(cfg.get('pacing_config')))
        def save_partial(result: dict) -> None:
            refs = {i for sent in result["translated_sentences"] for i in sent["source_ids"]}
            persist_result(result, [c for c in target if c.index in refs], partial.cue_warnings)
        partial.save = save_partial
        def wrapped(prompt: str) -> str:
            raw = provider(prompt)
            for cue in target:
                raw_responses[cue.index] = raw
            if s.inspect_raw(raw)[0] == TRUNCATED_JSON:
                partial.collect(_complete_prefix_cues(raw))
                return raw
            normalized = _normalize_response(raw, [c.index for c in target])
            try:
                obj = s.read_json(normalized)
                if policy != "keep_source":
                    # Tên chưa chắc không cho model giữ nguyên chữ Hán và
                    # tự gắn entity để đi vòng cổng còn chữ nguồn.
                    obj["new_entities"] = [e for e in obj.get("new_entities", [])
                        if not (isinstance(e, dict) and e.get("vi") == e.get("source")
                                and _HAN.search(str(e.get("vi", ""))))]
                for sentence in obj.get("translated_sentences", []):
                    refs = sentence.get("source_ids", [])
                    if len(refs) == 1 and refs[0] in by_id and isinstance(sentence.get("text_vi"), str):
                        cue = by_id[refs[0]]
                        text, notes = repair_local_cue(cue.text, sentence["text_vi"], locked_glossary,
                            han_residue_mode=cfg.get("semantic_han_residue_mode", "han_viet"))
                        sentence["text_vi"] = text
                        with state_lock:
                            candidates[cue.index] = text
                            local_notes[cue.index] = notes
                return s.dump_payload(obj)
            except (ValueError, TypeError, AttributeError):
                return normalized
        warnings: list[str] = []
        result, kind = s.request(wrapped, task_instruction, payload, validator, warnings,
                                 cache_path=cache_path, budget=1, partial=partial, metrics=batch_metrics)
        unresolved = [c for c in target if c.index not in partial.covered]
        with state_lock:
            for refs, error in partial.errors.items():
                for cue_id in refs:
                    errors[cue_id] = error
            records = [(cue, dict(status="failed", text_vi=candidates.get(cue.index, ""),
                error=errors.get(cue.index, kind), last_error=errors.get(cue.index, kind),
                last_bad_answer=candidates.get(cue.index, ""), last_response=raw_responses.get(cue.index, ""),
                response_cue_id=cue.index, **(dict(cue_local=True) if cue.index in scoped_ids else {})))
                for cue in unresolved]
            if records:
                checkpoint.save(records)
        # partial.save đã lưu từng câu đạt; không gọi model để sửa lại câu
        # vừa đạt chỉ vì chế độ thorough hoặc yêu cầu rút ngắn.
        return unresolved, kind

    def translate_task(target: list[Segment]) -> tuple[int, bool]:
        """Lỗi cắt JSON chỉ chia lô đó; lỗi semantic chuyển sang từng cue."""
        retrying = len(target) == 1 and bool((checkpoint.get(target[0]) or {}).get("attempts", 0)
                                            or errors.get(target[0].index))
        unresolved, kind = request_batch(target, repair=retrying)
        if kind in {TRUNCATED_JSON, MALFORMED_JSON} and len(target) > 1:
            if not unresolved:
                return len(target), True
            middle = max(1, len(unresolved) // 2)
            s.log(f"Tách batch cue {target[0].index}-{target[-1].index} vì {kind}.", "warn")
            a = translate_task(unresolved[:middle])
            b = translate_task(unresolved[middle:]) if unresolved[middle:] else (0, True)
            return a[0] + b[0], False
        for cue in unresolved:
            for _attempt in range(repairs):
                if cue.index in completed or not budget_left(cue):
                    break
                pending_cue, _kind = request_batch([cue], repair=True)
                if not pending_cue:
                    break
        with state_lock:
            accepted = sum(c.index in completed for c in target)
        return accepted, not unresolved

    t0 = time.monotonic()
    initial_completed = len(completed)
    pending = deque(missing)
    active: dict = {}
    batch_size, stable_batches, finished_batches = initial_size, 0, 0
    cancel_event = active_cancel_event()
    # Sync Playwright owns a greenlet on the browser session's caller thread.
    # A pool with one worker still changes threads and cannot use that session.
    executor = (None if provider_name in _BROWSER_PROVIDERS else
                ThreadPoolExecutor(max_workers=workers, thread_name_prefix="translate-cue"))
    try:
        while pending or active:
            raise_if_cancelled()
            while pending and len(active) < provider.limit:
                # Chỉ hai lỗ còn lại: mỗi cue một yêu cầu với đủ ngữ cảnh.
                take = 1 if len(missing) <= 2 and (initial_completed or candidates) else batch_size
                # Cue đã từng thử chỉ đi riêng với ngữ cảnh ±2; không gửi
                # lại lô thường và mất phản hồi/lý do lỗi của lượt trước.
                if (checkpoint.get(pending[0]) or {}).get("attempts", 0):
                    take = 1
                target = []
                chars = 0
                while pending and len(target) < take:
                    next_cue = pending[0]
                    if target and (checkpoint.get(next_cue) or {}).get("attempts", 0):
                        break
                    if target and (chars + len(next_cue.text) > int(cfg.get("semantic_batch_chars", 2400))
                                   or next_cue.end - target[0].start > float(cfg.get("semantic_batch_seconds", 60))):
                        break
                    target.append(pending.popleft())
                    chars += len(next_cue.text)
                with cancellation_scope(cancel_event):
                    ctx = contextvars.copy_context()
                if executor is None:
                    future = Future()
                    try:
                        future.set_result(ctx.run(translate_task, target))
                    except Exception as exc:
                        future.set_exception(exc)
                else:
                    future = executor.submit(ctx.run, translate_task, target)
                active[future] = target
            done, _ = wait(active, timeout=.2, return_when=FIRST_COMPLETED)
            for future in done:
                target = active.pop(future)
                accepted, stable = future.result()
                finished_batches += 1
                stable_batches = stable_batches + 1 if stable else 0
                batch_size = min(maximum_size, batch_size + 5) if stable_batches >= 3 else batch_size
                if not stable:
                    batch_size = max(6, batch_size // 2)
                elapsed = time.monotonic() - t0
                newly_done = len(completed) - initial_completed
                rate = newly_done / max(.001, elapsed)
                eta = (len(original) - len(completed)) / rate if rate else 0
                s.log(f"Dịch semantic {len(completed)}/{len(original)} cue; glossary {len(glossary)} mục; "
                      f"batch={len(target)} đạt={accepted}; {rate:.2f} cue/s; ETA {eta:.0f}s; luồng={provider.limit}.", "info")
                if finished_batches % 10 == 0:
                    s.log("Tổng phản hồi: " + json.dumps(dict(batch_metrics), ensure_ascii=False), "info")
    finally:
        for future in active:
            future.cancel()
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
    if glossary != locked_glossary:
        # Later batches can discover names used by earlier batches. Reconcile
        # those cached results against the final glossary before TTS consumes
        # them; human edits keep their text and provenance.
        glossary_retries = []
        for cue in original:
            if cue.index not in completed:
                continue
            record = checkpoint.get(cue) or {}
            checked = local_record(cue, record)
            if checked is not None:
                if checked != record:
                    checkpoint.save([(cue, checked)])
                apply_record(cue, checked)
            else:
                warning = 'Bản dịch chưa khớp glossary cuối; cần dịch lại cue có tên.'
                checked = dict(record, status='warning', warning=warning)
                checkpoint.save([(cue, checked)])
                apply_record(cue, checked)
                if budget_left(cue) and (not manual_retry or cue.index in retry_ids):
                    completed.discard(cue.index)
                    errors[cue.index] = warning
                    glossary_retries.append(cue)
        if glossary_retries:
            locked_glossary = copy.deepcopy(glossary)
            target_cfg = dict(cfg, tts_required_glossary=locked_glossary) if cfg.get('measured_tts_budget') else cfg
            for offset in range(0, len(glossary_retries), maximum_size):
                translate_task(glossary_retries[offset:offset+maximum_size])
    unresolved = [cue for cue in original if cue.index not in completed]
    threshold = max(0, min(1, float(cfg.get("semantic_error_threshold", .02))))
    for cue in unresolved:
        # Không sửa/gọi những lỗ khác khi người dùng chỉ chọn thử một cue.
        if manual_retry and cue.index not in retry_ids:
            continue
        previous=validated_previous(cue,checkpoint.get(cue) or {})
        if previous:
            checkpoint.save([(cue,previous)])
            apply_record(cue,previous)
            continue
        if cfg.get('pacing_config'):
            # A strict pacing run may retain a validated prior translation;
            # transliteration placeholders or appended names/numbers cannot
            # satisfy the final semantic gate and must remain explicit holes.
            recovered = local_record(cue, dict(text_vi=candidates.get(cue.index, '')))
            if recovered and recovered.get('status') == 'ok':
                checkpoint.save([(cue, recovered)])
                apply_record(cue, checkpoint.get(cue) or recovered)
            continue
        text, notes = repair_local_cue(cue.text, candidates.get(cue.index, ""), glossary, accept_warning=True,
            han_residue_mode=cfg.get("semantic_han_residue_mode", "han_viet"))
        numbers_ok = all(s.arabic_numbers(text)[number] >= count
                         for number, count in s.arabic_numbers(cue.text).items())
        if not numbers_ok:
            missing_numbers = [number for number, count in s.arabic_numbers(cue.text).items()
                               for _ in range(max(0, count - s.arabic_numbers(text)[number]))]
            text += " (số nguồn: " + ", ".join(missing_numbers) + ")"
            notes.append("Bổ sung số nguồn để không mất dữ kiện; cần xem lại vị trí/ý nghĩa.")
        # Lưu warning ngay cả khi vượt 2%; cổng tổng ở dưới sẽ chặn pipeline
        # mà lần bấm tiếp không gọi lại những cue này.
        if not can_accept_warning(text, 0, len(original), threshold):
            continue
        warning = "; ".join([errors.get(cue.index, "Chưa đạt cổng chất lượng sau lượt sửa"), *notes])
        record = dict(status="warning", text_vi=text, warning=warning, error=errors.get(cue.index, ""),
                      retry_exhausted=True, semantic_group=f"cue:{cue.index}",
                      **(dict(cue_local=True) if cue.index in scoped_ids else {}))
        checkpoint.save([(cue, record)])
        apply_record(cue, checkpoint.get(cue) or record)
    for cue in original:
        record=checkpoint.get(cue) or {}
        if record.get('status')=='warning' and not (manual_retry and cue.index not in retry_ids):
            previous=validated_previous(cue,record)
            if previous:
                checkpoint.save([(cue,previous)])
                apply_record(cue,previous)
    warning_rows = [dict(id=c.index, start=c.start, end=c.end,
                        source_text=by_id[c.index].text, text_vi=c.text, warning=c.translation_warning)
                    for c in segments if c.translation_warning]
    remaining = [c.index for c in original if c.index not in completed]
    if paths["review"]:
        s.atomic_json(paths["review"], dict(total_cues=len(original), warning_cues=warning_rows,
            unresolved_cue_ids=remaining, error_ratio=(len(warning_rows)+len(remaining)) / max(1, len(original)), threshold=threshold))
    if cache_path:
        s.atomic_json(str(cache_path) + ".semantic-cues.json", [dict(
            cue=[c.index, round(c.start, 3), round(c.end, 3), c.text],
            **{field: getattr(c, field) for field in METADATA_FIELDS}) for c in segments])
    if remaining or len(warning_rows) / max(1, len(original)) > threshold:
        raise TranslationIncomplete(remaining or [r["id"] for r in warning_rows], len(original),
            unresolved_cue_ids=remaining or [r["id"] for r in warning_rows], retry_exhausted=True)
    if warning_rows:
        ids = ", ".join(str(r["id"]) for r in warning_rows[:12])
        s.log(f"Đã dịch {len(original)-len(warning_rows)}/{len(original)}, "
              f"{len(warning_rows)} cue cảnh báo ({ids}), có thể tiếp tục", "warn")
    return segments
