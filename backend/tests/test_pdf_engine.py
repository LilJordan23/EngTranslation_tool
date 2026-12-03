"""Layout engine offline single test: column reading order, paragraph aggregation, mask loopback, skip strategy, erasure backfill. """

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import fitz
import pytest

from app.masking import DocumentContext
from app.qa import (
    _chars_in,
    _looks_english,
    _math_zone_drift,
    _measure_region_drift,
    _zone_chars_changed,
    audit,
)
from app.pdf_engine import (
    CAPTION_RE,
    COORDINATE_SPACE_UNKNOWN,
    OCR_RENDER_DPI,
    Block,
    DocumentLayout,
    PageLayout,
    MIN_LINE_HEIGHT_RATIO,
    WIDEN_MAX_RATIO,
    WIDEN_NEIGHBOUR_PAD,
    LineInfo,
    SpanInfo,
    _MATH_PLACEHOLDER_RE,
    APPENDIX_HEADING_RE,
    REFERENCE_HEADING_RE,
    RewriteReport,
    _absorb_formula_fragments,
    _apply_reference_skip,
    _covered_by_figure,
    _cjk_latin_gap,
    _figure_skip_rects,
    _fill_lines,
    _formula_density_blocked,
    _fragmented_layout,
    _group_lines,
    _header_footer_key,
    _hugs_body_span,
    _inside_any,
    _is_all_math,
    _is_data_row,
    _is_formula_only,
    _is_native_cjk,
    _join_span_text,
    _link_ratio,
    _looks_like_latex_source,
    _merge_math_spans,
    _merge_number_spans,
    _merge_ocr_paragraphs,
    _page_columns,
    _skip_ocr_figure_labels,
    _ocr_spans,
    _right_widen_allowance,
    _recover_visible_text_equations,
    _skip_reason,
    _split_formula_and_prose_lines,
    _span_is_math,
    _strip_figure_text,
    _strip_symbol_pua,
    _subtract_rects,
    _to_pdf_bbox,
    extract_fingerprint,
    extract_layout,
    fit_block,
    fit_block_around,
    layout_stale_reason,
    layout_to_api_dict,
    layout_to_storage_dict,
    load_font_pair,
    load_layout,
    load_translations,
    load_translations_payload,
    rewrite_pdf,
    save_layout,
    save_translations,
    selftest,
    to_mupdf_bbox,
    wrap_text,
)


@pytest.fixture(scope="module")
def extracted(two_column_pdf: Path, settings):
    layout, ctx = extract_layout(two_column_pdf, settings)
    return layout, ctx


def test_roundtrip_is_lossless(extracted):
    layout, ctx = extracted
    report = selftest(layout, ctx)
    checked = report["roundtrip"]["checked"]
    assert checked > 0, "样本里应当存在可译块"
    assert report["roundtrip"]["mismatched"] == []
    assert report["roundtrip"]["matched"] == checked
    assert report["non_contiguous"] == {}


