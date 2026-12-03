"""Layout/translation placement, readback and fingerprinting. """

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import asdict
from pathlib import Path


from ..config import Settings
from ..masking import (
    DocumentContext,
)

from .model import (
    Block,
    COORDINATE_SPACE_UNKNOWN,
    DocumentLayout,
    EXTRACT_ALGORITHM_VERSION,
    PDF_COORDINATE_SPACE,
    PageLayout,
    TIER_OCR,
    TIER_PARTIAL,
    TIER_TEXT,
)

def _ocr_model_version() -> str:
    """The version identifier of the OCR engine, used to extract fingerprints.

    For the same PDF and the same engine switch, the recognition results will change after replacing RapidOCR (with its own recognition model).
    The old layout cache must be invalidated. Give a constant when the engine is not installed: documents with `off` turned on do not involve recognition results.

    Only recognize "which distribution is installed" and do not look at the engine instance: the engine is loaded lazily, but the fingerprint is counted once at each of the two moments.
    (The engine is loaded when the disk is re-extracted, and it is still a new process when it is verified before reuse next time). The two writing methods will give two different strings.
    The result is that the cache will always be invalidated - OCR will be re-sampled and re-run every time it is accepted, and jitter in the recognition results will be treated as a regression.
    """
    try:
        from importlib.metadata import version

        # The new package name takes precedence; if rapidocr-onnxruntime is still installed in the old environment, the old identifier will continue to be used.
        for package in ("rapidocr", "rapidocr-onnxruntime"):
            try:
                return f"{package}={version(package)}"
            except Exception:
                continue
        return "rapidocr=unknown"
    except Exception:
        return "rapidocr=unknown"

