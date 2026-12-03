"""Product reading: layout JSON, original PDF, translation download, bilingual comparison PDF. """

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response

from ..pdf_engine import layout_to_api_dict
from ..reports import BILINGUAL_MODES, bilingual_pdf
from .deps import Services, attachment, safe_stem


def artifacts_router(services: Services) -> APIRouter:
    router = APIRouter()

    @router.get("/api/jobs/{job_id}/bilingual")
    async def job_bilingual(job_id: str, mode: str = "side") -> Response:
        """Original text/translation comparison PDF: `mode=side` side by side, `mode=stack` alternating pages.

        On-site synthesis, no disk placement: The product catalog only contains the translations that users really want. If either the original document or the translation is missing, it will be directly
        Error - This document cannot be downgraded.
        """
        if mode not in BILINGUAL_MODES:
            raise HTTPException(
                status_code=422,
                detail=f"mode 必须是 {' / '.join(BILINGUAL_MODES)} 之一",
            )
        job = services.job_or_404(job_id)
        source = Path(job.source_path)
        if not source.exists():
            raise HTTPException(status_code=404, detail="原始文件已不存在")
        if not job.terminal:
            raise HTTPException(status_code=409, detail=f"任务尚未完成（{job.status}）")
        output = Path(job.output_path)
        if not output.exists():
            raise HTTPException(status_code=404, detail="译文文件不存在")
        try:
            data = await asyncio.to_thread(bilingual_pdf, source, output, mode=mode)
        except Exception as exc:
            # PyMuPDF throws various fitz exceptions for damaged/encrypted files: give a readable explanation instead of 500.
            raise HTTPException(status_code=409, detail=f"对照本合成失败：{exc}") from exc
        return Response(
            content=data,
            media_type="application/pdf",
            headers=attachment(f"{safe_stem(job.filename)}-对照.pdf"),
        )

    @router.get("/api/jobs/{job_id}/layout")
    async def job_layout(job_id: str) -> JSONResponse:
        """Returns the extracted layout structure (block bbox/mask text/skip reason) for use in the double-column comparison viewport.

        Use `layout_to_api_dict`: `math_rects` / `protected_rects` is the internal accounting used for backfilling,
        The browser does not consume it and should not appear in the public response.
        """
        job = services.job_or_404(job_id)
        layout = await asyncio.to_thread(services.read_layout, job)
        return JSONResponse(layout_to_api_dict(layout))

    @router.get("/api/jobs/{job_id}/source")
    async def job_source(job_id: str) -> FileResponse:
        job = services.job_or_404(job_id)
        source = Path(job.source_path)
        if not source.exists():
            raise HTTPException(status_code=404, detail="原始文件已不存在")
        return FileResponse(source, media_type="application/pdf", filename=job.filename)

    @router.get("/api/jobs/{job_id}/download")
    async def job_download(job_id: str) -> FileResponse:
        job = services.job_or_404(job_id)
        output = Path(job.output_path)
        if not job.terminal:
            raise HTTPException(status_code=409, detail=f"任务尚未完成（{job.status}）")
        if not output.exists():
            raise HTTPException(status_code=404, detail="译文文件不存在")
        return FileResponse(output, media_type="application/pdf", filename=output.name)

    return router
