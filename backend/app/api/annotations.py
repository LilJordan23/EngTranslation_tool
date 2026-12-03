"""Reviewer comments: anchoring by block, adding, deleting, modifying and exporting."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Response

from ..jobs import ANNOTATION_BODY_MAX, ANNOTATION_TAGS
from ..pdf_engine import load_layout
from ..reports import build_rows, csv_report, markdown_report
from ..research import parse_block_id
from .deps import Services, attachment, safe_stem


def annotations_router(services: Services) -> APIRouter:
    router = APIRouter()

    def _clean_block_id(raw: object) -> str:
        """Verify the block number in the request body. Return the address after strip. If the format is incorrect, it will be 422."""
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(status_code=422, detail="block_id 不能为空")
        cleaned = raw.strip()
        if parse_block_id(cleaned) is None:
            raise HTTPException(
                status_code=422,
                detail=f"block_id 必须是「页码:块序」（如 4:3）：{cleaned}",
            )
        return cleaned

    def _clean_annotation_body(raw: object) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise HTTPException(status_code=422, detail="body 不能为空")
        body = raw.strip()
        if len(body) > ANNOTATION_BODY_MAX:
            raise HTTPException(
                status_code=422, detail=f"body 不能超过 {ANNOTATION_BODY_MAX} 字"
            )
        return body

    def _clean_annotation_tag(raw: object) -> str:
        if not isinstance(raw, str) or raw not in ANNOTATION_TAGS:
            raise HTTPException(
                status_code=422,
                detail=f"tag 必须是 {' / '.join(ANNOTATION_TAGS)} 之一",
            )
        return raw

    def _require_anchor_block(job, block_id: str) -> None:
        """Confirm that the block pointed to by the block number is actually in this layout (the format is guaranteed by `_clean_block_id`).

        The storage layer doesn't do this: it has to read the DB and layout JSON at the same time, and the two causes of failure are mixed together. Read here once
        The layout is JSON, and the amount of comments is far less than the number of manuscript readings.
        """
        page, index = parse_block_id(block_id) or (0, 0)
        path = services.require_layout(job, "版面结构尚未生成，无法定位批注")
        layout, _ = load_layout(path)
        if page >= len(layout.pages) or index >= len(layout.pages[page].blocks):
            raise HTTPException(status_code=409, detail=f"版面里没有这个块：{block_id}")

    @router.get("/api/jobs/{job_id}/annotations")
    async def list_annotations(job_id: str) -> dict[str, object]:
        """List comments by block in the document."""
        services.job_or_404(job_id)
        items = services.store.list_annotations(job_id)
        return {"job_id": job_id, "annotations": [item.to_dict() for item in items]}

    @router.post("/api/jobs/{job_id}/annotations")
    async def create_annotation(
        job_id: str, payload: dict[str, object] = Body(...)
    ) -> dict[str, object]:
        """Put a comment on a block (`tag` defaults to `note`).

        The format of the block number is wrong. 422. The block does not exist in the layout. 409: Once the annotation is saved, it will be the basis for exporting the report. It is better to do it on the spot.
        Reject, and do not accept a record that points to a non-existent block.
        """
        job = services.job_or_404(job_id)
        block_id = _clean_block_id(payload.get("block_id"))
        body = _clean_annotation_body(payload.get("body"))
        tag = _clean_annotation_tag(payload.get("tag", "note"))
        await asyncio.to_thread(_require_anchor_block, job, block_id)
        return services.store.add_annotation(job_id, block_id, body, tag).to_dict()

    @router.patch("/api/jobs/{job_id}/annotations/{annotation_id}")
    async def update_annotation(
        job_id: str, annotation_id: str, payload: dict[str, object] = Body(...)
    ) -> dict[str, object]:
        """Change the comment text or category. The anchor block number cannot be changed: changing the block is equivalent to changing a comment."""
        services.job_or_404(job_id)
        raw_body = payload.get("body")
        raw_tag = payload.get("tag")
        if raw_body is None and raw_tag is None:
            raise HTTPException(status_code=422, detail="body 与 tag 至少要给一个")
        updated = services.store.update_annotation(
            job_id,
            annotation_id,
            body=_clean_annotation_body(raw_body) if raw_body is not None else None,
            tag=_clean_annotation_tag(raw_tag) if raw_tag is not None else None,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail=f"批注不存在：{annotation_id}")
        return updated.to_dict()

    @router.delete("/api/jobs/{job_id}/annotations/{annotation_id}")
    async def delete_annotation(job_id: str, annotation_id: str) -> dict[str, object]:
        """Delete a comment. Deleting a comment that does not exist will return 404 instead of "success". """
        services.job_or_404(job_id)
        if not services.store.delete_annotation(job_id, annotation_id):
            raise HTTPException(status_code=404, detail=f"批注不存在：{annotation_id}")
        return {"deleted": True, "annotation_id": annotation_id}

    @router.get("/api/jobs/{job_id}/annotations/export")
    async def export_annotations(job_id: str, fmt: str = "markdown") -> Response:
        """Export the comments of this document into a report: `fmt=markdown` (for human reading) or `fmt=csv` (for table use).

        Degradation while missing: For example, when the extraction is completed and the translation has not yet been released, all comments and original texts are still listed in the report.
        It’s just that there is no translation comparison, and the reason is stated on the letterhead - people’s opinions cannot be withheld just because the material has not been generated.
        """
        if fmt not in ("markdown", "csv"):
            raise HTTPException(status_code=422, detail="fmt 必须是 markdown / csv 之一")
        job = services.job_or_404(job_id)
        annotations = services.store.list_annotations(job_id)
        layout = await asyncio.to_thread(services.layout_or_none, job)
        translations = await asyncio.to_thread(services.translations_or_none, job)
        rows, notes = build_rows(annotations, layout, translations)
        stem = safe_stem(job.filename)
        if fmt == "csv":
            return Response(
                content=csv_report(rows),
                media_type="text/csv; charset=utf-8",
                headers=attachment(f"{stem}-批注.csv"),
            )
        exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return Response(
            content=markdown_report(job, rows, notes, exported_at),
            media_type="text/markdown; charset=utf-8",
            headers=attachment(f"{stem}-批注.md"),
        )

    return router
