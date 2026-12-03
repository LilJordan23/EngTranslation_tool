"""Render original PDF pages for multimodal paper analysis.

The extracted layout is useful for citation anchors and keyword search, but it
cannot represent figures, tables, formulas, or scanned pages faithfully. These
helpers send the original page raster instead, bounded by the attachment limits
used by the DSH account bridge.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import fitz

MAX_PROMPT_PAGES = 20
MAX_PAGE_WIDTH = 1600
JPEG_QUALITY = 84


@dataclass(frozen=True)
class PageImageBatch:
    """Original-page image parts plus honest coverage metadata."""

    pages: list[int] = field(default_factory=list)
    parts: list[dict[str, object]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    total_pages: int = 0
    omitted_pages: list[int] = field(default_factory=list)
    failed_pages: list[int] = field(default_factory=list)
    source_failed: bool = False

    @property
    def truncated(self) -> bool:
        return self.source_failed or bool(self.omitted_pages or self.failed_pages)


def select_page_numbers(
    total_pages: int,
    requested: Sequence[int] | None = None,
    *,
    max_pages: int = MAX_PROMPT_PAGES,
) -> tuple[list[int], list[int]]:
    """Return unique valid page numbers and any source pages omitted by the cap."""
    if total_pages <= 0:
        return [], []
    if requested is None:
        available = list(range(1, total_pages + 1))
    else:
        available = sorted(
            {
                page
                for page in requested
                if isinstance(page, int) and 1 <= page <= total_pages
            }
        )
    limit = max(1, min(max_pages, MAX_PROMPT_PAGES))
    if len(available) <= limit:
        return available, []
    if limit == 1:
        selected = [available[0]]
    else:
        indexes = {
            round(index * (len(available) - 1) / (limit - 1))
            for index in range(limit)
        }
        selected = [available[index] for index in sorted(indexes)]
    chosen = set(selected)
    return selected, [page for page in available if page not in chosen]


def _page_part(encoded: bytes) -> dict[str, object]:
    data = base64.b64encode(encoded).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {
            "url": f"data:image/jpeg;base64,{data}",
            "detail": "high",
        },
    }


def render_page_images(
    pdf_path: str | Path,
    pages: Sequence[int] | None = None,
    *,
    max_pages: int = MAX_PROMPT_PAGES,
) -> PageImageBatch:
    """Render selected original pages at a readable, bounded JPEG size.

    A broken source or one bad page must not fail the API request: the caller can
    continue with any successfully rendered pages and surface the real warning.
    """
    source = Path(pdf_path)
    try:
        document = fitz.open(source)
    except Exception as exc:  # noqa: BLE001 - invalid PDFs are user data, not a crash path.
        return PageImageBatch(
            warnings=[f"无法渲染原始 PDF 页面：{str(exc)[:160]}"],
            source_failed=True,
        )

    try:
        total_pages = int(document.page_count)
        if total_pages <= 0:
            return PageImageBatch(
                warnings=["原始 PDF 没有可渲染的页面。"],
                source_failed=True,
            )
        selected, omitted = select_page_numbers(
            total_pages,
            pages,
            max_pages=max_pages,
        )
        parts: list[dict[str, object]] = []
        rendered: list[int] = []
        failed: list[int] = []
        warnings: list[str] = []
        for page_number in selected:
            try:
                page = document.load_page(page_number - 1)
                width = max(float(page.rect.width), 1.0)
                zoom = min(2.5, MAX_PAGE_WIDTH / width)
                pixmap = page.get_pixmap(
                    matrix=fitz.Matrix(zoom, zoom),
                    colorspace=fitz.csRGB,
                    alpha=False,
                    annots=True,
                )
                encoded = pixmap.tobytes("jpeg", jpg_quality=JPEG_QUALITY)
                if not encoded:
                    raise ValueError("页面图像为空")
                parts.append(_page_part(encoded))
                rendered.append(page_number)
            except Exception as exc:  # noqa: BLE001 - skip only the broken page.
                failed.append(page_number)
                warnings.append(
                    f"第 {page_number} 页原始图像渲染失败：{str(exc)[:120]}"
                )

        if omitted:
            preview = "、".join(str(page) for page in omitted[:8])
            suffix = " 等" if len(omitted) > 8 else ""
            warnings.append(
                f"文档共 {total_pages} 页，单次最多分析 {max_pages} 页；"
                f"未发送第 {preview}{suffix} 页。"
            )
        return PageImageBatch(
            pages=rendered,
            parts=parts,
            warnings=warnings,
            total_pages=total_pages,
            omitted_pages=omitted,
            failed_pages=failed,
        )
    finally:
        document.close()


def attach_page_images(
    messages: Sequence[Mapping[str, object]],
    batch: PageImageBatch | None,
    *,
    label: str = "原始 PDF 页面",
) -> list[dict[str, object]]:
    """Append page labels and image parts to the final user turn only.

    Historical assistant turns remain text-only because DSH cannot replay
    assistant messages with image content supplied by an external client.
    """
    result = [dict(message) for message in messages]
    if batch is None or not batch.parts or not result:
        return result
    if result[-1].get("role") != "user":
        raise ValueError("原始页面只能附加到当前 user 消息")

    raw_content = result[-1].get("content")
    if isinstance(raw_content, list):
        content = [dict(part) for part in raw_content if isinstance(part, Mapping)]
    else:
        content = [{"type": "text", "text": str(raw_content or "")}]
    for page_number, part in zip(batch.pages, batch.parts, strict=True):
        content.append(
            {
                "type": "text",
                "text": (
                    f"[[p{page_number}]] {label}第 {page_number} 页。"
                    "下面这张图就是该页的完整原始版面，请结合文字、表格、公式和图像阅读。"
                ),
            }
        )
        content.append(dict(part))
    result[-1]["content"] = content
    return result


def text_chars(messages: Sequence[Mapping[str, object]]) -> int:
    """Count prompt text while ignoring base64 image payloads."""
    total = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and part.get("type") == "text":
                    total += len(str(part.get("text") or ""))
    return total


__all__ = [
    "MAX_PROMPT_PAGES",
    "PageImageBatch",
    "attach_page_images",
    "render_page_images",
    "select_page_numbers",
    "text_chars",
]
