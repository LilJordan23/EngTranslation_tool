"""Rendering of the annotation report and the bilingual comparison PDF (plan.md stage 3 "Reviewer Annotation Module").

The gateway is only responsible for "getting data, judging errors, and sending files"; how the text is arranged belongs here. One export reads the database, another reads the layout — if PDF generation were crammed into the route functions in `main.py`, they would turn into one long string concatenation that cannot be tested in isolation.

All exports follow the same rule: **degrade gracefully when layout or translation is missing, never raise**. The task may only have run through extraction; annotations are still valuable in that case (they are opinions written by people), as long as the report states "this text cannot be read". Do not withhold the whole report just because the context material was never generated (see GUI project bug #36/#38: a single point of failure should not bring down the whole).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from pathlib import Path

import fitz

from .jobs import ANNOTATION_TAGS, Annotation, Job
from .pdf_engine import DocumentLayout

# Chinese category names appear only here: the database stores stable English codes (`note` / `issue` / `suggestion`),
# while reports are meant for people. Unknown codes are passed through verbatim rather than guessed — hand-edited records must stay visible.
TAG_LABELS = {"note": "备注", "issue": "问题", "suggestion": "建议"}

# Bilingual comparison layouts: side by side (original and translation in left/right columns, saves paper) and stacked (original page followed by translation page, larger text).
BILINGUAL_MODES = ("side", "stack")


def tag_label(tag: str) -> str:
    return TAG_LABELS.get(tag, tag)


@dataclass(frozen=True)
class ReportRow:
    """One row of the report. `page` is 1-based — reports are human-facing, unlike the 0-based page prefix in `block_id`."""

    page: int
    block_id: str
    tag: str
    body: str
    source: str
    target: str
    created_at: str
    updated_at: str


def _page_of(block_id: str) -> int:
    """Block id → 0-based page number; when it does not parse, fall back to 0 (same choice as `jobs._block_order`)."""
    head, _, _ = block_id.partition(":")
    return int(head) if head.isdigit() else 0


def build_rows(
    annotations: list[Annotation],
    layout: DocumentLayout | None,
    translations: dict[str, str] | None,
) -> tuple[list[ReportRow], list[str]]:
    """Combine annotations + layout + translation into report rows, and collect notes about which paragraphs cannot be read.

    The notes are written into the report header: missing context must be visible, otherwise readers will assume these annotations never had original text to compare with.
    """
    blocks: dict[str, str] = {}
    if layout is not None:
        for page in layout.pages:
            for index, block in enumerate(page.blocks):
                blocks[f"{page.page}:{index}"] = block.raw_text

    rows: list[ReportRow] = []
    missing = 0
    for item in annotations:
        if layout is None:
            source = ""
        else:
            source = blocks.get(item.block_id, "")
            if not source:
                missing += 1
        rows.append(
            ReportRow(
                page=_page_of(item.block_id) + 1,
                block_id=item.block_id,
                tag=item.tag,
                body=item.body,
                source=source,
                target=(translations or {}).get(item.block_id, ""),
                created_at=item.created_at,
                updated_at=item.updated_at,
            )
        )

    notes: list[str] = []
    if layout is None:
        notes.append("版面结构尚未生成，报告里只有批注正文，没有原文/译文。")
    elif missing:
        notes.append(f"有 {missing} 条批注指向的块在当前版面里找不到，原文/译文为空。")
    if not translations:
        notes.append("译文文件不存在（任务可能还没跑到回填），报告里没有译文对照。")
    return rows, notes


def _summarize(rows: list[ReportRow]) -> str:
    """Summary in the form "共 N 条（问题 3 / 建议 2 / 备注 1）". Counts follow the fixed order of `ANNOTATION_TAGS` so exports never seem to change their counting convention just because of lexicographic order; unrecognized tags are appended at the end."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.tag] = counts.get(row.tag, 0) + 1
    known = [tag for tag in ANNOTATION_TAGS if counts.get(tag)]
    parts = [f"{tag_label(tag)} {counts[tag]}" for tag in known]
    extra = [tag for tag in counts if tag not in ANNOTATION_TAGS]
    parts.extend(f"{tag} {counts[tag]}" for tag in sorted(extra))
    return f"共 {len(rows)} 条" + (f"（{' / '.join(parts)}）" if parts else "")


def _quote(text: str) -> str:
    """Markdown blockquote: every line needs its `> ` prefix, otherwise multi-line text would leak out of the quote."""
    return "\n".join(f"> {line}" if line.strip() else ">" for line in text.splitlines())


