"""Local pacing text repairs; never manufacture a missing translation."""
from __future__ import annotations

import re


def repair_glossary(text: str, source: str, glossary: dict) -> str:
    """Replace declared aliases in place, protecting word boundaries.

    An alias belonging to two names is ambiguous and is left for the semantic
    gate. Longer spellings win so a short alias cannot damage a full name.
    """
    if not isinstance(text, str):
        return text
    selected = []
    owners = {}
    for key, entry in (glossary or {}).items():
        if not isinstance(key, str) or key not in (source or '') or not isinstance(entry, dict):
            continue
        vi = entry.get('vi')
        if not isinstance(vi, str) or not vi.strip() or vi == key:
            continue
        aliases = entry.get('aliases') or entry.get('vi_aliases') or []
        if isinstance(aliases, str):
            aliases = [aliases]
        elif not isinstance(aliases, (list, tuple)):
            aliases = []
        for alias in [key, vi, *aliases]:
            if not isinstance(alias, str) or not alias.strip():
                continue
            alias = ' '.join(alias.split())
            owners.setdefault(alias.casefold(), set()).add(vi)
            selected.append((alias, vi))
    for alias, vi in sorted(set(selected), key=lambda row: -len(row[0])):
        if len(owners[alias.casefold()]) != 1:
            continue
        pattern = r'\s+'.join(re.escape(word) for word in alias.split())
        if not re.search(r'[\u3400-\u9fff]', alias):
            pattern = r'(?<!\w)' + pattern + r'(?!\w)'
        text = re.sub(pattern, lambda _: vi, text, flags=re.IGNORECASE)
    return text


def dedupe_adjacent_repetition(text: str) -> str:
    """Propose exact adjacent clause deduplication for a semantic check.

    This is deliberately a proposal: a repeated plea can be meaningful, so a
    caller must check equivalence against the source before committing it.
    """
    if not isinstance(text, str) or not text.strip():
        return text
    original = text
    text = text.strip()
    pieces, cursor = [], 0
    for separator in re.finditer(r'[,;.!?]+\s*',text):
        pos = separator.start()
        # Decimal/group separators and dotted abbreviations belong to the
        # spoken token, not a clause. Splitting 2.400 fabricated "2. 400".
        if (text[pos:pos+1] in '.,' and pos > 0 and pos+1 < len(text)
                and ((text[pos-1].isdigit() and text[pos+1].isdigit())
                     or (text[pos:pos+1] == '.' and text[pos-1].isalpha() and text[pos+1].isalpha()))):
            continue
        pieces.extend((text[cursor:pos],separator.group()))
        cursor=separator.end()
    pieces.append(text[cursor:])
    result = []
    last = None
    changed = False
    for i in range(0, len(pieces), 2):
        clause = pieces[i].strip()
        if not clause:
            continue
        punctuation = pieces[i + 1].strip() if i + 1 < len(pieces) else ''
        normalized = clause.casefold()
        if normalized == last:
            changed = True
            if punctuation and result:
                result[-1] = (result[-1][0], punctuation)
            continue
        result.append((clause, punctuation))
        last = normalized
    return ' '.join(clause + punctuation for clause, punctuation in result) if changed else original


def pacing_numbers(text: str):
    """Compare the numeric readings used by the measured syllable counter.

    Vietnamese grouped integers (2.400 / 2,400) read as 2400. Separately
    spaced digits remain separate numbers; independent semantics still checks
    signs, units and contextual ambiguity for every candidate.
    """
    from collections import Counter
    tokens=[]
    for token in re.findall(r'\d+(?:[.,]\d+)*',str(text or '')):
        if re.fullmatch(r'\d{1,3}(?:[.,]\d{3})+',token):
            token=re.sub(r'[.,]','',token)
        else:
            token=token.replace(',','.')
        tokens.append(token)
    return Counter(tokens)