def test_pdf_engine_cli_selftest(two_column_pdf: Path):
    import os
    import subprocess
    import sys

    backend_dir = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    result = subprocess.run(
        [sys.executable, "-m", "app.pdf_engine", "--selftest", str(two_column_pdf)],
        cwd=backend_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert '"roundtrip"' in result.stdout


def test_block_id_is_page_colon_index(extracted):
    """`block_id` contract: `{page number}:{block serial number in this page}` (generation rule of `extract_layout`).

    This is the external key mapping (plan.md fix #5), the stub and the real extraction must have the same set of IDs; otherwise the gateway test
    What was verified was only the ID I made up, and the real contract was not tested.
    """
    layout, _ = extracted
    seen: list[str] = []
    for page in layout.pages:
        for block in page.blocks:
            assert block.page == page.page
            assert block.block_id == f"{page.page}:{block.index}"
            seen.append(block.block_id)
    assert len(set(seen)) == len(seen), "block_id 必须全局唯一"
    assert len(seen) == sum(len(page.blocks) for page in layout.pages)
    assert all(b.index == i for page in layout.pages for i, b in enumerate(page.blocks))


def test_full_width_title_is_own_band(extracted):
    layout, _ = extracted
    first = layout.pages[0].blocks[0]
    assert first.kind == "heading"
    assert first.align == "center"
    assert first.raw_text.startswith("A Pure CPU Layout Engine")


def test_columns_do_not_interleave(extracted):
    """Double-column text must be arranged according to "read the left column before reading the right column" and cannot be staggered. """
    layout, _ = extracted
    blocks = layout.pages[0].blocks
    left = [i for i, b in enumerate(blocks) if b.bbox[2] <= 290.0]
    right = [i for i, b in enumerate(blocks) if b.bbox[0] >= 300.0]
    assert left and right
    assert max(left) < min(right), "左右栏块索引发生交错，分栏或阅读顺序有误"


def test_narrow_gutter_and_cross_gutter_title_stay_separate():
    """The 10pt column gap must also be split into columns; the cross-column title cannot be mistakenly separated into the right column by centering it. """
    spans = [
        SpanInfo("Centered title spanning both columns", (150.0, 50.0, 430.0, 68.0), "helv", 18.0, 0)
    ]
    for row in range(12):
        y = 100.0 + row * 13.0
        spans.append(
            SpanInfo(
                f"left column line {row}",
                (50.0, y, 279.9, y + 9.0),
                "helv",
                9.0,
                0,
            )
        )
        spans.append(
            SpanInfo(
                f"right column line {row}",
                (290.1, y, 530.0, y + 9.0),
                "helv",
                9.0,
                0,
            )
        )

    columns = _page_columns(spans)

    assert len(columns) == 3
    assert [s.text for s in columns[0][2]] == ["Centered title spanning both columns"]
    assert columns[0][:2] == pytest.approx((50.0, 530.0))
    assert all(s.text.startswith("left column") for s in columns[1][2])
    assert all(s.text.startswith("right column") for s in columns[2][2])


def test_paragraph_aggregation_keeps_blocks_whole(extracted):
    layout, _ = extracted
    page = layout.pages[0]
    intro = next(b for b in page.blocks if b.raw_text.startswith("1 Introduction"))
    body = next(b for b in page.blocks if b.raw_text.startswith("Translation of scientific"))
    assert intro.kind == "heading"
    assert body.line_count >= 4, "两端对齐段落应聚合为整段，而不是逐行切块"
    assert "Johnson et al. 2020" in body.raw_text


def test_justified_paragraph_is_left_aligned(extracted):
    """Aligned text has edges on the left and right and is not allowed to be centered.

    Centered backfill will center the translation horizontally line by line: the ends of the lines are staggered, and the numbers in the translation will move out of their original positions.
    """
    layout, _ = extracted
    body = next(b for b in layout.pages[0].blocks if b.raw_text.startswith("Translation of scientific"))
    assert body.align == "left"


def test_indented_first_line_is_not_its_own_block(indented_pdf: Path, settings):
    """The indentation of the first line of a paragraph cannot allow the first line to form a separate block.

    The single-line block is only one font size high. When backfilling, the translation cannot be ranked in such a short block and the font size can only be reduced. The first sentence of the translation is obviously too small.
    """
    layout, _ = extract_layout(indented_pdf, settings)
    blocks = [b for page in layout.pages for b in page.blocks]
    body = next(b for b in blocks if b.raw_text.startswith("Translation quality"))
    assert body.line_count >= 4, "缩进首行必须与后续行聚合为同一段"
    assert body.align == "left", "缩进首行所在的段落不许被判成居中"
    assert "before any model sees the text" in body.raw_text


def test_citations_become_ref_placeholders(extracted):
    layout, _ = extracted
    body = next(
        b for b in layout.pages[0].blocks if b.raw_text.startswith("Translation of scientific")
    )
    assert "[12]" not in body.masked_text
    assert "[3, 4]" not in body.masked_text
    assert body.masked_text.count("[REF_") >= 3


def test_inline_formula_block_is_kept_as_is(extracted):
    """Inline formula blocks containing strong symbols such as ∑ shall retain the original text in their entirety (no erasure or translation).

    Erasing and then backfilling will compress the formula into ordinary characters of the same baseline, and the semantics of the formula will be lost; retaining the entire block is currently the only
    This method can ensure that the formula vector and superscript and subscript are present as they are.
    """
    layout, _ = extracted
    inline = next(b for b in layout.pages[0].blocks if "we compute" in b.raw_text)
    assert inline.skip_reason == "inline-math"
    assert not inline.translatable
    assert inline.masked_text == inline.raw_text


def test_inline_formula_is_masked_when_protection_off(two_column_pdf: Path, settings):
    """Return to the masked path after turning off formula protection: the formula is replaced with a placeholder, and the loopback is still lossless. """
    relaxed = replace(settings, protect_inline_math=False)
    layout, ctx = extract_layout(two_column_pdf, relaxed)
    inline = next(b for b in layout.pages[0].blocks if "we compute" in b.raw_text)
    assert inline.translatable
    assert "[MATH_" in inline.masked_text
    assert "\u2211" not in inline.masked_text
    assert ctx.unmask(inline.masked_text) == inline.raw_text


def test_inline_variable_without_structure_is_still_translated(settings, tmp_path: Path):
    """Inline variables that only change the font (same font size, no superscripts/subscripts/fractions) will not trigger protection.

    Otherwise, almost every paragraph in a scientific paper contains spans such as `α` and `f(x)`, and the entire article will be returned to the original text.
    """
    path = tmp_path / "greek.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=200)
    cursor = 50.0
    for chunk, fontname in (
        ("we evaluate the gain ", "helv"),
        ("\u03b1", "china-ss"),
        (" per row", "helv"),
    ):
        page.insert_text(fitz.Point(cursor, 100.0), chunk, fontname=fontname, fontsize=10.0)
        cursor += fitz.get_text_length(chunk, fontname=fontname, fontsize=10.0)
    doc.save(path)
    doc.close()

    layout, ctx = extract_layout(path, settings)
    block = layout.pages[0].blocks[0]
    assert block.translatable
    assert "[MATH_" in block.masked_text
    assert ctx.unmask(block.masked_text) == block.raw_text


def test_lone_operator_does_not_trip_formula_protection(settings, tmp_path: Path):
    """The isolation operator does not contain discardable structures. It follows the sentence as normal text and should not be dragged back to the entire original text.

    It is also no longer masked as a formula placeholder: masking and backfilling will delete it from the translation, leaving only a free glyph in its place.
    """
    path = tmp_path / "lone_operator.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=200)
    cursor = 50.0
    for chunk, fontname in (
        ("the detector is about 385", "helv"),
        ("\u00d7", "china-ss"),
        (" faster than the baseline", "helv"),
    ):
        page.insert_text(fitz.Point(cursor, 100.0), chunk, fontname=fontname, fontsize=10.0)
        cursor += fitz.get_text_length(chunk, fontname=fontname, fontsize=10.0)
    doc.save(path)
    doc.close()

    layout, ctx = extract_layout(path, settings)
    block = layout.pages[0].blocks[0]
    assert block.translatable
    assert "\u00d7" in block.masked_text
    assert "[MATH_" not in block.masked_text
    assert ctx.unmask(block.masked_text) == block.raw_text


def test_subscript_inline_math_block_is_protected(settings, tmp_path: Path):
    """Small font spans (superscripts and subscripts), even if they do not contain strong symbols, are judged as structural formulas and retained in their entirety."""
    path = tmp_path / "superscript.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=200)
    page.insert_text(fitz.Point(50.0, 100.0), "the residual term x", fontname="helv", fontsize=10.0)
    width = fitz.get_text_length("the residual term x", fontname="helv", fontsize=10.0)
    page.insert_text(fitz.Point(50.0 + width, 96.0), "2", fontname="helv", fontsize=7.0)
    doc.save(path)
    doc.close()

    layout, _ = extract_layout(path, settings)
    block = layout.pages[0].blocks[0]
    assert block.skip_reason == "inline-math"
    assert block.masked_text == block.raw_text


def _math_line(text: str, is_math: bool = True) -> LineInfo:
    span = SpanInfo(
        text=text, bbox=(0.0, 0.0, 10.0, 5.0), font="CMR5", size=5.0, color=0, is_math=is_math
    )
    return LineInfo(spans=[span], bbox=(0.0, 0.0, 10.0, 5.0), text=text, size=5.0, color=0)


def _spans_line(*parts: tuple[str, bool]) -> LineInfo:
    """Press `(text, whether math span)` to spell multiple spans in one line to reproduce the span segmentation in real extraction."""
    spans = [
        SpanInfo(
            text=text,
            bbox=(0.0, 0.0, 10.0, 5.0),
            font="CMR5" if is_math else "CMR10",
            size=5.0,
            color=0,
            is_math=is_math,
        )
        for text, is_math in parts
    ]
    return LineInfo(
        spans=spans,
        bbox=(0.0, 0.0, 10.0, 5.0),
        text="".join(text for text, _ in parts),
        size=5.0,
        color=0,
    )


def test_all_math_block_is_kept_as_is():
    """The entire block with only mathematical spans (summation upper and lower bounds `i=0 j=0`) remains as it is.

    It has no translatable words, but it escapes both barriers: the 0.35 character threshold for `math-dominant` is out of reach
    (`math_char_ratio('i=0 j=0')` = 0.3333, there are only two molecules `=`), `inline-math` also requires superscripts and subscripts
    or strong symbols. So it went all the way into the translation chain. When backfilling, no text fields could be separated by placeholders, so `rewrite_pdf` had to be written in one piece.
    Keep the original text, but leave one item in `untranslated` - move the criterion forward to `_skip_reason` to cross it out from the denominator.
    """
    assert _is_all_math([_math_line("i=0 j=0")])
    # Including a prose word is no longer a "whole formula" and still requires a translation chain.
    assert not _is_all_math([_math_line("i=0 j=0"), _math_line(" classes", is_math=False)])
    # Complete blank space does not count as "seen mathematical span", and empty paragraphs should not be crossed out by this criterion.
    assert not _is_all_math([_math_line("   ")])


def test_formula_only_block_is_kept_as_is():
    """The numbered formula lines (`xˆ=V(Mx), (6)`) remain in their entirety as original text.

    `_is_all_math` requires each span to be a mathematical span, and `=`, `(`, `)`, `, (6)` in the formula are treated as ordinary characters
    discharged, so this type of block can escape both gates, is sent to translation and then rearranged according to placeholders - the numbering is out of right alignment, `ˆ`
    Falling back to the baseline, the Chinese text below overlaps with the original text. Here it is required that "there is no half of the residue except operators, brackets, numbers, and accent marks."
    "Translatable words" is the same criterion as the upstream PDFMathTranslate's "Pure formula paragraphs are not translated".
    """
    formula = _spans_line(
        ("x", True), ("ˆ=", False), ("V", True), ("(", False), ("M", True), ("x", True), ("), (6)", False)
    )
    assert _is_formula_only([formula])
    # Adding a prose word is no longer a "whole formula".
    assert not _is_formula_only([formula, _spans_line((" where", False))])
    # The residue that has no mathematical span is not a formula, it is noise.
    assert not _is_formula_only([_math_line("(6)", is_math=False)])
    # Control characters are the fragments left by the failure of glyph mapping, and the criteria should not be allowed to pass as "clean residue".
    assert not _is_formula_only([_spans_line(("Z", True), ("\x15", False))])
    # Completely blank does not count as "seen mathematical span".
    assert not _is_formula_only([_math_line("   ")])


def test_split_formula_explanation_only_when_full_lines_are_separate(settings):
    formula = _math_line("∑ i x i + ∑ j y j")
    prose = _spans_line(("Where errors decrease.", False))
    prose.spans[0].bbox = (0.0, 8.0, 100.0, 13.0)
    prose.bbox = prose.spans[0].bbox
    assert _split_formula_and_prose_lines([formula, prose], settings) == [[formula], [prose]]

    # There is a gap in the normalized line frame, but the formula glyph cannot be divided when it extends to the next line.
    formula.spans[0].bbox = (0.0, 0.0, 10.0, 7.0)
    assert _split_formula_and_prose_lines([formula, prose], settings) == [[formula, prose]]
    formula.spans[0].bbox = (0.0, 0.0, 10.0, 5.0)
    mixed = _spans_line(("Where errors ", False), ("x", True), (" decrease.", False))
    mixed.spans[0].bbox = mixed.spans[1].bbox = mixed.spans[2].bbox = (0.0, 8.0, 100.0, 13.0)
    assert _split_formula_and_prose_lines([formula, mixed], settings) == [[formula, mixed]]


def test_separate_formula_explanation_rewrites_without_changing_formula(settings, tmp_path: Path):
    """The upper and lower lines that were originally merged into one piece: the instructions are translated, and the formula pixels and positions remain unchanged."""
    source = tmp_path / "formula-explanation.pdf"
    output = tmp_path / "formula-explanation-zh.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((50, 100), "∑ i x i + ∑ j y j", fontsize=10, fontname="china-ss")
    page.insert_text((50, 117), "Where errors decrease.", fontsize=10, fontname="helv")
    doc.save(source)
    doc.close()

    layout, ctx = extract_layout(source, settings)
    formula = next(b for b in layout.iter_blocks() if "∑" in b.raw_text)
    prose = next(b for b in layout.iter_blocks() if "Where errors" in b.raw_text)
    assert formula.skip_translate and prose.translatable
    report = rewrite_pdf(source, output, layout, ctx, {prose.block_id: "其中误差下降。"}, settings)
    assert prose.block_id in report.written
    with fitz.open(source) as original, fitz.open(output) as translated:
        clip = fitz.Rect(45, 82, 200, 103)
        assert original[0].get_pixmap(clip=clip).samples == translated[0].get_pixmap(clip=clip).samples
        text = translated[0].get_text()
        assert "Where errors" not in text and "其中误差下降" in text


def test_visible_equation_recovers_bad_actualtext_and_preserves_anchors(settings, tmp_path: Path):
    """ActualText is the source code but the screen is an English equation: read the visible glyphs and retain the equal sign and formula number."""
    source = tmp_path / "actualtext.pdf"
    output = tmp_path / "actualtext-zh.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=200)
    for x, text in [(40, "first image"), (120, "="), (145, "query image"), (250, "(2)")]:
        page.insert_text((x, 100), text, fontname="helv", fontsize=10)
    original_content = page.read_contents()
    xref = doc.get_new_xref()
    doc.update_object(xref, "<<>>")
    doc.update_stream(xref, b"/Span << /ActualText (\\\\text{first} = \\\\text{second}) >> BDC\n" + original_content + b"\nEMC")
    page.set_contents(xref)
    doc.save(source)
    doc.close()

    layout, ctx = extract_layout(source, settings)
    block = next(b for b in layout.iter_blocks() if "first image" in b.raw_text)
    anchors = _MATH_PLACEHOLDER_RE.findall(block.masked_text)
    assert block.translatable and len(anchors) == 2
    report = rewrite_pdf(source, output, layout, ctx, {
        block.block_id: f"第一张图像{anchors[0]}查询图像{anchors[1]}"
    }, settings)
    assert block.block_id in report.written
    with fitz.open(source) as before, fitz.open(output) as after:
        for clip in (fitz.Rect(120, 90, 125, 102), fitz.Rect(250, 90, 262, 102)):
            assert before[0].get_pixmap(clip=clip).samples == after[0].get_pixmap(clip=clip).samples
        assert "第一张图像" in after[0].get_text()


def test_visible_equation_rejects_fraction_lines_and_complex_math():
    original = [SpanInfo(r"\text{first} = \text{second}", (0, 0, 100, 10), "Helvetica", 10, 0)]
    visible = [
        SpanInfo("first image", (0, 0, 30, 10), "Helvetica", 10, 0),
        SpanInfo("=", (30, 0, 40, 10), "Helvetica", 10, 0),
        SpanInfo("query image", (40, 0, 90, 10), "Helvetica", 10, 0),
        SpanInfo("(2)", (90, 0, 100, 10), "Helvetica", 10, 0),
    ]
    assert _recover_visible_text_equations(original, visible, [fitz.Rect(45, 5, 65, 5)]) == original
    visible[2].font = "CMMI10"
    assert _recover_visible_text_equations(original, visible, []) == original


@pytest.mark.parametrize(
    "text,font",
    [
        (".", "CMMI10"),
        (",", "CMMI10"),
        ("=", "LiberationSerif-Bold"),
        ("\u00d7", "LiberationSerif-Bold"),
        ("\u2212", "CMMI10"),
        ("/", "CMMI10"),
    ],
)
def test_bare_punctuation_spans_are_not_math(text: str, font: str):
    """Pure punctuation span does not count as a formula, regardless of whether the font is a math family or not.

    The decimal point of `0.52` in LaTeX math mode also comes from CMMI10: it will be masked when it is judged as a formula, and it will be retrieved from the translation when backfilling
    If you delete it, the number will lose the decimal point (`0.52` → `052`), and the origin number will remain in place and become a free glyph.
    """
    assert not _span_is_math(SpanInfo(text, (0.0, 0.0, 4.0, 4.0), font, 9.0, 0))


@pytest.mark.parametrize(
    "text,font",
    [
        ("\u2211 i x i", "china-ss"),
        ("x_i", "CMMI10"),
        ("\u2211", "CMEX10"),
        ("\u2264 0.05", "CMSY10"),
    ],
)
def test_formula_spans_are_still_math(text: str, font: str):
    assert _span_is_math(SpanInfo(text, (0.0, 0.0, 4.0, 4.0), font, 9.0, 0))


def test_body_text_span_is_not_math():
    assert not _span_is_math(SpanInfo("we compute", (0.0, 0.0, 40.0, 9.0), "Helvetica", 9.0, 0))


def test_symbol_punctuation_is_not_a_subscript():
    """Pure punctuation span in mathematical fonts does not count as superscript or subscript.

    Symbol fonts such as CMSY draw `...` and `§` in a centered position, with the entire frame floating above the baseline, and there is no difference in geometry from superscripts.
    According to actual measurement, the size list (`RAD 512→448...`) and footnote description of a submitted PDF were therefore judged as inline formulas and returned.
    The original English text is retained in the finished product.
    """
    line_size = 9.0
    number = SpanInfo("392", (220.0, 93.0, 240.0, 102.0), "CMR9", 9.0, 0)
    centered = (240.2, 91.4, 243.6, 97.4)
    ellipsis = SpanInfo("\u2026", centered, "CMSY6", 6.0, 0)
    section = SpanInfo("\u00a7", centered, "CMSY6", 6.0, 0)
    # True superscript: also attached to the main body, also floating above, but carrying alphanumeric content
    superscript = SpanInfo("2", (240.2, 86.0, 244.0, 93.0), "CMR7", 7.0, 0)

    assert not _hugs_body_span([number, ellipsis], 1, line_size)
    assert not _hugs_body_span([number, section], 1, line_size)
    assert _hugs_body_span([number, superscript], 1, line_size)


def test_number_split_across_spans_merges_into_one_math_unit():
    """P0-2 direction ①: `0.69` is cut into `= 0` / `.` / `69`. The three sections must also be merged into one math unit.

    The decimal point in the middle is drawn in a mathematical symbol font, and is not regarded as a mathematical span (`., =` are treated as ordinary text). It can only be viewed
    Two adjacent spans will be broken here: the first half `= 0` is protected by the mask, and the second half `.69` falls into the translation rearrangement.
    Leave the `0` in the formula in the product where it is and write the translation again as `.69`.
    """
    size = 9.75
    spans = [
        SpanInfo(" = 0", (333.5, 485.0, 356.0, 494.9), "CMR10", size, 0, True),
        SpanInfo(".", (356.0, 485.0, 358.5, 494.9), "CMMI10", size, 0, False),
        SpanInfo("69", (358.5, 485.0, 364.5, 494.9), "CMR10", size, 0, False),
    ]
    merged = _merge_number_spans(spans)
    assert [span.text for span in merged] == [" = 0.69"]
    unit = merged[0]
    assert unit.is_math
    # After merging, it is still a rectangular interval, and the entire glyph is masked together and kept in place.
    assert unit.bbox == (333.5, 485.0, 364.5, 494.9)


def test_number_merge_stops_at_sentence_period():
    """The period in `(K = 1).` is not a decimal point; the merged span must end with a digit."""
    size = 9.0
    spans = [
        SpanInfo("K = 1", (100.0, 10.0, 120.0, 19.0), "CMR10", size, 0, True),
        SpanInfo(".", (120.0, 10.0, 122.0, 19.0), "CMR10", size, 0, False),
        SpanInfo("Next", (124.0, 10.0, 145.0, 19.0), "CMR10", size, 0, False),
    ]
    assert [span.text for span in _merge_number_spans(spans)] == ["K = 1", ".", "Next"]


def test_number_merge_ignores_subscripts():
    """The superscript and subscript have different font sizes and cannot be treated as cut numbers and included in the formula."""
    size = 9.0
    spans = [
        SpanInfo("= 0", (100.0, 10.0, 114.0, 19.0), "CMR10", size, 0, True),
        SpanInfo("2", (114.0, 6.0, 117.0, 13.0), "CMR7", 6.3, 0, False),
    ]
    assert [span.text for span in _merge_number_spans(spans)] == ["= 0", "2"]


def _row_span(text: str, x0: float, x1: float, is_math: bool, height: float = 11.96) -> SpanInfo:
    """Create a span within the text line: the font box height defaults to the measured value of 11.96pt (font size 12.0pt)."""
    font = "CMSY10" if height > 16 else "CMR10"
    return SpanInfo(text, (x0, 100.0, x1, 100.0 + height), font, 12.0, 0, is_math)


def test_formula_residue_spans_are_promoted_within_a_line():
    """Inline operators/parentheses/numbers are protected along with math spans.

    The extractor is marked as "span independent word", `= 1` in `x = 1` falls outside the mathematical span, and is regarded as translatable during rearrangement
    The text is moved - this is where the top-bottom arrangement of the formulas falls apart. Upstream PDFMathTranslate uses `vflag` to convert formulas
    Every character in run is treated as a mathematical character. Here, this kind of residue span is added back to mathematics in the `_group_lines` export.
    """
    spans = [
        _row_span("x", 100.0, 110.0, is_math=True),
        _row_span(" = 1", 110.0, 130.0, is_math=False),
    ]
    lines = _group_lines(spans)
    assert len(lines) == 1
    assert [span.is_math for span in lines[0]] == [True, True]


def test_prose_next_to_math_is_not_promoted():
    """The prose words next to the formula are not residue and must not be followed for promotion. """
    spans = [
        _row_span("U", 100.0, 110.0, is_math=True),
        _row_span(" where", 110.0, 140.0, is_math=False),
    ]
    assert [span.is_math for span in _group_lines(spans)[0]] == [True, False]


def test_line_without_math_span_is_untouched():
    """The entire line without mathematical span will not move, otherwise the commas and numbers in the text will be protected and dragged back to the original text. """
    spans = [
        _row_span("see Fig.", 100.0, 150.0, is_math=False),
        _row_span(" 3", 150.0, 162.0, is_math=False),
    ]
    assert [span.is_math for span in _group_lines(spans)[0]] == [False, False]


def test_tall_operator_is_not_promoted():
    """CMSY10's isolated operator text box height is about 2× the row median height, and promotion will ignite the super-high criterion of `_has_stacked_math`.

    Actual measurement `×`/`→`/`−`/`∼`/`≫` has a character frame height of 20.74pt and a line center height of 11.96pt (ratio 1.73 > 1.35). Once
    Promoted to mathematics, the entire paragraph of ordinary text was misjudged as a formula typesetting block and returned to the original text - math-heavy had 19 incorrect markings in an actual test
    Text block. These operators themselves are mathematical glyphs. Missing them only saves a glyph that is a few pt wide, and the cost is much less than mistyping an entire paragraph.
    """
    spans = [
        _row_span("the metric", 100.0, 150.0, is_math=False),
        _row_span("U", 152.0, 162.0, is_math=True),
        _row_span("\u00d7", 164.0, 174.0, is_math=False, height=20.74),
    ]
    promoted = {span.text: span.is_math for span in _group_lines(spans)[0]}
    assert promoted == {"the metric": False, "U": True, "\u00d7": False}


def test_protected_formula_block_keeps_original_glyphs(
    two_column_pdf: Path, settings, tmp_path: Path
):
    """Backfill must allow protected formula blocks: both the original text and formula glyphs must be present. """
    layout, ctx = extract_layout(two_column_pdf, settings)
    inline = next(b for b in layout.pages[0].blocks if "we compute" in b.raw_text)
    targets = {
        b.block_id: "\u8fd9\u662f\u8bd1\u6587\u3002"
        for b in layout.pages[0].blocks
        if b.translatable
    }
    assert targets
    out = tmp_path / "protected.pdf"
    report = rewrite_pdf(two_column_pdf, out, layout, ctx, targets, settings)
    assert inline.block_id not in report.written
    with fitz.open(out) as doc:
        text = doc[0].get_text()
    assert "we compute" in text and "\u2211" in text


def test_math_rects_are_keyed_by_placeholder(two_column_pdf: Path, settings):
    """P0-2: Inline formulas in translatable blocks must leave a "placeholder → original bbox" mapping.

    Mapping is the only basis for the erasure stage: only by knowing where each placeholder was originally drawn can we only erase the text and leave the formula behind.
    Glyph. The keys must correspond to the placeholders in `masked_text` one by one. If there is one more key or one less key, the key will be erased incorrectly or missed.
    """
    relaxed = replace(settings, protect_inline_math=False)
    layout, _ = extract_layout(two_column_pdf, relaxed)
    inline = next(b for b in layout.pages[0].blocks if "we compute" in b.raw_text)
    assert inline.translatable

    placeholders = set(_MATH_PLACEHOLDER_RE.findall(inline.masked_text))
    assert placeholders, inline.masked_text
    assert set(inline.math_rects) == placeholders

    x0, y0, x1, y1 = inline.bbox
    for placeholder, rects in inline.math_rects.items():
        assert rects, placeholder
        for rect in rects:
            assert rect[0] < rect[2] and rect[1] < rect[3], rect
            # The formula area must fall within the block rectangle (both are PDF user spaces and can be directly compared)
            assert x0 - 1.0 <= rect[0] and rect[2] <= x1 + 1.0, (placeholder, rect, inline.bbox)
            assert y0 - 1.0 <= rect[1] and rect[3] <= y1 + 1.0, (placeholder, rect, inline.bbox)


def test_inline_formula_glyphs_survive_rewrite(two_column_pdf: Path, settings, tmp_path: Path):
    """P0-2: When backfilling, the formula fonts are retained in place, and the translation bypasses the formula area for typesetting.

    Whole-block erasure and rearrangement will compress `∑ i x i` into ordinary characters with the same baseline, and lose the mathematical font and structure. Now the formula
    The area is not erased, the translation only places words in the gaps on the left and right sides of the formula, and placeholder literals cannot appear in the translation.
    """
    relaxed = replace(settings, protect_inline_math=False)
    layout, ctx = extract_layout(two_column_pdf, relaxed)
    inline = next(b for b in layout.pages[0].blocks if "we compute" in b.raw_text)
    assert inline.translatable

    placeholders = _MATH_PLACEHOLDER_RE.findall(inline.masked_text)
    assert placeholders
    targets = {b.block_id: "\u8bd1\u6587\u3002" for b in layout.pages[0].blocks if b.translatable}
    # The placeholder must be returned as is, otherwise the placeholder check will reject the write
    targets[inline.block_id] = "\u6211\u4eec\u8ba1\u7b97\u6bcf\u884c" + "".join(placeholders)

    out = tmp_path / "formula_flow.pdf"
    report = rewrite_pdf(two_column_pdf, out, layout, ctx, targets, settings)
    assert inline.block_id in report.written
    assert inline.block_id not in report.overflow

    with fitz.open(out) as doc:
        spans = _page_spans(doc[0])
    kept = [rect for rect, text in spans if "\u2211" in text]
    assert kept, "公式字形没有留在产物里"
    assert "[MATH_" not in "".join(text for _, text in spans)
    assert "\u6211\u4eec\u8ba1\u7b97" in "".join(text for _, text in spans)

    obstacle = kept[0]
    overlapped = [
        (rect, text)
        for rect, text in spans
        if text.strip() and "\u2211" not in text and _overlaps(rect, obstacle, tol=0.5)
    ]
    assert not overlapped, f"译文压到了公式上：{overlapped}"


def test_formula_layout_failure_keeps_original_block(
    two_column_pdf: Path, settings, tmp_path: Path
):
    """When the formula area cannot fit outside the row, the original text will be retained in the entire block and will no longer fall back to "entire erase + normal line break".

    Dangerous fallback will rewrite the formula as ordinary characters, discarding superscripts, subscripts, fractions, and mathematical fonts. Now change it to: don’t wipe the whole piece
    If not written, the formula will remain in the product as it is, and the block will only be recorded as `formula_layout_failed` (to be distinguished from model translation failure).
    """
    relaxed = replace(settings, protect_inline_math=False)
    layout, ctx = extract_layout(two_column_pdf, relaxed)
    inline = next(b for b in layout.pages[0].blocks if "we compute" in b.raw_text)
    placeholders = _MATH_PLACEHOLDER_RE.findall(inline.masked_text)
    assert placeholders

    targets = {b.block_id: "译文。" for b in layout.pages[0].blocks if b.translatable}
    # The translation is so long that it cannot fit into the gaps on both sides of the formula at any font size: forced bypassing fails.
    targets[inline.block_id] = "极长译文" * 1000 + "".join(placeholders)

    out = tmp_path / "formula_fail.pdf"
    report = rewrite_pdf(two_column_pdf, out, layout, ctx, targets, settings)
    assert inline.block_id in report.formula_layout_failed
    assert inline.block_id not in report.written
    # is distinguished from "not translated": both the translation and the placeholder are good, but they cannot be ranked.
    assert inline.block_id not in report.untranslated
    assert inline.block_id not in report.overflow
    assert inline.block_id not in report.min_size_hits

    with fitz.open(out) as doc:
        text = doc[0].get_text()
    assert "we compute" in text, "绕排失败必须整块保留原文"
    assert "\u2211" in text, "公式字形不能被擦掉重写"


def _page_spans(page: fitz.Page) -> list[tuple[fitz.Rect, str]]:
    out: list[tuple[fitz.Rect, str]] = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                out.append((fitz.Rect(span["bbox"]), span["text"]))
    return out


def _overlaps(a: fitz.Rect, b: fitz.Rect, tol: float) -> bool:
    return a.x0 < b.x1 - tol and b.x0 < a.x1 - tol and a.y0 < b.y1 - tol and b.y0 < a.y1 - tol


def test_subtract_rects_keeps_area_and_avoids_cuts():
    """Erase is issued according to rectangles, and the split must strictly dig out the formula area without losing the area (otherwise the original text will be missed)."""
    block = fitz.Rect(0.0, 0.0, 100.0, 40.0)
    hole = fitz.Rect(40.0, 10.0, 60.0, 30.0)
    pieces = _subtract_rects(block, [hole])
    assert pieces
    assert all(not _overlaps(piece, hole, tol=0.0) for piece in pieces)
    area = sum((piece.x1 - piece.x0) * (piece.y1 - piece.y0) for piece in pieces)
    assert area == pytest.approx(100.0 * 40.0 - 20.0 * 20.0)
    assert _subtract_rects(block, [block]) == []


def test_fill_lines_keeps_formula_sides_apart(settings):
    """P0-2 direction ②: The text on both sides of the formula must be on both sides and cannot be squeezed into the gap on the same side.

    The translation of `Few-shot detection (K = 1)` is cut into two paragraphs `Few-shot detection (` and `)` according to the placeholder, `(` follows the first paragraph
    falls in the gap on the left side of the formula. If two tokens are allowed to be mixed into the same line, `)` will fall into the same one immediately after `(`
    In the gap, the empty brackets `()` that are not in the original text are spelled out, and the formula is placed outside the brackets instead.
    """
    from app.pdf_engine import load_font_pair

    font, _, _, _ = load_font_pair(settings)
    size = 9.0
    obstacle = fitz.Rect(60.0, 10.0, 120.0, 22.0)  # Formula reserved area (PyMuPDF page frame)
    lines, is_overflow = _fill_lines(
        ["\u5c11\u6837\u672c\u68c0\u6d4b(", ")"],
        font,
        size,
        0.0,
        200.0,
        10.0,
        40.0,
        settings.line_height_ratio,
        [obstacle],
    )
    assert not is_overflow
    left = "".join(text for x, _, text in lines if x + font.text_length(text, size) <= obstacle.x0)
    right = "".join(text for x, _, text in lines if x >= obstacle.x1)
    assert left == "\u5c11\u6837\u672c\u68c0\u6d4b("
    assert right == ")"


def test_fill_lines_ignores_obstacle_barely_touching_the_row(settings):
    """P0-2 direction ②: The formula on the next row is a little bit higher than the current row, so it cannot create a false gap in this row.

    `ρ = 0.69` is two lines adjacent to the original text of the second `ρ`. After the reserved area is expanded by 0.8pt, the second `ρ` will be pressed to the previous line.
    A very small section of row height. If it is judged by "any intersection with the row grid", there will be an extra 7.6pt false gap in the previous row.
    `(` and `)` are split on both sides of the false gap, and read as empty brackets `( )` that are not found in the original text.
    """
    from app.pdf_engine import load_font_pair

    font, _, _, _ = load_font_pair(settings)
    size = 9.0
    pitch = size * settings.line_height_ratio
    same_row = fitz.Rect(50.0, 10.0, 90.0, 10.0 + size + 1.0)  # Formula that goes with this line of text
    next_row = fitz.Rect(20.0, 10.0 + size + 0.2, 25.0, 10.0 + pitch + size)  # Formula for next line
    lines, is_overflow = _fill_lines(
        ["\u7532\u4e59\u4e19\u4e01", ")"],
        font,
        size,
        0.0,
        200.0,
        10.0,
        40.0,
        settings.line_height_ratio,
        [same_row, next_row],
    )
    assert not is_overflow
    first_row = [(round(x, 1), text) for x, y, text in lines if y == 10.0]
    assert first_row == [(0.0, "\u7532\u4e59\u4e19\u4e01"), (90.0, ")")]


def test_fill_lines_keeps_part_below_its_formula_floor(settings):
    """Candidate ④: The k-th paragraph (the text after the k-th formula) must not be spread above the line where the formula is located.

    When the formula is completely blank at the bottom and top of the block, the paragraphs will only be laid down in token order, and the second paragraph will be immediately above the first paragraph.
    In the blank lines, the vertical order is reversed from the original text (it is this link that the upstream `vfix` makes up for).
    """
    font, _, _, _ = load_font_pair(settings)
    obstacle = fitz.Rect(50.0, 37.5, 150.0, 47.5)
    args = (
        ["\u7532\u4e59", "\u4e19\u4e01"],
        font,
        9.0,
        0.0,
        200.0,
        10.0,
        40.0,
        settings.line_height_ratio,
        [obstacle],
    )
    loose, is_overflow = _fill_lines(*args)
    assert not is_overflow
    assert [(y, text) for _x, y, text in loose if text == "\u4e19\u4e01"] == [(10.0 + 9.0 * settings.line_height_ratio, "\u4e19\u4e01")]

    tight, is_overflow = _fill_lines(*args, [obstacle.y0, obstacle.y0])
    assert not is_overflow
    assert [(y, text) for _x, y, text in tight if text == "\u4e19\u4e01"] == [(37.0, "\u4e19\u4e01")]


def test_fill_lines_never_places_preceding_text_below_final_formula(settings):
    """When the end of the translation is a formula, the empty paragraph anchor point is also retained, and the previous text cannot go below the formula. """
    font, _, _, _ = load_font_pair(settings)
    formula = fitz.Rect(30, 10, 70, 20)
    placed, overflow = _fill_lines(
        ["很长的公式之前的说明文字无法放入第一行", ""], font, 9, 0, 100, 10, 50,
        settings.line_height_ratio, [formula], [10, formula.y0], [None, formula],
    )
    assert overflow
    assert all(top < formula.y1 for _, top, _ in placed)


def test_fill_lines_floor_compares_row_bottom(settings):
    """The lower bound is relative to the bottom of the line: when the top edge of the formula falls within the current line, the text of the current line is not counted above the formula.

    The top edge of an in-line formula is usually lower than the top of the line it is in. If the line top ratio is used, the text in the same row as the formula will be pushed all the way down.
    Blocks that cannot be arranged directly become bypassing failures.
    """
    font, _, _, _ = load_font_pair(settings)
    same_row = fitz.Rect(50.0, 12.0, 150.0, 18.0)
    lines, is_overflow = _fill_lines(
        ["\u7532\u4e59", "\u4e19\u4e01"],
        font,
        9.0,
        0.0,
        200.0,
        10.0,
        40.0,
        settings.line_height_ratio,
        [same_row],
        [same_row.y0, same_row.y0],
    )
    assert not is_overflow
    assert [(round(x, 1), y, text) for x, y, text in lines] == [
        (0.0, 10.0, "\u7532\u4e59"),
        (150.0, 10.0, "\u4e19\u4e01"),
    ]


def test_fill_lines_uses_last_partial_row(settings):
    """The rows are laid out from the top of the block in accordance with the row spacing, and the end part that is less than one row spacing can still fit into the next row.

    `height // pitch` discards the last cell. If the lower bound falls exactly on the last line, the segment will have nowhere to arrange and the whole block will report overflow.
    """
    font, _, _, _ = load_font_pair(settings)
    pitch = 9.0 * settings.line_height_ratio
    lines, is_overflow = _fill_lines(
        ["\u7532\u4e59"],
        font,
        9.0,
        0.0,
        200.0,
        10.0,
        40.0,
        settings.line_height_ratio,
        [],
        [10.0 + 2 * pitch, 10.0 + 2 * pitch],
    )
    assert not is_overflow
    assert [(y, text) for _x, y, text in lines] == [(10.0 + 2 * pitch, "\u7532\u4e59")]


def test_fit_block_around_passes_floors_to_fill_lines(settings):
    """`fit_block_around` uses the same set of vertical lower bounds when finding font sizes, and cannot discard `floors`. """
    font, _, _, _ = load_font_pair(settings)
    obstacle = fitz.Rect(50.0, 37.5, 150.0, 47.5)
    parts = ["\u7532\u4e59", "\u4e19\u4e01"]
    args = (
        parts,
        font,
        0.0,
        200.0,
        10.0,
        40.0,
        9.0,
        9.0,
        settings.line_height_ratio,
        [obstacle],
    )
    _size, _ratio, loose, is_overflow = fit_block_around(*args)
    assert not is_overflow
    assert any(text == "\u4e19\u4e01" and y < obstacle.y0 for _x, y, text in loose)

    size, _ratio, tight, is_overflow = fit_block_around(*args, [obstacle.y0, obstacle.y0])
    assert not is_overflow
    assert all(y + size >= obstacle.y0 - 0.01 for _x, y, text in tight if text == "\u4e19\u4e01")


def test_fit_block_around_keeps_floors_when_no_solution_exists(settings):
    """Return to the original text when the vertical order cannot be satisfied. You cannot allow the translation to run above the formula to preserve the font size. """
    font, _, _, _ = load_font_pair(settings)
    parts = ["\u7532\u4e59", "\u4e19\u4e01"]
    args = (
        parts,
        font,
        0.0,
        200.0,
        10.0,
        40.0,
        9.0,
        9.0,
        settings.line_height_ratio,
        [],
    )
    blocked, is_overflow = _fill_lines(
        parts, font, 9.0, 0.0, 200.0, 10.0, 40.0, settings.line_height_ratio, [], [1e6, 1e6]
    )
    assert is_overflow and blocked == []

    size, _ratio, lines, is_overflow = fit_block_around(*args, [1e6, 1e6])
    assert is_overflow and size == 0 and lines == []


def test_fit_block_keeps_font_for_single_row_block(settings):
    """The header of each sentence is made smaller: the single-line block whose bbox height is exactly equal to the font size must maintain the original font size.

    The first line of a paragraph in the source PDF is often cut into a separate block, and the bbox height is equal to the font size. Earlier press `count * size * ratio`
    Counting the height means leaving a full line spacing for the last line. This type of block is always judged as "cannot be placed", and it converges to
    `height / MIN_LINE_HEIGHT_RATIO` ≈ 8.5pt, the first line in the same paragraph is one circle smaller than the other lines.
    """
    font, _, _, _ = load_font_pair(settings)
    size, ratio, lines, is_overflow = fit_block(
        "\u5bf9\u4e8eDA\u4efb\u52a1",
        font,
        200.0,
        10.0,
        10.0,
        6.0,
        settings.line_height_ratio,
    )
    assert not is_overflow
    assert size == 10.0
    assert ratio == settings.line_height_ratio
    assert len(lines) == 1


def test_fit_block_tolerates_ink_tight_bbox_of_single_row_block(settings):
    """The block bbox measures the glyph ink: 10pt Chinese glyphs are only 9.9626pt high, and single-line blocks cannot be judged as unable to fit.

    This is the form of "the header of each sentence becomes smaller" in the real PDF: `_line_v_extent` The obtained ink height is shorter than the font size
    Four thousandths, when calculating the height according to "one font size", it will always be a little bit behind. After two points, it will drop one notch (10.0 -> 9.75).
    """
    font, _, _, _ = load_font_pair(settings)
    size, ratio, lines, is_overflow = fit_block(
        "\u5bf9\u4e8eDA\u4efb\u52a1", font, 200.0, 9.9626, 10.0, 6.0, settings.line_height_ratio
    )
    assert not is_overflow
    assert size == 10.0
    assert ratio == settings.line_height_ratio
    assert len(lines) == 1


def test_fit_block_squeezes_line_height_before_shrinking_font(settings):
    """When it cannot fit, first reduce the line spacing and keep the font size unchanged: two-line blocks can be placed by changing the line spacing from 1.5 to 1.3. """
    font, _, _, _ = load_font_pair(settings)
    size, ratio, lines, is_overflow = fit_block(
        "\u7532\u4e59\u4e19\u4e01\u620a\u5df1\u5e9a\u8f9b\u58ec\u7678",
        font,
        52.0,
        23.0,
        10.0,
        6.0,
        settings.line_height_ratio,
    )
    assert not is_overflow
    assert size == 10.0
    assert ratio == pytest.approx(1.3)
    assert len(lines) == 2


def test_fit_block_shrinks_font_only_when_line_height_hits_the_floor(settings):
    """Reducing the font size when the line spacing reaches the lower limit and still cannot fit; single-line blocks have no line spacing to press, so the font size can only be reduced. """
    font, _, _, _ = load_font_pair(settings)
    size, ratio, _lines, is_overflow = fit_block(
        "\u7532\u4e59", font, 200.0, 7.0, 10.0, 6.0, settings.line_height_ratio
    )
    assert not is_overflow
    assert size == pytest.approx(7.0)
    assert ratio == MIN_LINE_HEIGHT_RATIO

    size, ratio, _lines, is_overflow = fit_block(
        "\u7532\u4e59", font, 200.0, 4.0, 10.0, 6.0, settings.line_height_ratio
    )
    assert is_overflow
    assert size == 6.0
    assert ratio == MIN_LINE_HEIGHT_RATIO


def test_right_widen_allowance_caps_at_ratio_of_block_width():
    """There is an upper limit to the borrowing width when there are no adjacent blocks: there is nothing on the right side of the right column block, and if there is no gate, it will be borrowed all the way to the outer edge of the page. """
    box = fitz.Rect(50.0, 100.0, 100.0, 120.0)
    assert _right_widen_allowance(box, []) == pytest.approx(50.0 * WIDEN_MAX_RATIO)


def test_right_widen_allowance_only_stops_at_same_row_neighbour():
    """Adjacent blocks with different heights vertically and horizontally are irrelevant to this block; adjacent blocks in the same row will press the borrow width to its left boundary minus the gap.

    The space on the right side of the block box is left by "the original English is not full": empty spaces between columns and page margins are counted. Neighboring blocks in the same row occupy this section of x,
    Whether it is the main text or tables/figures that maintain the original text, it cannot be borrowed from it.
    """
    box = fitz.Rect(50.0, 100.0, 100.0, 120.0)
    above = fitz.Rect(104.0, 60.0, 200.0, 99.0)  # Completely above this block
    below = fitz.Rect(104.0, 121.0, 200.0, 160.0)  # Completely below this block
    on_the_left = fitz.Rect(0.0, 105.0, 40.0, 115.0)  # Left side of this block
    assert _right_widen_allowance(box, [above, below, on_the_left]) == pytest.approx(
        50.0 * WIDEN_MAX_RATIO
    )

    same_row = fitz.Rect(104.0, 110.0, 200.0, 118.0)  # Overlap vertically with this block
    # The left boundary of the adjacent block 104 is closer than the proportional gate (100 * 1.06 = 106), whichever is smaller, leaving a gap.
    expected = 104.0 - WIDEN_NEIGHBOUR_PAD - 100.0
    assert _right_widen_allowance(box, [same_row]) == pytest.approx(expected)


def test_right_widen_allowance_is_zero_when_the_neighbour_is_flush():
    """Neighboring blocks cannot borrow any width when they are close to the right edge of this block (clamped to 0, not a negative number)."""
    box = fitz.Rect(50.0, 100.0, 100.0, 120.0)
    flush = fitz.Rect(100.0, 105.0, 180.0, 115.0)
    assert _right_widen_allowance(box, [flush]) == 0.0


def test_fit_block_widens_before_squeezing_line_height(settings):
    """If there is a gap on the right side, borrow the width and rearrange it first: after borrowing it, the original font size and original line spacing will fit in one line. You should not pressurize the line spacing or reduce the font size."""
    font, _, _, _ = load_font_pair(settings)
    text = "\u7532\u4e59\u4e19\u4e01\u620a"  # 5 Chinese characters
    char = font.text_length("\u7532", 10.0)
    width = 4 * char + 0.5  # The original width can only fit 4 rows
    widen = char + 1.0  # After borrowing the width, it can accommodate 5 people

    # If the width is not used, the line cannot be arranged: you can only press the line spacing (it cannot be pressed here) and then reduce the font size.
    base_size, base_ratio, _base_lines, _ = fit_block(
        text, font, width, 20.0, 10.0, 6.0, settings.line_height_ratio
    )
    assert (base_size, base_ratio) != (10.0, settings.line_height_ratio)

    size, ratio, lines, is_overflow = fit_block(
        text, font, width, 20.0, 10.0, 6.0, settings.line_height_ratio, widen
    )
    assert not is_overflow
    assert size == 10.0
    assert ratio == settings.line_height_ratio
    assert lines == [text]


def test_fit_block_with_zero_widen_keeps_the_unwidened_behaviour(settings):
    """`widen=0` (default value) is exactly the same as not passing: the line spacing will still be pressed if it cannot fit, and the line spacing and font size will be rolled back unchanged."""
    font, _, _, _ = load_font_pair(settings)
    text = "\u7532\u4e59\u4e19\u4e01\u620a\u5df1\u5e9a\u8f9b\u58ec\u7678"
    plain = fit_block(text, font, 52.0, 23.0, 10.0, 6.0, settings.line_height_ratio)
    zero = fit_block(text, font, 52.0, 23.0, 10.0, 6.0, settings.line_height_ratio, 0.0)
    assert plain == zero
    assert plain[0] == 10.0
    assert plain[1] == pytest.approx(1.3)


def test_fit_block_squeezes_against_the_widened_width_when_widening_alone_is_not_enough(
    settings,
):
    """If the rows still cannot fit in the rows after borrowing the width, press the relaxed width to continue compressing the line spacing. The compression range will be one step smaller than when the width is not used.

    Use the width to convert 3 rows into 2 rows. The 2 rows still cannot fit according to the original spacing, but it is enough to reduce the row spacing from 1.5 to 1.45.
    Therefore, the font size is maintained; without borrowing the width, 3 lines cannot reach the lower limit (`MIN_LINE_HEIGHT_RATIO`), and the font size can only be reduced.
    """
    font, _, _, _ = load_font_pair(settings)
    text = "\u7532" * 12
    char = font.text_length("\u7532", 10.0)
    width = 5 * char  # The original width is 5 characters per line
    widen = char + 1.0  # Borrow 6 characters on the next line

    base_size, base_ratio, _base_lines, base_overflow = fit_block(
        text, font, width, 24.5, 10.0, 6.0, settings.line_height_ratio
    )
    assert base_size < 10.0, "不借宽时 3 行压不到下限，只能降字号"
    assert base_ratio == MIN_LINE_HEIGHT_RATIO
    assert not base_overflow

    size, ratio, lines, is_overflow = fit_block(
        text, font, width, 24.5, 10.0, 6.0, settings.line_height_ratio, widen
    )
    assert not is_overflow
    assert size == 10.0, "字号保住了"
    assert len(lines) == 2, "借宽把 3 行收成 2 行"
    assert MIN_LINE_HEIGHT_RATIO < ratio < settings.line_height_ratio


def test_math_dominant_and_link_blocks_are_skipped(extracted):
    layout, _ = extracted
    reasons = {b.skip_reason for b in layout.pages[0].blocks}
    assert "math-dominant" in reasons
    assert "link" in reasons
    for block in layout.pages[0].blocks:
        if block.skip_reason in {"math-dominant", "link"}:
            assert block.masked_text == block.raw_text


@pytest.mark.parametrize(
    "text",
    [
        # Author email list: Curly braces and commas separate the name and domain name, and the name fragment must also be included in the link character.
        "{kahe, v-xiangz, v-shren, jiansun}@microsoft.com",
        "{kahe,v-xiangz,v-shren,jiansun}@microsoft.com",
        # Unit name + email address, string them together with commas.
        "Google Inc.,sioffe@google.com Google Inc.,szegedy@google.com",
        # Single mailbox: name or page number prefix only accounts for a few.
        "1 malda@pauli.harvard.edu",
    ],
)
def test_email_blocks_count_as_links(text: str):
    """The mailbox block (including author list writing) is skipped entirely - the model cannot translate the mailbox and will only return the English top residual rate as it is."""
    assert _link_ratio(text) > 0.5


@pytest.mark.parametrize(
    "text",
    [
        # Bringing an email address in the text is only a small part of the sentence, and the entire sentence still needs to be translated.
        "The model is good. Contact kahe@microsoft.com",
        "We report the accuracy @1 over a single crop per image.",
        # The decorator in the code block is not a mailbox.
        "@app.post(\"/api/upload\") async def upload_paper(file: UploadFile = File(...)):",
        "import{defineTool}from'@deepseek-ai/dsh-tools'",
    ],
)
def test_prose_with_an_email_is_not_a_link_block(text: str):
    assert _link_ratio(text) <= 0.5


@pytest.mark.parametrize(
    "text",
    [
        "SubspaceAD CVPR\u201926 0.979 0.975 0.936 0.906 0.986 0.918 1,136.5 3.69 4,838",
        "MambaAD 256\u2192256 MoEAD 224\u2192224 DiAD 256\u2192256 UniNet 256\u2192256",
        "RAD 512\u2192448 InvAD 256\u2192none AnomalyMoE 448\u2192392 UniNet 256\u2192256",
    ],
)
def test_data_rows_are_skipped(text: str):
    """The table data row of "Model name + a string of indicators" cannot be translated, and the original text will be retained directly.

    If such lines are given to the model, they will only be returned unchanged (QA records them as "residual English") or the wrong numbers will be copied.
    """
    assert _is_data_row(text)


@pytest.mark.parametrize(
    "text",
    [
        # Natural language sentences: There are lowercase words.
        "ResNet-34 through layer3 (8.18M) Mamba student 15.99 + MFF-OCE 1.47",
        "Multi-class unified detection",
        # An all-caps title with no lowercase words, but no numbers either.
        "RELATED WORK",
        # Numbered chapter titles: too few numbers and should not be skipped along with the data rows.
        "1 INTRODUCTION",
        "4.1 MULTI-CLASS UNIFIED DETECTION",
        # Table header: full of abbreviations, but no numbers.
        "I P AU-PRO I P AU-PRO (M) (img/s) (MB)",
        # Title line with URL and date: not a data line, translated as usual (one line was missed in the actual test in the resume).
        "Google 2026 Gemma 4 Hackathon (https://hackathon.googdg.cn) 05/2026 – 07/2026",
    ],
)
def test_translatable_lines_are_not_data_rows(text: str):
    assert not _is_data_row(text)


@pytest.mark.parametrize(
    "text",
    [
        "构建一套高保真、低资源消耗且具备深度交互能力的学术论文翻译与研读系统，其核心矛盾在于",
        "Vite前端的协同机制",
        "基于内容寻址的SQLite缓存机制",
        "）的Cordis微内核实现插件化工具分发、会话事件溯源与状态编排，应用层则由FastAPI高性能",
        "排版擦除与文字框自适应回填",
        # The short fragments in the Chinese original are also in Chinese: they should not be sent to the English translation.
        "图 3 所示。",
    ],
)
def test_chinese_source_blocks_are_native(text: str):
    """Blocks whose original text is in Chinese will no longer be sent to the "English to Chinese" prompt word. """
    assert _is_native_cjk(text)


@pytest.mark.parametrize(
    "text",
    [
        # The few Chinese characters (terms cited, corpus names) in the English text cannot cover half of the text.
        "We evaluate on the Chinese corpus and the word 学习率 is used as a probe.",
        "ResNet-34 through layer3 (8.18M) Mamba student 15.99 + MFF-OCE 1.47",
        # The number of Chinese characters is less than the minimum limit: a single character cannot describe the language of the original manuscript.
        "摘要",
    ],
)
def test_latin_text_is_not_native(text: str):
    assert not _is_native_cjk(text)


def _native_chinese_pdf(path: Path) -> Path:
    """Create a Chinese manuscript: a full page of Chinese text, without any Latin words. """
    doc = fitz.open()
    page = doc.new_page(width=400, height=200)
    page.insert_text(
        (40, 60),
        "这是一段中文原稿的正文内容，用来验证分流判据。",
        fontname="china-s",
        fontsize=11,
    )
    doc.save(str(path))
    doc.close()
    return path


def test_chinese_source_document_has_no_translatable_block(settings, tmp_path: Path):
    """All blocks of the Chinese original manuscript marked `native` are retained as they are: they are not included in the translatable collection and will not be contaminated by rejection copywriting. """
    layout, _ = extract_layout(_native_chinese_pdf(tmp_path / "zh.pdf"), settings)
    blocks = list(layout.iter_blocks())
    assert blocks
    assert {block.skip_reason for block in blocks} == {"native"}
    assert layout.stats["translatable"] == 0
    assert all(block.masked_text == block.raw_text for block in blocks)


@pytest.mark.parametrize(
    "text",
    [
        "References",
        "6. References",
        "REFERENCES",
        "References and Notes",
        "II. Bibliography",
        "参考文献",
    ],
)
def test_reference_heading_recognizes_common_variants(text):
    """Recognize the common writing methods at the entrance to the reference area.

    `References and Notes` (How to write the title of Science Department) has been missed in the actual test: `holdout-dropout.pdf` Page 7
    This title cannot enter the entry criteria, and the entire reference document along with the appendix is sent for translation, `skipped` even `reference`
    There is no such key. After adding the `and notes` suffix, the article returns to normal.
    """
    assert REFERENCE_HEADING_RE.match(text)


@pytest.mark.parametrize(
    "text",
    ["References and Notes on the Method", "Reference list", "Related Work"],
)
def test_reference_heading_does_not_swallow_other_headings(text):
    """Only "the entire string is the title" is considered an entry.

    Once the entry criterion is relaxed to "begins with a keyword", the text that follows will also be included in the reference area - this is an omission of judgment.
    For more expensive errors, the regex must keep the entire string anchored.
    """
    assert not REFERENCE_HEADING_RE.match(text)


def test_reference_section_is_skipped(extracted):
    """Blocks in the reference area are not translated.

    There are no other chapter headings after `References` in the sample, so everything from the second page falls within the references area.
    """
    layout, _ = extracted
    tail = [b for page in layout.pages[1:] for b in page.blocks if b.translatable]
    assert tail == [], "参考文献区内的块必须全部标记为 reference"
    ref_blocks = [b for b in layout.pages[1].blocks if b.skip_reason == "reference"]
    assert ref_blocks


@pytest.fixture(scope="module")
def submission(submission_pdf: Path, settings):
    layout, ctx = extract_layout(submission_pdf, settings)
    return layout, ctx


def test_margin_line_numbers_are_not_content(submission):
    """The page margin line number bar neither enters a block of text nor drags the entire block into an inline formula. """
    layout, _ = submission
    assert not [b for b in layout.pages[0].blocks if "00000" in b.raw_text]
    texts = [b.raw_text for b in layout.pages[0].blocks]
    assert any(text.startswith("ABSTRACT") for text in texts), texts


def test_margin_line_numbers_do_not_trip_formula_protection(submission):
    """When the line number and the main text are on the same line, the font size ratio criterion shall not judge the main text as superscript or subscript. """
    layout, _ = submission
    body = next(b for b in layout.pages[0].blocks if "batch-one latency" in b.raw_text)
    assert body.translatable
    assert body.line_count == 6


def test_small_caps_heading_is_translated(submission):
    """Small caps titles (12pt + 9.6pt shared baseline) are not superscripts and subscripts and are translated as usual. """
    layout, _ = submission
    heading = next(b for b in layout.pages[0].blocks if b.raw_text.startswith("ABSTRACT"))
    assert heading.kind == "heading"
    assert heading.translatable


def test_appendix_after_references_is_still_translated(submission):
    """The reference area ends when it encounters the next chapter title, and the appendix text must be restored to be translatable."""
    layout, _ = submission
    refs = [b for b in layout.pages[1].blocks if b.skip_reason == "reference"]
    assert refs, "参考文献条目应当被跳过"
    appendix_heading = next(
        b for b in layout.pages[2].blocks if b.raw_text.startswith("A Parameter Composition")
    )
    appendix_body = next(b for b in layout.pages[2].blocks if "groups shared pretrained" in b.raw_text)
    assert appendix_heading.translatable
    assert appendix_body.translatable


@pytest.mark.parametrize(
    "text",
    [
        "Appendix A",
        "A Appendix",
        "6 Supplementary Material",
        "Supplementary Material",
        "Supplemental Material",
    ],
)
def test_appendix_heading_recognizes_supplement_variants(text):
    """`6 Supplementary Material` This type of numbered supplementary material title should also end the reference area."""
    assert APPENDIX_HEADING_RE.match(text)


def test_supplement_heading_ends_reference_region(settings):
    """The reference area ends when it encounters the title of supplementary material, and the main text of supplement is clearly translatable."""

    def block(index: int, text: str, kind: str = "paragraph") -> Block:
        return Block(
            block_id=f"0:{index}",
            page=0,
            index=index,
            bbox=(40.0, 700.0 - index * 20, 300.0, 710.0 - index * 20),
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

    page = PageLayout(
        page=0,
        width=595.0,
        height=842.0,
        blocks=[
            block(0, "References", "heading"),
            block(1, "1. Bai, J., et al.: Qwen technical report (2023)"),
            block(2, "6 Supplementary Material", "heading"),
            block(3, "6.1 Tool Implementation Details", "heading"),
            block(4, "Perceptive Zoomer enables the agent to access visual memory."),
        ],
    )
    _apply_reference_skip([page], settings)
    assert page.blocks[1].skip_reason == "reference"
    assert page.blocks[2].translatable and page.blocks[2].skip_reason == ""
    assert page.blocks[4].translatable and page.blocks[4].skip_reason == ""


@pytest.fixture(scope="module")
def figure_layout(figure_pdf: Path, settings):
    layout, ctx = extract_layout(figure_pdf, settings)
    return layout, ctx


def test_figure_labels_do_not_join_body_lines(figure_layout):
    """Small characters in pictures must not be included in the main text.

    In the picture, the panel titles and group labels overlap vertically with the text lines, and the font size is only half of the text. The line groups are only merged according to vertical overlap.
    They will be spelled into the main text line, and fragmented translations such as `In Multi-class` will appear in the product.
    """
    layout, _ = figure_layout
    page = layout.pages[0]
    text = "\n".join(block.raw_text for block in page.blocks)
    assert "Original" not in text
    assert "Multi-class" not in text
    assert "Stored" not in text, "压在图框左边界上的图例文字漏剔除"
    assert "Cost" not in text, "探出图框上边界零点几个点的图例文字漏剔除"
    body = next(b for b in page.blocks if b.raw_text.startswith("Industrial anomaly detection"))
    assert body.bbox[2] <= 300.0, "正文块 bbox 伸进了右侧图区"


def test_figure_labels_straddling_the_frame_are_stripped():
    """Legend text that is close to or crosses the boundary of the figure frame is also counted as text within the figure.

    Such fragments are very common in real papers: the x0 of the rotation axis label is exactly equal to the x0 of the figure area, and the lower edge of the panel title only sticks out of the figure area.
    A few tenths. `_inside_any` was used with `rect in candidate` (strictly included), these spans were always rejected and subsequently
    The lines are grouped and merged into the main text lines, and after translation, they are pressed back onto the picture. In the finished product, "Chinese legend is superimposed on the picture" appears.
    """
    frame = fitz.Rect(340.0, 90.0, 540.0, 220.0)
    body = SpanInfo(
        "body text long enough to be the dominant size of the page", (50.0, 100.0, 260.0, 112.0), "helv", 10.0, 0
    )
    full = SpanInfo("Multi-class", (350.0, 150.0, 380.0, 155.0), "helv", 5.0, 0)
    # 80% of the left side is in the picture area, and the rest sticks out of the picture frame
    left = SpanInfo("Stored", (334.0, 150.0, 360.0, 155.0), "helv", 5.0, 0)
    # Probe a few points from the upper edge of the frame
    top = SpanInfo("Cost", (430.0, 88.4, 445.0, 93.2), "helv", 5.0, 0)
    # Only scratch a corner outside the picture frame, which belongs to the main text
    grazing = SpanInfo("caption", (320.0, 150.0, 345.0, 155.0), "helv", 5.0, 0)

    assert _inside_any(full, [frame])
    assert _inside_any(left, [frame])
    assert _inside_any(top, [frame])
    assert not _inside_any(grazing, [frame])
    assert not _inside_any(body, [frame])

    kept = _strip_figure_text([body, full, left, top, grazing], [frame])
    assert [span.text for span in kept] == [body.text, "caption"]


def test_figure_caption_keeps_original(figure_layout):
    """The picture title remains the same as the original text of the picture it accompanies.

    The title is outside the figure area (`bbox[2] > 300`), so the reason why it is skipped is not the geometry, but the shape of the title of the block itself:
    The words in the icons are not translated, and the title of the picture is also not translated. There will be no semi-finished product like "Chinese picture title + original picture" in the finished product.
    """
    layout, _ = figure_layout
    caption = next(b for b in layout.pages[0].blocks if b.raw_text.startswith("Figure 1:"))
    assert not caption.translatable
    assert caption.skip_reason == "caption"
    assert caption.bbox[2] > 300.0, "图题本来就排在图区下方"


def test_boxed_text_in_large_frame_keeps_original(figure_layout):
    """The entire block of text enclosed by the large border is processed as a picture area, and the entire block remains the original text.

    The algorithm box, color block reference and picture frame are geometrically indistinguishable (they are all large rectangles that enclose the entire text), and the criteria can only be purely geometric. trade-off
    It is clear: it is better to keep this kind of text in the original text than to let the architecture diagram annotation be translated into Chinese and then pressed back onto the diagram - the latter will make the product
    It is not available directly, and the former is just one paragraph less translated.
    """
    layout, _ = figure_layout
    boxed = next(b for b in layout.pages[1].blocks if b.raw_text.startswith("Algorithm 1"))
    assert not boxed.translatable
    assert boxed.skip_reason == "figure"


@pytest.mark.parametrize(
    "text",
    [
        "Table 8 shows the results on the MS COCO validation set for every backbone.",
        "Figure 4 shows the breakdown of each error type averaged over the classes.",
    ],
)
def test_sentence_quoting_a_figure_number_is_not_a_caption(text: str):
    """The text quoting the figure number at the beginning of the sentence is not the figure title.

    The number must be followed by a separator (`Figure 1:`, `Table 2.`). Reduced to only recognize `Table 8`, this kind of sentence in the text will be
    If the problem is judged as a picture, the whole block will be skipped - one misjudgment will leave an entire paragraph in English, which is much more serious than missing a picture.
    """
    assert not CAPTION_RE.match(text)
    assert CAPTION_RE.match("Table 2. Top-1 error on ImageNet validation.")
    assert CAPTION_RE.match("Figure3.Examplenetwork architectures for ImageNet.")


def test_table_frame_is_not_a_figure_region():
    """The outer frame and header shading of the table are not included in the figure area.

    Both are large rectangles and will fall into `_figure_rects`; if not excluded, the text of the cell will hit "in the figure area" first.
    Even if I check the "Translation Form", it won't be translated.
    """
    table = fitz.Rect(60.0, 190.0, 540.0, 278.0)
    frame = fitz.Rect(60.0, 190.0, 540.0, 278.0)
    header = fitz.Rect(60.0, 190.0, 540.0, 212.0)
    figure = fitz.Rect(340.0, 90.0, 540.0, 220.0)
    assert _figure_skip_rects([frame, header, figure], [table]) == [figure]


def test_table_frame_is_not_taken_for_figure():
    """The outer frame of the table itself does not count as the figure area.

    For a real table with a frame, the outer frame is a large rectangle, which will fall into the picture area collection; if you only judge by "table area is covered by the picture area", the entire table
    They will all be turned into pictures, and the contents of the table will be translated. The reverse situation must also be blocked: `find_tables()` will
    The card grid is recognized as a table, and the table area can even be expanded from the picture frame to the header, and the header is circled into cells (actual measurement on page 8 of a submitted PDF,
    Only the header of the entire page is translated as a table, while it is translated as usual for the remaining 15 pages).
    """
    table = fitz.Rect(90.0, 30.0, 500.0, 260.0)
    assert not _covered_by_figure(table, [fitz.Rect(table)])
    assert _covered_by_figure(table, [fitz.Rect(108.0, 82.0, 504.0, 244.0)])
    shading = [
        fitz.Rect(90.0, 30.0, 500.0, 99.0),
        fitz.Rect(90.0, 99.0, 500.0, 168.0),
        fitz.Rect(90.0, 168.0, 500.0, 237.0),
    ]
    assert not _covered_by_figure(table, shading), "行底纹叠加不能凑成「表区在图里」"


def test_genuine_table_content_is_skipped(table_pdf: Path, settings):
    """The content of the real form is still not translated, and the text outside the form is translated as usual. """
    layout, _ = extract_layout(table_pdf, settings)
    page = layout.pages[0]
    cells = [b for b in page.blocks if b.raw_text.startswith("row 0 column 0")]
    assert cells, "表格单元格没有被抽成块"
    assert all(b.skip_reason == "table" for b in cells)
    body = next(b for b in page.blocks if b.raw_text.startswith("The paragraph after the table"))
    assert body.translatable


def test_whole_page_without_translatable_blocks_is_reported(
    submission_pdf: Path, settings, tmp_path: Path
):
    """The entire page is not included in the translatable collection and must be called out by quality inspection.

    The entire page 2 of the sample is a reference (all `skip_reason="reference"`), which will not be touched at all during the backfill phase.
    So `failed` and `untranslated` are both empty - exactly the form of "the whole page is not translated but the reason cannot be found",
    Only page-level coverage recalculation can point it out.
    """
    layout, ctx = extract_layout(submission_pdf, settings)
    targets = {
        block.block_id: "这是译文。"
        + "".join(part for part in block.masked_text.split() if part.startswith("["))
        for block in layout.iter_blocks()
        if block.translatable
    }
    out = tmp_path / "submission_zh.pdf"
    report = rewrite_pdf(submission_pdf, out, layout, ctx, targets, settings)

    quality = audit(submission_pdf, out, layout, ctx, targets, report, settings)
    assert quality.untranslated_pages == (1,)
    assert quality.as_dict()["untranslated_pages"] == [1]
    assert any("第 2 页没有任何块进入可译集合" in warning for warning in quality.warnings)


def test_residual_english_judges_by_chinese_not_latin_share():
    """Remaining English depends on "whether there is Chinese in the whole block", not the proportion of Latin letters.

    Chinese sentences in technical texts must contain the model name and indicator abbreviation, proportion criterion (`latin/(latin+cjk) > 0.5`)
    This kind of normal translation will be judged as a missed translation: 25 of the 35 alarms in the measured real product are of this type, and the residual rate will be raised to
    24% crossed the threshold and tasks were mislabeled as `done_with_warnings`.
    """
    translated = (
        "在K=1时，SubspaceAD、AnomalyDINO和FoundAD在MVTec-AD的I-AUROC上"
        "分别以0.979、0.970和0.966领先。"
    )
    assert not _looks_english(translated)

    # True missing translation: The model returns the original text as it is, with no Chinese in the entire block.
    assert _looks_english("RAD ICML'26 0.991 0.985 0.958 | InvAD CVPR'26 0.989 0.982 0.955")
    assert _looks_english("Table 1: Benchmark results on MVTec-AD and VisA.")

    # Short fragments (page number, `e.g.`, unit, figure number) with insufficient number of letters will not be included in the judgment.
    assert not _looks_english("Figure 3")
    assert not _looks_english("图 1：示例。")


def test_layout_json_roundtrip(extracted, tmp_path: Path):
    layout, _ = extracted
    path = save_layout(layout, tmp_path / "layout.json")
    restored, ctx = load_layout(path)
    assert restored.doc_id == layout.doc_id
    assert [b.block_id for b in restored.iter_blocks()] == [
        b.block_id for b in layout.iter_blocks()
    ]
    for block in restored.iter_blocks():
        assert ctx.unmask(block.masked_text) == block.raw_text
    assert restored.coordinate_space == "pdf"
    assert [(p.width, p.height, p.rotation) for p in restored.pages] == [
        (p.width, p.height, p.rotation) for p in layout.pages
    ]


def test_storage_and_api_views_separate_internal_rects(extracted):
    """Putting to disk means retaining the internal rectangles used for backfilling, and externally means not returning them."""
    layout, _ = extracted
    storage = layout_to_storage_dict(layout)
    api = layout_to_api_dict(layout)
    storage_blocks = [b for page in storage["pages"] for b in page["blocks"]]
    api_blocks = [b for page in api["pages"] for b in page["blocks"]]
    assert all("protected_rects" in block for block in storage_blocks)
    assert all("protected_rects" not in block for block in api_blocks)
    assert all("math_rects" not in block for block in api_blocks)
    # No public contract field must be missing.
    assert {"block_id", "bbox", "raw_text", "masked_text", "skip_reason"} <= set(api_blocks[0])
    assert api["coordinate_space"] == storage["coordinate_space"] == "pdf"


def test_bbox_is_emitted_in_pdf_user_space(extracted):
    """The external bbox must be in PDF user space (origin bottom left, y upward).

    The old implementation spits out PyMuPDF page frames (upper left origin, y downward), and the frontend `convertToViewportPoint`
    As interpreted in PDF user space, the box is mirrored to the lower half of the page along the horizontal centerline.
    """
    layout, _ = extracted
    page = layout.pages[0]
    assert layout.coordinate_space == "pdf"
    for block in page.blocks:
        assert 0.0 <= block.bbox[0] and block.bbox[2] <= page.width + 1e-6
        assert 0.0 <= block.bbox[1] and block.bbox[3] <= page.height + 1e-6

    title = page.blocks[0]
    assert title.kind == "heading"
    assert title.bbox[1] > page.height * 0.8, "标题在页面顶部，PDF 用户空间里 y 就该大"


def test_bbox_frame_helpers_are_inverse():
    """The conversion of the two page frames is reciprocal and takes into account the non-zero origin of the CropBox."""
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.set_cropbox(fitz.Rect(30, 40, 370, 560))
    box = (10.0, 20.0, 110.0, 60.0)  # PyMuPDF page frame: upper left origin, y downward
    pdf_box = _to_pdf_bbox(page, box)
    assert pdf_box == (40.0, 500.0, 140.0, 540.0)
    assert to_mupdf_bbox(page, pdf_box) == box
    doc.close()


def test_rotated_page_keeps_unrotated_frame(settings, tmp_path: Path):
    """/Rotate does not enter bbox, nor width/height: rotation is given to the front-end viewport."""
    path = tmp_path / "rot90.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 100), "ROTATED TITLE", fontsize=20)
    page.set_rotation(90)
    doc.save(path)
    doc.close()

    layout, _ = extract_layout(path, settings)
    only = layout.pages[0]
    assert only.rotation == 90
    # `page.rect` is 600x400 at this time, and using it will have different frames than bbox.
    assert (only.width, only.height) == (400.0, 600.0)

    block = only.blocks[0]
    assert abs(block.bbox[0] - 50.0) < 1.0
    assert abs(block.bbox[3] - (600.0 - 78.5)) < 1.0


def test_sideways_line_is_skipped_as_a_whole_block(settings, tmp_path: Path):
    """The entire string of text that has been rotated 90° remains the original text (`skip_reason='rotated'`).

    arXiv sidebar imprints and rotated axis labels are all arranged in this way: PyMuPDF reports them in one line, and the horizontal component of `dir` is
    0, and the span's box height is equal to the entire string length. The line band clamps the vertical range of the block to a height of one font size, and backfilling can only be done according to this band.
    Erase the original text and press this strip to arrange the Chinese text horizontally - the original text cannot be wiped clean, and the translated text still overflows from the right and bottom edges. The criterion follows rotational geometry,
    Regardless of the text content (the axis labels also jump), anything that rotates the entire block will not be translated.
    """
    path = tmp_path / "sideways.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595.0, height=842.0)
    page.insert_text(fitz.Point(60.0, 100.0), "Ordinary horizontal body line.", fontsize=10.0)
    rc = page.insert_textbox(
        fitz.Rect(400.0, 60.0, 430.0, 400.0),
        "arXiv:1706.03762v7  [cs.CL]  2 Aug 2023",
        fontsize=10.0,
        rotate=90,
    )
    assert rc >= 0, "旋转文字没放进给定矩形"
    doc.save(path)
    doc.close()

    layout, _ = extract_layout(path, settings)
    blocks = layout.pages[0].blocks
    assert {b.skip_reason for b in blocks if "arXiv" in b.raw_text} == {"rotated"}
    # The horizontal text on the same page will not be affected: the criterion only recognizes rotation, not "there is rotated text on this page".
    assert [b.translatable for b in blocks if "Ordinary" in b.raw_text] == [True]


def _plain_block(text: str) -> Block:
    """Create a normal paragraph block that "no criterion should hit" for use in boundary use cases of block-level criteria. """
    return Block(
        block_id="0:0",
        page=0,
        index=0,
        bbox=(0.0, 0.0, 200.0, 12.0),
        raw_text=text,
        masked_text=text,
        font_size=12.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
    )


def test_control_char_only_block_is_skipped_as_noise(settings):
    """Blocks with only control characters left in the block are skipped by `noise` and will not be sent to the translation chain.

    The actual measurement of `math-heavy` has 5 such blocks (`'\\x14 \\x15''` type): there is not a single translatable character in the block, and the model can only
    Return it as it is, backfill and rearrange it again - `6:7` is also recorded as an overflow because it cannot be arranged. The original text after skipping these few blocks
    Left in place, overflow is reset to zero at the same time as the `translatable` count.
    """
    assert _skip_reason(_plain_block("\u0014 \u0015"), [], [], settings) == "noise"


def test_noise_judgement_does_not_swallow_text_with_content(settings):
    """Blocks with a translatable character mixed in are translated as usual - `noise` only accepts blocks that are "not even scraps". """
    assert _skip_reason(_plain_block("\u0014 the method converges"), [], [], settings) == ""


def test_wrap_text_respects_cjk_and_forbidden_punctuation(settings):
    from app.pdf_engine import load_font_pair

    font, _, _, _ = load_font_pair(settings)
    text = "这是一个用于测试换行行为的较长中文句子，它必须按字断行而不能直接溢出裁剪。"
    lines = wrap_text(text, font, 10.0, 100.0)
    assert len(lines) > 1
    assert all(font.text_length(line, 10.0) <= 100.0 + 1e-6 for line in lines)
    assert "".join(lines) == text


def test_cjk_latin_gap_applies_only_between_han_and_alnum():
    """The gap between Chinese and English only recognizes "Chinese characters ↔ half-width letters/numbers".

    Full-angle brackets do not count: `in (ab)` has a bracket that is close to the word it modifies, and adding a space will cause the bracket to float apart. Chinese characters and Chinese characters,
    There is no addition between half-width letters and half-width letters.
    """
    assert _cjk_latin_gap("率", "9", 10.0) == pytest.approx(2.5)
    assert _cjk_latin_gap("n", "方", 10.0) == pytest.approx(2.5)
    assert _cjk_latin_gap("在", "（", 10.0) == 0.0
    assert _cjk_latin_gap("）", "a", 10.0) == 0.0
    assert _cjk_latin_gap("中", "文", 10.0) == 0.0
    assert _cjk_latin_gap("a", "b", 10.0) == 0.0
    assert _cjk_latin_gap("", "a", 10.0) == 0.0


def test_text_length_counts_the_cjk_latin_gap(settings):
    """When measuring the width, the intersection gap must be taken into account, otherwise the "drawn width" will always be wider than the "measured width". """
    font, _, _, _ = load_font_pair(settings)
    text = "\u51c6\u786e\u738795.3"  # Accuracy 95.3
    assert font.text_length(text, 10.0) > sum(font.text_length(ch, 10.0) for ch in text) + 1.0


def test_wrap_text_counts_cjk_latin_gap_in_line_width(settings):
    """Line breaks are accumulated according to token. The gaps between Chinese and English must be calculated together.

    The omitted rows will be judged as "can fit" and an extra token will be added, but the actual drawing will have several gaps wider than the column width;
    Almost every line in the translation has Chinese characters next to abbreviations or numbers, and the right edge of the entire paragraph will be jagged and spilled. The sample is intentionally unpunctuated.
    Avoid the slight overflow allowed by the first-of-line prohibition, so that "measured row width ≤ column width" is strictly true.
    """
    font, _, _, _ = load_font_pair(settings)
    text = "本文提出的BatchNorm方法在ImageNet上把准确率提升3.5"
    lines = wrap_text(text, font, 10.0, 120.0)
    assert len(lines) > 1
    assert all(font.text_length(line, 10.0) <= 120.0 + 1e-6 for line in lines)
    assert "".join(lines) == text


def test_fill_lines_counts_cjk_latin_gap_in_line_width(settings):
    """The same caliber of the bypass path: `_fill_lines` also accumulates line width according to token, and the gaps cannot be missed. """
    font, _, _, _ = load_font_pair(settings)
    placed, is_overflow = _fill_lines(
        ["本文提出的BatchNorm方法在ImageNet上把准确率提升3.5"],
        font,
        10.0,
        0.0,
        120.0,
        10.0,
        40.0,
        settings.line_height_ratio,
        [],
    )
    assert placed
    assert not is_overflow
    assert all(font.text_length(line, 10.0) <= 120.0 + 1e-6 for _, _, line in placed)


def test_rewrite_pdf_writes_chinese(two_column_pdf: Path, settings, tmp_path: Path):
    layout, ctx = extract_layout(two_column_pdf, settings)
    targets = {
        b.block_id: "\u8fd9\u662f\u8bd1\u6587\u3002" + "".join(
            part for part in b.masked_text.split() if part.startswith("[")
        )
        for b in layout.pages[0].blocks
        if b.translatable
        and ("Translation of scientific" in b.raw_text or "we compute" in b.raw_text)
    }
    assert targets, "样本页 1 应存在可译目标块"
    out = tmp_path / "out.pdf"
    report = rewrite_pdf(two_column_pdf, out, layout, ctx, targets, settings)
    assert set(report.written) == set(targets)
    with fitz.open(out) as doc:
        text = doc[0].get_text()
        assert "\u8fd9\u662f\u8bd1\u6587" in text
        assert "1 Introduction" in text, "未提供译文的块应保留原文"


def test_rewrite_pdf_skips_broken_placeholders(two_column_pdf: Path, settings, tmp_path: Path):
    layout, ctx = extract_layout(two_column_pdf, settings)
    block = next(
        b
        for b in layout.pages[0].blocks
        if b.translatable and "[REF_" in b.masked_text
    )
    out = tmp_path / "broken.pdf"
    report = rewrite_pdf(
        two_column_pdf, out, layout, ctx, {block.block_id: "\u7f3a\u5931\u5360\u4f4d\u7b26"}, settings
    )
    assert block.block_id not in report.written
    assert block.block_id in report.untranslated


def test_neighbour_redaction_keeps_formula_in_place(settings, tmp_path: Path):
    """The erasing rectangle of adjacent blocks is not allowed to cut into the formula reserved area of this block.

    `rewrite_pdf` erases fragments block by block, but once for the whole page `apply_redactions`; blocks will overlap slightly vertically
    (`bottom_limit` will also borrow a section of the block frame downwards), so the lower block's own frame will be pressed to the lower edge of the upper block of formula,
    Just digging holes in this reserved area cannot stop it. Actual measurement of `holdout-batchnorm` shows that the formula glyph with 5 blocks is separated by neighboring blocks in this way.
    Erased (real damage reported by `math_zone_drift`). Here it is nailed with a composite layout: the upper and lower pieces overlap by about 6 points,
    The formula falls in the box of the lower block. The formula must remain in the product as it is, and the original text of the lower block will be erased as usual.
    """
    formula = "f(x)=a+b"
    src = tmp_path / "overlap.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595.0, height=842.0)
    page.insert_text(fitz.Point(60.0, 100.0), formula, fontname="helv", fontsize=10.0)
    page.insert_text(fitz.Point(60.0, 132.0), "beta gamma delta", fontname="helv", fontsize=10.0)
    doc.save(str(src))
    doc.close()

    with fitz.open(str(src)) as source:
        source_page = source[0]
        hit = source_page.search_for(formula)[0]
        # The formula's tight bounding box falls on the lower edge of the block frame; the top of the box of the lower block presses into the lower edge of the formula, creating a real overlap.
        formula_box = (hit.x0, hit.y0, hit.x1, hit.y1)
        upper_box = (60.0, formula_box[1] - 16.0, 300.0, formula_box[3] + 4.0)
        lower_box = (60.0, formula_box[3] - 2.0, 300.0, formula_box[3] + 40.0)
        assert lower_box[1] < formula_box[3], "用例前提：下块的擦除矩形必须压住公式下沿"
        upper_bbox = _to_pdf_bbox(source_page, upper_box)
        lower_bbox = _to_pdf_bbox(source_page, lower_box)
        formula_bbox = _to_pdf_bbox(source_page, formula_box)

    ctx = DocumentContext(doc_id="overlap")
    placeholder = ctx.registry.register("MATH", formula)
    upper = Block(
        block_id="0:0",
        page=0,
        index=0,
        bbox=upper_bbox,
        raw_text=f"the loss {formula} drops",
        masked_text=f"the loss {placeholder} drops",
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
        math_rects={placeholder: [formula_bbox]},
    )
    lower = Block(
        block_id="0:1",
        page=0,
        index=1,
        bbox=lower_bbox,
        raw_text="beta gamma delta",
        masked_text="beta gamma delta",
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
    )
    layout, _ = extract_layout(src, settings)
    layout = replace(layout, pages=[replace(layout.pages[0], blocks=[upper, lower])])

    out = tmp_path / "overlap_out.pdf"
    report = rewrite_pdf(
        src,
        out,
        layout,
        ctx,
        {"0:0": f"见 {placeholder} 如下", "0:1": "贝塔 伽马 德尔塔"},
        settings,
    )

    assert set(report.written) == {"0:0", "0:1"}
    assert report.formula_layout_failed == ()
    with fitz.open(str(out)) as rewritten:
        text = rewritten[0].get_text()
    assert formula in text, "公式字形必须原样留在产物里"
    assert "见" in text and "如下" in text, "带公式的块译文应照常写入"
    assert "贝塔" in text, "下块译文应照常写入"
    assert "beta gamma delta" not in text, "下块原文应被擦掉"


def test_rewrite_pdf_borrows_the_gap_on_the_right(settings, tmp_path: Path):
    """When it can't fit in the queue, first borrow the space on the right: `rewrite_pdf` really feeds the same page block rectangle to `_right_widen_allowance`.

    The expanded single test of `fit_block` only proves the algorithm itself, and the wiring is nailed here. Leave a gap on the right side of the block to be translated on the left, and only allow it to be arranged vertically.
    One line: When there is a gap, the translation is arranged in one line according to the original font size, and the end of the line crosses the right boundary of the original block; move the adjacent block close to the right boundary of the block,
    The gap is reset to zero, and the same block is immediately returned to reduce the font size. On the same layout, only the adjacent blocks are moved, and the "adjacent block gate" and "borrowing width" are compared.
    Take effect" Both ends are online.
    """
    src = tmp_path / "widen.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595.0, height=842.0)
    page.insert_text(
        fitz.Point(60.0, 108.0), "alpha beta gamma delta epsilon", fontname="helv", fontsize=10.0
    )
    doc.save(str(src))
    doc.close()

    font, _, _, _ = load_font_pair(settings)
    # The original width is 200pt, and 20 Chinese characters can be arranged in one line; the translation has one more character, and only one line can be recovered if there is a gap.
    translation = "\u7532" * (int(200.0 / font.text_length("\u7532", 10.0)) + 1)

    # MuPDF page frame (y downward): the width of the left block is 200, and the height of a single line of ink is 8; the lower block reduces the rowable height to 12pt (only enough for one line);
    # The adjacent block on the right overlaps the block on the left vertically (y0 is slightly higher to ensure that it is in front of it when sorting, and does not let it replace the next block.
    # `bottom_limit`), the width of the gate is determined by it.
    left_box = (60.0, 100.0, 260.0, 108.0)
    below_box = (60.0, 114.0, 260.0, 122.0)
    neighbour_boxes = {
        "far": (420.0, 99.0, 560.0, 107.0),  # Far neighbor blocks: Let the proportion upper limit (6%) speak for itself
        "near": (260.5, 99.0, 400.5, 107.0),  #Close: return to zero when empty
    }

    layout, _ = extract_layout(src, settings)

    def run(case: str) -> tuple[RewriteReport, float, float]:
        """Run the backfill and return (report, end of line x, end of line). """
        with fitz.open(str(src)) as source:
            source_page = source[0]
            left_bbox = _to_pdf_bbox(source_page, left_box)
            below_bbox = _to_pdf_bbox(source_page, below_box)
            neighbour_bbox = _to_pdf_bbox(source_page, neighbour_boxes[case])

        def block(block_id: str, index: int, bbox, text: str) -> Block:
            return Block(
                block_id=block_id,
                page=0,
                index=index,
                bbox=bbox,
                raw_text=text,
                masked_text=text,
                font_size=10.0,
                color=0,
                align="left",
                kind="paragraph",
                line_count=1,
                skip_translate=False,
                skip_reason="",
            )

        pinned = [
            block("0:0", 0, left_bbox, "alpha beta gamma delta epsilon"),
            # Keep the original text neighbors: only participate in geometry (borrowing wide gates, rowable height), and will not be written in Chinese.
            replace(block("0:1", 1, below_bbox, "below block"), skip_translate=True),
            replace(block("0:2", 2, neighbour_bbox, "right neighbour"), skip_translate=True),
        ]
        pinned = replace(layout, pages=[replace(layout.pages[0], blocks=pinned)])

        out = tmp_path / f"{case}.pdf"
        report = rewrite_pdf(
            src, out, pinned, DocumentContext(doc_id=case), {"0:0": translation}, settings
        )
        assert report.written == ("0:0",)
        with fitz.open(str(out)) as rewritten:
            spans = [
                span
                for text_block in rewritten[0].get_text("dict")["blocks"]
                if text_block["type"] == 0
                for line in text_block["lines"]
                for span in line["spans"]
                if "\u7532" in span["text"]
            ]
        assert spans, "产物里应当能找到写入的汉字"
        return report, max(s["bbox"][2] for s in spans), max(s["size"] for s in spans)

    report, far_right, far_size = run("far")
    assert far_size == pytest.approx(10.0), "借到空档就该保住原字号"
    assert "0:0" not in report.min_size_hits
    assert far_right > left_box[2] + 1.0, "借宽后行尾必须越过原块右边界"
    assert far_right <= neighbour_boxes["far"][0], "但不得越进右侧邻块"

    _, near_right, near_size = run("near")
    assert near_size < 10.0, "空档被邻块占住，只能降字号"
    assert near_right <= left_box[2] + 1e-6, "没借到空档，行尾不该越过原块右边界"


def test_qa_audit_runs_on_real_artifact(two_column_pdf: Path, settings, tmp_path: Path):
    """Engine-level quality inspection: run an audit on the real PyMuPDF product, and the indicators are consistent with the backfill report.

    The API layer use cases all use stub functions. If the real erasure/drop path is nailed here, `min_size_hits` will also be filled in.
    And after `audit` reads back the product, the page number is consistent, the placeholders are complete, and the drift in the non-target area is measured.
    """
    layout, ctx = extract_layout(two_column_pdf, settings)
    targets = {
        b.block_id: "这是译文。" + "".join(part for part in b.masked_text.split() if part.startswith("["))
        for b in layout.pages[0].blocks
        if b.translatable
    }
    assert targets, "样本页 1 应存在可译目标块"
    out = tmp_path / "audited.pdf"
    report = rewrite_pdf(two_column_pdf, out, layout, ctx, targets, settings)

    assert isinstance(report.min_size_hits, tuple)
    assert set(report.min_size_hits) <= set(report.written)

    quality = audit(two_column_pdf, out, layout, ctx, targets, report, settings)
    assert quality.page_count_match
    assert quality.output_pages == layout.page_count
    assert quality.untranslated == report.untranslated
    assert quality.placeholder_mismatch == ()
    assert quality.non_target_drift is not None, "源文件可读时漂移必须测得出来"

    payload = quality.as_dict()
    assert set(payload) == {
        "source_pages",
        "output_pages",
        "page_count_match",
        "translatable",
        "written",
        "untranslated",
        "untranslated_ratio",
        "overflow",
        "overflow_ratio",
        "missing_glyph",
        "min_size_hits",
        "min_size_ratio",
        "font_shrink_hits",
        "font_shrink_ratio",
        "formula_layout_failed",
        "formula_layout_failed_ratio",
        "math_zone_drift",
        "residual_english",
        "residual_english_ratio",
        "placeholder_mismatch",
        "placeholder_ok_ratio",
        "numbers_rewrite_lost",
        "numbers_output_lost",
        "numbers_units_lost",
        "blank_pages",
        "untranslated_pages",
        "non_target_drift",
        "position_drift",
        "file_growth",
        "glossary_terms_expected",
        "glossary_violations",
        "glossary_compliance",
        "warnings",
    }
    assert isinstance(payload["warnings"], list)
    # Position drift and word frequency drift are calculated in the same batch: both must be measured when the source file can be read.
    assert quality.position_drift is not None
    assert quality.math_zone_drift == (), "样本页的公式保留区应原样留在产物里"
    # There is no glossary in the test workspace: the number of items that should be used is 0, and the compliance rate is always 1.0 (there is no agreement to violate).
    assert quality.glossary_terms_expected == 0
    assert quality.glossary_violations == ()
    assert quality.glossary_compliance == 1.0


def test_font_shrink_hits_catch_blocks_pushed_below_original_size(
    two_column_pdf: Path, settings, tmp_path: Path
):
    """Blocks whose font size is suppressed will be entered into `font_shrink_hits`, while blocks whose font size remains unchanged will not be entered.

    This indicator fills the gap of `min_size_hits`: the latter only captures the extreme of "shrinking to the minimum font size and bottoming out".
    The common shrinkage of 10pt to 7pt is equally uncomfortable for readers, but they can't check it out.
    """
    layout, ctx = extract_layout(two_column_pdf, settings)
    blocks = [b for b in layout.pages[0].blocks if b.translatable]
    assert blocks, "样本页 1 应存在可译目标块"

    def targets_for(filler: str) -> dict[str, str]:
        return {
            b.block_id: filler + "".join(p for p in b.masked_text.split() if p.startswith("["))
            for b in blocks
        }

    # The translation is much longer than the original text: the font size must be reduced to fit (the 10pt text is reduced to min_font_size 6pt).
    long_report = rewrite_pdf(
        two_column_pdf,
        tmp_path / "shrunk.pdf",
        layout,
        ctx,
        targets_for("这是被故意写得很长的译文句子，" * 40),
        settings,
    )
    assert set(long_report.font_shrink_hits) <= set(long_report.written)
    assert long_report.font_shrink_hits, "译文远长于原文时应有块被压小字号"

    # The translation is extremely short: the font size remains the original block font size (ratio 1.0) and should not be marked.
    short_report = rewrite_pdf(
        two_column_pdf,
        tmp_path / "kept_size.pdf",
        layout,
        ctx,
        targets_for("短。"),
        settings,
    )
    assert short_report.font_shrink_hits == ()


def test_document_context_is_per_document(two_column_pdf: Path, settings):
    """The placeholder numbers of the two documents do not affect each other, and there is no cross-document residue. """
    first, first_ctx = extract_layout(two_column_pdf, settings)
    second, second_ctx = extract_layout(two_column_pdf, settings)
    assert first.doc_id == second.doc_id
    assert first_ctx.doc_id == second_ctx.doc_id
    assert first_ctx.registry.entries() == second_ctx.registry.entries()
    assert first_ctx.registry.non_contiguous() == {}
    other = DocumentContext(doc_id="other")
    assert other.registry.counts().get("REF", 0) == 0


def _image_only_pdf(path: Path) -> Path:
    """Create a picture PDF: one picture on the entire page without any text layer. """
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    pixmap = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 40, 30), 0)
    page.insert_image(fitz.Rect(20, 20, 380, 280), pixmap=pixmap)
    doc.save(str(path))
    doc.close()
    return path


