"""Cross-layout acceptance: Run "Extraction → Translation → Backfill → Quality Inspection" according to the list, and then compare it with the baseline.

Usage (in `backend` directory):

    python tools/acceptance.py fetch # Fetch materials from the list to workspace/fixtures
    python tools/acceptance.py run # Run all materials and compare with the baseline (exit code 1 if there is degradation)
    python tools/acceptance.py run --case sin # Only run a certain article (match by name prefix)
    python tools/acceptance.py run --split holdout # Only run the hold test set (those articles that are not allowed to be read when adjusting the rules)
    python tools/acceptance.py run --update-baseline # Write the results of this round as a new baseline (retain the existing "to be repaired" label)
    python tools/acceptance.py run --refresh-layout # Force re-extraction without caching layout JSON
    python tools/acceptance.py run --pages 3 # Only run page 3 (cheap smoke, no baseline)
    python tools/acceptance.py show # Only look at the baseline, do not run

The materials are divided into two groups (`Case.split`):

    Tuning Use cases that can be seen when tuning rules. Every time the rules are changed, they are used to verify them, and the problems are fixed on them.
    holdout: A paper that has never been used to tune rules before. Its only purpose is to answer the question "Is this set of rules
             It only works for those few articles.” Use the failure above to modify `_skip_reason`, and it will degenerate into the second tuning
             Set, this layer of protection becomes invalid on the spot - to adjust the rules on it, first add a new holdout.

The baseline comparisons of the two groups are exactly the same (same set of thresholds). The only difference is "whether you are allowed to change the code by looking at its results".

The result is split into three mutually exclusive conclusions (the three are printed separately and dropped into summary.json):

    Whether the execution_pass process has been completed: `done` and `done_with_warnings` are both considered completed, and OCR use cases also require
                    "Recognized the content" rather than "recognized zero characters and stopped working"
    quality_pass Whether the quality reaches the acceptance target (for thresholds, see `QUALITY_MAX_RATIO`, etc., also includes source → translation → final
                    PDF's three-paragraph number check). Untested indicator flag `unknown` and failed - no bad news
                    Not equal to good news
    regression_pass is degraded compared to the baseline

`no-text-layer` This type of Chinese conversion software only tests "this type of input can come in" (functional connectivity), and does not affect the quality of English translation
Judgment: Its residual English ratio is already above 50%, and confusing it is equivalent to using "the entire order did not fail" as "the translation quality is up to standard."
In the same way, this type of use case only compares the connectivity items (status, number of blocks), quality lists such as residual English and overflow are not compared with it - take
A use case that declares "not judging quality" compared to the quality list is equivalent to reporting 55% of the inherent residual English as regression.

Items that have been identified but are not planned to be fixed in this round are tagged with the `known_issues` tag (one copy for each use case, written in the baseline file):

    "known_issues": {"lists": {"residual_english": ["11:27"]}, "numbers_lost": {...}}

The tagged entries still appear in the report (`To be repaired`), but they are no longer counted as "new returns"; a prompt is displayed when the entry disappears
"Removable tags". `--update-baseline` will leave the tags intact, so "update baseline" will not wash out known issues -
When `process.md` characterized the 28 numerical problems in ResNet as false positives, the partition defect of text in the picture being mixed into the main text also followed.
disappeared, and the label here is to avoid it happening again.

Why is there this script: The acceptance data in `process.md` has always been copied by hand - changing a PDF requires human rendering.
Counting the numbers in the figure and copying the conclusions back to the document, I can neither run out of regression nor answer "After changing `_fill_lines`
Have other formats been damaged?" Here, the same set of indicators is solidified into a command, and "the numbers in the block are not lost" are made
Automatic difference; materials are downloaded from arXiv and placed in `workspace/` (ignored by .gitignore), leaving only
Checklists and baselines.

Cost: The first run requires real-time tuning of the model (about a few cents for an article of more than ten pages). After that, all paragraph caches are hit, and the return cost is close to zero.

Smoke (`--pages`): Only the specified pages are sent for translation, and the remaining pages are left as they are. It specializes in "the first run of an unseen paper.
"Four dollars" - whether the criteria (columns, figure titles, tables, formula wraparounds) have been changed can be seen on one page. The limitations should also be explained clearly:
It only answers "Is this page correct?" and cannot answer "Have other layouts been damaged?"; the product is incomplete (the other pages are still in English),
Therefore, it neither participates in baseline comparison nor allows `--update-baseline`. The result is saved in `summary_smoke.json` to avoid
The record for the complete round was flushed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:  # Allow `python tools/acceptance.py` to run directly
    sys.path.insert(0, str(BACKEND_DIR))

import fitz  # noqa: E402

from app.config import Settings, apply_workspace_settings  # noqa: E402
from app.pdf_engine import (  # noqa: E402
    DocumentLayout,
    EXTRACT_ALGORITHM_VERSION,
    extract_fingerprint,
    extract_layout,
    layout_stale_reason,
    load_layout,
    pdf_content_hash,
    rewrite_pdf,
    save_layout,
)
from app.pipeline import TranslationPipeline, refusal_reason  # noqa: E402
from app.qa import audit, number_gaps  # noqa: E402

BASELINE_PATH = Path(__file__).with_name("acceptance_baseline.json")
FETCH_TIMEOUT = 180.0
USER_AGENT = "scitrans-acceptance/1.0 (local regression harness)"

# The allowable degradation range of counting indicators (relative to the baseline): extracting too few blocks and skipping too many blocks will make these numbers smaller.
COUNT_TOLERANCE = 0.03
# Allowed rise of ratio indicators (absolute value): The jitter of floating point and model wording is not worth alarming.
RATIO_TOLERANCE = 0.01
# Placeholder completeness is only allowed to go down so much (it should always be 1.0).
PLACEHOLDER_TOLERANCE = 0.001

# Quality gate (first round of acceptance targets, need to be recalibrated according to manual marking). Deliberately separated from `settings.qa_max_*`: there is
# The caliber of "backfill phase alarm" determines whether the task status is `done` or `done_with_warnings`; here is "whether the acceptance
# Pass" caliber. If the standard exceeds the standard, it will be directly recorded as quality_pass=False. No more relying on people to read the form.
QUALITY_MAX_RATIO = {
    "untranslated_ratio": 0.02,
    "overflow_ratio": 0.01,
    "min_size_ratio": 0.10,
    # Font size reduction ratio: `min_size_ratio` only captures "reduced to the minimum font size and bottomed out", this item captures "not bottomed out but obviously reduced".
    # The upper limit is stricter than the runtime alarm threshold (`qa_max_font_shrink_ratio`), which is consistent with the other ratios: alarm management
    # Task status, acceptance is more difficult.
    "font_shrink_ratio": 0.02,
    "residual_english_ratio": 0.05,
    "non_target_drift": 0.01,
    # Position drift: `non_target_drift` only compares word frequency. When the entire line is squeezed out, the number can be the same. This item is based on the same coordinate word center
    # Compare. Unmodified text coordinates remain unchanged, normally 0, and the tolerance is the same as `non_target_drift`.
    "position_drift": 0.01,
}
# The placeholder completeness rate should always be 1.0: if one is missing, the formula/reference is misplaced, and there is no tolerance zone.
QUALITY_PLACEHOLDER_MIN = 1.0
# Term compliance rate lower bound. The translation method stated in the glossary is a mandatory requirement, but rewriting the sentence will split the agreed translation method or break it across lines, leaving a little
# margin. When the number of terms to be used is 0 (no glossary), the compliance rate is always 1.0. This type of material is not affected by this item.
QUALITY_GLOSSARY_MIN = 0.9


@dataclass(frozen=True)
class Case:
    """An article of acceptance material.

    `expect` records the expected process status: `done_with_warnings` is also finished, but some indicators are out of bounds, quality
    It is also checked by `quality_pass`, so both are considered passed. Run out of other states (`ocr_required`, `failed`)
    This is considered a functional connectivity failure.

    `gate` determines whether this material will participate in the translation quality judgment: `connectivity` only checks "this type of input can come in".

    `split` determines which group this material belongs to: `tuning` is visible when adjusting rules, and `holdout` is never used to adjust rules.
    Keep the test set. The judgment logic of the two is exactly the same, the only difference is "whether you are allowed to change `_skip_reason` if it fails".
    """

    name: str
    kind: str
    note: str
    url: str = ""
    local: str = ""
    expect: tuple[str, ...] = ("done", "done_with_warnings")
    gate: str = "translation"
    split: str = "tuning"
    # Whether to enable OCR for this article: Only scanned materials are required, and the rest of the materials should be kept at the default (off) to avoid in vain recognition overhead.
    ocr: bool = False
    # Instead of downloading, rasterize the first N pages of another material into a scan of "zero characters + full page bitmap".
    from_case: str = ""
    pages: int = 0
    # Rasterization parameters: only meaningful for scans derived from `from_case`. Reduce the dpi and JPEG quality to create
    # The "real low-quality scan" group is used to answer "Will the entire text be mistakenly skipped when recognizing missing words?"
    raster_dpi: int = 200
    raster_quality: int = 95

    @property
    def filename(self) -> str:
        return f"{self.name}.pdf"


# One article for each of the six types of formats. The first four articles are real papers with complete text layer (single column/double column/formula-intensive/chart-intensive),
# The latter two categories are manuscripts with "no text layer". Only they explicitly turn on OCR (the rest of the materials remain off by default to avoid wasting recognition.
# Overhead), used to pin "the entire type of input can come in": identification → translation → blank backfill → quality inspection, complete the link.
# Among them, `scan` is an English scan (rasterized) derived in place, giving the OCR link a quality comparable evidence;
# `no-text-layer` is the Chinese translation file provided by the user, just to "no longer fail the whole order".
#
# This pile is `split="tuning"`: the rules are tuned on them, so their high pass rate does not mean that the rules are good.
# It only means that the rules have learned this batch of materials. "Does this set of rules work?" is answered by the reserved test set below.
TUNING_CASES: tuple[Case, ...] = (
    Case(
        name="single-column",
        kind="单栏",
        url="https://arxiv.org/pdf/1706.03762",
        note="Attention Is All You Need（NeurIPS，单栏，行内公式与脚注多）",
    ),
    Case(
        name="double-column",
        kind="双栏 LaTeX",
        url="https://arxiv.org/pdf/1512.03385",
        note="Deep Residual Learning（CVPR，双栏，图与表穿插）",
    ),
    Case(
        name="math-heavy",
        kind="行内公式密集",
        url="https://arxiv.org/pdf/hep-th/9711200",
        note="Maldacena AdS/CFT（单栏，通篇公式，用来压公式保护链路）",
    ),
    Case(
        name="figure-heavy",
        kind="图表密集",
        url="https://arxiv.org/pdf/1506.02640",
        note="YOLO（CVPR，双栏，整页图与图内标注多）",
    ),
    Case(
        name="scan",
        kind="扫描件（干净栅格化）",
        from_case="double-column",
        pages=4,
        ocr=True,
        raster_dpi=200,
        raster_quality=95,
        note="把 ResNet 前 4 页按 200dpi / JPEG 95 栅格化成纯图片 PDF（零字符、整页位图），验证扫描件走 OCR 后仍能译出成品",
    ),
    Case(
        name="scan-lowquality",
        kind="扫描件（低质量，模拟实拍/传真）",
        from_case="double-column",
        pages=4,
        ocr=True,
        # The same layout and number of pages as `scan`, only the rasterization quality is different: only by comparing the two groups can we distinguish "it is OCR that cannot recognize it"
        # Or "I recognized it but skipped the rules and misjudged it."
        raster_dpi=150,
        raster_quality=30,
        note="同一份 ResNet 前 4 页压到 150dpi / JPEG 30：识别会掉字，用来钉住「掉字不会让整块正文被误跳过」——跳过规则一旦把认残的段落当成图内文字，产物会整段少中文，而「未译率」这类指标反而更好看",
    ),
    Case(
        name="no-text-layer",
        kind="无文本层（扫描/转曲）",
        local="proj.pdf",
        ocr=True,
        # The source text is Chinese, and there should be a lot of Chinese in the output. The residual English ratio has no quality meaning here: this article only pins
        # Connectivity of the function "No more entire orders failing".
        gate="connectivity",
        note="文字转曲的 23 页导出件：开 OCR 后应照常译出成品，而不是整单失败",
    ),
)

# Keep the test set (`split="holdout"`): three papers that have never been used to adjust the rules, the layout is deliberately staggered with the tuning batch
# (Mixed layout of super long and wide tables and footers/JMLR floating boxes/text appendices). The only meaning of its existence is to answer "Are rules only for
# tuning Those few articles are useful" - once you change `_skip_reason` according to its failure, it becomes the second tuning set,
# This layer of protection fails immediately. To adjust the rules on it, first add a new holdout.
#
# Allow it to be worse than tuning: residual English on holdout and a little more overflow are expected, that is what "haven't seen it yet"
# Price. What we should pay attention to here is "ridiculously bad" - such as entire types of layouts exiting or connectivity status changing.
HOLDOUT_CASES: tuple[Case, ...] = (
    Case(
        name="holdout-bert",
        kind="单栏（宽表与超长参考文献）",
        split="holdout",
        url="https://arxiv.org/pdf/1810.04805",
        note="BERT（NAACL，跨栏宽表多、页脚密、参考文献占一整页）",
    ),
    Case(
        name="holdout-dropout",
        kind="双栏 JMLR（浮动框）",
        split="holdout",
        url="https://arxiv.org/pdf/1207.0580",
        note="Dropout（JMLR，带框浮动图与表、公式多、行内引用密）",
    ),
    Case(
        name="holdout-batchnorm",
        kind="单栏 ICML（正文+附录）",
        split="holdout",
        url="https://arxiv.org/pdf/1502.03167",
        note="Batch Normalization（ICML，正文与附录表格混排、算法伪代码块）",
    ),
)

CASES: tuple[Case, ...] = TUNING_CASES + HOLDOUT_CASES
SPLITS: tuple[str, ...] = ("tuning", "holdout")

# --------------------------------------------------------------------------------------
#grab material
# --------------------------------------------------------------------------------------


def _fixture_path(case: Case, settings: Settings) -> Path:
    if case.local:
        return REPO_DIR / case.local
    return settings.workspace_dir / "fixtures" / case.filename


def _rasterize(source: Path, target: Path, pages: int, *, dpi: int, quality: int) -> None:
    """Save the previous `pages` page as a new PDF by rendering it as a JPEG bitmap at `dpi`: a zero-character, full-page image.

    `dpi` and JPEG `quality` are the only two knobs that can control "scan quality": the page size remains unchanged and only the pixel density is changed.
    and compression loss, so the low-quality group is "deteriorated" by clean files of the same format, and the only variable between the two groups is quality.
    """
    matrix = fitz.Matrix(dpi / 72, dpi / 72)
    with fitz.open(str(source)) as src, fitz.open() as out:
        for index in range(min(pages, src.page_count)):
            page = src[index]
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            stream = pixmap.tobytes("jpeg", jpg_quality=quality)
            new_page = out.new_page(width=page.rect.width, height=page.rect.height)
            new_page.insert_image(new_page.rect, stream=stream)
        out.save(str(target))


def fetch_case(case: Case, settings: Settings) -> Path:
    """The material is in place and returned to the local path; the existing download results are directly reused."""
    target = _fixture_path(case, settings)
    if target.exists() and target.stat().st_size > 0:
        return target
    if case.local:
        raise SystemExit(f"[{case.name}] 本地素材不存在：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if case.from_case:
        origin = next((c for c in CASES if c.name == case.from_case), None)
        if origin is None:
            raise SystemExit(f"[{case.name}] 派生源不存在：{case.from_case}")
        _rasterize(
            fetch_case(origin, settings),
            target,
            case.pages,
            dpi=case.raster_dpi,
            quality=case.raster_quality,
        )
        return target
    request = urllib.request.Request(case.url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
        data = response.read()
    if not data.startswith(b"%PDF"):
        raise SystemExit(f"[{case.name}] 下载到的不是 PDF（{case.url}）：前 16 字节 {data[:16]!r}")
    target.write_bytes(data)
    return target


def describe_pdf(path: Path) -> str:
    """Print the beginning of the homepage to use the human eye to confirm whether the downloaded is the target paper (it can be discovered on the spot if the arXiv ID is written incorrectly)."""
    with fitz.open(str(path)) as doc:
        pages = doc.page_count
        text = doc[0].get_text("text").strip().replace("\n", " ")[:100]
    return f"{pages} pages | {text.encode('ascii', 'backslashreplace').decode()}"


# --------------------------------------------------------------------------------------
# Indicators
# --------------------------------------------------------------------------------------


def numbers_lost(layout, translations: dict[str, str]) -> dict[str, list[str]]:
    """Check block by block whether the "numbers in the masked text" appear in the translation as they are (the first paragraph of the three-stage check).

    Normalization directly reuses `qa.number_gaps`: thousandth place, Unicode sign, scientific notation, placeholder number are all
    It will be handled uniformly over there. This script used to come with a `\\d+(?:[.,]\\d+)*`, which will drift away from the quality inspection rules sooner or later.
    So "how many numbers are missing in the table" and "how many numbers in the alarm don't match" are fighting each other, and no one can tell which one is correct.

    The comparison is `masked_text` instead of `raw_text`: formulas and references have been replaced by placeholders, and the placeholders on both sides
    It's one-to-one, so here we only focus on the text and numbers. The numbers in the formula are guaranteed by "preserving the original glyph" and are not subject to this rule.
    —— Otherwise, each protected formula will report a bunch of false deficiencies.

    Skipped blocks (tables, references, formula blocks) are not involved: they should not have been rewritten in the first place.
    """
    return number_gaps(layout.blocks_by_id(), translations)


def _quality_ratio(quality: dict, key: str) -> float | None:
    """Missing test returns `None` (unknown), not `0.0`.

    The old `0.0` default value would cause "not measured" to score full points on all the "smaller is better" metrics: the product would not be built at all,
    Or the quality inspection was not performed, and the ratios were all 0, which looked better than the baseline.
    """
    value = quality.get(key)
    return None if value is None else float(value)


def evaluate_quality(case: Case, payload: dict) -> tuple[bool | None, list[str], list[str]]:
    """According to the results of this round of quality gate review, return `(passed or not, out-of-boundary items, untested items)`.

    `Passed` is `None`, which means "not applicable": the connectivity use case does not judge the translation quality, or the process does not go to quality inspection at all.
    This link (`ocr_required`) - the latter is responsible for reporting errors by `execution_pass`, so there is no need to deduct it again here.

    Untested items will all be counted as failed: "No bad news" does not equal "good news" when indicators are missing. So the quality inspection was run but the field was empty.
    Yes, I can’t take the shortcut above, but write down `unknown` item by item.

    Number verification comes in: `numbers_lost` is the source → translation section (the model moves the numbers by itself), and the quality inspection will calculate it in the product
    The `numbers_output_lost` (backfill did not drop the numbers into the product) and `numbers_units_lost` (the numbers are still there,
    The unit is lost) are the last two paragraphs. `process.md` once characterized the ResNet batch as false positives, but "the text in the picture was mixed into the main text"
    It is a partition defect in itself. Writing it into the baseline as an acceptable number will only make the problem disappear, so if it is left here, it will not be judged.
    Stay on until repaired. It only affects `quality_pass` (the qual column in the table) and does not change the exit code.
    """
    if case.gate != "translation":
        return None, [], []
    if "quality" not in payload:
        # Not yet reached the quality inspection stage (`ocr_required`, etc.): there are no products to review, not applicable.
        return None, [], []
    quality = payload.get("quality") or {}

    violations: list[str] = []
    unknown: list[str] = []

    for key, limit in QUALITY_MAX_RATIO.items():
        value = _quality_ratio(quality, key)
        if value is None:
            unknown.append(key)
        elif value > limit:
            violations.append(f"{key}={value:.4f} 超过上限 {limit}")

    placeholder = _quality_ratio(quality, "placeholder_ok_ratio")
    if placeholder is None:
        unknown.append("placeholder_ok_ratio")
    elif placeholder < QUALITY_PLACEHOLDER_MIN:
        violations.append(
            f"placeholder_ok_ratio={placeholder:.4f} 低于 {QUALITY_PLACEHOLDER_MIN}"
            "（占位符对不上，公式/引用可能错位）"
        )

    if quality.get("page_count_match") is not True:
        # If the number of pages does not match, it is a flaw; if the field itself is missing, it will also be considered a failure (open source files cannot be read, etc.).
        violations.append(f"page_count_match={quality.get('page_count_match')!r}，输出页数与原文不一致")

    failed = quality.get("formula_layout_failed")
    if failed:
        # When the formula cannot be arranged, keep the original text in its entirety: the formula in the product is safe, but there is indeed no translation in that part, so it cannot be considered qualified.
        violations.append(f"{len(failed)} 个块的公式绕排失败、整块保留原文：{list(failed)[:5]}")

    drifted = quality.get("math_zone_drift")
    if drifted is None:
        unknown.append("math_zone_drift")
    elif drifted:
        # The inline formula glyphs should remain in place (the backfill is deliberately not erased), but if they don’t match up, they will be covered or moved away by the translation. Hard damage, no tolerance.
        violations.append(f"{len(drifted)} 个块的行内公式字形没原样留在产物里：{list(drifted)[:5]}")

    compliance = _quality_ratio(quality, "glossary_compliance")
    if compliance is None:
        # If there is no such key in the old record, it will be recorded as unknown - the term compliance rate is the same as other indicators. Missing test does not mean there is no problem.
        unknown.append("glossary_compliance")
    elif compliance < QUALITY_GLOSSARY_MIN:
        # "The model received the glossary but still wrote it according to its own translation method" was not visible before: the extracted statistics only reported how many terms were injected.
        missed = quality.get("glossary_violations") or []
        violations.append(
            f"glossary_compliance={compliance:.4f} 低于 {QUALITY_GLOSSARY_MIN}"
            f"（{len(missed)} 项没按约定译法写）：{list(missed)[:5]}"
        )

    # First paragraph: source → model translation. Report the block number and the number of discards, so that you can directly compare it with the original text.
    lost = payload.get("numbers_lost") or {}
    if lost:
        sample = {block: nums[:3] for block, nums in list(lost.items())[:3]}
        violations.append(f"{len(lost)} 个块的数字与原文对不上（模型改过/丢了数字）：{sample}")

    # The second and third paragraphs: translation → the actual wording of the final PDF. The whole value is lost and returned to the context of the previous row, and the unit is lost in a single column.
    for key, label in (
        ("numbers_output_lost", "译文里的数字没落进产物（回填丢数字）"),
        ("numbers_units_lost", "数值还在、单位丢了"),
    ):
        blocks = quality.get(key)
        if blocks is None:
            unknown.append(key)
        elif blocks:
            violations.append(f"{len(blocks)} 个块{label}：{list(blocks)[:5]}")

    return not violations and not unknown, violations, unknown


def settings_snapshot(settings: Settings) -> dict[str, object]:
    """The part of the configuration that will affect the product but is not included in the fingerprint extraction.

    Complementary to fingerprinting: what was changed on the extraction side (skip threshold, chart strategy, OCR configuration, original content) by
    `provenance.extract_fingerprint` answer; what has been changed on the backfill and translation side (change model, change prompt,
    Adjust high, dynamic quality inspection threshold) fingerprints are invisible - and they will also change residual English, overflow, and even task status
    `done` or `done_with_warnings`. If this is not recorded in the baseline, "the indicators have changed after changing the model" can only rely on human memory.

    Deliberately not duplicate existing fields in the fingerprint: duplication will cause "Adjust `min_block_chars` from 3 to 5" to be reported at the same time
    There are two items: "Fingerprint has changed" and "Configuration has changed". The reader has to do it himself to remove duplicates.
    """
    return {
        "chat_model": settings.chat_model,
        "prompt_version": settings.prompt_version,
        "temperature": settings.temperature,
        "source_lang": settings.source_lang,
        "target_lang": settings.target_lang,
        "line_height_ratio": settings.line_height_ratio,
        "glossary_max_terms": settings.glossary_max_terms,
        "qa_max_untranslated_ratio": settings.qa_max_untranslated_ratio,
        "qa_max_overflow_ratio": settings.qa_max_overflow_ratio,
        "qa_max_min_size_ratio": settings.qa_max_min_size_ratio,
        "qa_font_shrink_ratio": settings.qa_font_shrink_ratio,
        "qa_max_font_shrink_ratio": settings.qa_max_font_shrink_ratio,
        "qa_max_residual_english_ratio": settings.qa_max_residual_english_ratio,
        "qa_max_non_target_drift": settings.qa_max_non_target_drift,
        "qa_max_position_drift": settings.qa_max_position_drift,
        "qa_min_glossary_compliance": settings.qa_min_glossary_compliance,
        "qa_max_file_growth": settings.qa_max_file_growth,
    }


def summarize(case: Case, source: Path, payload: dict, settings: Settings) -> dict[str, object]:
    """Divide the results of one round into "those items compared in the baseline" and give three conclusions for this round. """
    quality = payload.get("quality") or {}
    rewrite = payload.get("rewrite") or {}
    lost = payload.get("numbers_lost") or {}
    status = str(payload["status"])
    quality_pass, violations, unknown = evaluate_quality(case, payload)
    return {
        "status": status,
        # Which group does this article belong to. The purpose of writing the baseline is to let people know at a glance "which results were seen when adjusting the rules" when looking back at the baseline file.
        "split": case.split,
        # The page range of smoke run (page number starting from 0, None = the entire article). Note not for yourself: the pile of ratios above only covers
        # For these pages, people who read the record must know this first, so that they will not regard "one page is correct" as "the whole article is correct".
        "pages_scope": payload.get("pages_scope"),
        # This round was run under which input, which set of extraction criteria, and which set of configuration. Comparability between baselines is judged by it,
        # Don’t rely on others to remember “which version of the model was the last time I ran it”.
        "provenance": {
            "extract_fingerprint": payload.get("extract_fingerprint"),
            "input_hash": pdf_content_hash(source),
            "algorithm_version": EXTRACT_ALGORITHM_VERSION,
            "settings": settings_snapshot(settings),
        },
        "counts": {
            "pages": quality.get("source_pages"),
            "blocks": payload.get("blocks"),
            "translatable": payload.get("translatable"),
            "unique_texts": payload.get("unique_texts"),
            "written": rewrite.get("written"),
        },
        "ratios": {
            "untranslated_ratio": _quality_ratio(quality, "untranslated_ratio"),
            "overflow_ratio": _quality_ratio(quality, "overflow_ratio"),
            "min_size_ratio": _quality_ratio(quality, "min_size_ratio"),
            "font_shrink_ratio": _quality_ratio(quality, "font_shrink_ratio"),
            "residual_english_ratio": _quality_ratio(quality, "residual_english_ratio"),
            "non_target_drift": _quality_ratio(quality, "non_target_drift"),
            "position_drift": _quality_ratio(quality, "position_drift"),
            "file_growth": _quality_ratio(quality, "file_growth"),
            # The bigger the term compliance rate, the better, but `compare` compares `ratios` according to "cannot become larger". Put it here and it will
            # Report "Compliance rate increased from 90% to 100%" as a regression, so it only enters the `lists` and quality gate below,
            # Do not put in `ratios`.
        },
        "glossary": {
            "terms_expected": quality.get("glossary_terms_expected"),
            "compliance": _quality_ratio(quality, "glossary_compliance"),
        },
        "placeholder_ok_ratio": _quality_ratio(quality, "placeholder_ok_ratio"),
        "lists": {
            "overflow": sorted(rewrite.get("overflow") or []),
            "missing_glyph": sorted(rewrite.get("kept_missing_glyph") or []),
            "untranslated": sorted(rewrite.get("untranslated") or []),
            "formula_layout_failed": sorted(quality.get("formula_layout_failed") or []),
            # Font check for inline formula reserved areas: `formula_layout_failed` only covers "cannot be wrapped around, retain the original text in its entirety"
            # This is a safe fallback. If the formula is covered by the translation or erased by mistake, it will turn green. If not empty, it means regression (`compare` item-by-item difference).
            "math_zone_drift": sorted(quality.get("math_zone_drift") or []),
            "placeholder_mismatch": sorted(quality.get("placeholder_mismatch") or []),
            "residual_english": sorted(quality.get("residual_english") or []),
            "font_shrink": sorted(quality.get("font_shrink_hits") or []),
            "untranslated_pages": sorted(quality.get("untranslated_pages") or []),
            # The second and third paragraphs of the three-paragraph check (translation → actual wording in the final PDF). Put it in `lists` and it will automatically be
            # `compare` One-by-one difference: if a new number or a new unit is lost in the product, it is considered a regression.
            # There is no place in the first paragraph: it is the same thing as `numbers_lost` below. If you repeat it, it will be reported twice.
            "numbers_output_lost": sorted(quality.get("numbers_output_lost") or []),
            "numbers_units_lost": sorted(quality.get("numbers_units_lost") or []),
            # Details of terms that are not written according to the agreed translation method (`block number original text→conventional translation`). Non-empty extra entrance to the quality gate, here are the items
            # The difference is to make it possible to see that "the same batch of terms is wrong in other blocks this round".
            "glossary_violations": sorted(quality.get("glossary_violations") or []),
        },
        "numbers_lost": {block: nums for block, nums in sorted(lost.items())},
        "verdict": {
            # Whether the process is completed. `done_with_warnings` is also considered finished: the product can be downloaded, and the quality will be judged separately.
            "execution_pass": status in case.expect,
            # `None` = not applicable (connectivity use case, or no reviewable product produced in this round).
            "quality_pass": quality_pass,
            "quality_violations": violations,
            "quality_unknown": unknown,
            # Can only be filled in after comparing with the baseline, see `_run`.
            "regression_pass": None,
        },
        "cost_estimate": payload.get("cost_estimate", 0.0),
        "elapsed_seconds": payload.get("elapsed_seconds", 0.0),
        # Block-level failure (call failure/exhaustion of placeholder retries) means that this round of translation has not been completed, and the product is worse than "what it should be"
        # A piece of translation is missing. The baseline is recorded for the `--update-baseline` gate: use cases that have not passed the gate are not allowed to be entered into the database.
        "failed": int(payload.get("failed") or 0),
        "failures": dict(payload.get("failures") or {}),
    }


def _settings_diff(base: object, now: object) -> list[str]:
    """The difference between the two configuration snapshots; if either side is not a dictionary (the old baseline has not yet recorded this item), an empty table will be returned.

    Returning an empty table means "no difference can be seen", not "confirmation that there is no difference"; the old baseline will be used the next time `--update-baseline`
    This item will be made up, and the previous silence only lasts for one round.
    """
    if not isinstance(base, dict) or not isinstance(now, dict):
        return []
    return [
        f"{key}: {base.get(key)} → {now.get(key)}"
        for key in sorted(set(base) | set(now))
        if base.get(key) != now.get(key)
    ]


def compare(case: Case, baseline: dict, current: dict) -> tuple[list[str], list[str]]:
    """Return (regression item, prompt item). The prompt item is not considered a failure, it only prompts that the baseline can be updated.

    Unmeasured (`None`) are always recorded as regression terms: missing indicators cannot be regarded as "the same as the baseline", otherwise the product will not be generated.
    If the quality inspection is not run, the product will pass silently.

    The connectivity use case (`gate != "translation"`) only compares the status and the number of blocks: it does not judge the translation quality in the first place
    (`quality_pass` is always `None`), and then comparing it with the residual English and the overflow list, it is equivalent to changing the inherent characteristics of this type of input.
    55% residual English reporting is back - no one can fix what is reported, it will only drown out the real signal.

    Entries with the `known_issues` tag in the baseline are not counted as "new regressions", but are still reported as "not yet fixed" once in each round:
    The purpose of tags is to avoid repeated screen swiping, not to make the problem disappear. When an item no longer appears, it says "can be removed."
    """
    failures: list[str] = []
    notes: list[str] = []

    if baseline["status"] != current["status"]:
        failures.append(
            f"状态变了：基线 {baseline['status']} → 现在 {current['status']}"
            "（若是有意的行为变更，跑一次 --update-baseline）"
        )
        return failures, notes

    base_prov = baseline.get("provenance") or {}
    now_prov = current.get("provenance") or {}
    base_fp = base_prov.get("extract_fingerprint")
    now_fp = now_prov.get("extract_fingerprint")
    if base_fp and now_fp and base_fp != now_fp:
        # Fingerprint contains input hash and extraction algorithm/OCR/chart strategy version. If it changes, it means that this round and the baseline are not the same set of criteria.
        # The difference must be seen first as "changing the ruler", rather than as backfill degradation.
        notes.append("抽取指纹与基线不同（输入被换过，或抽取/OCR/图表等策略改过），本次差异需人工确认")

    # Fingerprint combines four things into a hash, and it is unclear whether the input has changed or the rules have changed - these three points explain the reasons clearly.
    # Prevent people from guessing based on a series of fingerprints. Neither of them will be considered a failure: the difference after changing the input/configuration should not be considered a regression of page backfill.
    base_alg, now_alg = base_prov.get("algorithm_version"), now_prov.get("algorithm_version")
    if base_alg and now_alg and base_alg != now_alg:
        notes.append(f"抽取算法版本与基线不同：{base_alg} → {now_alg}（判据换了版本）")
    base_hash, now_hash = base_prov.get("input_hash"), now_prov.get("input_hash")
    if base_hash and now_hash and base_hash != now_hash:
        notes.append("输入哈希与基线不同（同名素材被换过）")
    settings_diff = _settings_diff(base_prov.get("settings"), now_prov.get("settings"))
    if settings_diff:
        # Fingerprint invisible backfill and translation side configuration (model, prompt, row height, quality inspection threshold). Don't say a word here,
        # The next person will look for a change in the code that doesn't exist.
        notes.append("配置与基线不同（不是代码改动引起的）：" + "；".join(settings_diff))

    for key, base in baseline["counts"].items():
        now = current["counts"].get(key)
        if now is None:
            failures.append(f"{key} 未测（unknown），不能视为通过")
            continue
        if base is None:
            # This item is missing in the old baseline (it was not backfilled in the first round of adding indicators): using it to calculate the lower limit will directly cause a TypeError.
            notes.append(f"{key} 基线未测、本轮为 {now}（可更新基线）")
            continue
        floor = float(base) * (1 - COUNT_TOLERANCE)
        if float(now) < floor:
            failures.append(f"{key} 退化：{base} → {now}（下限 {floor:.1f}）")

    if case.gate != "translation":
        notes.append("本用例只验功能连通性，质量类指标（比例、清单、数字）不参与基线比对")
        return failures, notes

    for key, base in baseline["ratios"].items():
        now = current["ratios"].get(key)
        if now is None:
            failures.append(f"{key} 未测（unknown），不能视为通过")
            continue
        if base is None:
            notes.append(f"{key} 基线未测、本轮为 {now}（可更新基线）")
            continue
        if float(now) > float(base) + RATIO_TOLERANCE:
            failures.append(f"{key} 越界：{base} → {now}")

    base_ph = baseline.get("placeholder_ok_ratio")
    now_ph = current.get("placeholder_ok_ratio")
    if now_ph is None:
        failures.append("placeholder_ok_ratio 未测（unknown），不能视为通过")
    elif base_ph is not None and float(now_ph) < float(base_ph) - PLACEHOLDER_TOLERANCE:
        failures.append(f"placeholder_ok_ratio 下降：{base_ph} → {now_ph}")

    known = baseline.get("known_issues") or {}
    known_lists = {
        key: {json.dumps(v, ensure_ascii=False) for v in values}
        for key, values in (known.get("lists") or {}).items()
    }
    known_lost = {
        (block, num)
        for block, nums in (known.get("numbers_lost") or {}).items()
        for num in nums
    }

    for key, base_values in baseline["lists"].items():
        base_set = {json.dumps(v, ensure_ascii=False) for v in base_values}
        flagged = known_lists.get(key, set())
        added = [
            v
            for v in current["lists"].get(key, [])
            if json.dumps(v, ensure_ascii=False) not in base_set
            and json.dumps(v, ensure_ascii=False) not in flagged
        ]
        if added:
            failures.append(f"{key} 新增 {len(added)} 条：{added[:5]}")

    for key, flagged in sorted(known_lists.items()):
        now_set = {json.dumps(v, ensure_ascii=False) for v in current["lists"].get(key, [])}
        still = [json.loads(v) for v in sorted(flagged & now_set)]
        if still:
            notes.append(f"{key} 待修未修 {len(still)} 条：{still[:5]}")
        gone = [json.loads(v) for v in sorted(flagged - now_set)]
        if gone:
            notes.append(f"{key} 有 {len(gone)} 条待修标签已修好，可移除：{gone[:5]}")

    base_lost = {
        (block, num) for block, nums in baseline["numbers_lost"].items() for num in nums
    }
    now_lost = {(block, num) for block, nums in current["numbers_lost"].items() for num in nums}
    added_lost = sorted(item for item in now_lost - base_lost if item not in known_lost)
    if added_lost:
        failures.append(f"块内数字丢失新增 {len(added_lost)} 处：{added_lost[:5]}")
    if base_lost - now_lost:
        notes.append(f"块内数字丢失减少 {len(base_lost - now_lost)} 处（可更新基线）")
    still_lost = sorted(known_lost & now_lost)
    if still_lost:
        notes.append(f"块内数字丢失待修未修 {len(still_lost)} 处：{still_lost[:5]}")
    gone_lost = sorted(known_lost - now_lost)
    if gone_lost:
        notes.append(f"块内数字丢失有 {len(gone_lost)} 处待修标签已修好，可移除：{gone_lost[:5]}")

    return failures, notes


# --------------------------------------------------------------------------------------
# Run an article
# --------------------------------------------------------------------------------------


def _scope_pages(layout: DocumentLayout, pages: frozenset[int]) -> DocumentLayout:
    """Cut the layout to the specified pages (page numbers starting from 0) for cheap smoke testing.

    `page_count` retains its original value: it describes "how many pages does the source file have", `audit` reconciles it with the number of pages in the product, and the product is always
    Complete copy (`rewrite_pdf` opens the source file and writes page by page, leaving the pages not in the layout as they are). What is changed here is just "which pages
    "Leave it to translation and quality inspection", not "How many pages does the product have?"
    """
    return DocumentLayout(
        doc_id=layout.doc_id,
        pdf_path=layout.pdf_path,
        page_count=layout.page_count,
        pages=[page for page in layout.pages if page.page in pages],
        placeholders=layout.placeholders,
        stats=dict(layout.stats),
        coordinate_space=layout.coordinate_space,
    )


async def run_case(
    case: Case,
    settings: Settings,
    source: Path,
    *,
    refresh_layout: bool = False,
    pages: frozenset[int] | None = None,
) -> dict[str, object]:
    layout_file = settings.workspace_dir / "acceptance" / "layout" / f"{case.name}.json"
    reuse = layout_file.exists() and not refresh_layout
    if reuse:
        layout, ctx = await asyncio.to_thread(load_layout, layout_file)
        # The fingerprint is different (the original has been replaced, the extraction algorithm version has changed, the OCR configuration or chart/formula/reference strategy has changed)
        # It cannot be reused, otherwise the layout under the old criteria will be read back, and what you will see is a false return.
        reuse = not await asyncio.to_thread(layout_stale_reason, layout, source, settings)
    if not reuse:
        layout, ctx = await asyncio.to_thread(extract_layout, source, settings)
        await asyncio.to_thread(save_layout, layout, layout_file)
    if pages is not None:
        # Smoke: Cut before "sent to translation". The layout is still based on the full text - the criteria for columns, tables, and picture frames depend on the entire page or even
        # In the entire context, if you only extract one page, you will not be able to test the real criterion. By taking it out and cutting it, you only save money on the model section.
        layout = _scope_pages(layout, pages)

    translatable = sum(1 for block in layout.iter_blocks() if block.translatable)
    ocr_pages = [int(page) for page in (layout.stats.get("ocr_required_pages") or [])]
    ocr_done = [int(page) for page in (layout.stats.get("ocr_pages") or [])]
    if pages is not None:
        # The OCR list comes from the stats extracted from the full text, and is cropped to match the actual pages processed in this round.
        ocr_pages = [page for page in ocr_pages if page in pages]
        ocr_done = [page for page in ocr_done if page in pages]
    payload: dict[str, object] = {
        "case": case.name,
        "kind": case.kind,
        "note": case.note,
        "source": str(source),
        "blocks": len(list(layout.iter_blocks())),
        "translatable": translatable,
        "ocr_required_pages": ocr_pages,
        "ocr_pages": ocr_done,
        "reused_layout": reuse,
        # The page range of smoke run (page number starting from 0, None = the entire article). The summary is written so that "this record only covers a few pages."
        # It is well-documented, rather than recalling by looking through the command history.
        "pages_scope": sorted(pages) if pages is not None else None,
        # This round of input hash + extraction algorithm version + OCR/chart/formula strategy are written into the baseline: will the next comparison be the same?
        # The same input and the same set of criteria must be seen from the baseline file itself, rather than relying on people to remember "whether --refresh-layout was added last time".
        "extract_fingerprint": await asyncio.to_thread(extract_fingerprint, source, settings),
    }
    if ocr_pages and layout.stats.get("blocks", 0) == 0:
        # The same criterion as jobs.py: PDFs without text layers are only marked without hard translation. I turned on OCR and got here.
        # It means that the text is not obtained in the recognition step, and "OCR is not turned on" are two different faults.
        payload.update(
            {
                "status": "ocr_required",
                "reason": "ocr_found_nothing" if case.ocr else "no_text_layer",
            }
        )
        return payload

    result = await TranslationPipeline(settings).run(layout, ctx)
    output = settings.workspace_dir / "acceptance" / "outputs" / f"{case.name}_zh.pdf"
    output.parent.mkdir(parents=True, exist_ok=True)
    rewrite = await asyncio.to_thread(
        rewrite_pdf, source, output, layout, ctx, result.translations, settings
    )
    report = await asyncio.to_thread(
        audit, source, output, layout, ctx, result.translations, rewrite, settings
    )
    stats = result.stats.as_dict()
    payload.update(
        {
            # Same caliber as jobs.py: Quality inspection out of bounds does not change product availability, only downgrades the status. The acceptance side is also copied.
            # Otherwise "acceptance is always done" will cover up the alarm status in the real task.
            "status": "done_with_warnings" if report.warnings else "done",
            "output": str(output),
            "font": rewrite.font_name,
            "font_source": rewrite.font_source,
            "unique_texts": stats["unique_texts"],
            "cache_hits": stats["cache_hits"],
            "cache_misses": stats["cache_misses"],
            "requests": stats["requests"],
            "failed": stats["failed"],
            "failures": result.failures,
            "cost_estimate": stats["cost_estimate"],
            "elapsed_seconds": stats["elapsed_seconds"],
            "rewrite": {
                "written": len(rewrite.written),
                "overflow": list(rewrite.overflow),
                "kept_missing_glyph": list(rewrite.kept_missing_glyph),
                "untranslated": list(rewrite.untranslated),
                "formula_layout_failed": list(rewrite.formula_layout_failed),
            },
            "quality": report.as_dict(),
            "numbers_lost": numbers_lost(layout, result.translations),
        }
    )
    return payload


# --------------------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------------------


def _verdict_label(value: object) -> str:
    """Display of three-state conclusions: True/False/None (None = not applicable or not tested)."""
    if value is None:
        return "n/a"
    return "PASS" if value else "FAIL"


def _fmt(value: object, spec: str = ".2f", suffix: str = "") -> str:
    """`None` is "untested" and is displayed as `?` - don't let it pass with a number like 0. """
    return "?" if value is None else f"{float(value):{spec}}{suffix}"


