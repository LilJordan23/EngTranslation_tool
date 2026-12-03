"""Read-only translations and formula snippets: compare to the view's data source. """

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import fitz
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from ..pdf_engine import load_layout, load_translations_payload, to_mupdf_bbox
from ..services.comparison import comparison_views
from .deps import Services


def _read_translation_view(
    services: Services, job, block_id: str | None = None
) -> dict[str, object] | None:
    path = services.translations_file(job)
    if not path.exists():
        return None
    translations, fingerprint = load_translations_payload(path)
    # The comparison view of a large document is taken in blocks: `?block_id=` Only the segments of this block are constructed, eliminating the need to read and serialize the entire page.
    # It is normal that the specified block has no translation (the chart formula was not translated originally, it has not been turned yet, and it failed to be skipped), and an empty mapping is returned instead of 404.
    selected = (
        translations
        if block_id is None
        else ({block_id: translations[block_id]} if block_id in translations else {})
    )
    layout_file = services.layout_file(job)
    try:
        layout = load_layout(layout_file)[0] if layout_file.exists() else None
    except (OSError, ValueError, KeyError, TypeError):
        layout = None
    compatibility, views = comparison_views(layout, selected, fingerprint)
    return {
        "translations": selected,
        "layout_compatibility": compatibility,
        "comparison": views,
    }


def _formula_preview(
    services: Services, job, block_id: str, placeholder: str
) -> bytes | None:
    """Render the first original anchor, only when the current translation owns it."""
    if not re.fullmatch(r"\[MATH_\d+\]", placeholder):
        return None
    layout_file = services.layout_file(job)
    translation_file = services.translations_file(job)
    if not layout_file.exists() or not translation_file.exists() or not Path(job.source_path).exists():
        return None
    layout, _ = load_layout(layout_file)
    translations, fingerprint = load_translations_payload(translation_file)
    compatibility, views = comparison_views(layout, translations, fingerprint)
    if compatibility != "matched" or not any(
        segment.get("preview") == placeholder for segment in views.get(block_id, [])
    ):
        return None
    block = layout.blocks_by_id().get(block_id)
    if not block or not block.math_rects.get(placeholder):
        return None
    with fitz.open(job.source_path) as document:
        if block.page < 0 or block.page >= len(document):
            return None
        page = document[block.page]
        rect = fitz.Rect(to_mupdf_bbox(page, block.math_rects[placeholder][0]))
        if rect.is_empty or rect.width > 240 or rect.height > 100:
            return None
        rect = fitz.Rect(rect.x0 - 2, rect.y0 - 2, rect.x1 + 2, rect.y1 + 2)
        clip = (rect * page.rotation_matrix) & page.rect
        if clip.is_empty:
            return None
        return page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), clip=clip, alpha=False).tobytes("png")


def translations_router(services: Services) -> APIRouter:
    router = APIRouter()

    @router.get("/api/jobs/{job_id}/translations")
    async def job_translations(job_id: str, block_id: str | None = None) -> dict[str, object]:
        job = services.job_or_404(job_id)
        result = await asyncio.to_thread(
            _read_translation_view, services, job, block_id
        )
        if result is None:
            raise HTTPException(status_code=409, detail="译文尚未生成")
        return {"job_id": job_id, **result}

    @router.get("/api/jobs/{job_id}/formula-preview")
    async def formula_preview(job_id: str, block_id: str, placeholder: str) -> Response:
        job = services.job_or_404(job_id)
        try:
            data = await asyncio.to_thread(
                _formula_preview, services, job, block_id, placeholder
            )
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            data = None
        if data is None:
            raise HTTPException(status_code=404, detail="公式片段不可用，请查看原 PDF")
        return Response(data, media_type="image/png", headers={"Cache-Control": "no-store"})

    return router