def _vector_only_pdf(path: Path) -> Path:
    """Create a text-converted PDF: full page vector path, zero characters, zero images (such as `proj.pdf`)."""
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    shape = page.new_shape()
    for row in range(18):
        for col in range(10):
            x = 10 + col * 38
            y = 10 + row * 15
            shape.draw_rect(fitz.Rect(x, y, x + 24, y + 6))
    shape.finish(color=(0, 0, 0), fill=(0.8, 0.8, 0.8))
    shape.commit()
    doc.save(str(path))
    doc.close()
    return path


def test_image_only_page_is_flagged_as_ocr_required(settings, tmp_path: Path):
    """Full-page images and no text layer must be marked explicitly and cannot be passed silently as a normal empty document."""
    layout, _ = extract_layout(_image_only_pdf(tmp_path / "scan.pdf"), settings)
    assert layout.pages[0].ocr_required
    assert layout.stats["ocr_required_pages"] == [0]
    assert layout.stats["blocks"] == 0


def test_vector_only_page_is_flagged_as_ocr_required(settings, tmp_path: Path):
    """The text conversion software also does not have a text layer, and it will be missed if you only look at the bitmap, so it must be marked together."""
    layout, _ = extract_layout(_vector_only_pdf(tmp_path / "outlined.pdf"), settings)
    assert layout.pages[0].ocr_required
    assert layout.stats["ocr_required_pages"] == [0]


