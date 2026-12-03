"""Document tasks: upload, list, status, SSE, cancel/continue, delete."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

from ..jobs import BLOCK_ACTIONS, BlockActionError
from .deps import Services, safe_stem

MAX_UPLOAD_BYTES = 64 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
SSE_POLL_SECONDS = 0.4
SSE_HEARTBEAT_TICKS = 25


def documents_router(services: Services) -> APIRouter:
    router = APIRouter()

    @router.post("/api/documents", status_code=201)
    async def upload(file: UploadFile) -> dict[str, object]:
        """Receive the PDF, place it and return the task number immediately; extraction/translation/backfilling runs in the background."""
        resolved = services.settings
        stem = safe_stem(file.filename)
        suffix = Path(file.filename or "").suffix.lower() or ".pdf"
        if suffix != ".pdf":
            raise HTTPException(status_code=415, detail="只接受 PDF 文件")

        token = uuid.uuid4().hex[:8]
        source = resolved.upload_dir / f"{stem}-{token}.pdf"
        written = 0
        header = b""
        try:
            with source.open("wb") as sink:
                while chunk := await file.read(CHUNK_BYTES):
                    if written == 0:
                        header = chunk[:5]
                    written += len(chunk)
                    if written > MAX_UPLOAD_BYTES:
                        sink.close()
                        source.unlink(missing_ok=True)
                        raise HTTPException(status_code=413, detail="文件超过 64MB 上限")
                    sink.write(chunk)
        finally:
            # 413/415 branch must also be closed: there is a temporary file behind UploadFile, and handles will be saved if it is not closed.
            await file.close()
        if header != b"%PDF-":
            source.unlink(missing_ok=True)
            raise HTTPException(status_code=415, detail="不是合法的 PDF 文件")

        job = services.store.create(
            filename=file.filename or source.name,
            source_path=source,
            output_path=resolved.output_dir / f"{source.stem}_zh.pdf",
        )
        services.runner.submit(job.job_id)
        return job.to_dict()

    @router.get("/api/jobs")
    async def list_jobs(limit: int = 50) -> list[dict[str, object]]:
        return [
            job.to_dict()
            for job in services.store.list(limit=max(1, min(limit, 200)))
        ]

    @router.get("/api/jobs/{job_id}")
    async def job_status(job_id: str) -> dict[str, object]:
        return services.job_or_404(job_id).to_dict()

    @router.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: str, request: Request) -> StreamingResponse:
        services.job_or_404(job_id)

        async def stream():
            last: str | None = None
            ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                job = services.store.get(job_id)
                if job is None:
                    yield 'data: {"error": "job disappeared"}\n\n'
                    break
                payload = json.dumps(job.to_dict(), ensure_ascii=False)
                if payload != last:
                    yield f"data: {payload}\n\n"
                    last = payload
                    ticks = 0
                elif ticks % SSE_HEARTBEAT_TICKS == 0:
                    yield ": keep-alive\n\n"
                if job.terminal:
                    break
                ticks += 1
                await asyncio.sleep(SSE_POLL_SECONDS)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @router.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> dict[str, object]:
        job = services.job_or_404(job_id)
        if job.terminal:
            return {"cancelled": False, "status": job.status}
        accepted = await services.runner.cancel(job_id)
        return {"cancelled": accepted, "status": services.store.get(job_id).status}  # type: ignore[union-attr]

    @router.post("/api/jobs/{job_id}/resume")
    async def resume_job(
        job_id: str, payload: dict[str, object] | None = Body(None)
    ) -> dict[str, object]:
        """Resume running from the interruption stage: reuse the extracted layout JSON, and the cached paragraphs will no longer request the model.

        `allow_degraded` is the user's authorization at the degradation decision point: when the task is stopped due to `degradation_required`,
        Click "Continue" to bring it with you, which means "you don't need to omit the pages that lack text layers."
        """
        job = services.job_or_404(job_id)
        allow_degraded = bool((payload or {}).get("allow_degraded", False))
        if not services.runner.resume(job_id, allow_degraded=allow_degraded):
            return {"resumed": False, "status": job.status}
        return {"resumed": True, "status": "queued"}

    @router.delete("/api/jobs/{job_id}")
    async def delete_job(job_id: str) -> dict[str, object]:
        """Delete tasks and their products: uploads original, outputs translation, extracted layout/translation JSON.

        - The running task must be stopped first and then deleted, otherwise the coroutine will write out the product after the file is deleted;
        - The shared translation cache (cache.db) removes duplicates by text and is not isolated by task. It will not be moved here.
        """
        job = services.job_or_404(job_id)
        await services.runner.stop(job_id)
        for path in (
            Path(job.source_path),
            Path(job.output_path),
            services.layout_file(job),
            services.translations_file(job),
        ):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # The file is being occupied (typically: the browser is downloading the translation) and the entire task should not be left in the list.
                pass
        services.store.delete(job_id)
        return {"deleted": True, "job_id": job_id}

    @router.post("/api/jobs/{job_id}/blocks")
    async def block_action(
        job_id: str, payload: dict[str, object] = Body(...)
    ) -> dict[str, object]:
        """Execute "Keep original text / Retranslate / Ignore / Undo" for a single forum block.

        The block number is in the form of `4:3` (page number: block sequence, both 0-based), with a colon - putting it in the path segment will be decoded/rewritten by the agent, so
        Go to the request body. The action will update the task `stats` and product PDF in place; "Ignore" only records accounting and does not rearrange products.
        The rest of the actions are re-arranged throughout the article (re-translation will skip the cache to ensure that it is actually requested again).
        """
        services.job_or_404(job_id)
        block_id = payload.get("block_id")
        action = payload.get("action")
        if not isinstance(block_id, str) or not block_id.strip():
            raise HTTPException(status_code=422, detail="block_id 不能为空")
        if not isinstance(action, str) or action not in BLOCK_ACTIONS:
            raise HTTPException(
                status_code=422,
                detail=f"action 必须是 {' / '.join(sorted(BLOCK_ACTIONS))} 之一",
            )
        try:
            return await services.runner.apply_block_action(job_id, block_id.strip(), action)
        except BlockActionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
