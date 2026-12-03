"""Bounded, inspectable evidence for the existing paper Q&A workflow."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from ..glossary import Glossary
from ..pdf_engine import DocumentLayout
from ..research import Paragraph, bm25_search, build_index, tokenize

MAX_BLOCKS = 12
MAX_CHARS = 18_000
_PAGE = re.compile(r"第\s*([0-9零〇一二两三四五六七八九十百]+)\s*页|\bpage\s*(\d+)\b", re.IGNORECASE)
_FORMULA = re.compile(r"(?:公式|方程|等式|式\s*[（(]?\s*\d|\bequation\b|\beq\.?|\bformula\b)", re.IGNORECASE)
_FORMULA_NUMBER = re.compile(r"(?:公式|方程|等式|式|\bequation\b|\beq\.?)\s*[（(]?\s*(\d+(?:\.\d+)*)\s*[）)]?", re.IGNORECASE)
_OVERVIEW = re.compile(r"全文|整篇|概括|总结|主要贡献|整体|(?:论文|这篇).{0,12}(?:贡献|提出|研究|解决|主要|采用|架构)|\boverview\b|\bsummari[sz]e\b", re.IGNORECASE)
_FIGURE = re.compile(r"图表|图片|图像|图中|图里|表格|表中|表里|[图表]\s*\d|\b(?:figure|table|chart)\b", re.IGNORECASE)
_REF = re.compile(r"\[\[(?:b(\d+):(\d+)|p(\d+))\]\]", re.IGNORECASE)
_FORMULA_REASONS = {"inline-math", "math-dominant", "all-math", "latex-source", "formula-fragment"}
_PLACEHOLDER = re.compile(r"\[(?:MATH|REF)_\d+\]")
# Small transparent query expansion, not a translation of the answer.
_QUERY_ALIASES = {
    "训练损失": "training loss objective", "损失函数": "loss function objective",
    "数据集": "dataset benchmark", "准确率": "accuracy", "错误率": "error rate",
    "实验": "experiment evaluation", "结论": "conclusion results",
    "残差": "residual", "注意力": "attention", "学习率": "learning rate",
    "递归": "recurrence recurrent", "循环网络": "recurrent neural network",
    "目标检测": "object detection", "推理速度": "inference speed",
}


@dataclass(frozen=True)
class Evidence:
    block_id: str
    page: int  # one based
    text: str  # exact text included in the model context

    def as_dict(self) -> dict[str, object]:
        return {"block_id": self.block_id, "page": self.page, "text": self.text[:500]}


def _page_number(value: str) -> int | None:
    if value.isascii() and value.isdigit():
        return int(value)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    total = current = 0
    for char in value:
        if char in digits:
            current = current * 10 + digits[char]
        elif char in {"十", "百"}:
            total += (current or 1) * (10 if char == "十" else 100)
            current = 0
        else:
            return None
    return total + current


def _question_terms(question: str, glossary: Glossary) -> str:
    additions = [term.source for term in glossary.entries if term.target and term.target in question]
    additions.extend(english for chinese, english in _QUERY_ALIASES.items() if chinese in question)
    return " ".join([question, *additions[:12]])


def select_evidence(
    layout: DocumentLayout, index: Sequence[Paragraph], question: str,
    translations: Mapping[str, str], translations_match: bool, glossary: Glossary,
) -> tuple[list[Evidence], bool, bool]:
    """Select source blocks deterministically; translations assist ranking only."""
    augmented = [
        replace(item, tokens=tuple(tokenize(item.text + " " + _PLACEHOLDER.sub(" ", translations.get(item.block_id, "")))))
        if translations_match else item for item in index
    ]
    by_id = {item.block_id: item for item in index}
    page_match = _PAGE.search(question)
    explicit_page = _page_number(page_match.group(1) or page_match.group(2)) if page_match else None
    candidates: list[Paragraph] = []
    if explicit_page is not None:
        candidates = [item for item in index if item.page + 1 == explicit_page]
        if _FIGURE.search(question):
            blocks = layout.blocks_by_id()
            captions = [item for item in build_index(layout, translatable_only=False)
                        if item.page + 1 == explicit_page
                        and blocks[item.block_id].skip_reason == "caption"]
            candidates = captions + candidates
    elif _OVERVIEW.search(question):
        selected_sections = set()
        for item in index:
            label = (item.section_title + " " + item.text[:120]).lower()
            for section, words in (
                ("abstract", ("abstract", "摘要")), ("intro", ("introduction", "引言")),
                ("method", ("method", "approach", "方法")), ("experiment", ("experiment", "实验")),
                ("conclusion", ("conclusion", "结论")),
            ):
                if section not in selected_sections and any(word in label for word in words):
                    candidates.append(item)
                    if item.kind == "heading":
                        pos = next(i for i, candidate in enumerate(index) if candidate.block_id == item.block_id)
                        if pos + 1 < len(index) and index[pos + 1].section_id == item.section_id:
                            candidates.append(index[pos + 1])
                    selected_sections.add(section)
        candidates.extend(by_id[hit.block_id] for hit in bm25_search(augmented, _question_terms(question, glossary), limit=5))
    else:
        formula_match = _FORMULA_NUMBER.search(question)
        if formula_match:
            number = formula_match.group(1)
            for page in layout.pages:
                if any(b.skip_reason in _FORMULA_REASONS and re.search(rf"\({re.escape(number)}\)", b.raw_text) for b in page.blocks):
                    candidates.extend(item for item in index if item.page == page.page)
                    break
        hits = bm25_search(augmented, _question_terms(question, glossary), limit=5)
        for hit in hits:
            pos = next((i for i, item in enumerate(index) if item.block_id == hit.block_id), -1)
            if pos < 0:
                continue
            candidates.append(index[pos])
            for neighbour in (pos - 1, pos + 1):
                if 0 <= neighbour < len(index) and index[neighbour].page == index[pos].page:
                    candidates.append(index[neighbour])
    # No lexical evidence: retain the existing first-page fallback, without calling it a hit.
    found = bool(candidates)
    if not candidates and explicit_page is None:
        pages = sorted({item.page for item in index})[:2]
        candidates = [item for item in index if item.page in pages]
    # An abstract gives a compact paper-level anchor even when a keyword hit is
    # in a later section. Explicit page/formula requests keep their strict scope.
    if explicit_page is None and not _FORMULA.search(question):
        heading = next((i for i, item in enumerate(index)
                        if re.match(r"\s*(?:abstract|摘要)(?=\s|[:：]|$)", item.text, re.IGNORECASE)), None)
        if heading is not None:
            abstract = [index[heading]]
            for item in index[heading + 1:heading + 6]:
                if item.page != index[heading].page or item.kind == "heading":
                    break
                abstract.append(item)
                # Fragmented two-column abstracts need several small blocks;
                # one substantial paragraph is enough for the anchor.
                if len(item.text) > 400:
                    break
            candidates = abstract + candidates
    records: list[Evidence] = []
    seen: set[str] = set()
    used = 0
    truncated = False
    for item in candidates:
        if item.block_id in seen:
            continue
        seen.add(item.block_id)
        if len(records) >= MAX_BLOCKS or used >= MAX_CHARS:
            truncated = True
            break
        available = MAX_CHARS - used
        text = item.text[:available]
        if not text:
            truncated = True
            break
        records.append(Evidence(item.block_id, item.page + 1, text))
        used += len(text)
        if len(text) < len(item.text):
            truncated = True
            break
    records.sort(key=lambda item: (item.page, int(item.block_id.split(":")[1])))
    return records, truncated, found


def material_warnings(layout: DocumentLayout, evidence: Sequence[Evidence], question: str) -> list[str]:
    """Return extraction caveats that still matter after original pages are attached.

    Formulas, tables, figures, and OCR-only regions are no longer limitations here:
    the reader sends the original raster pages alongside these text anchors.
    """
    return []


def evidence_digest(evidence: Sequence[Evidence], warnings: Sequence[str]) -> str:
    ordered = sorted(evidence, key=lambda item: (item.page, int(item.block_id.split(":")[1])))
    lines = [f"[[p{item.page}]] [[b{item.block_id}]] {item.text}" for item in ordered]
    if warnings:
        lines.append("材料限制：" + " ".join(warnings))
    return "\n".join(lines)


def validate_citations(
    text: str,
    evidence: Sequence[Evidence],
    *,
    allowed_pages: Sequence[int] = (),
) -> tuple[str, list[str]]:
    """Only keep clickable references to content actually sent; support is not verified."""
    blocks = {item.block_id for item in evidence}
    pages = {item.page for item in evidence} | set(allowed_pages)
    invalid: list[str] = []
    def check(match: re.Match[str]) -> str:
        block = f"{match.group(1)}:{match.group(2)}" if match.group(1) is not None else None
        allowed = block in blocks if block is not None else int(match.group(3)) in pages
        if allowed:
            return f"[[b{block}]]" if block is not None else f"[[p{int(match.group(3))}]]"
        invalid.append(match.group(0))
        return "〔引用待核对〕"
    return _REF.sub(check, text), invalid