def test_text_pages_are_not_flagged(settings, two_column_pdf: Path):
    """Normal text pages should not be mismarked for OCR."""
    layout, _ = extract_layout(two_column_pdf, settings)
    assert layout.stats["ocr_required_pages"] == []
    assert all(not page.ocr_required for page in layout.pages)


def _one_line_pdf(path: Path, y: float, text: str = "alpha beta gamma delta") -> Path:
    """A synthetic sample of one page and one line of text: Pin "the word is still there but the position has moved" and "the formula glyph is gone" separately. """
    doc = fitz.open()
    page = doc.new_page(width=595.0, height=842.0)
    page.insert_text(fitz.Point(60.0, y), text, fontname="helv", fontsize=10.0)
    doc.save(str(path))
    doc.close()
    return path


def _formula_block(
    block_id: str,
    bbox: tuple[float, float, float, float],
    rects: list[tuple[float, float, float, float]],
) -> Block:
    page, index = (int(part) for part in block_id.split(":"))
    return Block(
        block_id=block_id,
        page=page,
        index=index,
        bbox=bbox,
        raw_text="f(x)=a+b",
        masked_text="[[m1]]",
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
        math_rects={"[[m1]]": rects},
    )


def test_zone_chars_changed_tolerates_grid_jitter() -> None:
    """The reserved area is checked by character: after quantization, the jitter of ±1 frame is considered unchanged, and the jitter with fewer words/more words/moved further is considered changed.

    Relaxing one frame is for rewriting the content flow: the unerased glyphs will be reserialized, and the floating point coordinates will have sub-point jitter, just under the
    Just flip one square on the grid line. If the formula is covered or removed, the entire piece will not match, and the two situations will not be confused.
    """
    before = [(char, 10, 20) for char in "abc"]

    assert not _zone_chars_changed(before, [(char, 10, 20) for char in "abc"])
    assert not _zone_chars_changed(before, [("a", 10, 19), ("b", 11, 20), ("c", 10, 20)])
    # One character missing (covered/erased)
    assert _zone_chars_changed(before, [("a", 10, 20), ("b", 11, 20)])
    # One more character (the translation is pushed into the reserved area)
    assert _zone_chars_changed(before, [(char, 10, 20) for char in "abcd"])
    # It’s still there, but the whole piece was moved
    assert _zone_chars_changed(before, [("a", 10, 20), ("b", 11, 20), ("c", 30, 20)])


