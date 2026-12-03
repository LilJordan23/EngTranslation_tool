"""Glossary: Make the same term translated consistently throughout the text and even across documents.

Corresponds to item 9 of process.md "Make a glossary first, then search and Q&A". Revenues follow two independent paths:

1. **Prompt injection**: Only insert the terms that are really hit in this paragraph into the user prompt (`select`), no matter how large the term list is
   Make each prompt longer;
2. **Cache key with fingerprint**: `fingerprint` Enter `pipeline.cache_key`, change a term and change the key.
   Old translations will not be misused under the new glossary.

Stored in a single JSON file (`workspace/glossary.json`): The glossary is a manually maintained asset that can be viewed directly.
You can directly diff and enter the repository, and the scale is far from requiring indexing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

GLOSSARY_VERSION = 1

# Boundary of hit determination: no more letters/numbers are allowed before and after, otherwise "ion" will hit "translation".
_LEFT_EDGE = r"(?<![0-9A-Za-z])"
_RIGHT_EDGE = r"(?![0-9A-Za-z])"

# Use temporary files + os.replace to ensure atomicity when writing files; the lock is only used to serialize concurrent writes within the same process.
_WRITE_LOCK = threading.Lock()


@lru_cache(maxsize=4096)
def _pattern_for(source: str, case_sensitive: bool) -> re.Pattern[str]:
    """The matching pattern of the term. Cache the compilation results to avoid recompiling dozens of regular rules for each piece of text. """
    # Allow arbitrary whitespace inside terms: PDF extracted text often splits "Monte Carlo" into two lines.
    body = r"\s+".join(re.escape(part) for part in source.split())
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(f"{_LEFT_EDGE}{body}{_RIGHT_EDGE}", flags)


@lru_cache(maxsize=4096)
def _target_pattern_for(target: str, case_sensitive: bool) -> re.Pattern[str]:
    """The matching mode of the agreed translation: the boundary follows the first and last characters of the term itself, not both sides are added unconditionally.

    The boundaries on both sides are set for Latin roots (`ion` should not hit `translation`), but when applied to Chinese translation, it will
    The common writing method of "abbreviation + terminology" is judged as not being followed - actual measurement `double-column 0:11` (`COCO target detection`) and
    `scan 0:17` (`CocO target detection`) The two red reports come from this, and the translation in the product clearly follows it. Chinese character stickers
    There will be no root confusion problem (Chinese characters cannot be substrings of Latin words), so only add boundaries when there are letters/numbers on that side:
    `IoU` is the same on both sides, but `target detection` is not added on both sides.
    """
    body = r"\s+".join(re.escape(part) for part in target.split())
    flags = 0 if case_sensitive else re.IGNORECASE
    left = _LEFT_EDGE if target[:1].isascii() and target[:1].isalnum() else ""
    right = _RIGHT_EDGE if target[-1:].isascii() and target[-1:].isalnum() else ""
    return re.compile(f"{left}{body}{right}", flags)


@dataclass(frozen=True)
class Term:
    source: str
    target: str
    case_sensitive: bool = False
    note: str = ""

    def matches(self, text: str) -> bool:
        return _pattern_for(self.source, self.case_sensitive).search(text) is not None

    def target_matches(self, text: str) -> bool:
        """Are there any missing characters in the translation according to the agreed translation method?

        Use `matches` (see the original text) to determine "which term should be used", and use this method to determine "whether it was followed or not" (see the agreed translation).
        The boundary is different from the original text side: the boundary is only required when the side is Latin letters/numbers (`IoU` remains the same), the Chinese character side does not add -
        See `_target_pattern_for` for details.
        """
        return _target_pattern_for(self.target, self.case_sensitive).search(text) is not None

    def as_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "target": self.target,
            "case_sensitive": self.case_sensitive,
            "note": self.note,
        }


@dataclass(frozen=True)
class Glossary:
    entries: tuple[Term, ...] = ()

    @property
    def fingerprint(self) -> str:
        """Glossary fingerprint: only changes with the content and has nothing to do with the order of entries.

        An empty list returns an empty string, and `pipeline.cache_key` skips this section accordingly. The cache of items without a glossary is not affected.
        """
        if not self.entries:
            return ""
        canonical = "\x1f".join(
            sorted(
                "\x1e".join((term.source, term.target, "1" if term.case_sensitive else "0", term.note))
                for term in self.entries
            )
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def select(self, text: str, limit: int) -> tuple[Term, ...]:
        """The terms hit in this paragraph can only be `limit` at most (in the order of the glossary, the excess can only be judged by the model itself). """
        hits: list[Term] = []
        for term in self.entries:
            if len(hits) >= limit:
                break
            if term.matches(text):
                hits.append(term)
        return tuple(hits)


def prompt_section(terms: tuple[Term, ...]) -> str:
    """Renders the hit term into a section in the prompt word; if there is no hit, an empty string is returned, and the caller skips injection accordingly. """
    if not terms:
        return ""
    lines: list[str] = []
    for term in terms:
        line = f"- {term.source} → {term.target}"
        if term.note:
            line += f"（{term.note}）"
        lines.append(line)
    return "术语表（下列术语必须按给定译法翻译，其余内容照常翻译）：\n" + "\n".join(lines)


def _clean(value: object) -> str:
    return str(value).strip() if value is not None else ""


def parse_entries(payload: object) -> tuple[Term, ...]:
    """Converge external JSON into legal terms: discard empty entries, remove duplicates according to the original text, and maintain the original order.

    Tolerate both `{"entries": [...]}` and naked array shapes, and single entries also allow `[source, target]` abbreviation——
    Glossaries are often maintained manually, and a bad line should not render the entire list unreadable.
    """
    raw = payload.get("entries") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        return ()

    terms: list[Term] = []
    seen: set[str] = set()
    for item in raw:
        note = ""
        case_sensitive = False
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            source, target = item[0], item[1]
        elif isinstance(item, dict):
            source, target = item.get("source"), item.get("target")
            case_sensitive = bool(item.get("case_sensitive"))
            note = _clean(item.get("note"))
        else:
            continue
        source = _clean(source)
        target = _clean(target)
        # Entries without translation or original text have no binding force on the model and will occupy the prompt in vain.
        if not source or not target:
            continue
        key = source if case_sensitive else source.lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(Term(source=source, target=target, case_sensitive=case_sensitive, note=note))
    return tuple(terms)


def load_glossary(path: str | Path) -> Glossary:
    """Read the glossary. Missing or damaged files will always be treated as empty tables.

    The glossary is an optional enhancement, and the entire document cannot be translated just because of a bad handwritten JSON;
    After the empty table is read out, the frontend will also see the "empty table" and will not silently continue to take the old terms as valid.
    """
    file = Path(path)
    if not file.exists():
        return Glossary()
    try:
        payload = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Glossary()
    return Glossary(entries=parse_entries(payload))


def save_glossary(path: str | Path, glossary: Glossary) -> None:
    """Write the entire table back. Write the temporary file first and then `os.replace` to avoid concurrency or interruption and leaving half of the JSON. """
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": GLOSSARY_VERSION,
        "entries": [term.as_dict() for term in glossary.entries],
    }
    temp = file.with_name(f"{file.name}.tmp")
    with _WRITE_LOCK:
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, file)


def glossary_payload(glossary: Glossary) -> dict[str, object]:
    """API response shape: fingerprint is added in addition to the file content, and the frontend can use this to see "which version is currently in effect." """
    return {
        "version": GLOSSARY_VERSION,
        "fingerprint": glossary.fingerprint,
        "entries": [term.as_dict() for term in glossary.entries],
    }