def pdf_content_hash(pdf_path: str | Path) -> str:
    """PDF content hash. In addition to extracting fingerprints, the acceptance baseline also directly stores a hash of the original. """
    digest = hashlib.sha256()
    with open(pdf_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()

def extract_fingerprint(pdf_path: str | Path, settings: Settings) -> str:
    """Version fingerprint of the extraction result: Only if the fingerprints are the same, the layout JSON of the disk is allowed to be reused.

    Composition (if any one item is missing, a false return of "the rules are changed but the old version is read" will appear):

    - PDF content hash: the original has been replaced (retransmitted with the same name) and must be re-extracted;
    - Extraction algorithm version: Semantic version of layout analysis/column/skip criterion;
    - OCR configuration and engine version: engine switch, recognition model version, and two thresholds for deciding whether to use OCR;
    - Processing strategies for charts/references/formulas: These switches directly change the partitioning and skip reasons of blocks.
    """
    parts = [
        f"algorithm={EXTRACT_ALGORITHM_VERSION}",
        f"pdf={pdf_content_hash(pdf_path)}",
        f"ocr_engine={settings.ocr_engine}",
        f"ocr_version={_ocr_model_version()}",
        f"ocr_graphics_area_ratio={settings.ocr_graphics_area_ratio}",
        f"ocr_max_chars_per_page={settings.ocr_max_chars_per_page}",
        f"ocr_margin_mask={settings.ocr_margin_mask}",
        # Strategy items: Do not translate the figure area/table area, keep the original text of figure and table titles, keep the entire inline formula, and skip the references.
        f"translate_tables={settings.translate_tables}",
        f"skip_references={settings.skip_references}",
        f"skip_header_footer={settings.skip_header_footer}",
        f"protect_inline_math={settings.protect_inline_math}",
        f"min_block_chars={settings.min_block_chars}",
        f"math_dominant_ratio={settings.math_dominant_ratio}",
        f"space_gap_ratio={settings.space_gap_ratio}",
        f"min_font_size={settings.min_font_size}",
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]

def layout_stale_reason(
    layout: DocumentLayout, pdf_path: str | Path, settings: Settings
) -> str:
    """Whether the drop layout can be reused; returns an empty string to indicate that it can be used, otherwise it returns "why it cannot be used".

    There are two more gates than the old "Look Only OCR Switch":

    - The old JSON that lacks the coordinate version is immediately invalid. The old format spits out PyMuPDF page frame coordinates (upper left origin, y downward),
      When read back according to the PDF user space interpretation, the box will be mirrored along the horizontal centerline - guessing a default coordinate system is much more expensive than redrawing it again.
    - Re-extraction if fingerprints are different: Any changes in algorithm version, original content, OCR configuration, charts/formulas/reference strategies will be counted.
    """
    if layout.coordinate_space != PDF_COORDINATE_SPACE:
        return f"旧缓存坐标版本为 {layout.coordinate_space!r}，不是当前的 {PDF_COORDINATE_SPACE!r}"
    stored = layout.stats.get("extract_fingerprint")
    if not isinstance(stored, str) or not stored:
        return "旧缓存没有抽取指纹（早于指纹机制），无法确认与当前规则一致"
    current = extract_fingerprint(pdf_path, settings)
    if stored != current:
        return f"抽取指纹不一致（缓存 {stored} ≠ 当前 {current}）"
    return ""

def degraded_pages(stats: dict[str, object]) -> list[int]:
    """Pages with missing content (starting from 0, in ascending order): pages that are missing text layers and have not been filled in by OCR.

    It has the same origin as `layout_tier`. It is extracted separately for "stop and ask the user": when reporting an error, it is necessary to clarify which pages will be missing.
    It just says "some pages don't have a text layer" and users can't judge the cost.
    """
    required = {int(page) for page in (stats.get("ocr_required_pages") or [])}
    done = {int(page) for page in (stats.get("ocr_pages") or [])}
    return sorted(required - done)

def layout_tier(stats: dict[str, object]) -> str:
    """The quality level is derived from the extracted stats (see `TIER_*` for the value).

    Only two lists are recognized: `ocr_required_pages` (pages missing text layer) and `ocr_pages` (pages with OCR really added).
    The gear level is **derived** and does not save the state, so it can still be calculated even if there is no `tier` key in the old JSON placed before the change.
    ——There is no need to invalidate all historical layouts for a new field, which will also require re-running OCR on documents that have been translated at a cost.

    What the caller should do after getting the file is very clear: `text` runs directly down; `ocr` and `partial` both mean product quality
    Lower than "original lossless restoration", `partial` will still have missing pages (see `degraded_pages`) - at this time it is time to stop and ask the user,
    Instead of losing a few pages for him.
    """
    required = {int(page) for page in (stats.get("ocr_required_pages") or [])}
    if not required:
        return TIER_TEXT
    return TIER_PARTIAL if degraded_pages(stats) else TIER_OCR

def layout_to_storage_dict(layout: DocumentLayout) -> dict:
    """Placement means: **Contains** internal fields required for backfilling (`math_rects` / `protected_rects`).

    Internal fields and external fields must be separated: `/api/jobs/{id}/layout` is for the browser, it does not require a formula protection rectangle,
    And continuation/block-level action backfilling is required. Sharing a function will allow "internal implementation fields to be mixed into the public response", and will also make it difficult in the future
    The risk of accidentally deleting a field falls on the persistence side.
    """
    return asdict(layout)

def layout_to_api_dict(layout: DocumentLayout) -> dict:
    """External representation: only retain the fields actually consumed by the interface. """
    data = layout_to_storage_dict(layout)
    for page in data.get("pages", []):
        for block in page.get("blocks", []):
            # The backfill barrier (placeholder → rectangle) and the protection rectangle that skips the formula block are both internal accounting and cannot be read by the interface.
            block.pop("math_rects", None)
            block.pop("protected_rects", None)
    return data

def layout_path(pdf_path: str | Path, settings: Settings) -> Path:
    """The placement path of the extraction results.

    `extract_layout` takes the stem of pdf as `doc_id` by default, so the path has the same origin as `doc_id`. Place disk, read back,
    All the `/layout` endpoints at the gateway layer go here to avoid mismatching the paths after trying them out in each of the three places (historical hazard).
    """
    return settings.extract_dir / f"{Path(pdf_path).stem}.json"

def translations_path(pdf_path: str | Path, settings: Settings) -> Path:
    """The placement path of each translation block (same directory and stem as `layout_path`, distinguished by suffix).

    `rewrite_pdf` is a complete rewrite, there is no single block entry; "Keep the original text / Retranslate / Ignore" should be able to change only one piece and then rearrange it.
    It is necessary to keep the "current translation of each block" alive until the end of the task - otherwise the translation will be lost along with the memory as soon as the task ends, and the interface will
    Clicking "Retranslate" will only rerun the entire article. Put `extract_dir` instead of `output_dir`: it is the same as layout JSON
    In the intermediate state, the product directory only contains things that users can download directly.
    """
    return settings.extract_dir / f"{Path(pdf_path).stem}.translations.json"

def _atomic_write_text(path: Path, text: str) -> None:
    """Write the temporary file in the same directory first and then `os.replace`: half of the writing will cause the process to crash and only leave a negligible .tmp.
    The target file is either old or new and will never be truncated (the layout/translation JSON is the lifeblood of continued running. Half-cut files will cause
    The task is permanently stuck in the load phase).
    """
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)