def test_chars_in_ignores_glyphs_straddling_zone_boundary() -> None:
    """Adjacent text glyphs pressed on the boundary of the reserved area are not counted as formula glyphs.

    The reserved area is a tight bounding box of the formula span, and adjacent text lines will press on its boundary: the center of the word is still within the area, and the lower half has crossed the boundary.
    4.8 points. After the translation is rearranged, these characters will inevitably change. According to "the center of the character is within the area", they will be erased as formulas - actual measurement in
    7 blocks of false positives were flushed on the double-column. The formula's own glyph fits perfectly with the bounding box (out of bounds 0.0), criterion
    Tightening it to "the whole character is within the area" will not miss any really erased glyphs.
    """
    rect = fitz.Rect(100.0, 100.0, 200.0, 120.0)
    inside = ("A", fitz.Rect(110.0, 105.0, 118.0, 115.0))
    # Adjacent text lines: The word center y=118.0 is still in the area, and the lower edge is 4.8 points out of bounds.
    straddling = ("g", fitz.Rect(110.0, 111.2, 118.0, 124.8))

    assert _chars_in([inside], rect) == [("A", 57, 55)]
    assert _chars_in([inside, straddling], rect) == [("A", 57, 55)]
    # Sub-point jitter (0.4 points out of bounds) is still within tolerance: unerased glyph reserialization will pick up this jitter.
    jittered = ("B", fitz.Rect(110.0, 99.6, 118.0, 109.6))
    assert _chars_in([jittered], rect) == [("B", 57, 52)]


