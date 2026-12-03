"""Study: dialogue, catalog, search, single block interpretation."""

from __future__ import annotations

import asyncio
from dataclasses import asdict

from fastapi import APIRouter, Body, HTTPException

from ..glossary import load_glossary
from ..pdf_engine import load_layout, load_translations_payload
from ..pipeline import ApiError, build_chat_messages
from ..research import (
    FOCUS_MODES,
    bm25_search,
    build_focus_messages,
    build_index,
    build_outline,
    build_outline_digest,
    focus_targets,
    parse_block_id,
)
from ..services.evidence import (
    Evidence,
    evidence_digest,
    material_warnings,
    select_evidence,
    validate_citations,
)
from ..services.page_images import attach_page_images, render_page_images
from .deps import Services


def research_router(services: Services) -> APIRouter:
    router = APIRouter()

    @router.post("/api/jobs/{job_id}/chat")
    async def chat_job(job_id: str, payload: dict[str, object] = Body(...)) -> dict[str, object]:
        """Do a study Q&A round on user questions and use the original PDF pages as authoritative material.

        The text index is only used for retrieval and clickable citation; the original page image is responsible for fully presenting the text, tables, formulas,
        Illustrations and scanned content. Every time you ask a question (including follow-up questions), the original page will be re-attached, without relying on the previous round of models.
        Do you remember the content of the picture?
        """
        resolved = services.settings
        question = str(payload.get("question") or "").strip()
        if not question:
            raise HTTPException(status_code=422, detail="question 不能为空")
        raw_history = payload.get("history")
        if raw_history is not None and not isinstance(raw_history, list):
            raise HTTPException(status_code=422, detail="history 必须是消息数组")

        job = services.job_or_404(job_id)
        path = services.require_layout(job, "版面结构尚未生成，无法对话")
        services.require_api_key()

        def _prepare():
            """Read layout and text anchors in one worker thread."""
            parsed, _ = load_layout(path)
            index = build_index(parsed) or build_index(parsed, translatable_only=False)
            translations: dict[str, str] = {}
            matched = False
            translation_file = services.translations_file(job)
            if translation_file.exists():
                try:
                    translations, fingerprint = load_translations_payload(translation_file)
                    matched = bool(
                        fingerprint and fingerprint == parsed.stats.get("extract_fingerprint")
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            return (
                parsed,
                index,
                build_outline_digest(index),
                translations,
                matched,
                load_glossary(resolved.glossary_path),
            )

        layout, index, outline, translations, matched, glossary = await asyncio.to_thread(
            _prepare
        )

        evidence, truncated, found = await asyncio.to_thread(
            select_evidence, layout, index, question, translations, matched, glossary
        )
        batch = await asyncio.to_thread(render_page_images, job.source_path)
        if not evidence and not batch.pages:
            detail = "原始 PDF 与文本版面都无法读取，暂时不能进行 AI 解读"
            if batch.warnings:
                detail += "：" + " ".join(batch.warnings)
            raise HTTPException(status_code=409, detail=detail)
        warnings = list(batch.warnings)
        warnings.extend(material_warnings(layout, evidence, question))
        if evidence and not found:
            warnings.append("未检索到明确匹配的文本锚点，回答将以原始页面为主要依据。")
        elif not evidence:
            warnings.append("没有可用的文字锚点，回答完全依据附上的原始页面。")

        def _compose() -> str:
            body = evidence_digest(evidence, warnings)
            return f"{outline}\n\n{body}" if body else outline

        digest = _compose()
        history = list(raw_history or [])
        client = services.runner.client()
        messages = build_chat_messages(digest, history, question)
        messages = attach_page_images(messages, batch)
        try:
            reply = await client.chat(messages)
        except ApiError as exc:
            raise HTTPException(status_code=502, detail=f"对话失败：{exc}") from exc
        text, invalid = validate_citations(
            reply.text,
            evidence,
            allowed_pages=batch.pages,
        )
        estimated_cost = (
            (reply.cache_miss_tokens or max(reply.prompt_tokens - reply.cache_hit_tokens, 0))
            * resolved.price_input_miss
            + reply.cache_hit_tokens * resolved.price_input_hit
            + reply.completion_tokens * resolved.price_output
        ) / 1_000_000
        return {
            "job_id": job_id,
            "truncated": truncated or batch.truncated,
            "pages": sorted({item.page for item in evidence}),
            "visual_pages": batch.pages,
            "model": resolved.chat_model,
            "reply": text,
            "sources": [item.as_dict() for item in evidence],
            "material_warnings": list(dict.fromkeys(warnings)),
            "invalid_citations": len(invalid),
            "calls": 1,
            "prompt_tokens": reply.prompt_tokens,
            "completion_tokens": reply.completion_tokens,
            "cost_estimate": round(estimated_cost, 6),
        }

    @router.get("/api/jobs/{job_id}/outline")
    async def job_outline(job_id: str) -> dict[str, object]:
        """Chapter structure (title block + level + number of paragraphs in this section), for the left column table of contents."""
        job = services.job_or_404(job_id)
        index = await asyncio.to_thread(services.research_index, job)
        return {"job_id": job_id, "sections": [asdict(item) for item in build_outline(index)]}

    @router.get("/api/jobs/{job_id}/search")
    async def job_search(job_id: str, q: str = "", limit: int = 5) -> dict[str, object]:
        """BM25 full-text search, returns the first `limit` hits (including page number, chapter and abstract fragment)."""
        query = q.strip()
        if not query:
            raise HTTPException(status_code=422, detail="q 不能为空")
        job = services.job_or_404(job_id)
        index = await asyncio.to_thread(services.research_index, job)
        hits = bm25_search(index, query, limit=max(1, min(limit, 20)))
        return {"job_id": job_id, "query": query, "hits": [asdict(item) for item in hits]}

    @router.post("/api/jobs/{job_id}/focus")
    async def focus_job(job_id: str, payload: dict[str, object] = Body(...)) -> dict[str, object]:
        """Explain the selected paragraph, or summarize the section it is in.

        `block_id` takes the request body (in the form of `4:3`, with a colon, and will be rewritten by the proxy when placed in the path segment). The original text is taken from the index,
        Only feed this short paragraph (or this section) to the model; the block number cannot be found directly in the layout as 409.
        """
        resolved = services.settings
        block_id = payload.get("block_id")
        mode = payload.get("mode", "explain")
        if not isinstance(block_id, str) or not block_id.strip():
            raise HTTPException(status_code=422, detail="block_id 不能为空")
        if not isinstance(mode, str) or mode not in FOCUS_MODES:
            raise HTTPException(
                status_code=422, detail=f"mode 必须是 {' / '.join(FOCUS_MODES)} 之一"
            )
        if parse_block_id(block_id) is None:
            raise HTTPException(
                status_code=422,
                detail=f"block_id 必须是「页码:块序」（如 4:3）：{block_id.strip()}",
            )
        job = services.job_or_404(job_id)
        index = await asyncio.to_thread(services.research_index, job)
        source_layout = await asyncio.to_thread(services.read_layout, job)
        targets, truncated = focus_targets(index, block_id.strip(), mode)
        selected_formula = False
        selected = source_layout.blocks_by_id().get(block_id.strip())
        if not targets and mode == "explain":
            if selected and selected.skip_reason in {
                "all-math",
                "inline-math",
                "math-dominant",
                "latex-source",
                "formula-fragment",
            }:
                selected_formula = True
                targets = sorted(
                    (item for item in index if item.page == selected.page),
                    key=lambda item: abs(int(item.block_id.split(":")[1]) - selected.index),
                )[:2]
                targets.sort(key=lambda item: int(item.block_id.split(":")[1]))
        if mode == "explain" and not selected_formula:
            position = next(
                (i for i, item in enumerate(index) if item.block_id == block_id.strip()), -1
            )
            if position >= 0:
                targets = [
                    index[i]
                    for i in range(max(0, position - 1), min(len(index), position + 2))
                    if index[i].page == index[position].page
                ]
        services.require_api_key()
        evidence = [Evidence(item.block_id, item.page + 1, item.text) for item in targets]
        selected_page = (
            selected.page + 1
            if selected is not None
            else (evidence[0].page if evidence else None)
        )
        if selected_page is None:
            raise HTTPException(status_code=409, detail=f"版面里没有这个块：{block_id.strip()}")
        if mode == "explain":
            page_numbers = [selected_page]
        else:
            page_numbers = sorted({item.page for item in evidence} | {selected_page})
        batch = await asyncio.to_thread(
            render_page_images,
            job.source_path,
            page_numbers,
        )
        if not evidence and not batch.pages:
            detail = "该块没有可读文本，原始页面也无法渲染，暂时不能解释"
            if batch.warnings:
                detail += "：" + " ".join(batch.warnings)
            raise HTTPException(status_code=409, detail=detail)
        warnings = list(batch.warnings)
        warnings.extend(
            material_warnings(source_layout, evidence, "公式" if selected_formula else "")
        )
        messages = build_focus_messages(targets, mode)
        if not evidence:
            messages[-1]["content"] += (
                "\n\n本次没有可用的文本锚点；请直接依据附上的原始页面解释，"
                "引用整页时使用 [[pN]]。"
            )
        messages = attach_page_images(messages, batch, label="选中内容所在原始页面")
        try:
            reply = await services.runner.client().chat(messages)
        except ApiError as exc:
            raise HTTPException(status_code=502, detail=f"研读失败：{exc}") from exc
        text, invalid = validate_citations(
            reply.text,
            evidence,
            allowed_pages=batch.pages,
        )
        return {
            "job_id": job_id,
            "model": resolved.chat_model,
            "mode": mode,
            "block_id": block_id.strip(),
            "truncated": truncated or batch.truncated,
            "reply": text,
            "visual_pages": batch.pages,
            "sources": [item.as_dict() for item in evidence],
            "material_warnings": warnings,
            "invalid_citations": len(invalid),
            "calls": 1,
            "prompt_tokens": reply.prompt_tokens,
            "completion_tokens": reply.completion_tokens,
            "cost_estimate": round(
                (
                    (reply.cache_miss_tokens or max(reply.prompt_tokens - reply.cache_hit_tokens, 0))
                    * resolved.price_input_miss
                    + reply.cache_hit_tokens * resolved.price_input_hit
                    + reply.completion_tokens * resolved.price_output
                )
                / 1_000_000,
                6,
            ),
        }

    return router
