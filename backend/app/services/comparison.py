"""Create a reading view without modifying the translation used for PDF rewriting."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Literal, TypedDict

from ..masking import PLACEHOLDER_RE
from ..pdf_engine import DocumentLayout


class ComparisonSegment(TypedDict, total=False):
    kind: Literal["text", "formula", "reference", "unresolved"]
    text: str
    preview: str


def _readable(value: str) -> bool:
    """Do not present damaged PDF text as a faithful mathematical expression."""
    return bool(value.strip()) and not re.search(r"\\[A-Za-z]{2,}", value) and all(
        char != "\ufffd" and unicodedata.category(char) not in {"Cc", "Co", "Cn"}
        for char in value
    )


def comparison_views(
    layout: DocumentLayout | None, translations: dict[str, str], fingerprint: str
) -> tuple[str, dict[str, list[ComparisonSegment]]]:
    """Resolve symbols only against a matching stored layout and the same source block.

    Legacy translations without a fingerprint remain available, but their formula
    identifiers must not be resolved against a potentially unrelated layout.
    """
    layout_fingerprint = str(layout.stats.get("extract_fingerprint") or "") if layout else ""
    compatibility = (
        "unknown" if not fingerprint or not layout_fingerprint else
        "matched" if fingerprint == layout_fingerprint else "mismatch"
    )
    blocks = layout.blocks_by_id() if layout else {}
    views: dict[str, list[ComparisonSegment]] = {}
    for block_id, translation in translations.items():
        block = blocks.get(block_id)
        source_tokens = Counter(PLACEHOLDER_RE.findall(block.masked_text)) if block else Counter()
        translated_tokens = Counter(PLACEHOLDER_RE.findall(translation))
        segments: list[ComparisonSegment] = []
        cursor = 0
        for match in PLACEHOLDER_RE.finditer(translation):
            if match.start() > cursor:
                segments.append({"kind": "text", "text": translation[cursor:match.start()]})
            token = match.group(0)
            value = layout.placeholders.get(token, "") if layout else ""
            key = (match.group(1), match.group(2))
            safe = (
                compatibility == "matched"
                and source_tokens[key] > 0
                and source_tokens[key] == translated_tokens[key]
                and _readable(value)
            )
            if not safe:
                segment: ComparisonSegment = {"kind": "unresolved", "text": "公式或引用请查看原文"}
            else:
                segment = {
                    "kind": "formula" if match.group(1) == "MATH" else "reference",
                    "text": value,
                }
                if match.group(1) == "MATH" and block and block.math_rects.get(token):
                    segment["preview"] = token
            segments.append(segment)
            cursor = match.end()
        if cursor < len(translation):
            segments.append({"kind": "text", "text": translation[cursor:]})
        views[block_id] = segments
    return compatibility, views