def test_region_drift_separates_word_count_from_position(tmp_path: Path) -> None:
    """The same batch of words are moved across the entire line: the word frequency drift is 0, and the position drift must be reported.

    This is the reason why positional difference exists: `non_target_drift` only looks at the quantity, and it can be the same when the entire row is squeezed out.
    No blocks on this page have been rewritten, and the entire page is considered a non-target area.
    """
    source = _one_line_pdf(tmp_path / "source.pdf", 100.0)
    same = _one_line_pdf(tmp_path / "same.pdf", 100.0)
    moved = _one_line_pdf(tmp_path / "moved.pdf", 160.0)
    source_doc = fitz.open(str(source))
    same_doc = fitz.open(str(same))
    moved_doc = fitz.open(str(moved))
    try:
        assert _measure_region_drift(source_doc, same_doc, {}) == (0.0, 0.0)

        drift, position = _measure_region_drift(source_doc, moved_doc, {})
        assert drift == 0.0, "词一个不差，词频漂移不该动"
        # The caliber is consistent with word frequency drift: a moved word is recorded once on both sides of "the old position is less" and "the new position is more".
        # Remove all 4 words in the entire line, which is 8 / 4 = 2.0 - the ratio can be greater than 1, it measures the deviation rather than the ratio.
        assert position == pytest.approx(2.0)
    finally:
        source_doc.close()
        same_doc.close()
        moved_doc.close()


def test_drift_items_are_unmeasurable_without_source() -> None:
    """The source file cannot be read: both drift items are None ("cannot be measured"), and the protected area check returns empty and does not report again. """
    doc = fitz.open()
    doc.new_page(width=595.0, height=842.0)
    try:
        assert _measure_region_drift(None, doc, {}) == (None, None)
        assert _math_zone_drift(None, doc, {}) == ()
    finally:
        doc.close()


def test_math_zone_drift_flags_formula_not_left_in_place(tmp_path: Path) -> None:
    """Inline formula glyphs are reported if they are not left as they are in the product; if they are left as they are, they are all green.

    `formula_layout_failed` only covers the safe fallback of "cannot wrap around, keep the original text in its entirety", the formula is covered by the translation
    Or it turns green when it is accidentally wiped. This is an independent evidence collection. The reserved area falls within the allowed change area of the block, and the word frequency and position drift at two levels
    They all regard it as their own and skip it, so they can only check it individually by character.
    """
    formula = "f(x)=a+b"
    source_doc = fitz.open(str(_one_line_pdf(tmp_path / "src.pdf", 100.0, formula)))
    same_doc = fitz.open(str(_one_line_pdf(tmp_path / "same.pdf", 100.0, formula)))
    blank_doc = fitz.open()
    blank_doc.new_page(width=595.0, height=842.0)
    try:
        hits = source_doc[0].search_for(formula)
        assert hits, "样本里应能定位到公式"
        # The formula bbox is obtained from the PyMuPDF frame of the source page, converted into a PDF user space and stored in a block (consistent with backfilling).
        box = _to_pdf_bbox(source_doc[0], (hits[0].x0, hits[0].y0, hits[0].x1, hits[0].y1))
        written = {0: [_formula_block("0:0", box, [box])]}

        assert _math_zone_drift(source_doc, same_doc, written) == ()
        assert _math_zone_drift(source_doc, blank_doc, written) == ("0:0",)
    finally:
        source_doc.close()
        same_doc.close()
        blank_doc.close()


def test_ocr_flag_survives_layout_json_roundtrip(settings, tmp_path: Path):
    layout, _ = extract_layout(_image_only_pdf(tmp_path / "scan.pdf"), settings)
    path = save_layout(layout, tmp_path / "layout.json")
    restored, _ = load_layout(path)
    assert restored.pages[0].ocr_required
    assert restored.stats["ocr_required_pages"] == [0]


def _stub_ocr(monkeypatch: pytest.MonkeyPatch, items: list[list[object]]) -> None:
    """Replace the recognition engine with a fixed-result stub: the returned frame is the pixel coordinates, making it easy to back-end whether the conversion is correct."""

    def fake_loader():
        return lambda _image: (items, None)

    monkeypatch.setattr("app.pdf.extract._load_ocr_engine", fake_loader)


def _line_item(x0: float, y0: float, x1: float, y1: float, text: str) -> list[object]:
    return [[[x0, y0], [x1, y0], [x1, y1], [x0, y1]], text, 0.99]


def _ocr_block(
    block_id: str,
    bbox: tuple[float, float, float, float],
    text: str,
    *,
    kind: str = "paragraph",
    skip_reason: str = "",
) -> Block:
    return Block(
        block_id=block_id,
        page=0,
        index=int(block_id.split(":")[1]),
        bbox=bbox,
        raw_text=text,
        masked_text=text,
        font_size=10.0,
        color=0,
        align="left",
        kind=kind,
        line_count=1,
        skip_translate=bool(skip_reason),
        skip_reason=skip_reason,
    )


def test_ocr_fragmented_lines_are_merged_into_paragraphs():
    """OCR's line-by-line blocks must be merged back into paragraphs, otherwise the translation will be cut off line by line and only fit into half a column."""
    page = PageLayout(page=0, width=600.0, height=800.0, ocr_applied=True)
    page.blocks = [
        _ocr_block("0:0", (50.0, 500.0, 280.0, 520.0), "line one"),
        _ocr_block("0:1", (50.0, 480.0, 280.0, 500.0), "line two"),
    ]

    _merge_ocr_paragraphs(page)

    assert len(page.blocks) == 1
    merged = page.blocks[0]
    assert merged.block_id == "0:0"
    assert merged.raw_text == "line one line two"
    assert merged.masked_text == "line one line two"
    assert merged.bbox == (50.0, 480.0, 280.0, 520.0)
    assert merged.line_count == 2


def test_ocr_figure_labels_above_caption_are_skipped():
    """The axes/legend above the figure title cannot be sent for translation, and the text below the figure title must be retained."""
    page = PageLayout(page=0, width=600.0, height=800.0, ocr_applied=True)
    page.blocks = [
        _ocr_block("0:0", (300.0, 400.0, 550.0, 450.0), "Figure 1.", skip_reason="caption"),
        _ocr_block("0:1", (320.0, 470.0, 500.0, 500.0), "training error (%)"),
        _ocr_block("0:2", (320.0, 100.0, 550.0, 300.0), "body text below the caption"),
    ]

    _skip_ocr_figure_labels(page)

    assert page.blocks[1].skip_reason == "figure"
    assert not page.blocks[1].translatable
    assert page.blocks[2].translatable


