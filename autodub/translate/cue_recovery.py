"""Sửa một cue đã dịch và kiểm tra điều kiện chấp nhận kèm cảnh báo."""
from __future__ import annotations

import math
import re
import unicodedata

from .cjk_residue import (
    RESIDUE_KEYS,
    _smart_replace,
    repair_residual_cjk,
    residue_translation_hints,
    source_has_tax_term,
    strip_standalone_names,
)
from .const import _CJK_RE
from .han_normalize import ISOLATED_FALLBACK, han_viet_run, normalize_glossary, normalize_han

_HAN_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_EDGE_PUNCT = " \t\r\n,.!?;:，。！？；：、…\"'“”‘’()（）[]【】"
_NAME_TYPES = frozenset({
    "person", "place", "location", "org", "organization", "family",
    "family_name", "clan", "title", "item", "ability", "technique", "skill",
    "skill_book", "creature", "plant", "cultivation_level", "faction", "group",
})
_TERMS = {
    "乃至": "thậm chí", "迂腐": "cổ hủ", "妄想": "ảo tưởng", "妄图": "toan",
    "妄言": "nói bừa", "妄动": "manh động", "狂妄": "ngông cuồng",
    "虚妄": "hão huyền", "猛然": "đột ngột", "猛烈": "dữ dội",
    "猛虎": "mãnh hổ", "凶猛": "hung dữ", "勇猛": "dũng mãnh",
    "猛攻": "tấn công dữ dội", "妄称": "tự xưng bừa",
}
_CONTEXTUAL = (
    ("妄", ("妄想",), "ảo tưởng"),
    ("妄", ("妄图",), "toan"),
    ("妄", ("妄言",), "nói bừa"),
    ("妄", ("妄动",), "manh động"),
    ("妄", ("狂妄",), "ngông cuồng"),
    ("妄", ("虚妄",), "hão huyền"),
    ("猛", ("猛然", "猛地"), "đột ngột"),
    ("猛", ("猛烈",), "dữ dội"),
    ("猛", ("猛虎",), "mãnh hổ"),
    ("猛", ("凶猛",), "hung dữ"),
    ("猛", ("勇猛",), "dũng mãnh"),
    ("猛", ("猛攻",), "dữ dội"),
    ("妄", ("妄称",), "bừa"),
)


def _has_latin(text: str) -> bool:
    """Nhận chữ Latin, gồm dấu tiếng Việt, không nhận chữ Cyrillic."""
    return any(ch.isalpha() and "LATIN" in unicodedata.name(ch, "") for ch in text)


def _name_entry(source: str, entry: dict) -> bool:
    """Chỉ nhận tên/cụm danh xưng đã biết, không nhận từ còn sót."""
    return (isinstance(source, str) and len(source) >= 2
            and source not in RESIDUE_KEYS and source not in _TERMS
            and str(entry.get("type") or "").lower() in (_NAME_TYPES | {""}))


def _allowed_names(source: str, glossary: dict) -> tuple[str, ...]:
    """Lấy tên được phép giữ chữ nguồn và thật sự có trong cue."""
    return tuple(src for src, entry in glossary.items()
                 if isinstance(entry, dict) and isinstance(src, str) and len(src) >= 2
                 and src in source and entry.get("vi") == src
                 and src not in RESIDUE_KEYS and src not in _TERMS
                 and (_name_entry(src, entry)
                      or entry.get("type") in {"uncertain_name", "keep_source"}))


def _extra_terms(source: str) -> dict[str, str]:
    """Chọn nghĩa của chữ đa nghĩa khi ngữ cảnh nguồn chỉ ra một nghĩa."""
    replacements = {src: vi for src, vi in _TERMS.items() if src in source}
    for token in {row[0] for row in _CONTEXTUAL}:
        senses = {vi for glyph, contexts, vi in _CONTEXTUAL
                  if glyph == token and any(context in source for context in contexts)}
        if len(senses) == 1:
            replacements[token] = senses.pop()
    return replacements


def _repair_terms(source: str, text: str, allowed_names: tuple[str, ...]) -> str:
    """Che cả cụm Hán chưa biết trước khi dùng bộ thay thế có sẵn."""
    if source_has_tax_term(source):
        text = _smart_replace(text, "摊丁入亩", "gộp thuế đinh vào thuế ruộng", whole_run=True)
    if not _has_latin(text):
        return text
    extras = _extra_terms(source)
    known = set(RESIDUE_KEYS) | set(extras) | set(residue_translation_hints(source))
    if source_has_tax_term(source):
        known.add("摊")
    protected: list[tuple[str, str]] = []

    def mask(match: re.Match[str]) -> str:
        run = match.group()
        if run in known:
            return run
        token = f"\x00HAN{len(protected)}\x00"
        protected.append((token, run))
        return token

    out = _HAN_RUN.sub(mask, text)
    out = repair_residual_cjk(out, allowed_names, source=source)
    if "猛攻" in source:
        out = _smart_replace(out, "猛 công", "tấn công dữ dội", whole_run=True)
    for src, vi in sorted(extras.items(), key=lambda pair: -len(pair[0])):
        # Model có thể giữ 妄 rồi đã dịch phần sau thành "tưởng.".
        # Khớp cả cách viết lai để không lặp từ do dấu câu dính cuối từ.
        words = vi.split()
        for length in range(len(words), 0, -1):
            suffix = r"\s+".join(re.escape(word) for word in words[-length:])
            pattern = re.escape(src) + r"\s*" + suffix + r"(?!\w)"
            for hybrid in dict.fromkeys(re.findall(pattern, out, flags=re.IGNORECASE)):
                out = _smart_replace(out, hybrid, vi, whole_run=True)
        out = _smart_replace(out, src, vi, whole_run=True)
    for token, run in protected:
        out = out.replace(token, run)
    return " ".join(out.split())