def _pct(value: object) -> str:
    """The proportion is displayed as a percentage; `None` (not measured) displays `?`. """
    return "?" if value is None else f"{float(value) * 100:.2f}"


def _landed_block_count(summary: dict) -> int:
    """Translation→How many pieces are involved in the two paragraphs of the product (the number falls into the product + the value is still there but the unit is lost).

    The old baseline does not have these two keys, `.get` catches up: there is no need to distinguish between the missing field and "0 position" here, this column is for the two subkeys
    For the total, the actual judgment is done item by item in `evaluate_quality`, and the missing fields are counted as `unknown`.
    """
    lists = summary.get("lists") or {}
    return len(lists.get("numbers_output_lost") or []) + len(lists.get("numbers_units_lost") or [])


def _print_table(rows: list[dict[str, object]]) -> None:
    header = (
        f"{'case':<16}{'exec':<6}{'qual':<6}{'regr':<6}{'pages':>6}{'blocks':>7}{'transl':>7}"
        f"{'written':>8}{'untr%':>7}{'ovf%':>7}{'resid%':>8}{'ph%':>7}"
        f"{'lost':>6}{'land':>6}{'cost':>7}"
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        summary = row["summary"]
        counts, ratios, verdict = summary["counts"], summary["ratios"], summary["verdict"]
        lost = sum(len(nums) for nums in summary["numbers_lost"].values())
        landed = _landed_block_count(summary)
        ph = summary.get("placeholder_ok_ratio")
        pages_label = _fmt(counts["pages"], ".0f")
        scope = summary.get("pages_scope")
        if scope:
            # When smoking, `counts['pages']` is the number of pages in the source file (quality inspection will check it with the number of product pages). Only reporting 12 will make people
            # I thought the entire article had been translated; it was written as `1/12` and I could tell at a glance how many pages this round covered.
            pages_label = f"{len(scope)}/{pages_label}"
        print(
            f"{row['case']:<16}{'ok' if verdict['execution_pass'] else 'fail':<6}"
            f"{_verdict_label(verdict['quality_pass']):<6}"
            f"{_verdict_label(verdict['regression_pass']):<6}"
            f"{pages_label:>6}{_fmt(counts['blocks'], '.0f'):>7}"
            f"{_fmt(counts['translatable'], '.0f'):>7}{_fmt(counts['written'], '.0f'):>8}"
            f"{_pct(ratios['untranslated_ratio']):>7}{_pct(ratios['overflow_ratio']):>7}"
            f"{_pct(ratios['residual_english_ratio']):>8}"
            f"{_pct(ph):>7}{lost:>6}{landed:>6}{_fmt(summary['cost_estimate'], '.2f'):>7}"
        )
    print(
        "exec=流程跑完 / qual=质量达标 / regr=不比基线退化（n/a=不适用或未测，?=未测）"
        "；lost=源→译文丢的数字处数 / land=译文→产物没落下去或丢了单位的块数"
        "（两者都进门：有就判 qual 不过，明细见 summary.json）"
    )


def _diff_note(old: dict | None, new: dict) -> str:
    """Write down "what has changed in this round compared to the old baseline" in one sentence, and save it into the file along with the new baseline.

    "Updating the baseline" can most easily become an action to eliminate the problem: looking back later, `numbers_lost` has changed from 28 to 6.
    No one knows if it was fixed or if it was written in as an acceptable number. The difference description is written in the baseline, follow the baseline.
    """
    if not old:
        return "首次记录，无旧基线可比。"
    parts: list[str] = []
    if old.get("status") != new.get("status"):
        parts.append(f"状态 {old.get('status')} → {new.get('status')}")
    old_fp = (old.get("provenance") or {}).get("extract_fingerprint")
    new_fp = (new.get("provenance") or {}).get("extract_fingerprint")
    if old_fp and new_fp and old_fp != new_fp:
        parts.append("抽取指纹变了（输入或抽取/OCR/图表等策略改过）")
    # The fingerprint only says "changed", not "which item has changed". The following three items break down the reasons, write them into the baseline file, and follow the baseline——
    # Otherwise, the next person will only know "the ruler was changed at that time" and not know which ruler was changed.
    old_prov = old.get("provenance") or {}
    new_prov = new.get("provenance") or {}
    if old_prov.get("algorithm_version") != new_prov.get("algorithm_version"):
        parts.append(
            f"抽取算法版本 {old_prov.get('algorithm_version')} → {new_prov.get('algorithm_version')}"
        )
    if old_prov.get("input_hash") and new_prov.get("input_hash") and (
        old_prov["input_hash"] != new_prov["input_hash"]
    ):
        parts.append("输入哈希变了（原件被换过）")
    changed_settings = _settings_diff(old_prov.get("settings"), new_prov.get("settings"))
    if changed_settings:
        parts.append("配置变更：" + "；".join(changed_settings))
    old_counts, new_counts = old.get("counts") or {}, new.get("counts") or {}
    for key, value in new_counts.items():
        if old_counts.get(key) != value:
            parts.append(f"{key} {old_counts.get(key)} → {value}")
    old_ratios, new_ratios = old.get("ratios") or {}, new.get("ratios") or {}
    for key, value in new_ratios.items():
        if old_ratios.get(key) != value:
            parts.append(f"{key} {old_ratios.get(key)} → {value}")
    for key, values in (new.get("lists") or {}).items():
        before = len((old.get("lists") or {}).get(key) or [])
        if before != len(values):
            parts.append(f"{key} {before} → {len(values)} 条")
    before_lost = sum(len(nums) for nums in (old.get("numbers_lost") or {}).values())
    after_lost = sum(len(nums) for nums in (new.get("numbers_lost") or {}).values())
    if before_lost != after_lost:
        parts.append(f"numbers_lost {before_lost} → {after_lost} 处")
    return "；".join(parts) + "。" if parts else "与旧基线一致。"


def _blocking_failures(summary: dict) -> list[tuple[str, str]]:
    """The block level that is "not a rejection" in this round fails and returns `[(block, reason)]`.

    Rejection ("the model determines that there is no translation content") does not count: that is a definite conclusion that "this piece should not be translated in the first place", and retaining the original text is exactly
    Expected result: `no-text-layer` type of twists will have one in each round. The rest (call failure, placeholder retries exhausted,
    The context is too long) are all "should have a translation but didn't get it." This round of translation has not been completed and cannot be used as a baseline.
    """
    failures = summary.get("failures") or {}
    return sorted(
        (block, reason) for block, reason in failures.items() if not refusal_reason(reason)
    )


def _load_baseline() -> dict[str, dict]:
    if not BASELINE_PATH.exists():
        return {}
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["cases"]


def _save_baseline(cases: dict[str, dict]) -> None:
    BASELINE_PATH.write_text(
        json.dumps({"version": 1, "cases": cases}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _selected(cases: list[Case], prefixes: list[str]) -> list[Case]:
    if not prefixes:
        return cases
    picked = [case for case in cases if any(case.name.startswith(p) for p in prefixes)]
    missing = [p for p in prefixes if not any(case.name.startswith(p) for case in cases)]
    if missing:
        raise SystemExit(f"清单里没有这些素材：{missing}；可选 {[c.name for c in cases]}")
    return picked


def _by_split(cases: list[Case], split: str) -> list[Case]:
    """Filter by `tuning` / `holdout` group; `all` means both.

    Used in combination with `--case` (first by group, then by name prefix). Empty results are not let go silently: I didn’t find out until halfway through
    "Oh, I wrote --split wrong, so I didn't run the article." It's more troublesome than reporting an error directly.
    """
    if split == "all":
        return cases
    picked = [case for case in cases if case.split == split]
    if not picked:
        raise SystemExit(f"没有 split={split} 的素材；可选 {'/'.join(SPLITS)} 或 all")
    return picked


def _ocr_engine_available() -> bool:
    """Does this machine have RapidOCR installed?

    `rapidocr-onnxruntime` is an optional dependency (`requirements.txt` is not installed by default): OCR is turned off by default, clean machine
    There is no need to memorize an onnxruntime for the four scanned materials. When the scan is not installed, the entire use case is skipped instead of the entire round of acceptance.
    Judge it as a failure - that would mean "failed" as "broken". Skipping must be printed, otherwise it will be passed silently.
    """
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except Exception:
        return False
    return True


async def _run(args: argparse.Namespace, settings: Settings) -> int:
    baseline = _load_baseline()
    pages = _parse_pages(args.pages)
    rows: list[dict[str, object]] = []
    results: dict[str, dict] = {}
    failures: list[str] = []
    notes: list[str] = []
    skipped_ocr: list[str] = []
    ocr_ready = _ocr_engine_available()

    selected = _by_split(_selected(list(CASES), args.case), args.split)
    for case in selected:
        if case.ocr and not ocr_ready:
            # Skip instead of fail: The OCR link has not been tested in this round, so the word "pass" cannot appear in the conclusion.
            skipped_ocr.append(case.name)
            continue
        source = fetch_case(case, settings)
        # Only scanned materials enable OCR: keep the rest of the materials off by default to avoid in vain recognition overhead.
        case_settings = replace(settings, ocr_engine="rapidocr") if case.ocr else settings
        scope_note = ""
        if pages is not None:
            scope_note = " | 冒烟只跑第 " + "、".join(str(page + 1) for page in sorted(pages)) + " 页"
        print(f"== {case.name} ({case.kind}) [{case.split}] | {describe_pdf(source)}{scope_note}")
        payload = await run_case(
            case, case_settings, source, refresh_layout=args.refresh_layout, pages=pages
        )
        summary = summarize(case, source, payload, case_settings)
        verdict = summary["verdict"]

        if not verdict["execution_pass"]:
            # The process is not completed (`ocr_required` / `failed`): This is a functional connectivity issue and is reported separately from quality.
            failures.append(
                f"[{case.name}] 流程未完成：期望 {'/'.join(case.expect)}，实际 {summary['status']}"
            )

        base = baseline.get(case.name)
        if pages is not None:
            # Smoke only ran through these pages: the rest of the pages are still in English, and the return column is left blank instead of judging "no degradation" - untested areas
            # Don't pass it off as "passed".
            verdict["regression_pass"] = None
        elif args.update_baseline or base is None:
            # There is no comparable object (first run), or this round itself is the new baseline: leave the regression column blank, no need to pretend to be "passed".
            verdict["regression_pass"] = None
        else:
            case_failures, case_notes = compare(case, base, summary)
            verdict["regression_pass"] = not case_failures
            failures.extend(f"[{case.name}] {item}" for item in case_failures)
            notes.extend(f"[{case.name}] {item}" for item in case_notes)

        if summary["status"] == "ocr_required":
            print(f"   -> ocr_required：{payload.get('reason')}（未进入翻译）")
        else:
            ocr_note = ""
            if payload.get("ocr_pages"):
                ocr_note = f"OCR 识别 {len(payload['ocr_pages'])} 页，"
            print(
                f"   -> {ocr_note}版面 {'复用缓存' if payload.get('reused_layout') else '重新抽取'}"
                f"（指纹 {str(payload.get('extract_fingerprint'))[:12]}），"
                f"cache {payload['cache_hits']}命中/{payload['cache_misses']}未命中，"
                f"失败 {payload['failed']}，耗时 {payload['elapsed_seconds']}s，"
                f"费用 {payload['cost_estimate']} 元"
            )
            if payload.get("failures"):
                print(f"   -> 失败块：{list(payload['failures'].items())[:3]}")
        print(
            "   -> 产物 "
            + (payload.get("output") or "（无）").replace("\\", "/")
        )
        print(
            f"   -> 流程 {'通过' if verdict['execution_pass'] else '未通过'} | "
            f"质量 {_verdict_label(verdict['quality_pass'])} | "
            f"回归 {_verdict_label(verdict['regression_pass'])}"
        )
        for item in verdict["quality_violations"]:
            print(f"      质量越界：{item}")
        if verdict["quality_unknown"]:
            print(f"      未测指标（按不通过计）：{'、'.join(verdict['quality_unknown'])}")
        if verdict["quality_pass"] is None and case.gate == "connectivity":
            print("      本用例只验功能连通性，不参与翻译质量判定")
        rows.append({"case": case.name, "summary": summary})
        results[case.name] = summary

    if args.update_baseline:
        merged = dict(baseline)
        kept = 0
        skipped: list[str] = []
        for name, summary in results.items():
            if not summary["verdict"]["execution_pass"]:
                # The process has not been completed (the status is not in `case.expect`): There is no comparable product in this round. put a portion
                # Freezing the empty list into a baseline is equivalent to using "no bad news" as "good news", which is inconsistent with the "unmeasured indicators" of this tool.
                # Fail meter" is the same rule. Keep the old baseline and run again in the next round.
                skipped.append(f"{name}：流程未跑完（状态 {summary['status']}）")
                continue
            blocked = _blocking_failures(summary)
            if blocked:
                # An untranslated round cannot be used as a baseline: block-level failure will leave untranslated blocks, and freezing them as baselines is equivalent to "failure status"
                # Establish a standard - in the future, if it is really repaired, it will be displayed as "improvement", but if it is really degraded, it may be covered by this layer of noise.
                # (This is exactly what happened in `process.md`’s note of “SSLError solidified after only half of the translation.”) This article
                # Keep the old baseline and run again in the next round; if the first run fails and there is no old baseline, it will not be included in the database.
                skipped.append(
                    f"{name}：{len(blocked)} 个块没译成，例如 {blocked[0][0]}（{blocked[0][1][:60]}）"
                )
                continue
            old = baseline.get(name) or {}
            entry = dict(summary)
            if old.get("known_issues"):
                # Tags are judged by people one by one and cannot be discarded just because of "re-running": discarding is equivalent to whitewashing the items to be repaired.
                # This is exactly what happened after `process.md` mixed the text in the image into the text and classified it as a false positive.
                entry["known_issues"] = old["known_issues"]
                kept += 1
            entry["diff_note"] = _diff_note(old, summary)
            merged[name] = entry
        _save_baseline(merged)
        print(f"\n基线已写入 {BASELINE_PATH}（{len(merged)} 篇，保留 {kept} 篇的待修标签）")
        if skipped:
            print("以下用例这一轮没译完，未写入基线（保留旧基线，下轮重跑）：")
            for item in skipped:
                print(f"  - {item}")

    summary_path = settings.workspace_dir / "acceptance" / (
        "summary_smoke.json" if pages is not None else "summary.json"
    )
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps({"cases": results, "failures": failures}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print()
    _print_table(rows)
    for note in notes:
        print(f"note: {note}")
    if skipped_ocr:
        print(
            "\n跳过 OCR 用例（本机没装 rapidocr-onnxruntime）："
            + "、".join(skipped_ocr)
            + "\n      「扫描件进得来」这一条本轮没有验证，别把这份结论当成六类版式都过了。"
            "\n      要补跑：python -m pip install rapidocr-onnxruntime 后重跑本命令。"
        )
    if failures:
        # There is no comparison in the column that returns when there is smoke. There are only problems like "the process is not completed". If the title still says "return item", it will point in the wrong direction.
        print("\n未通过项：" if pages is not None else "\n回归项：")
        for item in failures:
            print(f"  - {item}")
    if pages is not None:
        print(
            "\n冒烟：只跑了第 "
            + "、".join(str(page + 1) for page in sorted(pages))
            + " 页，其余页保持英文；不与基线比回归，也未写基线，整篇结论仍要跑一次完整的 `run`。"
            "\n      质量栏别当过关凭证：一页只有十来个块，5% 这类比率阈值一两个块就能顶破"
            "（比如本来就该保留的英文专名），它只用来把问题块定位出来。"
        )
    print(f"\n明细：{summary_path}")
    if args.update_baseline or not baseline:
        if not baseline:
            print("还没有基线：确认上面这轮结果合理后，跑一次 `run --update-baseline` 固化。")
        return 0
    return 1 if failures else 0


def _show() -> int:
    baseline = _load_baseline()
    if not baseline:
        print(f"还没有基线：{BASELINE_PATH} 不存在，先跑 `run --update-baseline`。")
        return 0
    for name, summary in baseline.items():
        counts = summary["counts"]
        ratios = summary["ratios"]
        verdict = summary.get("verdict") or {}
        if verdict:
            exec_label = "ok" if verdict.get("execution_pass") else "fail"
            qual_label = _verdict_label(verdict.get("quality_pass"))
            regr_label = _verdict_label(verdict.get("regression_pass"))
        else:
            # The old baseline written before the three-state conclusion is introduced: the process conclusion is pushed according to the state, quality and regression are not recorded, marked `?`
            # instead of `n/a` - that is "intentionally not applicable", which is not the same thing as "this field did not exist at the time".
            exec_label = "ok" if summary.get("status") in ("done", "done_with_warnings") else "fail"
            qual_label = regr_label = "?"
        print(
            f"{name:<16}{summary['status']:<20}"
            f"exec={exec_label:<5}"
            f"qual={qual_label:<5}"
            f"regr={regr_label:<5}"
            f"pages={_fmt(counts.get('pages'), '.0f'):<4}"
            f"blocks={_fmt(counts.get('blocks'), '.0f'):<5}"
            f"translatable={_fmt(counts.get('translatable'), '.0f'):<5}"
            f"written={_fmt(counts.get('written'), '.0f'):<5}"
            f"untr={_pct(ratios.get('untranslated_ratio'))}%"
            f"ovf={_pct(ratios.get('overflow_ratio'))}%"
            f"resid={_pct(ratios.get('residual_english_ratio'))}%"
            f" lost={sum(len(nums) for nums in (summary.get('numbers_lost') or {}).values())}"
            f" land={_landed_block_count(summary)}"
            # The old baseline does not have this item, mark `?` instead of guessing a default value: the grouping will change (the holdout will be changed to
            # A new holdout must be added when tuning). If you guess wrong, people will think that this article has never been read.
            f" split={summary.get('split') or '?'}"
        )
        pending = sum(
            len(values) for values in ((summary.get("known_issues") or {}).get("lists") or {}).values()
        ) + sum(
            len(nums)
            for nums in ((summary.get("known_issues") or {}).get("numbers_lost") or {}).values()
        )
        if pending:
            # Just because the baseline looks clean does not mean there is no problem: the pending label is the pile of "known but not yet fixed".
            print(f"{'':<16}待修 {pending} 条（含在基线里，每轮仍会报「待修未修」）")
        note = (summary.get("known_issues") or {}).get("note")
        if note:
            # The label only says "Known to be unrepaired" but does not say "why". If you don't write a clear sentence, the next person can only check it again.
            # Or simply delete it as a false positive - this is how the 28 numbers in `process.md` are washed out.
            print(f"{'':<16}待修说明：{note}")
        if summary.get("diff_note"):
            print(f"{'':<16}相对上一版基线：{summary['diff_note']}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="跨版式验收（抽取 → 翻译 → 回填 → 质检 → 基线比对）")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="按清单抓素材到 workspace/fixtures")
    fetch.add_argument("--case", action="append", default=[], help="只抓名字以此开头的素材，可重复")
    fetch.add_argument("--split", choices=(*SPLITS, "all"), default="all", help="只抓某一组")

    sub.add_parser("show", help="打印基线")

    run = sub.add_parser("run", help="跑素材并与基线比对")
    run.add_argument("--case", action="append", default=[], help="只跑名字以此开头的素材，可重复")
    run.add_argument(
        "--split",
        choices=(*SPLITS, "all"),
        default="all",
        help="只跑某一组：tuning（调规则时可见） / holdout（保留测试集，默认不许照它改规则） / all",
    )
    run.add_argument("--update-baseline", action="store_true", help="把本轮结果写成基线")
    run.add_argument("--refresh-layout", action="store_true", help="强制重新抽取版面")
    run.add_argument(
        "--pages",
        default="",
        metavar="SPEC",
        help="只跑指定页（1 起页码，形如 3 / 1,3 / 2-4）。便宜的冒烟：不与基线比回归，也不能写基线",
    )
    return parser


def _parse_pages(spec: str) -> frozenset[int] | None:
    """Parse `3` / `1,3` / `2-4` into a set of page numbers starting from 0; an empty string returns `None` (the entire article).

    Always use page numbers starting from 1 externally: writing `--pages 3` in the command refers to page 3. And `Block.page`, `skip_reason`
    The `page:block` printed in all starts from 0, so replace it here at once, don't let it seep into the calling place - the two calibers are mixed
    Using it, a wrong number that is off by 1 always looks "quite reasonable".
    """
    if not spec.strip():
        return None
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        first, sep, last = part.partition("-")
        if sep:
            start, end = int(first), int(last)
            pages.update(range(min(start, end), max(start, end) + 1))
        else:
            pages.add(int(part))
    if not pages:
        return None
    if min(pages) < 1:
        raise SystemExit("--pages 用 1 起的页码：第 1 页写 1，不写 0")
    return frozenset(page - 1 for page in pages)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = apply_workspace_settings(Settings.from_env())
    settings.ensure_dirs()

    if args.command == "fetch":
        for case in _by_split(_selected(list(CASES), args.case), args.split):
            path = fetch_case(case, settings)
            print(f"{case.name:<20}{str(path).replace(chr(92), '/')}")
            print(f"{'':<20}{describe_pdf(path)}")
        return 0
    if args.command == "show":
        return _show()

    if args.command == "run" and args.pages and args.update_baseline:
        # The baseline is the certificate that "the entire article has been verified". Writing the results of only three pages is equivalent to washing "these three pages are fine" into
        # "There is no problem with this article" - This is the same rule as "Updating the baseline is not allowed to cover up unresolved problems".
        print("--pages 只跑了几页，不能写基线：要更新基线请去掉 --pages 跑整篇。")
        return 2

    if not settings.api_key and not args.update_baseline:
        print("提示：工作区里没有可用的 API Key，本轮只能跑「段落缓存全命中」的场景。")
    return asyncio.run(_run(args, settings))


if __name__ == "__main__":
    raise SystemExit(main())