def test_ocr_long_body_above_caption_is_not_skipped():
    """The long text above the figure title cannot be swallowed up as an in-figure annotation; only short blocks are treated as legends."""
    page = PageLayout(page=0, width=600.0, height=800.0, ocr_applied=True)
    page.blocks = [
        _ocr_block("0:0", (300.0, 400.0, 550.0, 450.0), "Figure 1.", skip_reason="caption"),
        _ocr_block(
            "0:1",
            (320.0, 470.0, 500.0, 620.0),
            "This is ordinary body text that happens to sit above the caption " * 4,
        ),
    ]

    _skip_ocr_figure_labels(page)

    assert page.blocks[1].translatable
    assert page.blocks[1].skip_reason == ""


@pytest.mark.parametrize("text", [
    "The method converges reliably on all benchmark test sets",
    "这个方法在所有测试数据集上表现良好",
])
def test_ocr_sentence_without_final_punctuation_near_caption_remains_reviewable(text):
    page = PageLayout(page=0, width=600.0, height=800.0, ocr_applied=True)
    caption = _ocr_block("0:0", (300, 400, 550, 450), "Figure 1.", skip_reason="caption")
    body = _ocr_block("0:1", (320, 470, 500, 490), text)
    page.blocks = [caption, body]
    _skip_ocr_figure_labels(page)
    assert body.translatable


def test_short_sentence_above_caption_keeps_translation_but_does_not_cover_figure(settings, tmp_path: Path):
    """Short text cannot be recognized as a legend; when the attribution of a chart is unclear, the original image cannot be covered with a white background."""
    source, output = tmp_path / "scan.pdf", tmp_path / "result.pdf"
    doc = fitz.open()
    pg = doc.new_page(width=600, height=800)
    pg.draw_rect(fitz.Rect(120, 285, 330, 300), color=(0, 0, 0), fill=(0, 0, 0))
    doc.save(source)
    doc.close()
    body = _ocr_block("0:0", (120, 500, 330, 515), "The method converges on this benchmark.")
    caption = _ocr_block("0:1", (80, 450, 520, 475), "Figure 1.", skip_reason="caption")
    page = PageLayout(page=0, width=600, height=800, ocr_applied=True, ocr_required=True, blocks=[body, caption])
    _skip_ocr_figure_labels(page)
    assert body.translatable
    layout = DocumentLayout(doc_id="scan", pdf_path=str(source), page_count=1, pages=[page], placeholders={}, stats={})
    ctx = DocumentContext(doc_id="scan")
    report = rewrite_pdf(source, output, layout, ctx, {body.block_id: "方法在此基准上收敛。"}, settings)
    assert body.block_id in report.ocr_layout_failed
    assert body.block_id not in report.written
    with fitz.open(source) as before, fitz.open(output) as after:
        clip = fitz.Rect(120, 285, 330, 300)
        assert before[0].get_pixmap(clip=clip).samples == after[0].get_pixmap(clip=clip).samples
    quality = audit(source, output, layout, ctx, {body.block_id: "方法在此基准上收敛。"}, report, settings)
    assert any("保留原图" in warning for warning in quality.warnings)


def test_ocr_figure_zone_stops_at_author_email_but_keeps_chart_protected(settings, tmp_path: Path):
    from app.pdf.ocr_layout import _ocr_figure_zones

    caption = _ocr_block("0:0", (307, 445, 547, 488), "Figure 1.", skip_reason="caption")
    chart = _ocr_block("0:1", (320, 540, 500, 560), "The chart shows training errors.")
    email = _ocr_block("0:2", (195, 596, 401, 608), "{authors} @example.com", skip_reason="link")
    author = _ocr_block("0:3", (321, 627, 460, 641), "Shaoqing Ren Jian Sun")
    page = PageLayout(page=0, width=612, height=792, ocr_applied=True, blocks=[caption, chart, email, author])
    assert _ocr_figure_zones(page) == [(307, 488, 547, 594.0)]
    source, output = tmp_path / "scan.pdf", tmp_path / "out.pdf"
    with fitz.open() as doc:
        doc.new_page(width=612, height=792)
        doc.save(source)
    layout = DocumentLayout(doc_id="scan", pdf_path=str(source), page_count=1, pages=[page], placeholders={}, stats={"ocr_margin_mask": True})
    ctx = DocumentContext(doc_id="scan")
    translations = {chart.block_id: "训练误差", author.block_id: "邵庆仁 孙剑"}
    report = rewrite_pdf(source, output, layout, ctx, translations, settings)
    assert chart.block_id in report.ocr_layout_failed
    assert author.block_id in report.written
    quality = audit(source, output, layout, ctx, translations, report, settings)
    assert any("页边遮罩" in warning for warning in quality.warnings)


def test_ocr_margin_filter_keeps_edge_text_and_numbers(settings, tmp_path: Path):
    from app.pdf.extract import _drop_ocr_margin_noise
    from app.pdf.model import SpanInfo
    def span(text, bbox):
        return SpanInfo(text=text, bbox=bbox, font="OCR", size=10, color=0)
    doc = fitz.open()
    page = doc.new_page(width=600, height=800)
    spans = [span("A sentence near the page edge.", (2, 200, 150, 215)),
             span("42", (100, 300, 115, 315)), span("3", (300, 780, 310, 790)),
             span("arXiv:1512.03385", (2, 100, 40, 200)),
             span("arXiv:1 important results", (2, 500, 150, 515))]
    kept = _drop_ocr_margin_noise(spans, page)
    assert [s.text for s in kept] == ["A sentence near the page edge.", "42", "arXiv:1 important results"]
    doc.close()


def test_ocr_attached_arxiv_stamp_is_not_written_over_original(settings, tmp_path: Path):
    source, output = tmp_path / "scan.pdf", tmp_path / "result.pdf"
    doc = fitz.open()
    doc.new_page(width=600, height=800)
    doc.save(source)
    doc.close()
    block = _ocr_block("0:0", (60, 400, 300, 420), "arXiv:1 places on the dataset.")
    page = PageLayout(page=0, width=600, height=800, ocr_applied=True, blocks=[block])
    layout = DocumentLayout(doc_id="scan", pdf_path=str(source), page_count=1, pages=[page], placeholders={}, stats={})
    report = rewrite_pdf(source, output, layout, DocumentContext(doc_id="scan"), {block.block_id: "数据集取得第一名。"}, settings)
    assert block.block_id in report.ocr_layout_failed
    assert block.block_id not in report.written


def test_ocr_mask_setting_changes_layout_fingerprint(settings, two_column_pdf: Path):
    on = extract_fingerprint(two_column_pdf, replace(settings, ocr_engine="rapidocr", ocr_margin_mask=True))
    off = extract_fingerprint(two_column_pdf, replace(settings, ocr_engine="rapidocr", ocr_margin_mask=False))
    assert on != off


@pytest.mark.parametrize("enabled,edge_is_white", [(True, True), (False, False)])
def test_ocr_margin_mask_is_explicitly_configurable(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled, edge_is_white):
    import io
    from PIL import Image

    observed = []
    def fake_engine(image_bytes):
        with Image.open(io.BytesIO(image_bytes)) as image:
            observed.append((image.getpixel((14, 556)), image.getpixel((278, 556))))
        return ([], None)

    monkeypatch.setattr("app.pdf.extract._load_ocr_engine", lambda: fake_engine)
    with fitz.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.draw_rect(fitz.Rect(1, 190, 12, 210), color=None, fill=(0, 0, 0))
        page.draw_rect(fitz.Rect(90, 190, 110, 210), color=None, fill=(0, 0, 0))
        _ocr_spans(page, replace(settings, ocr_margin_mask=enabled))
    edge, center = observed[0]
    assert (edge == (255, 255, 255)) is edge_is_white
    assert center == (0, 0, 0)