def _canonicalize_aliases(text: str, vi: str, aliases: list[str]) -> tuple[str, bool]:
    """Chuẩn hóa tên đầy đủ/biệt danh đã khai báo, giữ ranh giới từ."""
    alternatives: list[str] = []
    for alias in sorted(set([vi, *aliases]), key=len, reverse=True):
        parts = alias.split()
        if not parts:
            continue
        alternatives.append(r"\s+".join(re.escape(part) for part in parts))
    if not alternatives:
        return text, False
    pattern = r"(?<!\w)(?:" + "|".join(alternatives) + r")(?!\w)"
    out, count = re.subn(pattern, lambda match: vi, text, flags=re.IGNORECASE)
    return out, bool(count)


def _append_name(text: str, name: str, *, ambiguous: bool = False) -> str:
    """Thêm tên trước dấu kết câu, tránh làm mất lời Việt đã có."""
    match = re.search(r"([.!?。！？…]+[\"'”’)]*)$", text)
    ending = match.group() if match else ""
    body = text[:match.start()].rstrip() if match else text.rstrip()
    addition = f"({name})" if ambiguous else name
    return f"{body} {addition}{ending}".strip()


def repair_local_cue(
    source: str, text: str, glossary: dict, *, accept_warning: bool = False,
    han_residue_mode: str = "han_viet",
) -> tuple[str, list[str]]:
    """Sửa cue riêng; mọi sửa đoán vị trí/xóa chữ đều có cảnh báo.

    Hàm không bỏ qua cổng số, phủ định hay độ phủ; bên gọi vẫn kiểm tra chúng.
    Chữ Hán lẻ có âm đã biết được sửa trước API; cụm chưa biết chỉ sửa khi
    chấp nhận cảnh báo, kèm ghi rõ mất nghĩa hoặc phiên âm chưa chắc chắn.
    """
    if han_residue_mode not in {"han_viet", "remove"}:
        raise ValueError("han_residue_mode phải là han_viet hoặc remove")
    source, out = normalize_han(source), normalize_han(text)
    glossary = normalize_glossary(glossary)
    warnings: list[str] = []
    allowed = _allowed_names(source, glossary)
    # Thuật ngữ đã khóa cũng được thay; chỉ tên riêng mới được tự chèn thêm.
    for src, entry in sorted(glossary.items(), key=lambda pair: -len(pair[0])):
        if (isinstance(entry, dict) and entry.get("locked")
                and isinstance(entry.get("vi"), str) and entry["vi"].strip()
                and entry["vi"] != src
                and (src in source or (src == "摊丁入亩" and source_has_tax_term(source)))):
            out = _smart_replace(out, src, entry["vi"], whole_run=True)
    entries = [(src, entry) for src, entry in glossary.items()
               if isinstance(entry, dict) and entry.get("locked")
               and _name_entry(src, entry) and src in source
               and isinstance(entry.get("vi"), str) and entry["vi"].strip()
               and entry["vi"] != src]
    alias_owners: dict[str, set[str]] = {}
    for _src, entry in entries:
        vi = entry["vi"]
        aliases = entry.get("aliases") or entry.get("vi_aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        for alias in [vi, *(a for a in aliases if isinstance(a, str))]:
            key = " ".join(alias.casefold().split())
            alias_owners.setdefault(key, set()).add(vi)

    missing: list[tuple[str, str]] = []
    for src, entry in sorted(entries, key=lambda pair: -len(pair[0])):
        vi = entry["vi"]
        # Không đổi phần tên nằm trong một cụm Hán dài hơn chưa xác định.
        out = _smart_replace(out, src, vi, whole_run=True)
        aliases = entry.get("aliases") or entry.get("vi_aliases") or []
        if isinstance(aliases, str):
            aliases = [aliases]
        aliases = [alias for alias in aliases if isinstance(alias, str)
                   and len(alias_owners.get(" ".join(alias.casefold().split()), ())) == 1]
        out, present = _canonicalize_aliases(out, vi, aliases)
        if not present:
            missing.append((src, vi))

    out = _repair_terms(source, out, allowed)
    stripped_source = source.strip(_EDGE_PUNCT)
    for src, vi in missing:
        # Tên lặp lại hoặc nằm giữa câu không đủ bằng chứng để đoán vị trí.
        if source.count(src) == 1 and stripped_source == src:
            ending = source[len(source.rstrip(_EDGE_PUNCT)):].strip()
            punctuation = "".join({"。": ".", "！": "!", "？": "?", "，": ","}.get(ch, ch)
                                  for ch in ending if ch in ".!?。！？，,")
            out = vi + punctuation
        elif source.count(src) == 1 and stripped_source.startswith(src) and out.strip():
            out = out.lstrip()
            first = out.split()[0]
            if (first[0].isupper() and not first.isupper()
                    and not any(out.startswith(entry["vi"]) for _src, entry in entries)):
                out = out[0].lower() + out[1:]
            tail = stripped_source[len(src):].lstrip()
            separator = ", " if tail.startswith((",", "，", ":", "：")) else " "
            out = vi + separator + out
        elif source.count(src) == 1 and stripped_source.endswith(src) and out.strip():
            out = _append_name(out, vi)
        elif accept_warning and out.strip() and _has_latin(out):
            out = _append_name(out, vi, ambiguous=True)
            warnings.append(f"Đã bổ sung tên đã khóa {src} → {vi} ở cuối cue; "
                            "vị trí giữa câu chưa xác định, cần xem lại.")
        else:
            warnings.append(f"Thiếu tên đã khóa {src} → {vi}; chưa đủ ngữ cảnh "
                            "để chèn đúng vị trí.")

    unknown_runs = _HAN_RUN.findall(strip_standalone_names(out, allowed))
    for run in dict.fromkeys(unknown_runs):
        if len(run) == 1 and run in ISOLATED_FALLBACK and run in source:
            replacement = han_viet_run(run)[0] if han_residue_mode == "han_viet" else ""
            out = _smart_replace(out, run, replacement, whole_run=True)
            action = f"phiên âm Hán-Việt {run} → {replacement}" if replacement else f"bỏ chữ {run}"
            warnings.append(f"Đã {action}; nghĩa theo ngữ cảnh chưa chắc chắn, cần xem lại cue.")

    unknown_runs = _HAN_RUN.findall(strip_standalone_names(out, allowed))
    if accept_warning and unknown_runs:
        unknown_count = sum(len(run) for run in unknown_runs)
        for run in dict.fromkeys(unknown_runs):
            replacement = han_viet_run(run)[0] if han_residue_mode == "han_viet" else ""
            out = _smart_replace(out, run, replacement, whole_run=True)
        if han_residue_mode == "remove":
            warnings.append(f"Đã bỏ {unknown_count} chữ Hán chưa dịch: "
                            + ", ".join(dict.fromkeys(unknown_runs))
                            + "; có thể mất nghĩa, cần xem lại cue.")
        else:
            warnings.append("Đã dùng phiên âm Hán-Việt/đánh dấu phần chưa dịch được cho: "
                            + ", ".join(dict.fromkeys(unknown_runs))
                            + "; có thể mất nghĩa, cần xem lại cue.")
    if accept_warning:
        if not _has_latin(out):
            out = f"Lời thoại chưa dịch được. {out}".strip()
            warnings.append("Chưa có bản dịch đủ nghĩa; giữ đánh dấu để xem lại, không gọi API tự động nữa.")
        for src, vi in missing:
            _unchanged, present = _canonicalize_aliases(out, vi, [])
            if not present:
                out = _append_name(out, vi, ambiguous=True)
                warnings.append(f"Đã bổ sung tên đã khóa {src} → {vi}; vị trí cần xem lại.")
        # Không để bản trả lời lỗi làm mất số; phần bổ sung được báo rõ trong UI.
        missing_numbers = list(dict.fromkeys(number for number in re.findall(r"\d+", source)
                                            if number not in re.findall(r"\d+", out)))
        if missing_numbers:
            out = _append_name(out, "số trong nguồn: " + ", ".join(missing_numbers), ambiguous=True)
            warnings.append("Đã giữ lại số trong nguồn " + ", ".join(missing_numbers)
                            + "; vị trí trong lời thoại cần xem lại.")
    out = " ".join(out.split())
    return out, warnings


def can_accept_warning(
    text: str, failed_count: int, total: int, threshold: float = .02, *,
    allowed_names: tuple[str, ...] = (),
) -> bool:
    """Chỉ cho qua lời Latin sạch chữ nguồn khi tỷ lệ lỗi không vượt ngưỡng."""
    if (type(failed_count) is not int or type(total) is not int
            or total <= 0 or not 0 <= failed_count <= total
            or not isinstance(threshold, (int, float)) or isinstance(threshold, bool)
            or not math.isfinite(threshold) or not 0 <= threshold <= 1):
        return False
    if not isinstance(text, str) or not text.strip() or not _has_latin(text):
        return False
    return (failed_count / total <= threshold
            and not _CJK_RE.search(strip_standalone_names(text, allowed_names)))