def markdown_report(job: Job, rows: list[ReportRow], notes: list[str], exported_at: str) -> str:
    """Markdown report: grouped by page, each annotation shows the original text, the translation, and the annotation.

    The page number is shown to the reader as "page N" (1-based); the block id is kept verbatim — it is the stable jump/highlight address in the reading UI, and without it the report would no longer match positions in the interface.
    """
    lines = [
        f"# 审稿批注 · {job.filename}",
        "",
        f"- 任务：`{job.job_id}`",
        f"- 导出时间：{exported_at}",
        f"- 批注：{_summarize(rows)}",
        "",
    ]
    lines.extend(f"> {note}" for note in notes)
    if notes:
        lines.append("")
    if not rows:
        lines.append("（这份文档还没有批注。）")
        return "\n".join(lines) + "\n"

    current_page: int | None = None
    for row in rows:
        if row.page != current_page:
            current_page = row.page
            lines.extend(["", f"## 第 {current_page} 页", ""])
        lines.append(f"### `{row.block_id}` · {tag_label(row.tag)}")
        lines.append("")
        if row.source:
            lines.extend(["**原文**", "", _quote(row.source), ""])
        if row.target:
            lines.extend(["**译文**", "", _quote(row.target), ""])
        lines.extend(["**批注**", "", _quote(row.body), ""])
        lines.append(f"*创建 {row.created_at} · 修改 {row.updated_at}*")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


CSV_COLUMNS = ("页码", "块号", "分类", "批注", "原文", "译文", "创建时间", "修改时间")


def csv_report(rows: list[ReportRow]) -> str:
    """CSV report. Page number is 1-based (shown to humans); block id is verbatim (used for locating).

    Carries a UTF-8 BOM: without it, Excel on Chinese Windows decodes the file as GBK and the whole report comes out garbled. The downstream consumer of this file is the reviewer opening it in Excel.
    """
    buffer = io.StringIO()
    # `\r\n` line endings are the CSV spec (RFC 4180) and what Excel expects; embedded newlines in the text are handled by the csv module's quoting.
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [row.page, row.block_id, tag_label(row.tag), row.body,
             row.source, row.target, row.created_at, row.updated_at]
        )
    return "\ufeff" + buffer.getvalue()


def _fit(rect: fitz.Rect, source: fitz.Rect) -> fitz.Rect:
    """Center `source` inside `rect` while preserving its aspect ratio.

    Calling `show_pdf_page(rect, ...)` directly stretches the page to fill the whole rect: when the original and translated pages differ slightly in size (or a page was rearranged), the deformation is obvious and readers see squashed text.
    """
    if source.width <= 0 or source.height <= 0:
        return rect
    scale = min(rect.width / source.width, rect.height / source.height)
    width, height = source.width * scale, source.height * scale
    x0 = rect.x0 + (rect.width - width) / 2
    y0 = rect.y0 + (rect.height - height) / 2
    return fitz.Rect(x0, y0, x0 + width, y0 + height)


def bilingual_pdf(
    source_path: str | Path,
    output_path: str | Path,
    *,
    mode: str = "side",
) -> bytes:
    """Combine the original and the translation into a single comparison PDF.

    - `side`: original page on the left, translated page on the right. When the page counts differ, the missing side is left blank — the page is still emitted, so readers see "this page has no translation yet" instead of the paragraph vanishing silently.
    - `stack`: original and translated pages alternate, with larger text.

    The output is a newly created empty document that only references pages from both sides (`show_pdf_page`); the source files are never modified or rearranged. A page-count mismatch (failed backfill / pages never written) is not an error either — the comparison exists precisely to make the difference visible.
    """
    if mode not in BILINGUAL_MODES:
        raise ValueError(f"mode 必须是 {' / '.join(BILINGUAL_MODES)} 之一")
    source = fitz.open(source_path)
    target = fitz.open(output_path)
    merged = fitz.open()
    try:
        for pno in range(source.page_count):
            source_page = source[pno]
            source_rect = source_page.rect
            has_target = pno < target.page_count
            target_page = target[pno] if has_target else None
            if mode == "side":
                target_rect = target_page.rect if target_page is not None else source_rect
                width = source_rect.width + target_rect.width
                height = max(source_rect.height, target_rect.height)
                page = merged.new_page(width=width, height=height)
                page.show_pdf_page(_fit(fitz.Rect(0, 0, source_rect.width, height), source_rect), source, pno)
                if target_page is not None:
                    page.show_pdf_page(
                        _fit(fitz.Rect(source_rect.width, 0, width, height), target_rect), target, pno
                    )
            else:
                page = merged.new_page(width=source_rect.width, height=source_rect.height)
                page.show_pdf_page(_fit(page.rect, source_rect), source, pno)
                if target_page is not None:
                    page = merged.new_page(width=target_page.rect.width, height=target_page.rect.height)
                    page.show_pdf_page(_fit(page.rect, target_page.rect), target, pno)
        return merged.tobytes()
    finally:
        merged.close()
        target.close()
        source.close()


__all__ = [
    "BILINGUAL_MODES",
    "CSV_COLUMNS",
    "ReportRow",
    "TAG_LABELS",
    "bilingual_pdf",
    "build_rows",
    "csv_report",
    "markdown_report",
    "tag_label",
]
