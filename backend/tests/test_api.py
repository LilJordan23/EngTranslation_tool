"""Gateway layer offline single test: upload verification, task status, SSE, cancellation, download.

The model side and layout engine are all replaced with local stubs, which do not require an API Key and do not require an Internet connection.
Corresponds to plan.md correction items #10 (status dropped/progress/cancelled) and #11 (true SSE).
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import fitz
import pytest
from fastapi.testclient import TestClient

from app import jobs as jobs_module
from app import main as main_module
import app.api.reading as reading_api_module
import app.api.research as research_api_module
from app.api import documents as documents_module
from app.config import (
    Settings,
    load_dotenv,
    load_workspace_settings,
    save_workspace_settings,
    secret_storage,
)
from app.jobs import ERROR_CATALOG, ERROR_CODES, JobStore
from app.main import create_app
from app.masking import DocumentContext
from app.pdf_engine import (
    Block,
    _to_pdf_bbox,
    DocumentLayout,
    PageLayout,
    RewriteReport,
    extract_fingerprint,
    layout_path,
    load_layout,
    load_translations,
    save_layout,
    save_translations,
    translations_path,
)
from app.pipeline import FATAL, ApiError, ChatResult
from app.reports import bilingual_pdf
from app.services.page_images import PageImageBatch
from app.schemas import (
    AnnotationDeleteOut,
    AnnotationListOut,
    AnnotationOut,
    BlockActionResultOut,
    CancelResultOut,
    ChatOut,
    DeleteResultOut,
    DocumentLayoutOut,
    FocusOut,
    GlossaryPayloadOut,
    HealthOut,
    JobErrorCode,
    JobOut,
    ModelCatalogOut,
    ModelSettingsOut,
    OutlineOut,
    ResumeResultOut,
    ReadingOut,
    SearchOut,
    TranslationsOut,
)

BLOCK_TEXT = "A pure CPU layout engine keeps the formulas intact."
# Keep the same contract as the real extraction (`f"{page_index}:{index}"` of `pdf_engine.py`). If the pile is its own set
# ID, the gateway test is just to verify your own fabrication, not the real contract.
BLOCK_ID = "0:0"
DEFAULT_READING_REPLY = json.dumps(
    {
        "summary": {
            "one_line": "论文提出纯 CPU 版面引擎 [[b0:0]]",
            "problem": "公式和版面难以完整保留",
            "method": "抽取结构化版面并原位改写",
            "results": ["公式保持原样 [[b0:0]]"],
            "contributions": ["无需 GPU"],
            "limitations": ["测试样本有限"],
        },
        "close_reading": [
            {
                "section": "Introduction",
                "page": 1,
                "block_ids": [BLOCK_ID],
                "points": ["核心方法是结构化版面引擎 [[b0:0]]"],
            }
        ],
        "mind_map": {
            "label": "论文主题",
            "block_id": BLOCK_ID,
            "detail": "结构化版面引擎与公式保留",
            "children": [
                {
                    "label": "核心方法",
                    "block_id": BLOCK_ID,
                    "detail": "抽取版面后原位改写",
                    "children": [],
                }
            ],
        },
    },
    ensure_ascii=False,
)


# --------------------------------------------------------------------------------------
# Pile: Layout engine and model side
# --------------------------------------------------------------------------------------


def _fake_extract(
    pdf_path: Path, settings: Settings, ctx: DocumentContext | None = None, doc_id: str | None = None
):
    """Returns a single layout, replacing the actual PyMuPDF extraction. """
    block = Block(
        block_id=BLOCK_ID,
        page=0,
        index=0,
        bbox=(50.0, 100.0, 280.0, 140.0),
        raw_text=BLOCK_TEXT,
        masked_text=BLOCK_TEXT,
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=2,
        skip_translate=False,
        skip_reason="",
    )
    layout = DocumentLayout(
        doc_id=doc_id or Path(pdf_path).stem,
        pdf_path=str(pdf_path),
        page_count=1,
        pages=[PageLayout(page=0, width=595.0, height=842.0, blocks=[block])],
        placeholders={},
        # The same set of keys as the real extraction (`pdf_engine.extract_layout`), otherwise the contract test is just verifying the fabrication of the stub.
        stats={
            "pages": 1,
            "blocks": 1,
            "translatable": 1,
            "skipped": {"translatable": 1},
            "registry": {},
            "ocr_required_pages": [],
            # "Really added OCR page" and tiers derived from two lists (`pdf_engine.layout_tier`):
            # Without them, the pile will be different from the real extraction, and the gateway's degradation gate will never be triggered in the test.
            "ocr_pages": [],
            "tier": "text",
            # Real extraction records this fingerprint in stats so the gateway can decide whether
            # the cached layout is reusable (`layout_stale_reason`). Without it, every run looks stale
            # and the "resume without re-running layout analysis" assertion stops testing the contract.
            "extract_fingerprint": extract_fingerprint(pdf_path, settings),
        },
    )
    return layout, (ctx or DocumentContext(doc_id=layout.doc_id))


def _heading_extract(
    pdf_path: Path, settings: Settings, ctx: DocumentContext | None = None, doc_id: str | None = None
):
    """A two-section layout with a title hierarchy: Table of Contents and Search has something to measure."""
    layout, context = _fake_extract(pdf_path, settings, ctx, doc_id)

    def block(block_id: str, index: int, text: str, kind: str = "paragraph") -> Block:
        return Block(
            block_id=block_id,
            page=0,
            index=index,
            bbox=(50.0, 100.0, 280.0, 140.0),
            raw_text=text,
            masked_text=text,
            font_size=10.0,
            color=0,
            align="left",
            kind=kind,
            line_count=1,
            skip_translate=False,
            skip_reason="",
        )

    blocks = [
        block("0:0", 0, "1 Introduction", "heading"),
        block("0:1", 1, "The layout engine keeps formulas intact."),
        block("0:2", 2, "2.1 Method", "heading"),
        block("0:3", 3, "We use BM25 to rank paragraphs."),
    ]
    stats = dict(layout.stats)
    stats.update({"blocks": len(blocks), "translatable": len(blocks), "skipped": {"translatable": 0}})
    pages = [PageLayout(page=0, width=595.0, height=842.0, blocks=blocks)]
    return replace(layout, pages=pages, stats=stats), context


def _fake_rewrite(src, dst, layout, ctx, translations, settings) -> RewriteReport:
    """Generate a placeholder "translation" PDF so that the download endpoint has a real file to send. """
    doc = fitz.open()
    page = doc.new_page(width=595.0, height=842.0)
    page.insert_text(fitz.Point(50.0, 100.0), "译文占位", fontname="china-ss", fontsize=10.0)
    doc.save(str(dst))
    doc.close()
    return RewriteReport(
        font_name="stub",
        font_source="stub",
        written=(BLOCK_ID,) if translations else (),
        kept_missing_glyph=(),
        overflow=(),
        min_size_hits=(),
        untranslated=(),
        subset_applied=False,
    )


def _image_part(page: int) -> dict[str, object]:
    return {
        "type": "image_url",
        "image_url": {
            "url": f"data:image/jpeg;base64,cGFnZS17cGFnZX0=",
            "detail": "high",
        },
    }


def _fake_page_batch(
    _pdf_path: Path,
    pages: list[int] | None = None,
    *,
    max_pages: int = 20,
) -> PageImageBatch:
    """Avoid parsing the deliberately tiny PDFs used by API tests."""
    selected = sorted(set(pages or [1]))
    total = max(selected) if selected else 1
    return PageImageBatch(
        pages=selected,
        parts=[_image_part(page) for page in selected],
        total_pages=total,
    )


def _content_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        str(part.get("text") or "")
        for part in content
        if isinstance(part, dict) and part.get("type") == "text"
    )


class StubClient:
    """Fake model side: echo the translation and fake usage, used to verify cost statistics and cache short circuit. """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.counters = {"requests": 0, "retries": 0, "throttled": 0}
        self.limiter = SimpleNamespace(limit=1)
        self.prompts: list[str] = []
        self.chat_messages: list[list[dict[str, object]]] = []
        self.reading_reply = DEFAULT_READING_REPLY
        self.closed = False
        # Consistent with the real client: task-level statistics are attributed according to `job_id`, and global `counters` are only accumulated.
        self._job_counters: dict[str, dict[str, int]] = {}

    def _bump(self, job_id: str | None, key: str) -> None:
        self.counters[key] += 1
        if job_id is not None:
            bucket = self._job_counters.setdefault(
                job_id, {"requests": 0, "retries": 0, "throttled": 0}
            )
            bucket[key] += 1

    def finish_job(self, job_id: str) -> dict[str, int]:
        return self._job_counters.pop(job_id, {"requests": 0, "retries": 0, "throttled": 0})

    async def complete(
        self,
        masked_text: str,
        reminder: str | None = None,
        terms: tuple = (),
        *,
        context_section: str = "",
        job_id: str | None = None,
        settings: Settings | None = None,
    ) -> ChatResult:
        self._bump(job_id, "requests")
        self.prompts.append(masked_text)
        return ChatResult(
            text=f"译文：{masked_text}",
            prompt_tokens=10,
            completion_tokens=5,
            cache_hit_tokens=0,
            cache_miss_tokens=10,
        )

    async def chat(
        self, messages: list[dict[str, object]], *, settings: Settings | None = None
    ) -> ChatResult:
        """The dialogue does not follow the translation path (the system prompt and statistical attribution are different), and each link returns a paragraph.

        The prompt word for study (`/focus`) contains the block number `[[b0:0]]`, which distinguishes the two links: Markup format in reply
        It is what the frontend wants to render into a clickable block number. If you just return a page number mark, you will not be able to detect that rendering path.
        """
        self.chat_messages.append(messages)
        prompt = _content_text(messages[-1].get("content"))
        full_prompt = "\n".join(_content_text(message.get("content")) for message in messages)
        if "close_reading" in full_prompt:
            return ChatResult(
                text=self.reading_reply,
                prompt_tokens=12,
                completion_tokens=8,
            )
        if "[[b" in prompt:
            return ChatResult(text="这一段讲版面引擎 [[b0:0]]。", prompt_tokens=8, completion_tokens=4)
        return ChatResult(
            text="这篇论文提出了纯 CPU 的版面引擎 [[p1]]，公式原样保留 [[p1]]。",
            prompt_tokens=10,
            completion_tokens=5,
        )

    async def close(self) -> None:
        self.closed = True


# --------------------------------------------------------------------------------------
# fixture
# --------------------------------------------------------------------------------------


@pytest.fixture
def api(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    resolved = replace(settings, workspace_dir=workspace, api_key="test-key")
    resolved.ensure_dirs()
    monkeypatch.setattr(jobs_module, "extract_layout", _fake_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)
    monkeypatch.setattr(research_api_module, "render_page_images", _fake_page_batch)
    monkeypatch.setattr(reading_api_module, "render_page_images", _fake_page_batch)
    application = create_app(resolved)
    with TestClient(application) as client:
        yield client, application, resolved


def _upload(client: TestClient, name: str = "paper.pdf", payload: bytes = b"%PDF-1.7 stub"):
    return client.post("/api/documents", files={"file": (name, payload, "application/pdf")})


def _wait_terminal(client: TestClient, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        payload = client.get(f"/api/jobs/{job_id}").json()
        if payload["status"] in {"done", "done_with_warnings", "failed", "cancelled"}:
            return payload
        time.sleep(0.02)
    raise AssertionError(f"任务未在 {timeout}s 内进入终态：{payload}")


# --------------------------------------------------------------------------------------
# Upload verification
# --------------------------------------------------------------------------------------


def test_health_reports_configuration(api):
    client, _, resolved = api
    payload = client.get("/api/health").json()
    assert payload["status"] == "ok"
    assert payload["model"] == resolved.chat_model
    assert payload["api_key_configured"] is True


def test_health_reports_native_launcher_instance(api, monkeypatch):
    client, _, _ = api
    monkeypatch.setenv("SCITRANS_INSTANCE_ID", "launch-test")

    payload = client.get("/api/health").json()

    assert payload["instance_id"] == "launch-test"


def test_upload_rejects_non_pdf_suffix(api):
    client, _, resolved = api
    response = _upload(client, name="notes.txt")
    assert response.status_code == 415
    assert list(resolved.upload_dir.iterdir()) == []


def test_upload_rejects_pdf_without_magic_header(api):
    client, _, resolved = api
    response = _upload(client, payload=b"not really a pdf")
    assert response.status_code == 415
    assert list(resolved.upload_dir.iterdir()) == []


def test_upload_rejects_oversized_file(api, monkeypatch: pytest.MonkeyPatch):
    client, _, resolved = api
    monkeypatch.setattr(documents_module, "MAX_UPLOAD_BYTES", 64)
    response = _upload(client, payload=b"%PDF-1.7" + b"x" * 200)
    assert response.status_code == 413
    assert list(resolved.upload_dir.iterdir()) == []


def test_upload_sanitizes_hostile_filename(api):
    """Neither Windows illegal characters nor path traversal fragments must fall on the disk path (similar to GUI project bug #8.2.1)."""
    client, _, resolved = api
    assert _upload(client, name="re:po*rt<>|?.pdf").status_code == 201
    assert _upload(client, name="../../evil.pdf").status_code == 201

    names = sorted(path.name for path in resolved.upload_dir.iterdir() if path.is_file())
    assert len(names) == 2
    assert names[0].startswith("evil-")
    assert names[1].startswith("re_po_rt-")
    assert not (resolved.workspace_dir.parent / "evil.pdf").exists()


def test_stale_running_job_is_reconciled_on_startup(settings: Settings, tmp_path: Path):
    """The remaining running tasks after the last round of processes were forcibly killed must converge to the failed state when restarted, otherwise the frontend will be permanently stuck."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    resolved = replace(settings, workspace_dir=workspace)
    resolved.ensure_dirs()

    store = JobStore(workspace / "jobs.db")
    stale = store.create(
        filename="stale.pdf",
        source_path=resolved.upload_dir / "stale.pdf",
        output_path=resolved.output_dir / "stale_zh.pdf",
    )
    store.update(stale.job_id, status="running", stage="translating", progress=3, total=10)
    store.close()

    with TestClient(create_app(resolved)) as client:
        payload = client.get(f"/api/jobs/{stale.job_id}").json()
        assert client.get(f"/api/jobs/{stale.job_id}/download").status_code == 404

    assert payload["status"] == "failed"
    assert payload["stage"] == "failed"
    assert "重启" in payload["error"]


# --------------------------------------------------------------------------------------
# Task life cycle
# --------------------------------------------------------------------------------------


def test_upload_runs_to_done_and_serves_artifacts(api):
    client, _, resolved = api
    created = _upload(client)
    assert created.status_code == 201
    job_id = created.json()["job_id"]

    job = _wait_terminal(client, job_id)
    assert job["status"] == "done", job["error"]
    assert job["percent"] == 100
    assert job["stage"] == "done"
    # Independent quality inspection of clean products should not report any warnings, otherwise done and done_with_warnings will not be distinguished.
    assert job["stats"]["quality"]["warnings"] == []
    assert job["stats"]["quality"]["page_count_match"] is True

    layout = client.get(f"/api/jobs/{job_id}/layout")
    assert layout.status_code == 200
    assert layout.json()["pages"][0]["blocks"][0]["block_id"] == BLOCK_ID
    # Backfilling internal fields does not enter the public response (the placement is still retained, see test_storage_and_api_views_separate_internal_rects).
    assert "math_rects" not in layout.json()["pages"][0]["blocks"][0]
    assert "protected_rects" not in layout.json()["pages"][0]["blocks"][0]

    source = client.get(f"/api/jobs/{job_id}/source")
    assert source.status_code == 200
    assert source.headers["content-type"] == "application/pdf"

    download = client.get(f"/api/jobs/{job_id}/download")
    assert download.status_code == 200
    assert download.content.startswith(b"%PDF-")

    listed = client.get("/api/jobs").json()
    assert [item["job_id"] for item in listed] == [job_id]


# --------------------------------------------------------------------------------------
# Translation comparison: get the translation by block
# --------------------------------------------------------------------------------------


def test_translations_endpoint_serves_per_block_map(api):
    """On the interface, "mark a section to see the translation" takes the number by block: the key must be the block number in the layout, and the value is the translation of the block. """
    client, _, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    assert job["status"] == "done", job["error"]

    payload = TranslationsOut.model_validate(
        client.get(f"/api/jobs/{job['job_id']}/translations").json()
    )
    assert payload.job_id == job["job_id"]
    assert payload.translations == {BLOCK_ID: f"译文：{BLOCK_TEXT}"}


def test_translations_endpoint_filters_by_block(api):
    """`?block_id=` Only this block is returned: the comparison column of a large document does not need to be divided into sections for one sentence.

    It is normal for the specified block to have no translation (the chart formula is not translated, it is not yet the turn, and it fails to be skipped), and an empty mapping is returned instead of 404.
    """
    client, _, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])

    one = TranslationsOut.model_validate(
        client.get(f"/api/jobs/{job['job_id']}/translations?block_id={BLOCK_ID}").json()
    )
    assert one.translations == {BLOCK_ID: f"译文：{BLOCK_TEXT}"}
    assert list(one.comparison) == [BLOCK_ID]

    missing = TranslationsOut.model_validate(
        client.get(f"/api/jobs/{job['job_id']}/translations?block_id=99:99").json()
    )
    assert missing.translations == {}
    assert missing.comparison == {}


def test_translations_endpoint_tolerates_skipped_blocks(api, monkeypatch: pytest.MonkeyPatch):
    """The blocks that are skipped and not translated have no keys, but the entire request is still 200 - missing individual blocks is normal, not "cannot be found".

    The front-end will mark "Keep the original text as agreed" block by block based on this, rather than failing the entire comparison (the latter will make the box select the chart
    The entire panel reports an error, and the chart should not have translations in the first place).
    """
    client, _, _ = api

    def extract(pdf_path, settings, ctx=None, doc_id=None):
        layout, context = _fake_extract(pdf_path, settings, ctx, doc_id)

        def block(block_id: str, index: int, text: str, *, skip: bool, reason: str) -> Block:
            return Block(
                block_id=block_id,
                page=0,
                index=index,
                bbox=(50.0, 100.0 + index * 20.0, 280.0, 110.0 + index * 20.0),
                raw_text=text,
                masked_text=text,
                font_size=10.0,
                color=0,
                align="left",
                kind="paragraph",
                line_count=1,
                skip_translate=skip,
                skip_reason=reason,
            )

        blocks = [
            block("0:0", 0, "A pure CPU layout engine.", skip=False, reason=""),
            block("0:1", 1, "Figure 1: overview of the pipeline.", skip=True, reason="caption"),
        ]
        stats = dict(layout.stats)
        stats.update({"blocks": 2, "translatable": 1, "skipped": {"translatable": 0, "caption": 1}})
        pages = [PageLayout(page=0, width=595.0, height=842.0, blocks=blocks)]
        return replace(layout, pages=pages, stats=stats), context

    monkeypatch.setattr(jobs_module, "extract_layout", extract)
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    assert job["status"] in {"done", "done_with_warnings"}, job["error"]

    response = client.get(f"/api/jobs/{job['job_id']}/translations")
    assert response.status_code == 200
    payload = TranslationsOut.model_validate(response.json())
    assert set(payload.translations) == {"0:0"}
    assert payload.translations["0:0"] == "译文：A pure CPU layout engine."


def test_translations_endpoint_reports_missing_file_as_409(api):
    """The entire translation has not yet been released, which is 409 (the task has not been translated yet), and it is not an empty dictionary.

    If the dictionary is returned empty, the frontend will display "the task is still reading the layout" as "these blocks have no translation", and the user will look up the picture.
    Why the table is not translated - that's two different things.
    """
    client, _, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    path = translations_path(Path(job["source_path"]), resolved)
    assert path.exists()

    path.unlink()
    assert client.get(f"/api/jobs/{job['job_id']}/translations").status_code == 409
    # The task itself is still there: 409 means "it has not been translated yet", not "the task does not exist".
    assert client.get(f"/api/jobs/{job['job_id']}").status_code == 200
    assert client.get("/api/jobs/no-such-job/translations").status_code == 404


def test_paper_sections_find_section_and_formulas(api):
    """The chapter tool finds sections by title/keyword and returns the original text and the protected formula of the block."""
    client, _, settings = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    source = Path(job["source_path"])
    path = layout_path(source, settings)

    heading = Block(
        block_id="0:0", page=0, index=0, bbox=(40.0, 700.0, 300.0, 720.0),
        raw_text="3 Method", masked_text="3 Method", font_size=12.0, color=0,
        align="left", kind="heading", line_count=1, skip_translate=False, skip_reason="",
    )
    body = Block(
        block_id="0:1", page=0, index=1, bbox=(40.0, 600.0, 300.0, 680.0),
        raw_text="We compute [MATH_1] for each row.", masked_text="We compute [MATH_1] for each row.",
        font_size=10.0, color=0, align="left", kind="paragraph", line_count=2,
        skip_translate=False, skip_reason="",
    )
    save_layout(
        DocumentLayout(
            doc_id="paper", pdf_path=str(source), page_count=1,
            pages=[PageLayout(page=0, width=595.0, height=842.0, blocks=[heading, body])],
            placeholders={"[MATH_1]": "x^2"}, stats={"extract_fingerprint": "fp"},
        ),
        path,
    )

    payload = client.get(f"/api/papers/{job['job_id']}/sections", params={"query": "Method"}).json()
    assert payload["paper_id"] == job["job_id"]
    assert [section["title"] for section in payload["sections"]] == ["3 Method"]
    section = payload["sections"][0]
    assert section["block_ids"] == ["0:0", "0:1"]
    assert section["formulas"] == {"[MATH_1]": "x^2"}
    assert "We compute" in section["text"]

    outline = client.get(f"/api/papers/{job['job_id']}/sections").json()
    assert [s["title"] for s in outline["sections"]] == ["3 Method"]
    assert outline["sections"][0]["text"] == ""
    assert client.get("/api/papers/no-such-paper/sections").status_code == 404


def test_reasoning_uses_reasoner_and_validates(api, monkeypatch: pytest.MonkeyPatch):
    """The reasoning endpoint defaults to the reasoner_model in the configuration, and blocks any model and overly long messages."""
    client, application, settings = api
    seen: dict[str, object] = {}

    async def fake_chat(messages, *, settings=None):
        seen["messages"] = messages
        seen["model"] = settings.chat_model if settings is not None else None
        return ChatResult(text="推导过程", prompt_tokens=12, completion_tokens=8)

    monkeypatch.setattr(application.state.runner.client(), "chat", fake_chat)

    body = {"model": settings.reasoner_model, "messages": [{"role": "user", "content": "解释公式"}]}
    payload = client.post("/api/llm/reasoning", json=body).json()
    assert payload["analysis"] == "推导过程"
    assert payload["model"] == settings.reasoner_model
    assert seen["model"] == settings.reasoner_model
    assert seen["messages"] == [{"role": "user", "content": "解释公式"}]

    # By default, both models are flash; when you explicitly want v4-pro, you must either select it in the settings first, or it will be blocked by 422.
    alias = client.post(
        "/api/llm/reasoning",
        json={"model": "deepseek-reasoner", "messages": [{"role": "user", "content": "x"}]},
    )
    if settings.reasoner_model != "deepseek-v4-pro":
        assert alias.status_code == 422
    else:
        assert alias.status_code == 200

    single = client.post("/api/llm/reasoning", json={"prompt": "推导这一步"}).json()
    assert single["model"] == settings.reasoner_model
    assert seen["messages"] == [{"role": "user", "content": "推导这一步"}]

    bad_model = client.post(
        "/api/llm/reasoning", json={"model": "gpt-4", "messages": [{"role": "user", "content": "x"}]}
    )
    assert bad_model.status_code == 422
    assert client.post("/api/llm/reasoning", json={}).status_code == 422
    too_long = client.post("/api/llm/reasoning", json={"prompt": "x" * 20001})
    assert too_long.status_code == 422


def test_models_endpoint_prefers_official_catalog(api, monkeypatch: pytest.MonkeyPatch):
    """The model drop-down in the settings panel comes from the official `/models`, not a hard-coded list in the code."""
    from app.services import models as models_module

    client, application, settings = api
    models_module._CACHE.clear()

    async def fake_list_models():
        return [
            {
                "id": "deepseek-flash",
                "name": "DeepSeek-V4.1-Flash",
                "context_window": 1048576,
                "max_output_tokens": 393216,
                "input_modalities": ["text", "image"],
            },
            {
                "id": "deepseek-v4-pro",
                "name": "DeepSeek-V4-Pro",
                "context_window": 1048576,
                "max_output_tokens": 393216,
                "input_modalities": ["text"],
            },
        ]

    monkeypatch.setattr(
        application.state.runner.client(), "list_models", fake_list_models, raising=False
    )
    payload = ModelCatalogOut.model_validate(client.get("/api/models").json())
    assert payload.source == "api"
    assert [item.id for item in payload.models] == ["deepseek-flash", "deepseek-v4-pro"]
    assert payload.models[0].name == "DeepSeek-V4.1-Flash"
    assert payload.configured["reasoner_model"] == settings.reasoner_model


def test_settings_persist_reasoner_model(api):
    """The inference model and the translation model are stored separately: changing the inference model cannot change the translation link."""
    client, _, settings = api
    payload = client.put(
        "/api/settings", json={"reasoner_model": "deepseek-v4-pro"}
    ).json()
    assert payload["reasoner_model"] == "deepseek-v4-pro"
    assert payload["chat_model"] == settings.chat_model
    stored = load_workspace_settings(settings.workspace_dir).values
    assert stored["reasoner_model"] == "deepseek-v4-pro"


def test_settings_exposes_font_options_and_runtime_contract(api):
    """The settings page should be able to see whether each font is available and which file is currently in effect."""
    client, _, _ = api
    payload = client.get("/api/settings").json()

    ModelSettingsOut.model_validate(payload)
    assert payload["cjk_font_presets"]
    assert payload["latin_font_presets"]
    assert payload["cjk_font_runtime"]["requested_preset"] == payload["cjk_font_preset"]
    assert payload["latin_font_runtime"]["requested_preset"] == payload["latin_font_preset"]
    assert all(
        {"value", "label", "available", "reason", "path"} <= item.keys()
        for item in payload["cjk_font_presets"]
    )


def test_settings_rejects_invalid_custom_font_before_persisting(api, tmp_path: Path):
    """Bad paths return 422, and cannot be written into settings.json first before reporting an error."""
    client, _, resolved = api
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(b"not a font")

    response = client.put(
        "/api/settings",
        json={"cjk_font_preset": "custom", "cjk_font_path": str(broken)},
    )

    assert response.status_code == 422
    stored = load_workspace_settings(resolved.workspace_dir).values
    assert "cjk_font_preset" not in stored
    assert "cjk_font_path" not in stored


def test_settings_custom_font_hot_swaps_live_runtime(api):
    """After saving the custom font, the setting interface and sharing service must point to the same real file immediately."""
    client, application, resolved = api
    current = client.get("/api/settings").json()
    font_path = next(
        (
            item["path"]
            for item in current["cjk_font_presets"]
            if item["available"] and item["path"]
        ),
        "",
    )
    if not font_path:
        pytest.skip("当前机器没有可作为自定义字体保存的系统字体")

    payload = client.put(
        "/api/settings",
        json={"cjk_font_preset": "custom", "cjk_font_path": font_path},
    ).json()

    assert payload["cjk_font_preset"] == "custom"
    assert payload["cjk_font_path"] == font_path
    assert payload["cjk_font_runtime"]["path"] == font_path
    assert application.state.settings.cjk_font_preset == "custom"
    assert str(application.state.settings.cjk_font_path) == font_path
    assert load_workspace_settings(resolved.workspace_dir).values["cjk_font_path"] == font_path


def test_translation_reading_view_matches_layout_and_never_rewrites_saved_data(api):
    client, _, settings = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    source = Path(job["source_path"])
    layout_file = layout_path(source, settings)
    layout, _ = load_layout(layout_file)
    block = layout.pages[0].blocks[0]
    block.masked_text = "Compare [MATH_1] and [MATH_2]"
    layout.placeholders = {"[MATH_1]": "x", "[MATH_2]": "y"}
    layout.stats["extract_fingerprint"] = "layout-a"
    save_layout(layout, layout_file)
    translations = {block.block_id: "[MATH_2] 比 [MATH_1] 小"}
    target = translations_path(source, settings)
    save_translations(translations, target, fingerprint="layout-a")
    payload = client.get(f"/api/jobs/{job['job_id']}/translations").json()
    assert payload["translations"] == translations
    assert payload["layout_compatibility"] == "matched"
    assert [segment["text"] for segment in payload["comparison"][block.block_id]] == ["y", " 比 ", "x", " 小"]
    assert load_translations(target) == translations

    save_translations(translations, target, fingerprint="old-layout")
    payload = client.get(f"/api/jobs/{job['job_id']}/translations").json()
    assert payload["layout_compatibility"] == "mismatch"
    assert all(segment["kind"] != "formula" for segment in payload["comparison"][block.block_id])


def test_reading_generates_structured_summary_close_reading_and_mind_map(api):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    stub = application.state.runner.client()

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 200, response.text
    payload = ReadingOut.model_validate(response.json())
    assert payload.cached is False
    assert payload.summary.one_line
    assert payload.close_reading[0].block_ids == [BLOCK_ID]
    assert payload.mind_map.children[0].block_id == BLOCK_ID
    assert payload.mind_map.children[0].detail == "抽取版面后原位改写"
    assert [source.block_id for source in payload.sources] == [BLOCK_ID]
    assert len(stub.chat_messages) == 1
    assert "close_reading" in stub.chat_messages[0][0]["content"]


def test_reading_mind_map_keeps_dense_paper_structure_beyond_old_node_limit(api):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    payload = json.loads(DEFAULT_READING_REPLY)
    payload["mind_map"] = {
        "label": "论文结构与证据链",
        "block_id": BLOCK_ID,
        "detail": "从问题到方法、实验和结论",
        "children": [
            {
                "label": f"章节 {branch}",
                "block_id": BLOCK_ID,
                "detail": f"章节 {branch} 的对象、机制或实验条件",
                "children": [
                    {
                        "label": f"关键点 {branch}-{leaf}",
                        "block_id": BLOCK_ID,
                        "detail": f"保留第 {branch}-{leaf} 个具体证据与原文位置",
                        "children": [],
                    }
                    for leaf in range(4)
                ],
            }
            for branch in range(7)
        ],
    }
    application.state.runner.client().reading_reply = json.dumps(payload, ensure_ascii=False)

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 200, response.text
    result = ReadingOut.model_validate(response.json())

    def count_nodes(node):
        return 1 + sum(count_nodes(child) for child in node.children)

    assert count_nodes(result.mind_map) == 36
    assert len(result.mind_map.children) == 7
    assert result.mind_map.children[0].detail == "章节 0 的对象、机制或实验条件"
    assert result.mind_map.children[0].children[0].detail == "保留第 0-0 个具体证据与原文位置"


def test_reading_mind_map_caps_nodes_at_forty_and_depth_at_four_levels(api):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    payload = json.loads(DEFAULT_READING_REPLY)
    payload["mind_map"] = {
        "label": "论文主题",
        "block_id": BLOCK_ID,
        "detail": "根节点保留",
        "children": [
            {
                "label": f"分支 {branch}",
                "block_id": BLOCK_ID,
                "detail": "一级分支",
                "children": [
                    {
                        "label": f"二级 {branch}",
                        "block_id": BLOCK_ID,
                        "detail": "二级节点",
                        "children": [
                            {
                                "label": f"三级 {branch}",
                                "block_id": BLOCK_ID,
                                "detail": "三级节点",
                                "children": [
                                    {
                                        "label": f"四级 {branch}",
                                        "block_id": BLOCK_ID,
                                        "detail": "超过层级上限后应被丢弃",
                                        "children": [],
                                    }
                                ],
                            }
                        ],
                    }
                    for _ in range(6)
                ],
            }
            for branch in range(7)
        ],
    }
    application.state.runner.client().reading_reply = json.dumps(payload, ensure_ascii=False)

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 200, response.text
    result = ReadingOut.model_validate(response.json())

    def count_and_depth(node, depth=0):
        count = 1
        maximum = depth
        for child in node.children:
            child_count, child_depth = count_and_depth(child, depth + 1)
            count += child_count
            maximum = max(maximum, child_depth)
        return count, maximum

    count, depth = count_and_depth(result.mind_map)
    assert count == 40
    assert depth == 3
    assert "超过层级上限" not in response.text


def test_reading_accepts_fenced_json_and_removes_invented_citations(api):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    payload = json.loads(DEFAULT_READING_REPLY)
    payload["summary"]["one_line"] = "结论 [[b9:9]]"
    payload["close_reading"][0]["block_ids"] = ["9:9"]
    payload["close_reading"][0]["points"] = ["有效 [[b0:0]]，无效 [[b8:8]]"]
    payload["mind_map"]["block_id"] = "9:9"
    application.state.runner.client().reading_reply = (
        "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    )

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 200, response.text
    result = ReadingOut.model_validate(response.json())
    assert result.invalid_citations == 4
    assert result.close_reading[0].block_ids == []
    assert result.mind_map.block_id == ""
    serialized = response.text
    assert "[[b9:9]]" not in serialized
    assert "[[b8:8]]" not in serialized
    assert [source.block_id for source in result.sources] == [BLOCK_ID]


def test_reading_normalizes_wrapped_block_ids_to_source_links(api):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    payload = json.loads(DEFAULT_READING_REPLY)
    payload["close_reading"][0]["block_ids"] = [f"[[b{BLOCK_ID}]]"]
    payload["mind_map"]["block_id"] = f"b{BLOCK_ID}"
    payload["mind_map"]["children"][0]["block_id"] = f"[[{BLOCK_ID}]]"
    application.state.runner.client().reading_reply = json.dumps(payload, ensure_ascii=False)

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 200, response.text
    result = ReadingOut.model_validate(response.json())
    assert result.invalid_citations == 0
    assert result.close_reading[0].block_ids == [BLOCK_ID]
    assert result.mind_map.block_id == BLOCK_ID
    assert result.mind_map.children[0].block_id == BLOCK_ID


def test_reading_rejects_invalid_model_json(api):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    application.state.runner.client().reading_reply = "这不是 JSON"

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 502
    assert "AI 阅读失败" in response.json()["detail"]


def test_reading_cache_hits_without_api_key_or_another_model_call(api):
    client, application, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    services = application.state.services
    stub = application.state.runner.client()

    first = client.post(f"/api/jobs/{job['job_id']}/reading")
    assert first.status_code == 200, first.text
    assert first.json()["cached"] is False
    model_calls = len(stub.chat_messages)

    services.apply_settings(replace(services.settings, api_key=""))
    cached = client.post(f"/api/jobs/{job['job_id']}/reading")
    assert cached.status_code == 200, cached.text
    assert cached.json()["cached"] is True
    assert len(stub.chat_messages) == model_calls

    services.apply_settings(
        replace(services.settings, workspace_dir=resolved.workspace_dir, chat_model="deepseek-v4-pro")
    )
    uncached = client.post(f"/api/jobs/{job['job_id']}/reading")
    assert uncached.status_code == 409
    assert "API Key" in uncached.json()["detail"]
    assert len(stub.chat_messages) == model_calls


def test_reading_requires_layout(api):
    client, _, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    layout_path(Path(job["source_path"]), resolved).unlink()

    response = client.post(f"/api/jobs/{job['job_id']}/reading")

    assert response.status_code == 409


@pytest.mark.parametrize("rotation", [0, 90])
def test_formula_preview_uses_matching_original_page_and_handles_rotation(api, rotation):
    client, _, settings = api
    original = fitz.open()
    page = original.new_page(width=300, height=200)
    page.insert_text((80, 80), "x=2", fontsize=14)
    page.set_rotation(rotation)
    source_bytes = original.tobytes()
    original.close()
    job = _wait_terminal(client, _upload(client, payload=source_bytes).json()["job_id"])
    source = Path(job["source_path"])
    layout_file = layout_path(source, settings)
    layout, _ = load_layout(layout_file)
    block = layout.pages[0].blocks[0]
    block.masked_text = "[MATH_1]"
    with fitz.open(source) as doc:
        rect = doc[0].search_for("x=2")[0]
        block.math_rects = {"[MATH_1]": [_to_pdf_bbox(doc[0], tuple(rect))]}
    layout.placeholders = {"[MATH_1]": "x=2"}
    layout.stats["extract_fingerprint"] = "matched"
    save_layout(layout, layout_file)
    target = translations_path(source, settings)
    save_translations({block.block_id: "公式 [MATH_1]"}, target, fingerprint="matched")
    params = {"block_id": block.block_id, "placeholder": "[MATH_1]"}
    response = client.get(f"/api/jobs/{job['job_id']}/formula-preview", params=params)
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    pixmap = fitz.Pixmap(response.content)
    assert pixmap.width > 5 and pixmap.height > 5 and min(pixmap.samples) < 200
    assert client.get(f"/api/jobs/{job['job_id']}/formula-preview", params={**params, "placeholder": "[MATH_9]"}).status_code == 404
    save_translations({block.block_id: "公式 [MATH_1]"}, target, fingerprint="old")
    assert client.get(f"/api/jobs/{job['job_id']}/formula-preview", params=params).status_code == 404


# --------------------------------------------------------------------------------------
# Block-level actions: keep original text/retranslate/ignore/undo
# --------------------------------------------------------------------------------------


def _block_action(client: TestClient, job_id: str, block_id: str, action: str):
    return client.post(f"/api/jobs/{job_id}/blocks", json={"block_id": block_id, "action": action})


def test_translations_are_persisted_so_blocks_stay_actionable(api):
    """The translation must survive the end of the task: `rewrite_pdf` is a complete rewrite. Without this document, you cannot just change one piece and then rearrange it."""
    client, _, resolved = api
    job_id = _upload(client).json()["job_id"]
    job = _wait_terminal(client, job_id)

    stored = translations_path(Path(job["source_path"]), resolved)
    assert stored.exists(), "任务收尾没把译文落盘，界面上「重译单块」会整篇丢译文"
    assert load_translations(stored) == {BLOCK_ID: f"译文：{BLOCK_TEXT}"}
    # When there is no manual intervention, it is an empty dictionary instead of a missing key: the frontend distinguishes "no intervention" and "old version of data" accordingly.
    assert job["stats"]["block_decisions"] == {}
    assert set(job["stats"]["stage_seconds"]) == {"extract", "translate", "rewrite", "audit"}
    assert all(value >= 0 for value in job["stats"]["stage_seconds"].values())


def test_keep_original_drops_block_from_rewrite_and_records_decision(api):
    client, _, resolved = api
    job_id = _upload(client).json()["job_id"]
    job = _wait_terminal(client, job_id)

    payload = BlockActionResultOut.model_validate(_block_action(client, job_id, BLOCK_ID, "keep").json())
    assert payload.decision == "keep"
    assert payload.rewritten is True
    assert client.get(f"/api/jobs/{job_id}").json()["stats"]["block_decisions"] == {BLOCK_ID: "keep"}

    # The decision is just to "remove this piece during rearrangement", and the placed translation is still there: canceling can put the translation back without re-requesting.
    stored = load_translations(translations_path(Path(job["source_path"]), resolved))
    assert stored == {BLOCK_ID: f"译文：{BLOCK_TEXT}"}

    restored = BlockActionResultOut.model_validate(
        _block_action(client, job_id, BLOCK_ID, "restore").json()
    )
    assert restored.decision == ""
    assert restored.rewritten is True
    assert client.get(f"/api/jobs/{job_id}").json()["stats"]["block_decisions"] == {}


def test_retranslate_bypasses_cache_and_charges_the_job(api):
    """Retranslation must actually request the model again, and the consumption this time must be recorded in the task account."""
    client, application, _ = api
    job_id = _upload(client).json()["job_id"]
    before = _wait_terminal(client, job_id)
    stub = application.state.runner.client()
    requests_before = len(stub.prompts)

    payload = BlockActionResultOut.model_validate(
        _block_action(client, job_id, BLOCK_ID, "retranslate").json()
    )
    assert payload.decision == "", "重译成功后这一块不再有决策，问题清单要按新结果重新判定"
    assert payload.rewritten is True
    assert len(stub.prompts) == requests_before + 1, "重译被缓存短路了，用户点了等于没点"

    after = client.get(f"/api/jobs/{job_id}").json()
    assert after["stats"]["translate"]["requests"] == before["stats"]["translate"]["requests"] + 1
    assert after["stats"]["translate"]["cache_misses"] == before["stats"]["translate"]["cache_misses"] + 1
    assert after["stats"]["translate"]["cost_estimate"] > before["stats"]["translate"]["cost_estimate"]


def test_ignore_only_records_and_leaves_artifact_alone(api):
    """"Ignore" means "I understand this warning", and the product should not be rearranged incidentally. """
    client, _, _ = api
    job_id = _upload(client).json()["job_id"]
    before = _wait_terminal(client, job_id)
    artifact_before = client.get(f"/api/jobs/{job_id}/download").content

    payload = BlockActionResultOut.model_validate(
        _block_action(client, job_id, BLOCK_ID, "ignore").json()
    )
    assert payload.decision == "ignore"
    assert payload.rewritten is False
    assert payload.status == before["status"]

    after = client.get(f"/api/jobs/{job_id}").json()
    assert after["stats"]["block_decisions"] == {BLOCK_ID: "ignore"}
    assert after["stats"]["quality"] == before["stats"]["quality"]
    assert client.get(f"/api/jobs/{job_id}/download").content == artifact_before


def test_block_action_rejects_bad_input(api):
    client, _, _ = api
    job_id = _upload(client).json()["job_id"]
    _wait_terminal(client, job_id)

    assert _block_action(client, job_id, BLOCK_ID, "explode").status_code == 422
    assert _block_action(client, job_id, "", "keep").status_code == 422
    assert _block_action(client, "nosuchjob", BLOCK_ID, "keep").status_code == 404
    unknown_block = _block_action(client, job_id, "9:9", "keep")
    assert unknown_block.status_code == 409
    assert "9:9" in unknown_block.json()["detail"]


def test_block_action_refuses_when_translations_were_never_saved(api):
    """Old tasks that were completed before the upgrade do not have translation files: I would rather reject it than rearrange the product of "the entire original text". """
    client, _, resolved = api
    job_id = _upload(client).json()["job_id"]
    job = _wait_terminal(client, job_id)
    translations_path(Path(job["source_path"]), resolved).unlink()

    response = _block_action(client, job_id, BLOCK_ID, "keep")
    assert response.status_code == 409
    assert "译文" in response.json()["detail"]


def test_quality_warnings_downgrade_status_but_keep_artifact(api, monkeypatch: pytest.MonkeyPatch):
    """When the backfill claims to be successful but independent quality inspection crosses the boundary: the status is downgraded to done_with_warnings, and the product is still available for download.

    This is exactly the gatekeeping test for GUI project bug #18 "The log says success, but the product is actually wrong": quality inspection only looks at the backfill report
    For data other than data (here the overflow is reported by the stub), the status must change accordingly.
    """

    def overflowing_rewrite(src, dst, layout, ctx, translations, settings):
        report = _fake_rewrite(src, dst, layout, ctx, translations, settings)
        return replace(report, overflow=(BLOCK_ID,), min_size_hits=(BLOCK_ID,))

    monkeypatch.setattr(jobs_module, "rewrite_pdf", overflowing_rewrite)

    client, _, _ = api
    job_id = _upload(client).json()["job_id"]
    job = _wait_terminal(client, job_id)

    assert job["status"] == "done_with_warnings"
    assert job["percent"] == 100
    quality = job["stats"]["quality"]
    assert quality["overflow_ratio"] == 1.0
    assert quality["min_size_ratio"] == 1.0
    # If the font size is not reported in the pile, the field must still appear in the response (the missing key means that the contract misses this indicator).
    assert quality["font_shrink_ratio"] == 0.0
    assert quality["overflow"] == [BLOCK_ID]
    assert any("溢出块" in warning for warning in quality["warnings"])
    assert client.get(f"/api/jobs/{job_id}/download").status_code == 200
    assert any(item["job_id"] == job_id for item in client.get("/api/jobs").json())


def test_job_and_output_paths_are_persisted(api):
    client, application, _ = api
    job_id = _upload(client).json()["job_id"]
    _wait_terminal(client, job_id)

    store = JobStore(application.state.settings.workspace_dir / "jobs.db")
    try:
        job = store.get(job_id)
        assert job is not None and job.status == "done"
        assert Path(job.output_path).exists()
    finally:
        store.close()


def test_response_payloads_match_pydantic_contract(api):
    """Feed the actual bytes sent by each endpoint to `app/schemas.py`, and the contract drift will explode on the spot.

    The front-end browser runs the same set of validations (zod of `frontend/src/api/schemas.ts`), and the two layers are combined to
    It is a complete contract. Here we deliberately read only the real response body: the route does not have `response_model` attached (FastAPI will
    Re-serialize by model, discard undeclared keys, and fill default fields with null, which is equivalent to replacing one with a more hidden bug.
    The contract drift that should have been reported here), so the contract can only be maintained in the test.

    If the backend sends one less field, changes the key name, or writes int to str, the `model_validate` step will fail.
    Instead of waiting until somewhere on the interface is rendered blank (similar to GUI project bug #18 "The log says success, but the product is actually wrong").
    """
    client, _, _ = api

    HealthOut.model_validate(client.get("/api/health").json())
    ModelSettingsOut.model_validate(client.get("/api/settings").json())
    ModelSettingsOut.model_validate(
        client.put("/api/settings", json={"api_key": "sk-contract"}).json()
    )

    GlossaryPayloadOut.model_validate(client.get("/api/glossary").json())
    GlossaryPayloadOut.model_validate(
        client.put(
            "/api/glossary",
            json={"entries": [{"source": "attention", "target": "注意力"}]},
        ).json()
    )

    job_id = _upload(client).json()["job_id"]
    # The running task `stats` only has some keys (completed piece by piece), so this side also needs to be reviewed.
    JobOut.model_validate(client.get(f"/api/jobs/{job_id}").json())

    job = _wait_terminal(client, job_id)
    assert job["status"] == "done", job["error"]
    # Only completed tasks will have complete four-section statistics of extract/translate/rewrite/quality.
    JobOut.model_validate(job)
    DocumentLayoutOut.model_validate(client.get(f"/api/jobs/{job_id}/layout").json())
    # The block-by-block translation has the same directory as the layout but has a single endpoint: the key is the block number in the layout above, and both sides must match.
    TranslationsOut.model_validate(client.get(f"/api/jobs/{job_id}/translations").json())
    ReadingOut.model_validate(client.post(f"/api/jobs/{job_id}/reading").json())

    # Use "ignore" to pass the contract: it only records accounts, does not rearrange products, and will not disrupt the product bytes of the following assertions.
    BlockActionResultOut.model_validate(
        _block_action(client, job_id, BLOCK_ID, "ignore").json()
    )

    CancelResultOut.model_validate(client.post(f"/api/jobs/{job_id}/cancel").json())
    ResumeResultOut.model_validate(client.post(f"/api/jobs/{job_id}/resume").json())
    ChatOut.model_validate(
        client.post(
            f"/api/jobs/{job_id}/chat", json={"question": "主要贡献是什么？"}
        ).json()
    )
    OutlineOut.model_validate(client.get(f"/api/jobs/{job_id}/outline").json())
    SearchOut.model_validate(client.get(f"/api/jobs/{job_id}/search", params={"q": "CPU"}).json())
    FocusOut.model_validate(
        client.post(f"/api/jobs/{job_id}/focus", json={"block_id": BLOCK_ID}).json()
    )
    annotation = AnnotationOut.model_validate(_annotate(client, job_id).json())
    AnnotationListOut.model_validate(client.get(f"/api/jobs/{job_id}/annotations").json())
    AnnotationOut.model_validate(
        client.patch(
            f"/api/jobs/{job_id}/annotations/{annotation.annotation_id}",
            json={"tag": "suggestion"},
        ).json()
    )
    # The export is plain text/CSV, not JSON contract: only confirm that the endpoint actually sent the file (the content is also protected by special use cases).
    assert (
        client.get(f"/api/jobs/{job_id}/annotations/export", params={"fmt": "csv"}).status_code
        == 200
    )
    AnnotationDeleteOut.model_validate(
        client.delete(f"/api/jobs/{job_id}/annotations/{annotation.annotation_id}").json()
    )
    # Delete last: it will take job_id away from the list.
    DeleteResultOut.model_validate(client.delete(f"/api/jobs/{job_id}").json())

    for item in client.get("/api/jobs").json():
        JobOut.model_validate(item)


def test_error_catalog_matches_the_code_enum():
    """Error codes are only registered once in `jobs.ERROR_CATALOG`, and `schemas.JobErrorCode` is its mirror.

    The front-end side is enumerated by Zod in the browser (if an unregistered code appears, the entire record will be rejected), here we focus on the back-end:
    If you add code to the code table but forget to write it into Literal, the contract test will explode with "the response field is not a legal enumeration value";
    If there is something in the code table but not in the literal value, it will be mismatched on the spot.
    """
    assert set(get_args(JobErrorCode)) - {""} == ERROR_CODES
    assert all(info.user_action for info in ERROR_CATALOG.values()), "每个码都要有用户动作"


def test_chat_answers_with_pages(api):
    """The dialogue takes one turn at a time: the table of contents and text anchors enter the system, and the original page image is attached to the current question. """
    client, application, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    response = client.post(
        f"/api/jobs/{job['job_id']}/chat",
        json={
            "question": "那方法呢？",
            "history": [
                {"role": "user", "content": "主要贡献是什么？"},
                {"role": "assistant", "content": "提出了纯 CPU 的版面引擎 [[p1]]。"},
            ],
        },
    )
    assert response.status_code == 200, response.text
    payload = ChatOut.model_validate(response.json())

    assert payload.job_id == job["job_id"]
    assert payload.model == resolved.chat_model
    assert payload.truncated is False
    assert payload.pages == [1]
    assert payload.visual_pages == [1]
    assert payload.reply == "这篇论文提出了纯 CPU 的版面引擎 [[p1]]，公式原样保留 [[p1]]。"

    sent = application.state.runner.client().chat_messages[-1]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert _content_text(sent[-1]["content"]).startswith("那方法呢？")
    assert any(
        isinstance(part, dict) and part.get("type") == "image_url"
        for part in sent[-1]["content"]
    )
    assert BLOCK_TEXT in sent[0]["content"], "首窗的正文要带上，模型才有依据可引"
    assert "[[p1]]" in sent[0]["content"], "页码标记在正文里，模型据此标 [[p1]]"


def test_chat_sanitizes_unsent_references_and_reports_actual_sources(api, monkeypatch):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])

    async def answer(messages, *, settings=None):
        return ChatResult(text="依据 [[b0:0]]，未提供 [[b8:9]] [[p42]]。", prompt_tokens=10, completion_tokens=5)

    monkeypatch.setattr(application.state.runner.client(), "chat", answer)
    payload = client.post(f"/api/jobs/{job['job_id']}/chat", json={"question": "第1页的公式是什么？"}).json()
    assert "[[b0:0]]" in payload["reply"]
    assert "[[b8:9]]" not in payload["reply"] and "[[p42]]" not in payload["reply"]
    assert payload["invalid_citations"] == 2
    assert payload["sources"][0]["block_id"] == "0:0" and payload["calls"] == 1
    assert payload["visual_pages"] == [1]


def test_chat_reports_page_render_failures(api, monkeypatch):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])

    def partial_batch(_pdf_path, _pages=None, *, max_pages=20):
        return PageImageBatch(
            pages=[1],
            parts=[_image_part(1)],
            warnings=["第 2 页原始图像渲染失败：测试"],
            total_pages=2,
            failed_pages=[2],
        )

    async def answer(messages, *, settings=None):
        return ChatResult(text="这是部分回答 [[p1]]。", prompt_tokens=5, completion_tokens=3)

    monkeypatch.setattr(research_api_module, "render_page_images", partial_batch)
    monkeypatch.setattr(application.state.runner.client(), "chat", answer)
    payload = client.post(f"/api/jobs/{job['job_id']}/chat", json={"question": "请解释方法"}).json()
    assert payload["truncated"] is True
    assert payload["visual_pages"] == [1]
    assert any("第 2 页" in warning for warning in payload["material_warnings"])


def test_chat_uses_original_pages_when_text_extraction_is_empty(api, monkeypatch):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    monkeypatch.setattr(
        research_api_module,
        "select_evidence",
        lambda *_args, **_kwargs: ([], False, False),
    )

    payload = client.post(
        f"/api/jobs/{job['job_id']}/chat",
        json={"question": "这张图说明了什么？"},
    ).json()

    assert payload["sources"] == []
    assert payload["visual_pages"] == [1]
    assert payload["calls"] == 1
    assert any("完全依据附上的原始页面" in item for item in payload["material_warnings"])


def test_chat_rejects_when_original_pdf_and_text_are_both_unavailable(api, monkeypatch):
    client, application, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    monkeypatch.setattr(
        research_api_module,
        "select_evidence",
        lambda *_args, **_kwargs: ([], False, False),
    )
    monkeypatch.setattr(
        research_api_module,
        "render_page_images",
        lambda *_args, **_kwargs: PageImageBatch(
            warnings=["无法打开原始 PDF"],
            source_failed=True,
        ),
    )
    calls_before = len(application.state.runner.client().chat_messages)

    response = client.post(
        f"/api/jobs/{job['job_id']}/chat",
        json={"question": "讲了什么？"},
    )

    assert response.status_code == 409
    assert "无法打开原始 PDF" in response.json()["detail"]
    assert len(application.state.runner.client().chat_messages) == calls_before


def test_chat_sends_all_17_original_pages_on_first_question_and_follow_up(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Re-render the entire article from the source PDF each round; don't shove the previous round's images into history. """
    resolved = _solo_app(settings, tmp_path / "workspace")
    source = fitz.open()
    for page_number in range(1, 18):
        page = source.new_page(width=595.0, height=842.0)
        page.insert_text((72, 72), f"Original page {page_number}", fontsize=12)
    pdf_bytes = source.tobytes()
    source.close()

    monkeypatch.setattr(jobs_module, "extract_layout", _fake_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    application = create_app(resolved)
    with TestClient(application) as client:
        job_id = _wait_terminal(client, _upload(client, payload=pdf_bytes).json()["job_id"])["job_id"]
        first = ChatOut.model_validate(
            client.post(f"/api/jobs/{job_id}/chat", json={"question": "先总结全文"}).json()
        )
        second = ChatOut.model_validate(
            client.post(
                f"/api/jobs/{job_id}/chat",
                json={
                    "question": "第 17 页的结论是什么？",
                    "history": [
                        {"role": "user", "content": "先总结全文"},
                        {"role": "assistant", "content": first.reply},
                    ],
                },
            ).json()
        )

    first, second = application.state.runner.client().chat_messages
    for sent in (first, second):
        content = sent[-1]["content"]
        images = [
            part for part in content
            if isinstance(part, dict) and part.get("type") == "image_url"
        ]
        text = _content_text(content)
        assert len(images) == 17
        assert all(f"[[p{page}]]" in text for page in range(1, 18))

    assert first is not second
    assert not any(
        isinstance(part, dict) and part.get("type") == "image_url"
        for message in second[:-1]
        for part in message.get("content", [])
        if isinstance(message.get("content"), list)
    ), "历史消息里不能夹带上一轮图片"



def test_chat_rejects_blank_question(api):
    """Empty question directly 422: Letting it go to the model is equivalent to burning the money of a full text context. """
    client, _, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    response = client.post(f"/api/jobs/{job['job_id']}/chat", json={"question": "   "})
    assert response.status_code == 422
    assert "question" in response.json()["detail"]


def test_chat_rejects_missing_layout(api):
    """409 was given before the layout JSON was released: it is probably that the tasks are still being extracted, and the frontend will prompt "try again later" accordingly. """
    client, _, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    layout_json = resolved.extract_dir / f"{Path(job['source_path']).stem}.json"
    layout_json.unlink()
    response = client.post(f"/api/jobs/{job['job_id']}/chat", json={"question": "讲了什么？"})
    assert response.status_code == 409
    assert "版面结构尚未生成" in response.json()["detail"]


def test_outline_and_search_read_the_layout(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The table of contents is divided into sections according to the title block (including the number of paragraphs in this section). The search hits include the page number and the chapter it belongs to, and the frontend jumps to the page accordingly. """
    resolved = _solo_app(settings, tmp_path / "workspace")
    monkeypatch.setattr(jobs_module, "extract_layout", _heading_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

        outline = OutlineOut.model_validate(client.get(f"/api/jobs/{job_id}/outline").json())
        assert [
            (item.block_id, item.level, item.title, item.paragraphs) for item in outline.sections
        ] == [("0:0", 1, "1 Introduction", 2), ("0:2", 2, "2.1 Method", 2)]

        search = SearchOut.model_validate(
            client.get(f"/api/jobs/{job_id}/search", params={"q": "BM25"}).json()
        )
        assert search.query == "BM25"
        assert [item.block_id for item in search.hits] == ["0:3"]
        assert search.hits[0].page == 0, "块号前一半就是 0 基页码，前端不用再拆一次字符串"
        assert search.hits[0].section == "2.1 Method"


def test_focus_explains_the_selected_block(api):
    """Study only sends the selected piece, not the entire article - this is where it is cheaper than `/chat`. """
    client, application, resolved = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    response = client.post(
        f"/api/jobs/{job_id}/focus", json={"block_id": BLOCK_ID, "mode": "explain"}
    )
    assert response.status_code == 200, response.text
    payload = FocusOut.model_validate(response.json())

    assert payload.job_id == job_id
    assert payload.block_id == BLOCK_ID
    assert payload.mode == "explain"
    assert payload.model == resolved.chat_model
    assert payload.truncated is False
    assert "[[b0:0]]" in payload.reply

    sent = application.state.runner.client().chat_messages[-1]
    assert [message["role"] for message in sent] == ["system", "user"]
    assert f"[[b{BLOCK_ID}]] {BLOCK_TEXT}" in _content_text(
        sent[1]["content"]
    ), "原文带块号才会被模型引用"
    assert any(
        isinstance(part, dict) and part.get("type") == "image_url"
        for part in sent[1]["content"]
    ), "研读也应附上选中内容所在的原始页面"
    assert BLOCK_TEXT not in sent[0]["content"], "整篇正文不该跟着走，研读只带选中的原文"


def test_focus_sanitizes_citations_outside_supplied_evidence(api, monkeypatch):
    client, application, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]
    async def answer(messages, *, settings=None):
        return ChatResult(text="相关 [[b0:0]]，未提供 [[b9:9]]。", prompt_tokens=5, completion_tokens=3)
    monkeypatch.setattr(application.state.runner.client(), "chat", answer)
    payload = client.post(f"/api/jobs/{job_id}/focus", json={"block_id": BLOCK_ID}).json()
    assert payload["sources"][0]["block_id"] == BLOCK_ID
    assert payload["invalid_citations"] == 1
    assert "[[b0:0]]" in payload["reply"] and "[[b9:9]]" not in payload["reply"]


def test_focus_defaults_to_explain(api):
    client, _, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    payload = FocusOut.model_validate(
        client.post(f"/api/jobs/{job_id}/focus", json={"block_id": BLOCK_ID}).json()
    )

    assert payload.mode == "explain"


def test_focus_rejects_bad_input(api):
    """Parameter error 422, block number is not in the layout 409: You shouldn't go to the model step to burn money. """
    client, _, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    bad_mode = client.post(f"/api/jobs/{job_id}/focus", json={"block_id": BLOCK_ID, "mode": "x"})
    assert bad_mode.status_code == 422
    assert client.post(f"/api/jobs/{job_id}/focus", json={"mode": "explain"}).status_code == 422
    assert client.post("/api/jobs/missing/focus", json={"block_id": BLOCK_ID}).status_code == 404

    unknown_block = client.post(f"/api/jobs/{job_id}/focus", json={"block_id": "9:9"})
    assert unknown_block.status_code == 409
    assert "9:9" in unknown_block.json()["detail"]


def test_focus_rejects_malformed_block_id_with_422(api):
    """If the address format is not correct, it is 422 (the request is written incorrectly), which is different from 409 which is "The format is correct but it is not in the layout."

    When it is mixed into a sentence of "not found", the frontend cannot tell whether to change the parameters or refresh the layout; the address compiled by the model also goes this way.
    We were stopped at the gateway level, so we didn’t have to wait for BM25 to search around.
    """
    client, _, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    for bad in ("abc", "4", "4:3:2", "-1:0", "4:", "4.5:3"):
        response = client.post(f"/api/jobs/{job_id}/focus", json={"block_id": bad})
        assert response.status_code == 422, f"{bad!r} 应该被当成格式错误"
        assert "页码:块序" in response.json()["detail"]


def test_search_rejects_blank_query(api):
    client, _, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    assert client.get(f"/api/jobs/{job_id}/search", params={"q": "   "}).status_code == 422


def test_research_endpoints_reject_missing_layout(api):
    """When the layout JSON has not yet been downloaded, 409: Most likely the task is still being extracted, and the frontend will prompt "try again later" accordingly. """
    client, _, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    layout_json = resolved.extract_dir / f"{Path(job['source_path']).stem}.json"
    layout_json.unlink()

    assert client.get(f"/api/jobs/{job['job_id']}/outline").status_code == 409
    assert client.get(f"/api/jobs/{job['job_id']}/search", params={"q": "CPU"}).status_code == 409
    focus = client.post(f"/api/jobs/{job['job_id']}/focus", json={"block_id": BLOCK_ID})
    assert focus.status_code == 409
    assert "版面结构尚未生成" in focus.json()["detail"]


def test_second_upload_is_fully_cached(api):
    """HTTP version of acceptance criterion 4: Second execution of the same paragraph no longer consumes tokens. """
    client, _, _ = api
    first = _wait_terminal(client, _upload(client).json()["job_id"])
    assert first["stats"]["translate"]["cache_misses"] > 0
    assert first["stats"]["translate"]["tokens_consumed"] > 0

    second = _wait_terminal(client, _upload(client, name="copy.pdf").json()["job_id"])
    assert second["status"] == "done", second["error"]
    translate = second["stats"]["translate"]
    assert translate["cache_misses"] == 0
    assert translate["cache_hits"] > 0
    assert translate["all_from_cache"] is True
    assert translate["tokens_consumed"] == 0


def test_unknown_job_is_404(api):
    client, _, _ = api
    assert client.get("/api/jobs/missing").status_code == 404
    assert client.post("/api/jobs/missing/cancel").status_code == 404
    assert client.delete("/api/jobs/missing").status_code == 404


def test_delete_job_removes_row_and_artifacts(api):
    """Deleting a task must also clear the original/translation/layout JSON. You cannot just delete a line from the list. """
    client, _, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    source = Path(job["source_path"])
    output = Path(job["output_path"])
    layout_json = resolved.extract_dir / f"{source.stem}.json"
    assert source.exists() and output.exists() and layout_json.exists()

    payload = client.delete(f"/api/jobs/{job['job_id']}").json()
    assert payload == {"deleted": True, "job_id": job["job_id"]}
    assert client.get(f"/api/jobs/{job['job_id']}").status_code == 404
    assert job["job_id"] not in {item["job_id"] for item in client.get("/api/jobs").json()}
    assert not source.exists() and not output.exists() and not layout_json.exists()


def test_delete_running_job_stops_it_first(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Running tasks can also be deleted: you must first terminate the coroutine and then clear the file, otherwise the file will be rewritten by the coroutine. """
    resolved = _solo_app(settings, tmp_path / "workspace")
    created: list[HangingClient] = []

    class TrackingHangingClient(HangingClient):
        def __init__(self, client_settings: Settings) -> None:
            super().__init__(client_settings)
            created.append(self)

    monkeypatch.setattr(jobs_module, "extract_layout", _fake_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", TrackingHangingClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        deadline = time.time() + 5
        while not created and time.time() < deadline:
            time.sleep(0.02)
        assert created and created[0].entered.wait(timeout=5), "任务没有进入翻译阶段"
        source = Path(client.get(f"/api/jobs/{job_id}").json()["source_path"])
        layout_json = resolved.extract_dir / f"{source.stem}.json"
        assert source.exists() and layout_json.exists()

        assert client.delete(f"/api/jobs/{job_id}").json()["deleted"] is True
        assert client.get(f"/api/jobs/{job_id}").status_code == 404
        assert not source.exists() and not layout_json.exists()


def test_image_only_document_fails_with_ocr_hint(api, monkeypatch: pytest.MonkeyPatch):
    """Image PDF cannot "successfully extract zero content": it must fail and indicate that OCR is required. """
    client, _, _ = api

    def scan_extract(pdf_path, settings, ctx=None, doc_id=None):
        layout, context = _fake_extract(pdf_path, settings, ctx, doc_id)
        layout.pages[0].blocks = []
        layout.stats = {
            "pages": 1,
            "blocks": 0,
            "translatable": 0,
            "skipped": {},
            "registry": {},
            "ocr_required_pages": [0],
        }
        return layout, context

    monkeypatch.setattr(jobs_module, "extract_layout", scan_extract)

    job_id = _upload(client).json()["job_id"]
    job = _wait_terminal(client, job_id)
    assert job["status"] == "failed"
    assert job["error_code"] == "ocr_required"
    assert job["retryable"] is False
    assert "文本层" in job["error"], "给人看的说明仍要说清是缺文本层"
    assert job["stats"]["extract"]["ocr_required_pages"] == [0]


def test_download_before_completion_is_conflict(api):
    client, application, _ = api
    store = application.state.store
    job = store.create(
        filename="pending.pdf",
        source_path=Path(application.state.settings.upload_dir) / "pending.pdf",
        output_path=Path(application.state.settings.output_dir) / "pending_zh.pdf",
    )
    store.update(job.job_id, status="running", stage="translating")
    response = client.get(f"/api/jobs/{job.job_id}/download")
    assert response.status_code == 409


def test_events_endpoint_streams_sse(api):
    client, application, _ = api
    job_id = _upload(client).json()["job_id"]
    _wait_terminal(client, job_id)

    response = client.get(f"/api/jobs/{job_id}/events")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"status": "done"' in response.text
    assert application.state.store.get(job_id).status == "done"


# --------------------------------------------------------------------------------------
# Cancel
# --------------------------------------------------------------------------------------


def test_cancel_during_extraction_marks_job_cancelled(api, monkeypatch: pytest.MonkeyPatch):
    client, _, _ = api
    gate = threading.Event()

    def blocked_extract(pdf_path, settings, ctx=None, doc_id=None):
        gate.wait(timeout=10)
        return _fake_extract(pdf_path, settings, ctx, doc_id)

    monkeypatch.setattr(jobs_module, "extract_layout", blocked_extract)

    job_id = _upload(client).json()["job_id"]
    accepted = client.post(f"/api/jobs/{job_id}/cancel").json()
    assert accepted["cancelled"] is True

    gate.set()
    job = _wait_terminal(client, job_id)
    assert job["status"] == "cancelled"
    assert job["stage"] == "cancelled"


def test_cancel_on_finished_job_is_rejected(api):
    client, _, _ = api
    job_id = _upload(client).json()["job_id"]
    _wait_terminal(client, job_id)
    payload = client.post(f"/api/jobs/{job_id}/cancel").json()
    assert payload == {"cancelled": False, "status": "done"}


class HangingClient(StubClient):
    """`complete` never returns: verification cancellation can immediately interrupt the request in progress instead of waiting for it to return itself."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.entered = threading.Event()

    async def complete(
        self,
        masked_text: str,
        reminder: str | None = None,
        terms: tuple = (),
        *,
        context_section: str = "",
        job_id: str | None = None,
        settings: Settings | None = None,
    ) -> ChatResult:
        self.entered.set()
        await asyncio.Event().wait()
        raise AssertionError("不可达")


def _solo_app(settings: Settings, workspace: Path, **overrides):
    """Customize a Settings and build an application according to test needs (reusing the stubbed engine and model side)."""
    workspace.mkdir(parents=True, exist_ok=True)
    resolved = replace(settings, workspace_dir=workspace, api_key="test-key", **overrides)
    resolved.ensure_dirs()
    return resolved


def test_jobs_beyond_max_active_wait_in_queue(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When more than MAX_ACTIVE_JOBS are uploaded at the same time, the extra tasks will stop in queued and other slots and will not seize the quota."""
    resolved = _solo_app(settings, tmp_path / "workspace", max_active_jobs=1)
    gate = threading.Event()

    def blocked_extract(pdf_path, settings_, ctx=None, doc_id=None):
        gate.wait(timeout=10)
        return _fake_extract(pdf_path, settings_, ctx, doc_id)

    monkeypatch.setattr(jobs_module, "extract_layout", blocked_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        job_ids = [
            _upload(client).json()["job_id"],
            _upload(client, name="second.pdf").json()["job_id"],
        ]
        statuses: list[str] = []
        deadline = time.time() + 5
        while time.time() < deadline:
            statuses = sorted(client.get(f"/api/jobs/{jid}").json()["status"] for jid in job_ids)
            if statuses == ["queued", "running"]:
                break
            time.sleep(0.02)
        assert statuses == ["queued", "running"], statuses

        gate.set()
        for job_id in job_ids:
            assert _wait_terminal(client, job_id)["status"] == "done"


def test_cancel_aborts_in_flight_request(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Cancellation must immediately interrupt the request in progress: if you only set the flag, you must wait for a translation to come back before it takes effect."""
    resolved = _solo_app(settings, tmp_path / "workspace")
    created: list[HangingClient] = []

    class TrackingClient(HangingClient):
        def __init__(self, client_settings: Settings) -> None:
            super().__init__(client_settings)
            created.append(self)

    monkeypatch.setattr(jobs_module, "extract_layout", _fake_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", TrackingClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        deadline = time.time() + 5
        while time.time() < deadline and not (created and created[0].entered.is_set()):
            time.sleep(0.02)
        assert created and created[0].entered.is_set(), "翻译请求尚未发出"

        assert client.post(f"/api/jobs/{job_id}/cancel").json()["cancelled"] is True
        job = _wait_terminal(client, job_id, timeout=5.0)
        assert job["status"] == "cancelled"
        assert job["error_code"] == "cancelled_by_user"
        assert job["error"] == "用户取消"


# --------------------------------------------------------------------------------------
# Resume running from breakpoint
# --------------------------------------------------------------------------------------


class FlakyClient(StubClient):
    """The first call failed fatally (the simulation process was killed/the quota was exhausted), and then it worked normally."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.failed_once = False

    async def complete(
        self,
        masked_text: str,
        reminder: str | None = None,
        terms: tuple = (),
        *,
        context_section: str = "",
        job_id: str | None = None,
        settings: Settings | None = None,
    ) -> ChatResult:
        if not self.failed_once:
            self.failed_once = True
            self._bump(job_id, "requests")
            # Fatal-level errors will directly penetrate the entire rollback chain, causing the task to die in the translation stage.
            raise ApiError(FATAL, "401 Unauthorized", status=401)
        return await super().complete(
            masked_text, reminder, terms, context_section=context_section, job_id=job_id, settings=settings
        )


def test_failed_job_resumes_without_re_extracting(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Tasks interrupted during the translation phase can be "continued": read back the extracted JSON without re-running the layout analysis. """
    resolved = _solo_app(settings, tmp_path / "workspace")
    extract_calls: list[str] = []

    def counting_extract(pdf_path, settings_, ctx=None, doc_id=None):
        extract_calls.append(str(pdf_path))
        return _fake_extract(pdf_path, settings_, ctx, doc_id)

    monkeypatch.setattr(jobs_module, "extract_layout", counting_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", FlakyClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        job = _wait_terminal(client, job_id)
        assert job["status"] == "failed"
        assert job["stage"] == "failed"
        assert job["failed_stage"] == "translating"
        assert job["resumable"] is True
        # 401 is determined as fatal by `classify_status` and falls into the code expressing "the model rejected this request";
        # It makes no sense to retry the same Key, so retryable is False, and the user action is to check the Key/model name.
        assert job["error_code"] == "api_rejected"
        assert job["retryable"] is False
        assert job["user_action"], "每个登记在案的错误码都要有一句用户动作"
        assert len(extract_calls) == 1

        assert client.post(f"/api/jobs/{job_id}/resume").json() == {
            "resumed": True,
            "status": "queued",
        }
        job = _wait_terminal(client, job_id)
        assert job["status"] == "done", job["error"]
        assert job["stats"]["reused_layout"] is True
        # Direct evidence of reusing JSON: extraction only happens once.
        assert len(extract_calls) == 1


def test_resume_is_rejected_without_reusable_state(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Tasks that have no continuation options (such as scanned documents missing text layers, never failed) should not be released by "Continue". """
    resolved = _solo_app(settings, tmp_path / "workspace")

    def scan_extract(pdf_path, settings_, ctx=None, doc_id=None):
        layout, context = _fake_extract(pdf_path, settings_, ctx, doc_id)
        layout.pages[0].blocks = []
        layout.stats = {"blocks": 0, "translatable": 0, "ocr_required_pages": [0]}
        return layout, context

    monkeypatch.setattr(jobs_module, "extract_layout", scan_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        assert _wait_terminal(client, job_id)["status"] == "failed"
        assert client.get(f"/api/jobs/{job_id}").json()["resumable"] is False
        assert client.post(f"/api/jobs/{job_id}/resume").json() == {
            "resumed": False,
            "status": "failed",
        }


def test_resume_clears_cancel_flag_and_reruns(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When continuing a canceled task, you must first clear the cancellation flag, otherwise the new task will be judged to be canceled as soon as it enters the door. """
    resolved = _solo_app(settings, tmp_path / "workspace")
    gate = threading.Event()

    def blocked_extract(pdf_path, settings_, ctx=None, doc_id=None):
        gate.wait(timeout=10)
        return _fake_extract(pdf_path, settings_, ctx, doc_id)

    monkeypatch.setattr(jobs_module, "extract_layout", blocked_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        assert client.post(f"/api/jobs/{job_id}/cancel").json()["cancelled"] is True
        gate.set()
        assert _wait_terminal(client, job_id)["status"] == "cancelled"
        assert client.get(f"/api/jobs/{job_id}").json()["resumable"] is True

        assert client.post(f"/api/jobs/{job_id}/resume").json()["resumed"] is True
        job = _wait_terminal(client, job_id)
        assert job["status"] == "done", job["error"]
        assert job["cancel_requested"] is False


def test_partial_extraction_stops_for_user_decision(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When there are several pages that have neither text layer nor OCR, the gateway stops and asks the user whether to decide which pages to discard for him.

    `ocr_required_pages` has pages but `ocr_pages` does not → `partial` files. Assert three things: the reported code is
    `degradation_required`, the task can be continued (the layout JSON is still there, and the continuation will not be repeated), and it can be run all the way after authorization.
    """
    resolved = _solo_app(settings, tmp_path / "workspace")
    extract_calls: list[Path] = []

    def partial_extract(pdf_path, settings_, ctx=None, doc_id=None):
        extract_calls.append(Path(pdf_path))
        layout, context = _fake_extract(pdf_path, settings_, ctx, doc_id)
        layout.stats["ocr_required_pages"] = [0]
        layout.stats["ocr_pages"] = []
        layout.stats["tier"] = "partial"
        return layout, context

    monkeypatch.setattr(jobs_module, "extract_layout", partial_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        job = _wait_terminal(client, job_id)
        assert job["status"] == "failed", job
        assert job["error_code"] == "degradation_required"
        assert job["retryable"] is True
        assert job["resumable"] is True, "报的是「要不要接受」，不是「没救了」"
        assert "第 1 页" in job["error"], "要说清是哪几页会缺内容，不能说「部分页」"
        assert job["allow_degraded"] is False

        # "Continue" without authorization: It is still the same decision point and cannot be released.
        assert client.post(f"/api/jobs/{job_id}/resume").json()["resumed"] is True
        job = _wait_terminal(client, job_id)
        assert (job["status"], job["error_code"]) == ("failed", "degradation_required")

        # Click with authorization: The user has replied "You don't need the missing pages", this time go to the end.
        resumed = client.post(f"/api/jobs/{job_id}/resume", json={"allow_degraded": True})
        assert resumed.json()["resumed"] is True
        job = _wait_terminal(client, job_id)
        assert job["status"] == "done", job["error"]
        assert job["allow_degraded"] is True, "授权留在任务上，后一次不带参数也不会被抹掉"
        assert len(extract_calls) == 1, "续跑复用已落盘的版面 JSON，不重抽"


def test_mark_interrupted_keeps_stage_for_resume(tmp_path: Path):
    """Retain the interruption phase when restarting bill collection: tasks that die in the middle can be resumed, and tasks that stop in the queue are not counted."""
    store = JobStore(tmp_path / "jobs.db")
    try:
        resumed = store.create("a.pdf", tmp_path / "a.pdf", tmp_path / "a_zh.pdf")
        store.update(resumed.job_id, status="running", stage="translating")
        queued = store.create("b.pdf", tmp_path / "b.pdf", tmp_path / "b_zh.pdf")

        assert store.mark_interrupted() == 2
        after = store.get(resumed.job_id)
        assert (after.status, after.stage, after.failed_stage) == ("failed", "failed", "translating")
        assert after.resumable is True
        assert after.error_code == "interrupted"
        assert after.retryable is True, "重启中断是可续的：用户点「继续」就能接着跑"
        assert store.get(queued.job_id).resumable is False
    finally:
        store.close()


# --------------------------------------------------------------------------------------
# Model access settings (workspace settings.json + DPAPI)
# --------------------------------------------------------------------------------------


def test_settings_put_encrypts_key_on_disk(api):
    """The Key filled in on the interface falls into the workspace file, and the plain text will never appear on the disk or in the response."""
    client, _, resolved = api
    payload = client.put(
        "/api/settings", json={"api_key": "sk-secret-value", "chat_model": "deepseek-v4-pro"}
    ).json()

    assert payload["api_key_configured"] is True
    assert payload["api_key_unreadable"] is False
    assert payload["chat_model"] == "deepseek-v4-pro"
    assert "api_key" not in payload, "响应里不许带明文密钥"
    # If the model name is changed, it must be immediately reflected in /api/health, otherwise the old model will still be displayed on the frontend.
    assert client.get("/api/health").json()["model"] == "deepseek-v4-pro"

    raw = (resolved.workspace_dir / "settings.json").read_text(encoding="utf-8")
    assert "sk-secret-value" not in raw
    # Windows uses DPAPI, macOS uses keychain first; if there is no desktop session/the keychain is unavailable, it is allowed to be downgraded to marked.
    # Local encoding. The test only requires that the file is clearly marked with the actual storage method, and does not judge CI's keychain environment as a regression.
    assert any(tag in raw for tag in ("dpapi:v1:", "keychain:v1:", "plain:v1:"))
    if secret_storage() != "plain":
        assert f"{secret_storage()}:v1:" in raw or "plain:v1:" in raw
    assert load_workspace_settings(resolved.workspace_dir).values["api_key"] == "sk-secret-value"


def test_settings_put_without_key_keeps_stored_one(api):
    """Just changing the model name cannot erase the filled-in Key (merged write semantics)."""
    client, _, resolved = api
    client.put("/api/settings", json={"api_key": "sk-keep-me"})
    client.put("/api/settings", json={"chat_model": "deepseek-v4-pro"})

    assert load_workspace_settings(resolved.workspace_dir).values["api_key"] == "sk-keep-me"


def test_settings_put_rejects_retired_model_names(api):
    """Rejection of the old name is much easier to troubleshoot than "save it in and run it to the translation stage, only to have 0% failure". """
    client, _, resolved = api
    response = client.put("/api/settings", json={"api_key": "sk-x", "chat_model": "deepseek-chat"})

    assert response.status_code == 422
    assert "deepseek-flash" in response.json()["detail"]
    # Rejection must occur before placing the order: you cannot report an error and write the bad model name at the same time.
    stored = load_workspace_settings(resolved.workspace_dir).values
    assert "chat_model" not in stored
    assert "api_key" not in stored


def test_settings_put_empty_key_clears_and_falls_back(api):
    """The empty string is "clear the overwrite in the file", not "clear the key": the basic configuration must be able to be installed. """
    client, application, _ = api
    client.put("/api/settings", json={"api_key": "sk-temp"})
    after = client.put("/api/settings", json={"api_key": ""}).json()

    assert after["api_key_configured"] is True
    assert application.state.settings.api_key == "test-key"


def test_settings_hot_swap_reaches_live_translation_client(api, monkeypatch: pytest.MonkeyPatch):
    """The shared client holds a configuration snapshot. If it is not replaced, the user will still report "Unconfigured API Key" after filling in the Key. """
    client, _, _ = api
    created: list[StubClient] = []

    class TrackingClient(StubClient):
        def __init__(self, client_settings: Settings) -> None:
            super().__init__(client_settings)
            created.append(self)

    monkeypatch.setattr(jobs_module, "TranslationClient", TrackingClient)
    assert _wait_terminal(client, _upload(client).json()["job_id"])["status"] == "done"
    assert created[0].settings.api_key == "test-key"

    client.put("/api/settings", json={"api_key": "sk-rotated"})

    # The client is shared by all applications (it is only built once), so created[0] is the one that is running.
    assert len(created) == 1
    assert created[0].settings.api_key == "sk-rotated"


def test_dsh_account_uses_relay_token_and_blocks_manual_key(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The DSH login account must exceed the old workspace key, and manual keys cannot be written in the plug-in. """
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    save_workspace_settings(
        workspace,
        api_key="sk-stale-workspace-key",
        chat_model="deepseek-v4-pro",
    )
    resolved = replace(
        settings,
        workspace_dir=workspace,
        api_key="relay-token",
        dsh_account=True,
    )
    resolved.ensure_dirs()
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)
    application = create_app(resolved)

    assert application.state.settings.api_key == "relay-token"
    assert application.state.settings.dsh_account is True
    with TestClient(application) as client:
        settings_payload = client.get("/api/settings").json()
        assert settings_payload["dsh_account"] is True
        assert settings_payload["api_key_configured"] is True
        assert settings_payload["api_key_unreadable"] is False
        assert settings_payload["chat_model"] == "deepseek-v4-pro"
        assert client.get("/api/health").json()["dsh_account"] is True

        rejected = client.put("/api/settings", json={"api_key": ""})
        assert rejected.status_code == 409
        assert "DSH" in rejected.json()["detail"]

        updated = client.put("/api/settings", json={"chat_model": "deepseek-flash"})
        assert updated.status_code == 200
        assert updated.json()["chat_model"] == "deepseek-flash"
        assert application.state.settings.api_key == "relay-token"


def test_dsh_account_hides_unreadable_stored_key(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """For old ciphertext that cannot be decrypted after changing machines, "Refill Key" should not pop up in account mode. """
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "settings.json").write_text(
        '{"version": 1, "api_key": "keychain:v1:bm90LWEtcmVhbC1ibG9i"}\n',
        encoding="utf-8",
    )
    resolved = replace(
        settings,
        workspace_dir=workspace,
        api_key="relay-token",
        dsh_account=True,
    )
    resolved.ensure_dirs()
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        payload = client.get("/api/settings").json()
        assert payload["dsh_account"] is True
        assert payload["api_key_configured"] is True
        assert payload["api_key_unreadable"] is False


@pytest.mark.parametrize("tag", ["dpapi:v1:", "keychain:v1:"])
def test_unreadable_ciphertext_asks_user_to_refill(
    tag: str, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The workspace was copied to another machine: the DPAPI ciphertext/keychain reference cannot be decrypted and must be prompted to refill. It cannot be treated as "unmatched". """
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "settings.json").write_text(
        f'{{"version": 1, "api_key": "{tag}bm90LWEtcmVhbC1ibG9i"}}\n', encoding="utf-8"
    )
    resolved = replace(settings, workspace_dir=workspace, api_key="")
    resolved.ensure_dirs()
    monkeypatch.setattr(jobs_module, "TranslationClient", StubClient)

    with TestClient(create_app(resolved)) as client:
        payload = client.get("/api/settings").json()
        assert payload["api_key_unreadable"] is True
        assert payload["api_key_configured"] is False

        # Refill it on this machine and it should return to normal. There is no need to delete settings.json manually.
        fixed = client.put("/api/settings", json={"api_key": "sk-refilled"}).json()
        assert fixed["api_key_unreadable"] is False
        assert fixed["api_key_configured"] is True


def test_dotenv_only_fills_missing_vars(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`.env` is "filling gaps" rather than "overwriting": real environment variables take precedence, and bad lines are skipped instead of crashing the startup. """
    path = tmp_path / ".env"
    path.write_text(
        "# comment\n"
        'export DEEPSEEK_API_KEY="sk-from-dotenv"\n'
        "\n"
        "TRANSLATE_MODEL=deepseek-reasoner\n"
        "NO_EQUALS_SIGN\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setenv("TRANSLATE_MODEL", "deepseek-chat")

    assert load_dotenv(path) == 1
    assert os.environ["DEEPSEEK_API_KEY"] == "sk-from-dotenv"
    assert os.environ["TRANSLATE_MODEL"] == "deepseek-chat", "不能拿 .env 盖掉已设的环境变量"
    assert load_dotenv(tmp_path / "missing.env") == 0


_LEGACY_SCHEMA = """
CREATE TABLE jobs (
    job_id TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    source_path TEXT NOT NULL,
    output_path TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def test_legacy_database_gains_new_columns(tmp_path: Path):
    """Upgrading should not require users to delete old jobs.db: columns will be automatically added when the database is opened, and the old data will still be readable. """
    path = tmp_path / "jobs.db"
    conn = sqlite3.connect(path)
    conn.executescript(_LEGACY_SCHEMA)
    conn.execute(
        "INSERT INTO jobs (job_id, filename, source_path, output_path, status, stage, "
        "created_at, updated_at) VALUES ('j1', 'a.pdf', 'a.pdf', 'a_zh.pdf', "
        "'running', 'translating', 't', 't')"
    )
    conn.commit()
    conn.close()

    store = JobStore(path)
    try:
        assert store.get("j1").stage == "translating"
        assert store.mark_interrupted() == 1
        assert store.get("j1").resumable is True
    finally:
        store.close()


# --------------------------------------------------------------------------------------
# Review comments and export
# --------------------------------------------------------------------------------------

ANNOTATION_BODY = "这里的术语前后不一致。"


def _annotate(
    client: TestClient,
    job_id: str,
    block_id: str = BLOCK_ID,
    body: str = ANNOTATION_BODY,
    tag: str | None = "issue",
):
    payload: dict[str, object] = {"block_id": block_id, "body": body}
    if tag is not None:
        payload["tag"] = tag
    return client.post(f"/api/jobs/{job_id}/annotations", json=payload)


def _source_pdf_bytes(pages: int = 1) -> bytes:
    """A **real** PDF: The `%PDF-1.7 stub` used for upload verification is placeholder bytes, and PyMuPDF cannot read it.
    The control copy needs to take pages from the source document, and the real document must be given here. """
    doc = fitz.open()
    for index in range(pages):
        page = doc.new_page(width=595.0, height=842.0)
        page.insert_text(fitz.Point(50.0, 100.0), f"source page {index}", fontsize=10.0)
    data = doc.tobytes()
    doc.close()
    return data


def _sequential_extract(count: int):
    """One page of `count` blocks (block number `0:0`...`0:{count-1}`): Whether the block number is sorted by numerical value or by string, only
    The two-digit block number can only be distinguished (`0:10` and `0:9`). """

    def extract(pdf_path: Path, settings: Settings, ctx=None, doc_id=None):
        layout, context = _fake_extract(pdf_path, settings, ctx, doc_id)
        blocks = [
            Block(
                block_id=f"0:{index}",
                page=0,
                index=index,
                bbox=(50.0, 100.0 + index * 12.0, 280.0, 110.0 + index * 12.0),
                raw_text=f"Paragraph {index}",
                masked_text=f"Paragraph {index}",
                font_size=10.0,
                color=0,
                align="left",
                kind="paragraph",
                line_count=1,
                skip_translate=False,
                skip_reason="",
            )
            for index in range(count)
        ]
        stats = dict(layout.stats)
        stats.update({"blocks": count, "translatable": count, "skipped": {"translatable": 0}})
        pages = [PageLayout(page=0, width=595.0, height=842.0, blocks=blocks)]
        return replace(layout, pages=pages, stats=stats), context

    return extract


def test_annotation_crud_roundtrip(api):
    """Memory one → list → correct text and classification → delete. Comments are the raw material for exporting reports, and the four steps must be closed."""
    client, _, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    created = AnnotationOut.model_validate(_annotate(client, job_id).json())
    assert created.job_id == job_id
    assert created.block_id == BLOCK_ID
    assert created.tag == "issue"
    assert created.body == ANNOTATION_BODY

    listed = AnnotationListOut.model_validate(
        client.get(f"/api/jobs/{job_id}/annotations").json()
    )
    assert listed.job_id == job_id
    assert [item.annotation_id for item in listed.annotations] == [created.annotation_id]

    # tag The default is note: This should not be recorded as a "problem" in the report when the category is not selected.
    default_tag = AnnotationOut.model_validate(
        _annotate(client, job_id, body="随手记一句。", tag=None).json()
    )
    assert default_tag.tag == "note"
    assert len(client.get(f"/api/jobs/{job_id}/annotations").json()["annotations"]) == 2

    updated = AnnotationOut.model_validate(
        client.patch(
            f"/api/jobs/{job_id}/annotations/{created.annotation_id}",
            json={"body": "改成：统一为「注意力」。", "tag": "suggestion"},
        ).json()
    )
    assert updated.body == "改成：统一为「注意力」。"
    assert updated.tag == "suggestion"
    assert updated.created_at == created.created_at
    # The timestamp only reaches seconds: it will not become larger if changed within the same second, but it must not become smaller.
    assert updated.updated_at >= created.updated_at

    deleted = AnnotationDeleteOut.model_validate(
        client.delete(f"/api/jobs/{job_id}/annotations/{created.annotation_id}").json()
    )
    assert deleted.deleted is True
    assert deleted.annotation_id == created.annotation_id
    remaining = client.get(f"/api/jobs/{job_id}/annotations").json()["annotations"]
    assert [item["annotation_id"] for item in remaining] == [default_tag.annotation_id]


def test_annotations_are_sorted_by_block_order(api, monkeypatch: pytest.MonkeyPatch):
    """"0:10" must be arranged after "0:9": the block number is the address, and arranging by string will cause confusion in the report. """
    client, _, _ = api
    monkeypatch.setattr(jobs_module, "extract_layout", _sequential_extract(11))
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    for block_id in ("0:10", "0:9"):
        assert _annotate(client, job_id, block_id=block_id).status_code == 200, block_id

    listed = client.get(f"/api/jobs/{job_id}/annotations").json()["annotations"]
    assert [item["block_id"] for item in listed] == ["0:9", "0:10"]


def test_annotation_rejects_bad_input(api):
    """There are four types of failures: format error 422, this block does not exist in the layout 409, task/annotation does not exist 404.

    When it is mixed into a sentence of "not found", the frontend cannot tell whether to change the parameters, refresh the layout, or refresh the annotation list; and a pointer to
    Once a comment that does not exist in a block is accepted, it will only become a line of data in the export report that no one can check.
    """
    client, _, _ = api
    job_id = _wait_terminal(client, _upload(client).json()["job_id"])["job_id"]

    for bad in ("", "   "):
        assert _annotate(client, job_id, block_id=bad).status_code == 422, bad

    for bad in ("abc", "4", "4:3:2", "-1:0", "4:", "4.5:3"):
        response = _annotate(client, job_id, block_id=bad)
        assert response.status_code == 422, f"{bad!r} 应该被当成格式错误"
        assert "页码:块序" in response.json()["detail"]

    assert _annotate(client, job_id, body="   ").status_code == 422
    assert _annotate(client, job_id, tag="x").status_code == 422
    assert _annotate(client, job_id, body="长" * 2001).status_code == 422

    unknown_block = _annotate(client, job_id, block_id="9:9")
    assert unknown_block.status_code == 409
    assert "9:9" in unknown_block.json()["detail"]

    assert client.get("/api/jobs/missing/annotations").status_code == 404
    assert _annotate(client, "missing").status_code == 404

    assert client.patch(
        f"/api/jobs/{job_id}/annotations/nope", json={"body": "x"}
    ).status_code == 404
    # Not providing both fields does not mean "no operation", it means the request was written incorrectly.
    assert client.patch(f"/api/jobs/{job_id}/annotations/nope", json={}).status_code == 422
    assert client.delete(f"/api/jobs/{job_id}/annotations/nope").status_code == 404


def test_annotations_export_markdown_and_csv(api):
    """Export two copies: Markdown for human reading (with original/translated text comparison), and CSV for Excel to use."""
    client, _, _ = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    job_id = job["job_id"]
    _annotate(client, job_id, body="公式编号对不上。", tag="issue")
    _annotate(client, job_id, body="建议补一句实验设置。", tag="suggestion")

    markdown = client.get(f"/api/jobs/{job_id}/annotations/export", params={"fmt": "markdown"})
    assert markdown.status_code == 200
    assert markdown.headers["content-type"].startswith("text/markdown")
    assert "filename*=UTF-8''" in markdown.headers["content-disposition"]
    assert markdown.text.startswith(f"# 审稿批注 · {job['filename']}")
    assert "## 第 1 页" in markdown.text
    assert "共 2 条（问题 1 / 建议 1）" in markdown.text
    assert f"### `{BLOCK_ID}` · 问题" in markdown.text
    # Both the original text and the translation must be brought: if there are only comments, the reviewer will not be able to see what he is saying.
    assert f"> {BLOCK_TEXT}" in markdown.text
    assert f"> 译文：{BLOCK_TEXT}" in markdown.text
    assert "公式编号对不上。" in markdown.text

    csv_response = client.get(f"/api/jobs/{job_id}/annotations/export", params={"fmt": "csv"})
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    lines = csv_response.text.splitlines()
    # BOM cannot be omitted: without it in Chinese Windows Excel, the entire report will be decoded into garbled characters according to GBK.
    assert lines[0] == "\ufeff" + "页码,块号,分类,批注,原文,译文,创建时间,修改时间"
    assert len(lines) == 3, "表头之外应有两条批注"

    assert (
        client.get(f"/api/jobs/{job_id}/annotations/export", params={"fmt": "x"}).status_code
        == 422
    )


def test_annotations_export_degrades_without_layout(api):
    """The report is still exported before the layout is released, and only "Which paragraph cannot be read" is written in the header.

    Comments are opinions written by people. You cannot withhold the entire report just because the layout used as context has not been generated.
    """
    client, _, resolved = api
    job = _wait_terminal(client, _upload(client).json()["job_id"])
    job_id = job["job_id"]
    _annotate(client, job_id, body="先记一条，回头核。")

    (resolved.extract_dir / f"{Path(job['source_path']).stem}.json").unlink()

    response = client.get(f"/api/jobs/{job_id}/annotations/export")
    assert response.status_code == 200
    assert "版面结构尚未生成" in response.text
    assert "先记一条，回头核。" in response.text
    # If the layout cannot be read, there is no original paragraph; the translation file is still there, so the translation is still brought.
    assert "**原文**" not in response.text
    assert f"> 译文：{BLOCK_TEXT}" in response.text


def test_bilingual_pdf_side_and_stack(api):
    """Side by side: the number of pages is the original text (here, there is one page on both sides); alternating: the original page and the translated page each occupy one page, a total of two pages. """
    client, _, _ = api
    job = _wait_terminal(client, _upload(client, payload=_source_pdf_bytes()).json()["job_id"])
    job_id = job["job_id"]

    for mode, expected_pages in (("side", 1), ("stack", 2)):
        response = client.get(f"/api/jobs/{job_id}/bilingual", params={"mode": mode})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/pdf"
        assert "filename*=UTF-8''" in response.headers["content-disposition"]
        assert response.content.startswith(b"%PDF-")
        document = fitz.open(stream=response.content, filetype="pdf")
        try:
            assert document.page_count == expected_pages, mode
        finally:
            document.close()

    # The default is side by side (open to compare left and right, no need to select first).
    assert client.get(f"/api/jobs/{job_id}/bilingual").status_code == 200
    bad_mode = client.get(f"/api/jobs/{job_id}/bilingual", params={"mode": "x"})
    assert bad_mode.status_code == 422


def test_bilingual_pdf_tolerates_page_count_mismatch(tmp_path: Path):
    """The source page of 3 pages and the translated page of 1 page are also laid out in the same way: the missing side is left blank, so that people can see that "these pages have not been translated yet" instead of reporting an error. """
    source = tmp_path / "source.pdf"
    target = tmp_path / "target.pdf"
    source.write_bytes(_source_pdf_bytes(3))
    target.write_bytes(_source_pdf_bytes(1))

    document = fitz.open(stream=bilingual_pdf(source, target, mode="side"), filetype="pdf")
    try:
        assert document.page_count == 3
    finally:
        document.close()


def test_bilingual_before_completion_is_conflict(api):
    client, application, _ = api
    source = Path(application.state.settings.upload_dir) / "pending.pdf"
    source.write_bytes(_source_pdf_bytes())
    job = application.state.store.create(
        filename="pending.pdf",
        source_path=source,
        output_path=Path(application.state.settings.output_dir) / "pending_zh.pdf",
    )
    application.state.store.update(job.job_id, status="running", stage="translating")
    assert client.get(f"/api/jobs/{job.job_id}/bilingual").status_code == 409


# --------------------------------------------------------------------------------------
# Engineered regression: bad cache fault tolerance / path traversal
# --------------------------------------------------------------------------------------


def test_corrupted_layout_json_triggers_re_extract_on_resume(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When the layout JSON is damaged (half-written/disk failure), press "Continue" to re-extract without cache, instead of being permanently stuck.

    Before repair: JSONDecodeError of `load_layout` directly judges the task as internal failure, and continues to run every time
    They all hit the same bad file first - the mission can never succeed again.
    """
    resolved = _solo_app(settings, tmp_path / "workspace")
    extract_calls: list[str] = []

    def counting_extract(pdf_path, settings_, ctx=None, doc_id=None):
        extract_calls.append(str(pdf_path))
        return _fake_extract(pdf_path, settings_, ctx, doc_id)

    monkeypatch.setattr(jobs_module, "extract_layout", counting_extract)
    monkeypatch.setattr(jobs_module, "rewrite_pdf", _fake_rewrite)
    monkeypatch.setattr(jobs_module, "TranslationClient", FlakyClient)

    with TestClient(create_app(resolved)) as client:
        job_id = _upload(client).json()["job_id"]
        job = _wait_terminal(client, job_id)
        assert job["status"] == "failed" and job["failed_stage"] == "translating"
        assert len(extract_calls) == 1

        # Cut the dropped layout JSON in half to simulate the bad cache left by a process crash.
        job_row = client.get(f"/api/jobs/{job_id}").json()
        layout_file = layout_path(Path(job_row["source_path"]), resolved)
        layout_file.write_text('{"pages": [', encoding="utf-8")

        assert client.post(f"/api/jobs/{job_id}/resume").json()["resumed"] is True
        job = _wait_terminal(client, job_id)
        assert job["status"] == "done", job["error"]
        # Bad files are discarded and re-extracted once; no more claims of "reused layout" can be made.
        assert len(extract_calls) == 2
        assert job["stats"]["reused_layout"] is False
        # After redrawing, the complete JSON will be placed: it can be read back normally next time.
        assert layout_file.read_text(encoding="utf-8").rstrip().endswith("}")


def test_block_action_reports_corrupted_translations_as_409(api):
    """When the translation JSON is corrupted, the block-level action returns 409 (a state that the user can handle) instead of bare 500."""
    client, _, resolved = api
    job_id = _upload(client).json()["job_id"]
    assert _wait_terminal(client, job_id)["status"] == "done"
    job_row = client.get(f"/api/jobs/{job_id}").json()
    tpath = translations_path(Path(job_row["source_path"]), resolved)
    tpath.write_text("{ not json", encoding="utf-8")

    response = _block_action(client, job_id, BLOCK_ID, "retranslate")
    assert response.status_code == 409
    assert "损坏" in response.json()["detail"]


def test_spa_catch_all_blocks_path_traversal(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """SPA routing must not resolve `..` outside of dist (there is an API Key in the .env of the project root).

    Starlette will decode `%2e%2e` into `..` before routing; `dist / full_path` will not be done before repairing
    Attribution verification, `GET /%2e%2e/secret.txt` will read files outside dist along ../.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    resolved = replace(settings, workspace_dir=workspace, api_key="test-key")
    resolved.ensure_dirs()

    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>SPA-SHELL</html>", encoding="utf-8")
    (dist / "inside.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP-SECRET", encoding="utf-8")
    monkeypatch.setattr(main_module, "FRONTEND_DIST_DIR", dist)

    with TestClient(create_app(resolved)) as client:
        # Forward comparison: The real files in dist must be served as usual (to prove that the route itself is not broken).
        assert client.get("/inside.txt").text == "inside"
        for probe in (
            "/%2e%2e/secret.txt",
            "/..%2fsecret.txt",
            "/%2e%2e/%2e%2e/secret.txt",
        ):
            body = client.get(probe).text
            assert "TOP-SECRET" not in body, probe
            assert "SPA-SHELL" in body, probe


def test_selection_preview_and_confirmed_translation(api):
    client, application, settings = api
    source = settings.upload_dir / "selection.pdf"
    doc = fitz.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((20, 40), "Chosen words")
    page.insert_text((20, 100), "Outside selection")
    doc.save(source)
    doc.close()
    job = application.state.store.create(filename="selection.pdf", source_path=source,
                                         output_path=settings.output_dir / "selection_zh.pdf")
    path = f"/api/jobs/{job.job_id}/selection"
    selection = {"page": 1, "bbox": [10, 150, 160, 175]}
    response = client.post(path + "/preview", json=selection)
    assert response.status_code == 200
    preview = response.json()
    assert "Chosen words" in preview["text"] and "Outside" not in preview["text"]
    assert client.post(path + "/translate", json={**selection, "fingerprint": "wrong"}).status_code == 409
    answer = client.post(path + "/translate", json={**selection, "fingerprint": preview["fingerprint"]})
    assert answer.status_code == 200 and answer.json()["text"]
    assert not (settings.output_dir / "selection_zh.pdf").exists()
    assert client.post(path + "/preview", json={"page": 1, "bbox": [-1, 1, 10, 10]}).status_code == 422


def test_cross_origin_write_is_rejected_before_route(api):
    client, _, _ = api
    path = "/api/jobs/missing/cancel"
    assert client.post(path, headers={"Host": "127.0.0.1:8000", "Origin": "https://evil.example"}).status_code == 403
    assert client.post(path, headers={"Host": "evil.example", "Origin": "http://evil.example"}).status_code == 403
    assert client.post(path, headers={"Host": "127.0.0.1:8000", "Origin": "http://127.0.0.1:8000"}).status_code == 404
