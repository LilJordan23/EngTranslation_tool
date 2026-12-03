"""`/api/*` Contract model of response body (plan.md P2-⑪ / process.md s11-2).

The problem on the backend side is not the "runtime type" - `Job.to_dict()` and `QualityReport.as_dict()` are all from
dataclass is a handwritten dict, and the compiler will not care if the fields are incorrectly written. The function of these models is to turn the response body itself into
An assertable object, let `tests/test_api.py::test_response_payloads_match_pydantic_contract`
Go through the real bytes every time you return: missing fields, changing key names, and changing types will explode on the spot, instead of waiting until the front-end interface
Somewhere is rendered blank (the same pitfall of GUI project bug #18 "The log says success, but the product is actually wrong").

On the front-end side, `frontend/src/api/schemas.ts` (Zod) performs similar verification in the browser. The two layers combined are
Complete contract. The three places (`schemas.ts` / `frontend/src/api/types.ts` / this file) must be aligned verbatim.

Deliberately **not** hook these models to the route's `response_model`: that will cause FastAPI to reserialize by model
In response, discard the undeclared keys and fill in the default fields with `null` - which is equivalent to using a bug that is more difficult to detect (the response quietly changes)
Change the contract drift that should have been reported in the test. Validation remains in the test, and the online response body remains intact.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

JobStatus = Literal["queued", "running", "done", "done_with_warnings", "failed", "cancelled"]
JobStage = Literal["queued", "extracting", "translating", "rewriting", "done", "failed", "cancelled"]
# The error code of task failure, the value corresponds to `jobs.ERROR_CATALOG` one-to-one (empty string = no error). Written as Literal
# Instead of `str`: When the contract test goes through the real response, if an unregistered code appears in the backend, an error will be reported on the spot, instead of letting
# The front-end moves quietly in the branch default (`test_error_catalog_matches_the_code_enum`, keep an eye on these two places and not lose touch).
JobErrorCode = Literal[
    "",
    "api_key_missing",
    "api_rejected",
    "api_rate_limited",
    "api_unavailable",
    "context_overflow",
    "ocr_required",
    "degradation_required",
    "cancelled_by_user",
    "interrupted",
    "interrupted_unresumable",
    "shutdown",
    "internal",
]


class ContractModel(BaseModel):
    """Contract model base class.

    `extra="allow"`: Only declared fields are verified, undeclared keys are retained as they are. Use the default `ignore` to equal
    "The model misses a field" becomes "the response secretly misses a field", which is a more dangerous way of failure - multiple back-end failures.
    The field is backwards compatible (front-end Zod will strip it) and should not be blocked here.
    """

    model_config = ConfigDict(extra="allow")


class HealthOut(ContractModel):
    """`GET /api/health`. Readiness detection and port preflight in `start.bat` both recognize `api_key_configured` here.

    The second half is **version self-certification**: `algorithm_version` explains which set of extraction rules the product is calculated by, `prompt_version`
    Indicates which version of the prompt word is used in the translation, and `build_time` indicates when the packaged product was built (the source code run is empty).
    For problems such as "the change did not take effect", first look at these three items, and there is no need to compare file timestamps.
    """

    status: str
    model: str
    reasoner_model: str
    dsh_account: bool
    api_key_configured: bool
    cache_entries: bool
    app_version: str
    algorithm_version: str
    prompt_version: str
    frozen: bool
    build_time: str | None = None
    instance_id: str | None = None


class ModelSettingsOut(ContractModel):
    """`GET/PUT /api/settings`. The plaintext key is never returned, only a Boolean state is returned. """

    dsh_account: bool
    api_key_configured: bool
    api_key_unreadable: bool
    secret_storage: str
    chat_model: str
    reasoner_model: str
    cjk_font_preset: str
    latin_font_preset: str
    cjk_font_path: str
    latin_font_path: str
    cjk_font_presets: list["FontPresetOut"]
    latin_font_presets: list["FontPresetOut"]
    cjk_font_runtime: "FontRuntimeOut"
    latin_font_runtime: "FontRuntimeOut"


class FontPresetOut(ContractModel):
    """A font preset on the settings page; `reason` is empty to indicate it is available. """

    value: str
    label: str
    available: bool
    reason: str
    path: str


class FontRuntimeOut(ContractModel):
    """The current actual effective font. When `available=false` `error` explains why backfilling cannot be performed. """

    requested_preset: str
    available: bool
    name: str
    source: str
    path: str
    warnings: list[str]
    error: str


class ModelInfoOut(ContractModel):
    """Official `/models`: id can be used directly for requests, name is only used for display. """

    id: str
    name: str
    context_window: int | None = None
    max_output_tokens: int | None = None
    input_modalities: list[str] = []


class ModelCatalogOut(ContractModel):
    """`GET /api/models`. `source` is `api` / `cache` / `builtin`. """

    source: str
    models: list[ModelInfoOut]
    configured: dict[str, str]
    error: str = ""


class ExtractStatsOut(ContractModel):
    """`pdf_engine.extract_layout` falls into the extraction statistics of `layout.stats`.

    The `pages` backend is always sending, but the front-end interface does not consume it, so it is optional in the list.
    """

    pages: int | None = None
    blocks: int
    translatable: int
    skipped: dict[str, int]
    registry: dict[str, int]
    ocr_required_pages: list[int] | None = None
    # Really added the OCR page, and the quality tier (`pdf_engine.layout_tier`) derived from these two lists.
    # The interface explains "how this product came from" - especially the `partial` file means that there are several pages missing content.
    ocr_pages: list[int] | None = None
    ocr_uncertain_blocks: list[str] = []
    tier: str | None = None


class TranslationStatsOut(ContractModel):
    """`pipeline.PipelineStats.as_dict()`。"""

    blocks: int
    translatable: int
    unique_texts: int
    cache_hits: int
    cache_misses: int
    requests: int
    retries: int
    throttled: int
    recovered_by_split: int
    failed: int
    glossary_terms: int
    glossary_fingerprint: str
    prompt_tokens: int
    completion_tokens: int
    tokens_consumed: int
    concurrency_limit: int
    cost_estimate: float
    elapsed_seconds: float
    all_from_cache: bool


class RewriteStatsOut(ContractModel):
    """Backfill statistics, block_id is placed in the three lists.

    `formula_layout_failed` was previously leaked out of the contract: the backend was always sending, and the frontend `RewriteStats` was also reading.
    But the backend model does not declare it, so the contract test cannot see "this field was renamed/deleted". Make up.
    """

    font: str
    font_source: str
    font_warnings: list[str] = []
    written: int
    kept_missing_glyph: list[str]
    overflow: list[str]
    untranslated: list[str]
    formula_layout_failed: list[str] = []
    # Blocks where the translation is available but the order of the formulas is different from the original text and therefore cannot be backfilled in place (the translations are in /translations).
    order_blocked: list[str] = []
    # If the OCR block of the scanned page intersects with the suspected diagram, cannot be arranged, or the font size is too small, keep the original image (the translation is still in /translations).
    ocr_layout_failed: list[str] = []


class QualityStatsOut(ContractModel):
    """`qa.QualityReport.as_dict()`. `non_target_drift` is `None` which means "cannot be measured", not "no problem". """

    source_pages: int
    output_pages: int
    page_count_match: bool
    translatable: int
    written: int
    untranslated: list[str]
    untranslated_ratio: float
    overflow: list[str]
    overflow_ratio: float
    missing_glyph: list[str]
    min_size_hits: list[str]
    min_size_ratio: float
    font_shrink_hits: list[str]
    font_shrink_ratio: float
    formula_layout_failed: list[str]
    formula_layout_failed_ratio: float
    # The glyphs in the inline formula reserved area are not left intact in the product block (the formula is overwritten or shifted).
    math_zone_drift: list[str]
    residual_english: list[str]
    residual_english_ratio: float
    placeholder_mismatch: list[str]
    placeholder_ok_ratio: float
    # Page numbers are always based on 0 (same caliber as the block_id prefix); "Page N" in the warnings copy is written to the user based on 1.
    blank_pages: list[int]
    untranslated_pages: list[int]
    non_target_drift: float | None
    # Same-coordinate word center drift in non-target areas; together with `non_target_drift`, it is null (the source file cannot be read).
    position_drift: float | None
    file_growth: float
    # Terms compliance: number of items that should use the agreed translation, details of those that are not followed, compliance rate (`1 - violation/should use`).
    # When the number of items that should be used is 0, the compliance rate is always 1.0 - there is no glossary to constrain, it is not "checked 0 items".
    glossary_terms_expected: int
    glossary_violations: list[str]
    glossary_compliance: float
    warnings: list[str]


class JobStatsOut(ContractModel):
    """`Job.stats`: Completed piece by piece as the task progresses, so each key may be missing."""

    extract: ExtractStatsOut | None = None
    translate: TranslationStatsOut | None = None
    rewrite: RewriteStatsOut | None = None
    quality: QualityStatsOut | None = None
    failures: dict[str, str] | None = None
    reused_layout: bool | None = None
    stage_seconds: dict[str, float] | None = None
    # Block-level decisions: `block_id` → `keep` / `ignore`. An empty dictionary (not a missing key) means "no one made this version of the product."
    # Intervened"; there is no such key in the old task, and the frontend must use the default empty object.
    block_decisions: dict[str, str] | None = None


class JobOut(ContractModel):
    """`jobs.Job.to_dict()`: The field order is consistent with dataclass, and the derived fields are added at the end.

    The last four (`percent` / `resumable` / `retryable` / `user_action`) are not included in the library.
    `Job.to_dict()` is now calculated.
    """

    job_id: str
    filename: str
    source_path: str
    output_path: str
    status: JobStatus
    stage: JobStage
    progress: int
    total: int
    stats: JobStatsOut
    error: str
    error_code: JobErrorCode
    allow_degraded: bool
    cancel_requested: bool
    failed_stage: str
    created_at: str
    updated_at: str
    percent: int
    resumable: bool
    # Two derived attributes of `error_code` (see `jobs.ERROR_CATALOG`): the former says "Is there any point in retrying",
    # The latter is a sentence that can be directly displayed to the user. Neither of them changes with the task status, only with the error code.
    retryable: bool
    user_action: str


class BlockOut(ContractModel):
    """`pdf_engine.Block`; `bbox` is the PDF user space coordinate `[x0, y0, x1, y1]`, the origin is in the lower left."""

    block_id: str
    page: int
    index: int
    bbox: tuple[float, float, float, float]
    raw_text: str
    masked_text: str
    font_size: float
    color: int
    align: str
    kind: str
    line_count: int
    skip_translate: bool
    skip_reason: str


class PageLayoutOut(ContractModel):
    """`pdf_engine.PageLayout`; `width/height` and `blocks[].bbox` belong to the same **unrotated** page frame."""

    page: int
    width: float
    height: float
    blocks: list[BlockOut]
    rotation: int
    ocr_required: bool


class DocumentLayoutOut(ContractModel):
    """`GET /api/jobs/{id}/layout`（`pdf_engine.layout_to_api_dict`）。"""

    doc_id: str
    pdf_path: str
    page_count: int
    pages: list[PageLayoutOut]
    placeholders: dict[str, str]
    stats: ExtractStatsOut
    coordinate_space: str


class CancelResultOut(ContractModel):
    """`POST /api/jobs/{id}/cancel`: The task in the final state returns `cancelled: false`, which is not an error."""

    cancelled: bool
    status: JobStatus


class ResumeResultOut(ContractModel):
    """`POST /api/jobs/{id}/resume`: When the run cannot be resumed, `resumed: false` will be returned instead of reporting an error."""

    resumed: bool
    status: JobStatus


class DeleteResultOut(ContractModel):
    """`DELETE /api/jobs/{id}`: If the product file cleanup fails, it will not be rolled back. The task line will be deleted if it has been deleted."""

    deleted: bool
    job_id: str


class BlockActionResultOut(ContractModel):
    """`POST /api/jobs/{id}/blocks`: The result of a block-level action.

    `decision` is the decision after the action (`keep` / `ignore`, empty string = no decision); `rewritten` description
    Is there any rearrangement of products in this step? When true, the frontend must invalidate the PDF.js cache of `/download`, otherwise you will see
    Still an old product (a pitfall of URL caching). The response deliberately only returns a summary: the complete status allows the frontend to pull `/api/jobs/{id}` again,
    Avoid having the same `stats` from two sources.
    """

    job_id: str
    block_id: str
    action: str
    decision: str
    status: JobStatus
    rewritten: bool


class EvidenceSourceOut(ContractModel):
    block_id: str
    page: int
    text: str


class ReadingSummaryOut(ContractModel):
    one_line: str
    problem: str
    method: str
    results: list[str] = []
    contributions: list[str] = []
    limitations: list[str] = []


class CloseReadingOut(ContractModel):
    section: str
    page: int
    block_ids: list[str] = []
    points: list[str] = []


class MindMapNodeOut(ContractModel):
    label: str
    block_id: str
    detail: str = ""
    children: list["MindMapNodeOut"] = []


class ReadingOut(ContractModel):
    """`POST /api/jobs/{id}/reading`: cached, source-linked paper reading."""

    job_id: str
    model: str
    summary: ReadingSummaryOut
    close_reading: list[CloseReadingOut]
    mind_map: MindMapNodeOut
    sources: list[EvidenceSourceOut] = []
    visual_pages: list[int] = []
    material_warnings: list[str] = []
    truncated: bool
    invalid_citations: int
    calls: int
    prompt_tokens: int
    completion_tokens: int
    cost_estimate: float
    cached: bool


MindMapNodeOut.model_rebuild()


class ChatOut(ContractModel):
    """`POST /api/jobs/{id}/chat`: A reply to a study conversation.

    `visual_pages` is the original page number actually attached to the model this time; `truncated` is only used when the original page exceeds the single limit or
    True if rendering fails. The conversation history is not saved, so only this round of responses is included in the response.
    """

    job_id: str
    model: str
    truncated: bool
    reply: str
    pages: list[int] = []
    visual_pages: list[int] = []
    sources: list[EvidenceSourceOut] = []
    material_warnings: list[str] = []
    invalid_citations: int = 0
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_estimate: float = 0.0


class OutlineSectionOut(ContractModel):
    """A section in `GET /api/jobs/{id}/outline`. `paragraphs` contains the title block itself."""

    block_id: str
    page: int
    level: int
    title: str
    paragraphs: int


class OutlineOut(ContractModel):
    """Chapter structure. Only the table of contents is returned, not the text: the text is fetched on demand from `/search` and `/focus`."""

    job_id: str
    sections: list[OutlineSectionOut]


class SearchHitOut(ContractModel):
    """A BM25 hit. The first half of `block_id` is the 0 base page number, and the frontend will jump to the page accordingly."""

    block_id: str
    page: int
    kind: str
    section: str
    score: float
    snippet: str


class SearchOut(ContractModel):
    """`GET /api/jobs/{id}/search`. `query` returns the normalized query string (stripped)."""

    job_id: str
    query: str
    hits: list[SearchHitOut]


class FocusOut(ContractModel):
    """`POST /api/jobs/{id}/focus`: A reply that explains a paragraph or summarizes a section.

    `visual_pages` is the original page attached this time; `truncated` means that the text excerpt or the original page is indeed missing.
    The `[[b4:3]]` / `[[p4]]` in the answer are rendered into clickable references by the frontend.
    """

    job_id: str
    model: str
    mode: str
    block_id: str
    truncated: bool
    reply: str
    visual_pages: list[int] = []
    sources: list[EvidenceSourceOut] = []
    material_warnings: list[str] = []
    invalid_citations: int = 0
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_estimate: float = 0.0


class AnnotationOut(ContractModel):
    """A review annotation (`jobs.Annotation.to_dict()`).

    `block_id` and study share the same set of stable addresses (`<page>:<block order>`, both are 0-based): once the two sets of coordinates drift,
    The comments will be attached to other blocks and will not be visible in the report. See `jobs.ANNOTATION_TAGS` for the value of `tag`.
    """

    annotation_id: str
    job_id: str
    block_id: str
    body: str
    tag: str
    created_at: str
    updated_at: str


class AnnotationListOut(ContractModel):
    """`GET /api/jobs/{id}/annotations`: Sort by the order of blocks in the document, and by writing time within the same block."""

    job_id: str
    annotations: list[AnnotationOut]


class AnnotationDeleteOut(ContractModel):
    """`DELETE /api/jobs/{id}/annotations/{annotation_id}`: Return 404 when the annotation does not exist."""

    deleted: bool
    annotation_id: str


class ComparisonSegmentOut(ContractModel):
    kind: Literal["text", "formula", "reference", "unresolved"]
    text: str
    preview: str | None = None


class TranslationsOut(ContractModel):
    """`GET /api/jobs/{id}/translations`: The current translation of each block, the key is the block number `<page>:<block order>` (both 0-based).

    Same directory as `DocumentLayoutOut` (`extract_dir/<stem>.translations.json`) but **a single endpoint**: layout
    It is an intermediate state that remains unchanged after being extracted once, but the translation is written block by block as the task progresses (`jobs.py` is saved incrementally), and the two are mixed together.
    In the response, the frontend will have to redo the entire page every time it gets a new batch of translations.

    Missing blocks are not errors: the tasks are written wherever they go, and the blocks that have not been translated (charts, formulas, etc.) were not originally translated, have not yet been turned, and failed.
    Skipped) means there is no key. The frontend marks "not translated yet" by block, instead of judging the entire query as failed.
    """

    job_id: str
    translations: dict[str, str]
    layout_compatibility: Literal["matched", "mismatch", "unknown"] = "unknown"
    comparison: dict[str, list[ComparisonSegmentOut]] = {}


class PaperSectionOut(ContractModel):
    """Section of `GET /api/papers/{paper_id}/sections`.

    `text` is the original text of each block of this section (may contain `[MATH_n]` placeholders), `formulas` maps the placeholders back to the extraction time
    Registered symbols - callers don't have to spell the formula themselves when they want to interpret it.
    """

    title: str
    level: int
    page: int
    block_ids: list[str]
    text: str = ""
    formulas: dict[str, str] = {}


class PaperSectionsOut(ContractModel):
    paper_id: str
    query: str
    sections: list[PaperSectionOut]


class ReasoningMessageIn(ContractModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ReasoningIn(ContractModel):
    """The request body of `POST /api/llm/reasoning`. Choose between `messages` and `prompt`. """

    model: str = ""
    messages: list[ReasoningMessageIn] = []
    prompt: str = ""


class ReasoningOut(ContractModel):
    analysis: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_estimate: float


class GlossaryTermOut(ContractModel):
    source: str
    target: str
    case_sensitive: bool
    note: str


class GlossaryPayloadOut(ContractModel):
    """`glossary.glossary_payload()`; `fingerprint` enters the translation cache key, and the key is changed when the table is changed. """

    version: int
    fingerprint: str
    entries: list[GlossaryTermOut]


__all__ = [
    "AnnotationDeleteOut",
    "AnnotationListOut",
    "AnnotationOut",
    "BlockActionResultOut",
    "BlockOut",
    "CancelResultOut",
    "ChatOut",
    "CloseReadingOut",
    "ContractModel",
    "DeleteResultOut",
    "DocumentLayoutOut",
    "ExtractStatsOut",
    "FocusOut",
    "GlossaryPayloadOut",
    "GlossaryTermOut",
    "HealthOut",
    "JobOut",
    "JobStage",
    "JobStatsOut",
    "JobStatus",
    "ModelCatalogOut",
    "ModelInfoOut",
    "ModelSettingsOut",
    "MindMapNodeOut",
    "OutlineOut",
    "OutlineSectionOut",
    "PageLayoutOut",
    "PaperSectionOut",
    "PaperSectionsOut",
    "QualityStatsOut",
    "ReasoningIn",
    "ReasoningMessageIn",
    "ReasoningOut",
    "ReadingOut",
    "ReadingSummaryOut",
    "ResumeResultOut",
    "RewriteStatsOut",
    "SearchHitOut",
    "SearchOut",
    "TranslationStatsOut",
    "TranslationsOut",
]