def save_translations(
    translations: dict[str, str], path: str | Path, *, fingerprint: str = ""
) -> Path:
    """The translation is on the market.

    `fingerprint` is **extract fingerprint** (`layout.stats["extract_fingerprint"]`): the block number may be changed after the layout is resampled
    Adding, deleting or rearranging, just reading back the old translation according to the block number will make you proud. Write disk with fingerprint, block-level action can be read back to reject data from different sources.
    Translation, rather than writing sentences from the previous page into other paragraphs.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 2, "fingerprint": fingerprint, "translations": translations}
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=1))
    return path

def load_translations_payload(path: str | Path) -> tuple[dict[str, str], str]:
    """Read the translation and extract its fingerprint. Compatible with the bare dict before upgrade (the fingerprint is an empty string). """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("translations"), dict):
        blocks = data["translations"]
        fingerprint = str(data.get("fingerprint") or "")
    else:
        blocks = data if isinstance(data, dict) else {}
        fingerprint = ""
    return (
        {str(key): str(value) for key, value in blocks.items()},
        fingerprint,
    )

def load_translations(path: str | Path) -> dict[str, str]:
    return load_translations_payload(path)[0]

def save_layout(layout: DocumentLayout, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(
        path, json.dumps(layout_to_storage_dict(layout), ensure_ascii=False, indent=1)
    )
    return path

def load_layout(path: str | Path, ctx: DocumentContext | None = None) -> tuple[DocumentLayout, DocumentContext]:
    """Restore surface structure from JSON with masked context (placeholder → original). """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    pages: list[PageLayout] = []
    for page in data["pages"]:
        blocks = [Block(**block) for block in page["blocks"]]
        for block in blocks:
            block.bbox = tuple(block.bbox)  # type: ignore[assignment]
            block.math_rects = {  # type: ignore[assignment]
                placeholder: [tuple(rect) for rect in rects]
                for placeholder, rects in (block.math_rects or {}).items()
            }
            block.protected_rects = [tuple(rect) for rect in block.protected_rects]  # type: ignore[assignment]
        pages.append(
            PageLayout(
                page=page["page"],
                width=page["width"],
                height=page["height"],
                blocks=blocks,
                rotation=int(page.get("rotation", 0)),
                ocr_required=bool(page.get("ocr_required", False)),
                ocr_applied=bool(page.get("ocr_applied", False)),
            )
        )
    layout = DocumentLayout(
        doc_id=data["doc_id"],
        pdf_path=data["pdf_path"],
        page_count=data["page_count"],
        pages=pages,
        placeholders=data.get("placeholders", {}),
        stats=data.get("stats", {}),
        # The old JSON does not have this key: do not fill in the default value and explicitly record it as `unknown`. The old format spits out PyMuPDF page frames
        # Coordinates, guessing `pdf` will cause downstream interpretation in user space, with the box mirrored along the horizontal centerline. `layout_stale_reason`
        # If it sees something other than `pdf`, it will be invalidated and drawn again.
        coordinate_space=data.get("coordinate_space", COORDINATE_SPACE_UNKNOWN),
    )
    context = ctx or DocumentContext(doc_id=layout.doc_id)
    for placeholder, value in layout.placeholders.items():
        match = re.fullmatch(r"\[(MATH|REF)_(\d+)\]", placeholder)
        if match:
            context.registry.register(match.group(1), value)
    return layout, context