def test_low_confidence_ocr_is_locatable_and_neighbour_cannot_cover_it(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Low-confidence recognition does not enter the translation, and the coordinates can be traced; the white background of the adjacent translation cannot cover it."""
    confident = _line_item(100, 300, 1000, 350, "The model performs well on the evaluation benchmark.")
    uncertain = _line_item(300, 300, 700, 350, "uncertain 123")
    uncertain[2] = 0.12
    _stub_ocr(monkeypatch, [confident, uncertain])
    source = _vector_only_pdf(tmp_path / "ocr-review.pdf")
    layout, ctx = extract_layout(source, replace(settings, ocr_engine="rapidocr"))
    low = [b for b in layout.pages[0].blocks if b.skip_reason == "ocr-low-confidence"]
    clear = [b for b in layout.pages[0].blocks if b.translatable]
    assert len(low) == 1 and low[0].raw_text == "uncertain 123"
    assert layout.stats["ocr_uncertain_blocks"] == [low[0].block_id]
    from app.schemas import ExtractStatsOut
    assert ExtractStatsOut.model_validate(layout.stats).model_dump()["ocr_uncertain_blocks"] == [low[0].block_id]
    restored, _ = load_layout(save_layout(layout, tmp_path / "layout.json"))
    assert restored.blocks_by_id()[low[0].block_id].bbox == low[0].bbox
    assert clear
    output = tmp_path / "review-zh.pdf"
    report = rewrite_pdf(source, output, layout, ctx, {clear[0].block_id: "模型表现良好。"}, settings)
    assert clear[0].block_id in report.ocr_layout_failed
    quality = audit(source, output, layout, ctx, {clear[0].block_id: "模型表现良好。"}, report, settings)
    assert any("OCR 识别不确定" in warning for warning in quality.warnings)


def test_ocr_missing_confidence_is_marked_uncertain(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    class Output:
        boxes = [[[100.0, 200.0], [500.0, 200.0], [500.0, 250.0], [100.0, 250.0]]]
        txts = ["Text whose score is unavailable"]
        scores = None
    monkeypatch.setattr("app.pdf.extract._load_ocr_engine", lambda: lambda _image: Output())
    with fitz.open(str(_image_only_pdf(tmp_path / "scan.pdf"))) as doc:
        spans = _ocr_spans(doc[0], settings)
    assert len(spans) == 1 and spans[0].ocr_uncertain


def test_legacy_ocr_missing_confidence_is_marked_uncertain(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    item = _line_item(100, 200, 500, 250, "Text whose score is unavailable")[:2]
    _stub_ocr(monkeypatch, [item])
    with fitz.open(str(_image_only_pdf(tmp_path / "scan-legacy.pdf"))) as doc:
        spans = _ocr_spans(doc[0], settings)
    assert len(spans) == 1 and spans[0].ocr_uncertain


def test_page_with_only_uncertain_ocr_keeps_reviewable_box(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    item = _line_item(100, 200, 500, 250, "faint text")
    item[2] = 0.1
    _stub_ocr(monkeypatch, [item])
    layout, _ = extract_layout(_vector_only_pdf(tmp_path / "faint.pdf"), replace(settings, ocr_engine="rapidocr"))
    assert layout.pages[0].ocr_applied
    assert [block.skip_reason for block in layout.pages[0].blocks] == ["ocr-low-confidence"]
    assert layout.stats["ocr_uncertain_blocks"] == [layout.pages[0].blocks[0].block_id]


def test_ocr_engine_keeps_low_score_results(monkeypatch: pytest.MonkeyPatch):
    import sys
    from types import SimpleNamespace
    from app.pdf import extract

    received = {}

    def fake_engine(**kwargs):
        received.update(kwargs)
        return object()

    monkeypatch.setitem(sys.modules, "rapidocr", SimpleNamespace(RapidOCR=fake_engine))
    monkeypatch.setattr(extract, "_OCR_ENGINE", None)
    extract._load_ocr_engine()
    assert received == {"params": {"Global.text_score": 0.0}}


def test_ocr_spans_accept_rapidocr3_output(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """RapidOCR 3.x returns `.boxes/.txts/.scores` objects, which are no longer tuples; coordinate conversion must be consistent."""

    class Output:
        boxes = [[[10.0, 20.0], [110.0, 20.0], [110.0, 50.0], [10.0, 50.0]]]
        txts = ["Scanned line"]
        scores = [0.99]

    monkeypatch.setattr("app.pdf.extract._load_ocr_engine", lambda: lambda _image: Output())
    doc = fitz.open(str(_image_only_pdf(tmp_path / "scan.pdf")))
    page = doc[0]
    spans = _ocr_spans(page, settings)
    doc.close()

    scale = OCR_RENDER_DPI / 72.0
    assert [span.text for span in spans] == ["Scanned line"]
    assert spans[0].bbox == pytest.approx((10 / scale, 20 / scale, 110 / scale, 50 / scale))


def test_ocr_spans_map_pixels_to_page_frame(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The recognition box is folded back to the page frame according to the scaling ratio, and the CropBox offset must no longer be superimposed.

    Here the CropBox is deliberately moved to a non-zero origin: the page frame itself is the coordinate system "from the upper left corner of the CropBox".
    `_to_pdf_bbox` is the step to add offset. If an offset is also added here, y will be offset by a CropBox height as a whole.
    The recognition result falls off the page.
    """
    doc = fitz.open(str(_image_only_pdf(tmp_path / "scan.pdf")))
    page = doc[0]
    page.set_cropbox(fitz.Rect(30.0, 40.0, 330.0, 240.0))
    _stub_ocr(monkeypatch, [_line_item(10.0, 20.0, 110.0, 50.0, "Scanned line")])

    spans = _ocr_spans(page, settings)
    doc.close()

    scale = OCR_RENDER_DPI / 72.0
    assert [span.text for span in spans] == ["Scanned line"]
    assert spans[0].bbox == pytest.approx((10 / scale, 20 / scale, 110 / scale, 50 / scale))
    # Page frame height 200: Any writing method that superimposes CropBox offset will push it out of the page
    assert spans[0].bbox[3] < 200.0


def test_ocr_spans_are_rotation_independent(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`/Rotate` is just a display attribute: temporarily set to zero before rendering, so that the identification frame will be consistent with the coordinates in the unrotated page frame. """
    items = [_line_item(10.0, 20.0, 110.0, 50.0, "Scanned line")]
    doc = fitz.open(str(_image_only_pdf(tmp_path / "scan.pdf")))

    page = doc[0]
    _stub_ocr(monkeypatch, items)
    upright = [_ocr_spans(page, settings)[0].bbox]

    page.set_rotation(90)
    _stub_ocr(monkeypatch, items)
    rotated = [_ocr_spans(page, settings)[0].bbox]
    restored_rotation = page.rotation
    doc.close()

    assert rotated == upright
    assert restored_rotation == 90  # The page object will continue to be read by the downstream, change it back


_SCAN_LINES = [
    _line_item(
        55.0,
        166.0,
        1050.0,
        220.0,
        "This page was exported with every glyph turned into an outline, so the file",
    ),
    _line_item(
        55.0,
        277.0,
        1050.0,
        333.0,
        "carries no text layer at all and the recognizer has to rebuild the paragraphs.",
    ),
]


def test_ocr_page_yields_translatable_blocks(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Scanned pages with OCR turned on will still produce translatable blocks as usual, instead of silent blanks of "Successfully extracted zero content". """
    _stub_ocr(monkeypatch, _SCAN_LINES)
    layout, _ = extract_layout(
        _vector_only_pdf(tmp_path / "outlined.pdf"), replace(settings, ocr_engine="rapidocr")
    )

    page = layout.pages[0]
    assert page.ocr_required and page.ocr_applied
    assert layout.stats["ocr_pages"] == [0]
    assert layout.stats["ocr_engine"] == "rapidocr"
    assert layout.stats["blocks"] > 0
    assert any(block.translatable for block in page.blocks)


def test_ocr_page_is_inert_when_engine_is_off(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Off by default: the same page will only be marked, recognition will not be triggered, and there should be no block output. """
    _stub_ocr(monkeypatch, _SCAN_LINES)
    layout, _ = extract_layout(_vector_only_pdf(tmp_path / "outlined.pdf"), settings)

    page = layout.pages[0]
    assert page.ocr_required and not page.ocr_applied
    assert layout.stats["ocr_pages"] == []
    assert layout.stats["blocks"] == 0


def test_ocr_applied_survives_layout_json_roundtrip(settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`ocr_applied` determines whether to backfill or erase. It must still be there when it is written and read back. """
    _stub_ocr(monkeypatch, _SCAN_LINES)
    layout, _ = extract_layout(
        _vector_only_pdf(tmp_path / "outlined.pdf"), replace(settings, ocr_engine="rapidocr")
    )
    restored, _ = load_layout(save_layout(layout, tmp_path / "layout.json"))

    assert restored.pages[0].ocr_applied
    assert restored.stats["ocr_pages"] == [0]
    assert restored.stats["ocr_engine"] == "rapidocr"


def test_layout_stale_reason_covers_every_extraction_input(settings, two_column_pdf: Path):
    """Fingerprint covers the original content, OCR configuration and chart/formula/reference strategy: any changes must be re-drawn.

    The old implementation only looked at the OCR switch; after changing the skip criterion, you had to manually remember to add `--refresh-layout`. If you forget, you will get the old layout.
    As a product of new rules, the regression conclusion is false.
    """
    layout, _ = extract_layout(two_column_pdf, settings)
    assert layout_stale_reason(layout, two_column_pdf, settings) == ""

    # OCR switch and two "OCR or not" thresholds
    assert layout_stale_reason(layout, two_column_pdf, replace(settings, ocr_engine="rapidocr"))
    assert layout_stale_reason(
        layout, two_column_pdf, replace(settings, ocr_max_chars_per_page=8)
    )
    #Charts/references/processing strategies for inline formulas
    assert layout_stale_reason(layout, two_column_pdf, replace(settings, translate_tables=True))
    assert layout_stale_reason(layout, two_column_pdf, replace(settings, skip_references=False))
    assert layout_stale_reason(
        layout, two_column_pdf, replace(settings, protect_inline_math=False)
    )
    # The original has been changed (retransmission with the same name): the content hash has changed.
    swapped = two_column_pdf.with_name("swapped.pdf")
    swapped.write_bytes(two_column_pdf.read_bytes() + b"\n% padding")
    assert "指纹不一致" in layout_stale_reason(layout, swapped, settings)


def test_layout_without_fingerprint_or_coordinate_space_is_not_reused(settings, two_column_pdf: Path):
    """Old JSON versions without fingerprints or coordinates will be invalid and will not be guessed or defaulted."""
    layout, _ = extract_layout(two_column_pdf, settings)

    no_fingerprint = replace(
        layout, stats={k: v for k, v in layout.stats.items() if k != "extract_fingerprint"}
    )
    assert "指纹" in layout_stale_reason(no_fingerprint, two_column_pdf, settings)

    # The old format spits out the PyMuPDF page frame coordinates. Guessing `pdf` will cause the frame to be mirrored along the horizontal centerline
    unknown_frame = replace(layout, coordinate_space=COORDINATE_SPACE_UNKNOWN)
    assert "坐标" in layout_stale_reason(unknown_frame, two_column_pdf, settings)


def test_loaded_layout_keeps_fingerprint(settings, two_column_pdf: Path, tmp_path: Path):
    """The fingerprint is read back along with the JSON disk, so that the judgment of `reused_layout` can be based on."""
    layout, _ = extract_layout(two_column_pdf, settings)
    restored, _ = load_layout(save_layout(layout, tmp_path / "layout.json"))
    assert restored.stats["extract_fingerprint"] == extract_fingerprint(two_column_pdf, settings)
    assert layout_stale_reason(restored, two_column_pdf, settings) == ""

    # Old JSON does not have a `coordinate_space` key: read back as `unknown`, do not guess a coordinate system for it
    raw = json.loads((tmp_path / "layout.json").read_text(encoding="utf-8"))
    raw.pop("coordinate_space")
    (tmp_path / "legacy.json").write_text(json.dumps(raw), encoding="utf-8")
    legacy, _ = load_layout(tmp_path / "legacy.json")
    assert legacy.coordinate_space == COORDINATE_SPACE_UNKNOWN
    assert layout_stale_reason(legacy, two_column_pdf, settings)


@pytest.fixture(scope="module")
def running_head(header_footer_pdf: Path, settings):
    layout, _ = extract_layout(header_footer_pdf, settings)
    return layout


def test_running_head_and_footer_are_skipped(running_head):
    """The same header is repeated on four pages, and the footer only differs in the page number, both of which remain in English."""
    skipped = [
        b for page in running_head.pages for b in page.blocks if b.skip_reason == "header-footer"
    ]
    assert len(skipped) == 7, "4 条页眉 + 3 条页脚"
    assert all(b.masked_text == b.raw_text for b in skipped), "跳过的块要原样保留原文"
    assert {b.raw_text for b in skipped if "Proceedings" not in b.raw_text} == {
        "Under review as a conference paper at ICLR 2026"
    }


def test_footer_page_number_is_compared_after_normalisation(running_head):
    """The footer increases page by page. Only by erasing the number into `#` can we get "repeat across pages". """
    footers = sorted(
        (
            b
            for page in running_head.pages
            for b in page.blocks
            if b.skip_reason == "header-footer" and "Proceedings" in b.raw_text
        ),
        key=lambda b: b.raw_text,
    )
    assert [b.raw_text.rsplit(" ", 1)[1] for b in footers] == ["1", "2", "3"]


def test_repeated_body_text_outside_the_band_is_translated(running_head):
    """The text is word-for-word identical on four pages, but not in the upper and lower margins: repetition cannot stand alone. """
    repeated = [
        b
        for page in running_head.pages
        for b in page.blocks
        if "no repeated text of its own" in b.raw_text
    ]
    assert len(repeated) == 4
    assert all(b.translatable for b in repeated)


def test_body_text_reaching_the_bottom_edge_is_translated(running_head):
    """The entire bottom text falls within the sideband, but it only appears once and cannot be used as a footer. """
    bottom = next(
        b for b in running_head.pages[3].blocks if "reaches all the way to the bottom edge" in b.raw_text
    )
    assert bottom.translatable


def test_disabling_the_switch_translates_the_running_head(header_footer_pdf: Path, settings):
    """`skip_header_footer=False` When the header and footer are translated as usual. """
    layout, _ = extract_layout(header_footer_pdf, replace(settings, skip_header_footer=False))
    assert not [b for page in layout.pages for b in page.blocks if b.skip_reason == "header-footer"]
    assert any(
        b.raw_text.startswith("Under review as a conference paper") for b in layout.pages[0].blocks
    )


def test_header_footer_key_needs_letters_or_digits():
    """Cross-page comparison key: Pure book title/pure numbers are accepted, scattered letters and empty strings are returned. """
    assert _header_footer_key("Under review as a conference paper at ICLR 2026")
    assert _header_footer_key("12") == "#", "纯页码抹掉数字后只剩占位符，照样能跨页比对"
    assert _header_footer_key("IEEE Transactions on Pattern Analysis, Vol. 45, No. 3")
    assert _header_footer_key("(a)") == ""
    assert _header_footer_key("") == ""


def test_save_layout_and_translations_are_atomic(extracted, tmp_path: Path):
    """The temporary file must be written first and then replaced when downloading: no .tmp remains in the directory, and reading back is consistent with writing. """
    layout, _ = extracted
    layout_file = save_layout(layout, tmp_path / "layout.json")
    translations = {"0:0": "第一段译文", "0:1": "第二段译文"}
    translations_file = save_translations(translations, tmp_path / "t.json")

    restored, _ = load_layout(layout_file)
    assert restored.doc_id == layout.doc_id
    assert len(restored.pages) == len(layout.pages)
    assert load_translations(translations_file) == translations
    assert list(tmp_path.glob("*.tmp")) == [], "原子写不该留下临时文件"


# --------------------------------------------------------------------------------------
# Line number columns on both sides/blank span/alignment strategy (v25)
# --------------------------------------------------------------------------------------


def test_both_margin_line_numbers_are_stripped(two_sided_lineno_pdf: Path, settings):
    """The line numbers in the left and right columns are not allowed to be mixed into the main text, and the block bbox is not allowed to cross the line number column.

    When only processing the left side, the right side line numbers such as ECCV will be integrated into the main text: the line text becomes
    `… recently 005 shown promise`, the right border is nailed to the right edge of the page, `_align` judges the entire paragraph to be centered.
    """
    layout, _ = extract_layout(two_sided_lineno_pdf, settings)
    blocks = layout.pages[0].blocks
    body = next(b for b in blocks if b.raw_text.startswith("The detector runs"))
    assert "001" not in body.raw_text and "008" not in body.raw_text
    assert not any(
        re.fullmatch(r"0\d\d", token) for token in body.raw_text.split()
    ), f"行号混进了正文：{body.raw_text[:80]!r}"
    assert body.bbox[2] < 500.0, "块 bbox 不该跨到右侧行号栏"
    assert body.align == "left"


def test_narrow_margin_line_numbers_are_stripped_with_strong_geometry(
    narrow_margin_lineno_pdf: Path, settings
):
    """Continuous line numbers in the 4–6pt narrow empty band must also be eliminated, and the block bbox must not cross the decorative column. """
    layout, _ = extract_layout(narrow_margin_lineno_pdf, settings)
    first = next(b for b in layout.pages[0].blocks if "Semantic segmentation" in b.raw_text)
    second = next(b for b in layout.pages[1].blocks if "Semantic segmentation" in b.raw_text)

    assert not any(re.fullmatch(r"\d{3}", token) for token in first.raw_text.split())
    assert not any(re.fullmatch(r"\d{3}", token) for token in second.raw_text.split())
    assert first.bbox[0] > 20.0, "左行号栏不能留在正文块 bbox 里"
    assert second.bbox[2] < 386.0, "右行号栏不能留在正文块 bbox 里"


def test_span_with_leading_space_keeps_a_space(settings):
    """Leading whitespace inherent in spans cannot be swallowed by `strip()`.

    LaTeX often leaves interword spaces in the next span of text (`'we propose'` + `' EGVLR'`), two bbox
    End to end, the geometric gap is 0; just looking at the gap will spell `proposeEGVLR`, and the model treats it as one word.
    """
    spans = [
        SpanInfo("we propose", (0.0, 0.0, 50.0, 10.0), "SFRM", 9.0, 0),
        SpanInfo(" EGVLR", (50.0, 0.0, 80.0, 10.0), "SFBX", 9.0, 0),
    ]
    assert _join_span_text(spans, settings, None) == "we propose EGVLR"


def test_strip_symbol_pua_replaces_private_use_with_separator():
    """Replace symbol-font bullets in U+F000-U+F0FF with visual separators."""
    assert _strip_symbol_pua("第一项\uf09f 第二项") == "第一项 · 第二项"
    assert _strip_symbol_pua("没有私用区字符") == "没有私用区字符"


def test_symbol_bullet_does_not_block_the_block(two_column_pdf: Path, settings, tmp_path: Path):
    """When the private area glyphs of a signed font are included in the translation, the entire block must still be dropped, instead of "missing glyphs" to retain the English language. """
    layout, ctx = extract_layout(two_column_pdf, settings)
    block = next(
        b
        for b in layout.pages[0].blocks
        if b.translatable and b.kind == "paragraph" and "[" not in b.masked_text
    )
    out = tmp_path / "bullet.pdf"
    report = rewrite_pdf(
        two_column_pdf, out, layout, ctx, {block.block_id: "第一项\uf09f 第二项"}, settings
    )
    assert block.block_id in report.written
    with fitz.open(out) as doc:
        assert "第一项" in doc[0].get_text()


def test_rewrite_preserves_centered_blocks_by_default(
    two_column_pdf: Path, settings, tmp_path: Path
):
    """The center of the original page is used by default; explicitly turn off `center_align` to align left."""
    layout, ctx = extract_layout(two_column_pdf, settings)
    title = next(
        b for b in layout.pages[0].blocks if b.kind == "heading" and b.align == "center"
    )

    def written_x0(out: Path) -> float:
        with fitz.open(out) as doc:
            page = doc[0]
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    for span in line["spans"]:
                        if "居" in span["text"]:
                            return span["bbox"][0]
        raise AssertionError("产物里找不到译文")

    centered = tmp_path / "centered.pdf"
    rewrite_pdf(
        two_column_pdf, centered, layout, ctx, {title.block_id: "居中的标题文字"}, settings
    )
    with fitz.open(centered) as doc:
        block_x0 = to_mupdf_bbox(doc[0], title.bbox)[0]
    assert written_x0(centered) > block_x0 + 20.0, "默认应按原版面居中"

    left = tmp_path / "left.pdf"
    rewrite_pdf(
        two_column_pdf,
        left,
        layout,
        ctx,
        {title.block_id: "居中的标题文字"},
        replace(settings, center_align=False),
    )
    assert written_x0(left) == pytest.approx(block_x0, abs=1.0), "关闭开关后应左对齐"


# --------------------------------------------------------------------------------------
# Formula: Merge adjacent mathematical spans / LaTeX source code skip / Translation fingerprint (v27)
# --------------------------------------------------------------------------------------


def test_adjacent_math_spans_merge_into_one(settings):
    """`x=2` is three spans in PDF. After merging, only one placeholder and one reserved area should remain."""
    spans = [
        SpanInfo("x", (10.0, 0.0, 16.0, 10.0), "CMMI", 10.0, 0, is_math=True),
        SpanInfo("=", (16.0, 0.0, 22.0, 10.0), "CMSY", 10.0, 0, is_math=True),
        SpanInfo("2", (22.0, 0.0, 28.0, 10.0), "CMR", 10.0, 0, is_math=True),
    ]
    merged = _merge_math_spans(spans, settings)
    assert len(merged) == 1
    assert merged[0].text == "x=2"
    assert merged[0].is_math
    assert merged[0].bbox == (10.0, 0.0, 28.0, 10.0)


def test_math_merge_keeps_the_space_before_the_variable(settings):
    """Leading spaces in italicized variable spans cannot be swallowed by merging: `and B` is not allowed to be spelled `andB`."""
    spans = [
        SpanInfo("and", (0.0, 0.0, 20.0, 10.0), "SFRM", 10.0, 0),
        SpanInfo(" B", (20.0, 0.0, 30.0, 10.0), "SFTI", 10.0, 0, is_math=True),
    ]
    merged = _merge_math_spans(spans, settings)
    assert _join_span_text(merged, settings, None) == "and B"


@pytest.mark.parametrize(
    "text",
    [
        r"\small \begin {aligned} y= &~ \texttt {<think>} ~\textt",
        r"\te xt {f i rst image} =\text {query image}",
        "{PV",
        r"\mathrm{PVE}",
    ],
)
def test_latex_source_blocks_are_recognized(text: str):
    assert _looks_like_latex_source(text)


@pytest.mark.parametrize(
    "text",
    [
        "The ratio is 3 × 3 and the threshold is 0.5.",
        "We typeset the paper with LaTeX and submit it as a PDF.",
        "See Figure 2 for the complete pipeline.",
    ],
)
def test_prose_is_not_taken_for_latex_source(text: str):
    assert not _looks_like_latex_source(text)


def test_formula_glyphs_are_not_glyph_checked(tmp_path: Path, settings):
    """Formula glyphs do not go through the backfill font, and the missing glyph check cannot be used to condemn the entire block to death.

    Actual measurement 7001 `5:12`: The translation is normal, but there is a character in `I˜` after unmask that is not found in CJK font.
    The old implementation kept the entire paragraph in English. Checking should only be done on actually written fragments.
    """
    source = tmp_path / "inline.pdf"
    output = tmp_path / "inline-zh.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((50, 100), "anchor", fontsize=10)
    doc.save(source)
    doc.close()

    ctx = DocumentContext(doc_id="probe")
    placeholder = ctx.registry.register("MATH", "\ue000")  # Private area characters: CJK font has no glyphs
    block = Block(
        block_id="0:0",
        page=0,
        index=0,
        bbox=(50.0, 120.0, 350.0, 200.0),
        raw_text="anchor",
        masked_text=f"中文 {placeholder} 继续中文",
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
        math_rects={placeholder: [(150.0, 150.0, 165.0, 165.0)]},
    )
    layout = DocumentLayout(
        doc_id="probe",
        pdf_path=str(source),
        page_count=1,
        pages=[PageLayout(page=0, width=400, height=300, blocks=[block])],
        placeholders=ctx.registry.entries(),
        stats={},
    )
    report = rewrite_pdf(
        source, output, layout, ctx, {"0:0": f"中文 {placeholder} 继续中文"}, settings
    )
    assert block.block_id not in report.kept_missing_glyph
    assert block.block_id in report.written or block.block_id in report.formula_layout_failed


def test_formula_density_guard_thresholds():
    """There are so many formulas that each line is ≥1 and the total number is ≥6: the paragraph-by-paragraph arrangement will inevitably break the Chinese text into pieces, and the original text will be preserved after rerouting."""
    assert _formula_density_blocked(6, 5)
    assert _formula_density_blocked(13, 6)
    assert not _formula_density_blocked(5, 5)
    assert not _formula_density_blocked(8, 10)
    assert not _formula_density_blocked(2, 1)


def test_fragmented_layout_detects_short_segments():
    """There are many paragraphs and there are only a few words left in each paragraph = the layout is broken, and it will also be treated as a typesetting failure."""
    assert _fragmented_layout([3] * 8)
    assert not _fragmented_layout([20] * 4)
    assert not _fragmented_layout([])


def test_formula_fragments_are_absorbed_into_nearby_equations():
    """The fragments cut out of the formula line should not be used for text translation: they will be written back into the formula area, erasing the denominator/subscript."""

    def block(block_id: str, bbox, text: str, skip: str = "") -> Block:
        return Block(
            block_id=block_id,
            page=0,
            index=int(block_id.split(":")[1]),
            bbox=bbox,
            raw_text=text,
            masked_text=text,
            font_size=9.0,
            color=0,
            align="left",
            kind="paragraph",
            line_count=1,
            skip_translate=bool(skip),
            skip_reason=skip,
        )

    page = PageLayout(
        page=0,
        width=400.0,
        height=600.0,
        blocks=[
            block("0:0", (100.0, 400.0, 300.0, 420.0), r"\hat{A}\frac{...}", "latex-source"),
            block("0:1", (150.0, 395.0, 200.0, 405.0), "}_ i = _i-"),
            block("0:2", (120.0, 425.0, 135.0, 431.0), "hca"),
            block(
                "0:3",
                (100.0, 300.0, 380.0, 340.0),
                "A long prose sentence with enough words to stay translatable.",
            ),
        ],
    )
    assert _absorb_formula_fragments(page) == 2
    assert page.blocks[1].skip_reason == "formula-fragment"
    assert page.blocks[1].protected_rects == [(150.0, 395.0, 200.0, 405.0)]
    assert page.blocks[2].skip_reason == "formula-fragment"
    assert page.blocks[3].skip_translate is False


def test_order_blocked_translation_is_not_written(tmp_path: Path, settings):
    """Translations with correct frequency and wrong order: backfilling refuses to be written, and is recorded separately as `order_blocked`, which is not counted as "untranslated". """
    source = tmp_path / "anchor.pdf"
    output = tmp_path / "anchor-zh.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text((50, 100), "anchor text", fontsize=10)
    doc.save(source)
    doc.close()

    ctx = DocumentContext(doc_id="probe")
    first = ctx.registry.register("MATH", "x")
    second = ctx.registry.register("MATH", "y")
    block = Block(
        block_id="0:0",
        page=0,
        index=0,
        bbox=(50.0, 197.0, 200.0, 210.0),
        raw_text="First x then y.",
        masked_text=f"First {first} then {second}.",
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
    )
    layout = DocumentLayout(
        doc_id="probe",
        pdf_path=str(source),
        page_count=1,
        pages=[PageLayout(page=0, width=400, height=300, blocks=[block])],
        placeholders=ctx.registry.entries(),
        stats={},
    )

    report = rewrite_pdf(
        source, output, layout, ctx, {"0:0": f"先 {second} 后 {first}"}, settings
    )
    assert report.order_blocked == ("0:0",)
    assert report.untranslated == ()
    assert report.written == ()

    # If the placeholder is really lost, it will still be treated as "untranslated" and cannot be taken away by order_blocked.
    report = rewrite_pdf(source, output, layout, ctx, {"0:0": "只译了正文"}, settings)
    assert report.untranslated == ("0:0",)
    assert report.order_blocked == ()


def test_translations_carry_the_extraction_fingerprint(tmp_path: Path):
    """The translation has fingerprints: Only after the layout is redrawn can the block-level action detect "different sources" and reject them. """
    path = save_translations({"0:0": "译文"}, tmp_path / "t.json", fingerprint="abc123")
    assert load_translations(path) == {"0:0": "译文"}
    blocks, fingerprint = load_translations_payload(path)
    assert blocks == {"0:0": "译文"}
    assert fingerprint == "abc123"

    # The naked dict before the upgrade is still readable, and the fingerprint is processed as an empty string (there is no way to judge, and it is released according to the original behavior).
    legacy = tmp_path / "legacy.json"
    legacy.write_text('{"0:0": "旧译文"}', encoding="utf-8")
    assert load_translations_payload(legacy) == ({"0:0": "旧译文"}, "")
