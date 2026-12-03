"""Thesis-level tool endpoint: fetch the original text by chapter and call the inference model on demand.

Corresponding design draft "Lightweight academic paper translation and reading system based on DeepSeek Harness microkernel and pure CPU rule engine
Architecture" Checklist item 3 on page 21: dsh plug-in uses `query_paper_section` / `explain_math_derivation`
Two tools are adjusted here.

Common constraints for both endpoints:

- **Read only**: Do not write the task library, do not change the translation, do not cache, and read the extracted layout JSON;
- **Get the number by task**: `paper_id` is the task number (`job_id` returned when uploading), there is no need to set up a separate set of paper identifiers;
- **No guessing**: If the chapter cannot be found, an empty list will be returned, if the task cannot be found, 404 will be returned, and if the model is not available, 409/422 will be returned;
- **reasoning endpoint is not a universal proxy**: the model only allows two in the configuration (`reasoner_model` / `chat_model`),
  There is an upper limit on the number of messages and the total number of words to avoid becoming a portal where prompts can be poured at will.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

from fastapi import APIRouter, HTTPException

from ..masking import PLACEHOLDER_RE
from ..pdf_engine import load_layout
from ..pipeline import ApiError
from ..research import build_index, build_outline, tokenize
from ..schemas import ReasoningIn, ReasoningOut
from .deps import Services

# The maximum number of sections and the maximum number of words in each section: the tool is for reading the model, not for filling the entire article with context.
MAX_SECTIONS = 5
MAX_SECTION_CHARS = 4000
MAX_REASONING_MESSAGES = 8
MAX_REASONING_CHARS = 20000

# The old name maps to the current service name; `deepseek-reasoner` stopped serving on 2026-07-24.
MODEL_ALIASES = {"deepseek-reasoner": "deepseek-v4-pro", "deepseek-chat": "deepseek-flash"}


def _section_formulas(layout, block) -> dict[str, str]:
    """The formula placeholder that appears in this block → the original text registered when extracting, for the tool to explain "what is this symbol". """
    if block is None:
        return {}
    formulas: dict[str, str] = {}
    for match in PLACEHOLDER_RE.finditer(block.masked_text):
        token = match.group(0)
        if token.startswith("[MATH_"):
            formulas.setdefault(token, str(layout.placeholders.get(token, "")))
    return formulas


def _collect_sections(layout, query: str) -> list[dict[str, object]]:
    index = build_index(layout) or build_index(layout, translatable_only=False)
    outline = build_outline(index)
    by_section: dict[str, list] = {}
    for item in index:
        by_section.setdefault(item.section_id, []).append(item)
    blocks = layout.blocks_by_id()

    def payload(section, paragraphs, text: str) -> dict[str, object]:
        formulas: dict[str, str] = {}
        for paragraph in paragraphs:
            formulas.update(_section_formulas(layout, blocks.get(paragraph.block_id)))
        return {
            "title": section.title,
            "level": section.level,
            "page": section.page,
            "block_ids": [paragraph.block_id for paragraph in paragraphs],
            "text": text[:MAX_SECTION_CHARS],
            "formulas": formulas,
        }

    # Without query: only return to the directory, leaving the text blank. The plug-in can look at the table of contents before deciding which section to read.
    if not query:
        return [
            {
                "title": section.title,
                "level": section.level,
                "page": section.page,
                "block_ids": [section.block_id],
                "text": "",
                "formulas": {},
            }
            for section in outline[:MAX_SECTIONS]
        ]

    needle = query.strip().lower()
    query_tokens = set(tokenize(query))
    scored: list[tuple[int, object, list]] = []
    for section in outline:
        paragraphs = by_section.get(section.block_id, [])
        title_hit = needle in section.title.lower()
        body_hits = sum(1 for paragraph in paragraphs if needle in paragraph.text.lower())
        token_hits = len(query_tokens & set(tokenize(section.title)))
        if not (title_hit or body_hits or token_hits):
            continue
        score = (100 if title_hit else 0) + 10 * token_hits + body_hits
        scored.append((score, section, paragraphs))
    scored.sort(key=lambda item: (-item[0], item[1].page))
    return [
        payload(section, paragraphs, "\n".join(paragraph.text for paragraph in paragraphs))
        for _, section, paragraphs in scored[:MAX_SECTIONS]
    ]


def paper_router(services: Services) -> APIRouter:
    router = APIRouter()

    @router.get("/api/papers/{paper_id}/sections")
    async def paper_sections(paper_id: str, query: str = "") -> dict[str, object]:
        """Find a section by title/keyword and return to the original text and the protected formula of the block.

        `paper_id` is the task number; when `query` is empty, only the directory will be returned (without the text attached), so that the caller can look at the structure first.
        """
        job = services.job_or_404(paper_id)
        path = services.require_layout(job, "版面结构尚未生成，无法检索章节")

        def _read() -> list[dict[str, object]]:
            layout, _ = load_layout(path)
            return _collect_sections(layout, query)

        sections = await asyncio.to_thread(_read)
        return {"paper_id": paper_id, "query": query, "sections": sections}

    @router.post("/api/llm/reasoning")
    async def reasoning(payload: ReasoningIn) -> ReasoningOut:
        """One inference call on demand: used for "read the entire article and then judge" questions such as formula derivation and review comments.

        The difference from `/chat` is **without paper context**: the context is taken from the chapter tool by the caller (plug-in) and put into it
        messages to avoid having to re-read the entire article every time you reason. The call does not count toward any task's translation usage.
        """
        resolved = services.settings
        services.require_api_key()

        requested = (payload.model or "").strip()
        model = MODEL_ALIASES.get(requested, requested) or resolved.reasoner_model
        if model not in {resolved.reasoner_model, resolved.chat_model}:
            raise HTTPException(status_code=422, detail=f"不支持的模型：{requested or model}")
        messages = [{"role": message.role, "content": message.content} for message in payload.messages]
        # Allow only one prompt: there is no need to spell messages yourself for single-round calls such as "Explain this formula" in the plug-in.
        if not messages and payload.prompt.strip():
            messages = [{"role": "user", "content": payload.prompt.strip()}]
        if not messages:
            raise HTTPException(status_code=422, detail="messages 不能为空")
        if len(messages) > MAX_REASONING_MESSAGES:
            raise HTTPException(
                status_code=422, detail=f"messages 最多 {MAX_REASONING_MESSAGES} 条"
            )
        total_chars = sum(len(message["content"]) for message in messages)
        if total_chars > MAX_REASONING_CHARS:
            raise HTTPException(
                status_code=422, detail=f"messages 总长度超过 {MAX_REASONING_CHARS} 字"
            )

        override = replace(resolved, chat_model=model)
        try:
            reply = await services.runner.client().chat(messages, settings=override)
        except ApiError as exc:
            raise HTTPException(status_code=502, detail=f"推理失败：{exc}") from exc

        cost = (
            (reply.cache_miss_tokens or max(reply.prompt_tokens - reply.cache_hit_tokens, 0))
            * resolved.price_input_miss
            + reply.cache_hit_tokens * resolved.price_input_hit
            + reply.completion_tokens * resolved.price_output
        ) / 1_000_000
        return ReasoningOut(
            analysis=reply.text,
            model=model,
            prompt_tokens=reply.prompt_tokens,
            completion_tokens=reply.completion_tokens,
            cost_estimate=round(cost, 6),
        )

    return router
