"""Structured AI reading: summary, close reading and a source-linked mind map."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from ..glossary import load_glossary
from ..pdf_engine import load_layout, load_translations_payload
from ..pipeline import ApiError
from ..reading import (
    ReadingFormatError,
    build_reading_messages,
    load_reading_cache,
    normalize_reading,
    reading_cache_key,
    save_reading_cache,
)
from ..research import build_index
from ..services.evidence import material_warnings, select_evidence
from ..services.page_images import attach_page_images, render_page_images
from .deps import Services

READING_QUERY = "全文总结 主要贡献 方法 实验 结论 局限"


def reading_router(services: Services) -> APIRouter:
    router = APIRouter()
    # One app process should not pay twice for the same uncached paper. React
    # StrictMode deliberately mounts effects twice in development, so the lock
    # and the second cache read are both required.
    lock = asyncio.Lock()

    @router.post("/api/jobs/{job_id}/reading")
    async def reading(job_id: str) -> dict[str, object]:
        job = services.job_or_404(job_id)
        layout = await asyncio.to_thread(services.read_layout, job)
        resolved = services.settings
        key = reading_cache_key(job_id, layout, resolved.chat_model)

        cached = await asyncio.to_thread(
            load_reading_cache, resolved.workspace_dir, key
        )
        if cached is not None:
            return {**cached, "job_id": job_id, "cached": True}

        async with lock:
            # Settings can change while a request waits for the lock, so both
            # the cache key and the API-key check belong inside the lock.
            resolved = services.settings
            key = reading_cache_key(job_id, layout, resolved.chat_model)
            cached = await asyncio.to_thread(
                load_reading_cache, resolved.workspace_dir, key
            )
            if cached is not None:
                return {**cached, "job_id": job_id, "cached": True}

            services.require_api_key("未配置 API Key，无法生成 AI 阅读")

            def prepare():
                index = build_index(layout) or build_index(
                    layout, translatable_only=False
                )
                translations: dict[str, str] = {}
                translations_match = False
                translation_file = services.translations_file(job)
                if translation_file.exists():
                    try:
                        translations, fingerprint = load_translations_payload(
                            translation_file
                        )
                        translations_match = bool(
                            fingerprint
                            and fingerprint
                            == str(layout.stats.get("extract_fingerprint") or "")
                        )
                    except (OSError, ValueError, KeyError, TypeError):
                        translations = {}
                        translations_match = False
                glossary = load_glossary(resolved.glossary_path)
                evidence, truncated, found = select_evidence(
                    layout,
                    index,
                    READING_QUERY,
                    translations,
                    translations_match,
                    glossary,
                )
                warnings = material_warnings(layout, evidence, READING_QUERY)
                if not found:
                    warnings.append(
                        "没有检索到明确的论文级证据，阅读结果可能只覆盖部分章节。"
                    )
                return index, evidence, truncated, warnings

            index, evidence, truncated, warnings = await asyncio.to_thread(prepare)
            batch = await asyncio.to_thread(render_page_images, job.source_path)
            if not evidence and not batch.pages:
                detail = "原始 PDF 与文本版面都无法读取，暂时不能生成 AI 阅读"
                if batch.warnings:
                    detail += "：" + " ".join(batch.warnings)
                raise HTTPException(status_code=409, detail=detail)
            warnings = list(dict.fromkeys([*batch.warnings, *warnings]))
            if not evidence:
                warnings.append("没有可用的文字锚点，阅读结果完全依据附上的原始页面。")

            messages = build_reading_messages(index, evidence, warnings)
            messages = attach_page_images(messages, batch)
            try:
                reply = await services.runner.client().chat(messages)
            except ApiError as exc:
                raise HTTPException(status_code=502, detail=f"AI 阅读失败：{exc}") from exc

            try:
                normalized = normalize_reading(
                    reply.text,
                    evidence,
                    allowed_pages=batch.pages,
                )
            except ReadingFormatError as exc:
                if reply.finish_reason == "length":
                    raise HTTPException(
                        status_code=502,
                        detail=(
                            "AI 阅读失败：脑图内容超过模型单次输出上限，JSON 被截断。"
                            "请重试生成。"
                        ),
                    ) from exc
                raise HTTPException(status_code=502, detail=f"AI 阅读失败：{exc}") from exc

            cost = (
                (
                    reply.cache_miss_tokens
                    or max(reply.prompt_tokens - reply.cache_hit_tokens, 0)
                )
                * resolved.price_input_miss
                + reply.cache_hit_tokens * resolved.price_input_hit
                + reply.completion_tokens * resolved.price_output
            ) / 1_000_000
            result: dict[str, object] = {
                "job_id": job_id,
                "model": resolved.chat_model,
                **normalized,
                "sources": [item.as_dict() for item in evidence],
                "visual_pages": batch.pages,
                "material_warnings": warnings,
                "truncated": truncated or batch.truncated,
                "calls": 1,
                "prompt_tokens": reply.prompt_tokens,
                "completion_tokens": reply.completion_tokens,
                "cost_estimate": round(cost, 6),
            }
            try:
                await asyncio.to_thread(
                    save_reading_cache, resolved.workspace_dir, key, result
                )
            except OSError:
                # Cache failures must not discard an already-paid successful result.
                pass
            return {**result, "cached": False}

    return router


__all__ = ["READING_QUERY", "reading_router"]
