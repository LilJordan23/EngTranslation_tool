"""Offline test fixture: use PyMuPDF to synthesize PDF, no API Key or external materials are required in the whole process. """

from __future__ import annotations

import sys
from pathlib import Path

import fitz
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import Settings  # noqa: E402

PAGE_W, PAGE_H = 595.0, 842.0
LEFT_X, COL_W = 50.0, 230.0
RIGHT_X = 305.0

TITLE = "A Pure CPU Layout Engine for Scientific PDF Translation"


def _write_heading(page: fitz.Page, x: float, baseline_y: float, text: str, size: float = 12.0) -> None:
    page.insert_text(fitz.Point(x, baseline_y), text, fontname="helv", fontsize=size)


def _write_paragraph(
    page: fitz.Page,
    x: float,
    top: float,
    text: str,
    size: float = 10.0,
    leading: float = 13.0,
    lines: int = 8,
) -> None:
    """Write a justified paragraph to simulate the text geometry after LaTeX typesetting. """
    rect = fitz.Rect(x, top, x + COL_W, top + leading * lines)
    rc = page.insert_textbox(
        rect, text, fontsize=size, fontname="helv", align=fitz.TEXT_ALIGN_JUSTIFY
    )
    assert rc >= 0, f"段落未放进给定矩形：{text[:24]}..."


def _write_inline_mixed_line(page: fitz.Page, x: float, baseline_y: float) -> None:
    """The inline formula spelled out by "text span + math span + text span" on the same baseline.

    Leave a real word spacing between spans (about 3.5pt at 10pt font size), consistent with the layout of LaTeX inline formulas;
    Tight 1pt gaps only appear inside formulas like `f(x)` and are not used to separate words.
    """
    size = 10.0
    cursor = x
    for chunk, fontname in (
        ("we compute", "helv"),
        ("\u2211 i x i", "china-ss"),
        ("for each row", "helv"),
    ):
        page.insert_text(fitz.Point(cursor, baseline_y), chunk, fontname=fontname, fontsize=size)
        cursor += fitz.get_text_length(chunk, fontname=fontname, fontsize=size) + 3.5


def build_two_column_pdf(path: Path) -> Path:
    """Two-page paper sample: banner title + two-column text + inline formulas + quotations + reference area. """
    doc = fitz.open()

    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    title_size = min(16.0, 460.0 / fitz.get_text_length(TITLE, fontname="helv", fontsize=10.0) * 10.0)
    title_width = fitz.get_text_length(TITLE, fontname="helv", fontsize=title_size)
    page.insert_text(
        fitz.Point((PAGE_W - title_width) / 2, 60.0),
        TITLE,
        fontname="helv",
        fontsize=title_size,
    )

    _write_heading(page, LEFT_X, 100.0, "1 Introduction")
    _write_paragraph(
        page,
        LEFT_X,
        110.0,
        "Translation of scientific PDFs usually relies on heavy vision models [12] and a "
        "lot of GPU memory. We instead project the layout [3, 4] and rebuild paragraphs "
        "in linear time, as shown by (Smith, 2019) and Johnson et al. 2020 in their survey.",
        lines=6,
    )
    _write_heading(page, LEFT_X, 205.0, "2 Method")
    _write_paragraph(
        page,
        LEFT_X,
        215.0,
        "Given a page we first split columns by projecting spans on the x axis, then merge "
        "lines into blocks and finally mask inline formulas before translation, see [7].",
        lines=5,
    )
    _write_inline_mixed_line(page, LEFT_X, 295.0)

    _write_paragraph(
        page,
        RIGHT_X,
        110.0,
        "The masked text keeps placeholders inline so that the model never sees raw symbols "
        "and cannot hallucinate the formulas of the original paper.",
        lines=5,
    )
    page.insert_text(
        fitz.Point(RIGHT_X, 205.0), "\u2211 \u222b \u03b1 \u03b2 \u2264 \u03b3 \u03b4 \u03b5",
        fontname="china-ss",
        fontsize=12.0,
    )
    _write_heading(page, RIGHT_X, 240.0, "3 Results")
    _write_paragraph(
        page,
        RIGHT_X,
        250.0,
        "We evaluate on one hundred papers and observe a stable throughput on a single CPU "
        "core without any GPU acceleration at all.",
        lines=5,
    )
    page.insert_text(
        fitz.Point(RIGHT_X, 340.0),
        "https://example.com/paper/12345",
        fontname="helv",
        fontsize=9.0,
    )

    second = doc.new_page(width=PAGE_W, height=PAGE_H)
    _write_heading(second, LEFT_X, 100.0, "References")
    for offset, entry in enumerate(
        (
            "[1] Smith J. Layout analysis for documents. 2019.",
            "[2] Johnson K. Vision models in practice. 2020.",
            "[3] Lee M. Caching strategies for translation. 2021.",
            "[4] Wang Q. Placeholder isolation revisited. 2022.",
        )
    ):
        second.insert_text(
            fitz.Point(LEFT_X, 120.0 + offset * 12.0), entry, fontname="helv", fontsize=9.0
        )
    _write_paragraph(
        second,
        RIGHT_X,
        110.0,
        "This paragraph sits in the right column of the second page and follows the "
        "references heading in reading order, so the engine must mark it as a reference "
        "and leave it untranslated to avoid wasting tokens on bibliography material.",
        lines=7,
    )

    doc.save(str(path))
    doc.close()
    return path


def build_submission_pdf(path: Path) -> Path:
    """Sample submission template: left line number column + small caps title + references + appendices.

    These are typesettings that actually exist in the ICLR/NeurIPS submission template but are not covered by `build_two_column_pdf`:

    - Margin line number column: A zero-padded 6-digit line number (8pt) is placed to the left of the text, separated from the text by an entire empty band. Row grouping by vertical
      Overlapping and merging will merge them into the main text line, and the font size ratio of 8/10 just falls into the superscript and subscript criteria.
    - Small caps title: `ABSTRACT` is split into 12pt `A` and 9.6pt `BSTRACT`, with `REFERENCES`
      The splitting methods are the same; both share the baseline, the small font size does not protrude from the main font frame, and it is not a superscript or a subscript.
    - References are followed by appendices: `A PARAMETER COMPOSITION` is the scientific text of the supplementary material, not the literature.
    """
    doc = fitz.open()
    num_x, body_x = 30.0, 80.0
    line_tops = [88.0, 100.0, 112.0, 124.0, 136.0, 148.0, 160.0]

    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    for offset, baseline in enumerate(line_tops):
        page.insert_text(
            fitz.Point(num_x, baseline), f"{offset + 1:06d}", fontname="helv", fontsize=8.0
        )
    page.insert_text(fitz.Point(body_x, line_tops[0]), "A", fontname="helv", fontsize=12.0)
    page.insert_text(
        fitz.Point(body_x + fitz.get_text_length("A", fontname="helv", fontsize=12.0), line_tops[0]),
        "BSTRACT",
        fontname="helv",
        fontsize=9.6,
    )
    for baseline, text in zip(
        line_tops[1:],
        (
            "We measure batch-one latency and throughput on one accelerator.",
            "The detector runs about 385 times faster than the baseline and",
            "the difference is stable across three random seeds in our sweep.",
            "Each number below is reported without any post-hoc selection.",
            "We keep the protocol identical for every method in the table.",
            "All runs use the same preprocessing and the same fitting schedule.",
        ),
    ):
        page.insert_text(fitz.Point(body_x, baseline), text, fontname="helv", fontsize=10.0)

    second = doc.new_page(width=PAGE_W, height=PAGE_H)
    _write_heading(second, LEFT_X, 100.0, "References")
    for offset, entry in enumerate(
        (
            "[1] Batzner K. EfficientAD: accurate visual anomaly detection. 2024.",
            "[2] Heckler L. Anomaly detection at millisecond latencies. 2023.",
            "[3] K nig R. Towards total recall in industrial inspection. 2022.",
        )
    ):
        second.insert_text(
            fitz.Point(LEFT_X, 120.0 + offset * 12.0), entry, fontname="helv", fontsize=9.0
        )

    third = doc.new_page(width=PAGE_W, height=PAGE_H)
    _write_heading(third, LEFT_X, 100.0, "A Parameter Composition")
    _write_paragraph(
        third,
        LEFT_X,
        110.0,
        "Table 2 groups shared pretrained checkpoints together with the task specific "
        "components that each method adds on top of them, so that the parameter budget "
        "of every entry can be compared on a single footing.",
        lines=6,
    )

    doc.save(str(path))
    doc.close()
    return path


def build_figure_pdf(path: Path) -> Path:
    """Sample of mixed image and text: main text + floating image on the same page (small text within the image), and an entire paragraph of text enclosed by a large border.

    This is the most common mixed arrangement of images and text in submissions: the text is arranged in a single column on the left, a result image is inserted in the upper right, and the panel title,
    The font size of the grouping label is much smaller than the main text, but vertically overlaps the main text line. Line groups are only merged according to vertical overlap, and they will be merged into the main text.
    OK, fragmentary translations such as `In Multi-class` appear in the product; the picture title is pulled into the middle of the text. The second page is enclosed by the border
    It is the entire text (algorithm box, color block reference): it is the same as the picture frame, which is a large rectangle that encloses the text. Click "The picture area will not be translated"
    Also keep the original text.
    """
    doc = fitz.open()

    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    _write_paragraph(
        page,
        LEFT_X,
        96.0,
        "Industrial anomaly detection measures detection accuracy and deployment cost "
        "jointly across many methods and datasets, so a common measurement protocol is "
        "required for every comparison.",
        lines=6,
    )
    figure = fitz.Rect(340.0, 90.0, 540.0, 220.0)
    page.draw_rect(figure, color=(0.2, 0.2, 0.2), width=0.8)
    for x, baseline, label in (
        (350.0, 104.0, "Original"),
        (420.0, 104.0, "Ground truth"),
        (350.0, 130.0, "Prediction"),
        (420.0, 130.0, "Anomaly map"),
        (350.0, 156.0, "Multi-class"),
    ):
        page.insert_text(fitz.Point(x, baseline), label, fontname="helv", fontsize=5.0)
    # The legend text that is close to/pressing the border of the frame: `_inside_any` has been strictly included to determine the overlap ratio of these two labels.
    # Only 80% and 60% respectively will be judged as "not in the picture" and merged into the main text line, and then pushed back to the picture after translation.
    page.insert_text(fitz.Point(figure.x0 - 6.0, 150.0), "Stored", fontname="helv", fontsize=5.0)
    page.insert_text(fitz.Point(430.0, figure.y0 + 2.0), "Cost", fontname="helv", fontsize=5.0)
    page.insert_text(
        fitz.Point(340.0, 240.0),
        "Figure 1: Qualitative results of five anomaly detection methods.",
        fontname="helv",
        fontsize=8.0,
    )
    page.insert_textbox(
        fitz.Rect(LEFT_X, 300.0, 545.0, 370.0),
        "Below the figure the text spans the full column again, and every sentence there "
        "belongs to the body of the paper rather than to the illustration above it.",
        fontsize=10.0,
        fontname="helv",
        align=fitz.TEXT_ALIGN_JUSTIFY,
    )

    boxed = doc.new_page(width=PAGE_W, height=PAGE_H)
    box = fitz.Rect(50.0, 90.0, 545.0, 200.0)
    boxed.draw_rect(box, color=(0.1, 0.1, 0.1), width=0.8)
    rc = boxed.insert_textbox(
        fitz.Rect(60.0, 100.0, 535.0, 190.0),
        "Algorithm 1 keeps every placeholder inline while the engine rebuilds paragraphs, "
        "so the model never sees the raw formulas of the original paper.",
        fontsize=10.0,
        fontname="helv",
        align=fitz.TEXT_ALIGN_JUSTIFY,
    )
    assert rc >= 0, "算法框里的正文没放进给定矩形"

    doc.save(str(path))
    doc.close()
    return path


def build_table_pdf(path: Path) -> Path:
    """Sample of a real form with borders: the content of the form is not translated, and the text outside the form is translated as usual.

    The table is drawn according to the common drawing method of the submission template: the outer frame is a rectangle, the internal horizontal and vertical lines are line segments, and the header line is shaded. outer frame
    If the rectangular area is large enough, it will fall into `_figure_rects`; if you only judge by "table area is covered by the picture area", the entire table will be regarded as a picture.
    The table content will be translated. This sample is used to block that change.
    """
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    _write_paragraph(
        page,
        LEFT_X,
        96.0,
        "Detection accuracy and deployment cost are reported together so that every entry "
        "of the comparison table can be read on the same footing.",
        lines=4,
    )
    x0, top, cw, rh = 60.0, 190.0, 160.0, 22.0
    rows, cols = 4, 3
    page.draw_rect(
        fitz.Rect(x0, top, x0 + cols * cw, top + rh), fill=(0.9, 0.9, 0.9), width=0
    )
    page.draw_rect(fitz.Rect(x0, top, x0 + cols * cw, top + rows * rh), width=0.7)
    for r in range(1, rows):
        y = top + r * rh
        page.draw_line(fitz.Point(x0, y), fitz.Point(x0 + cols * cw, y), width=0.7)
    for c in range(1, cols):
        x = x0 + c * cw
        page.draw_line(fitz.Point(x, top), fitz.Point(x, top + rows * rh), width=0.7)
    for r in range(rows):
        for c in range(cols):
            page.insert_text(
                fitz.Point(x0 + c * cw + 6.0, top + r * rh + 15.0),
                f"row {r} column {c} value {r * cols + c}",
                fontname="helv",
                fontsize=9.0,
            )
    _write_paragraph(
        page,
        LEFT_X,
        330.0,
        "The paragraph after the table is ordinary body text and has to be translated even "
        "though the content of the table itself is left untouched.",
        lines=4,
    )

    doc.save(str(path))
    doc.close()
    return path


def build_header_footer_pdf(path: Path) -> Path:
    """Header and footer sample: four pages of the same header + three pages of increasing footers, plus a bottom text.

    The headers and footers are not translated, and "falling within the upper and lower margins" and "repeating across pages" are indispensable. This sample lists each criterion individually.
    Pin alone:

    - The header is the same word-for-word on the four pages, and the footer only has an increasing page number - the former proves the "repetition", and the latter proves the cross-page comparison.
      You must first erase the number with `#`, otherwise you will never get a duplicate.
    - The text paragraph is word-for-word identical on four pages but translated as usual: it falls in the middle of the page and the position rule does not hold.
    - The main text on page 4 is attached to the bottom of the page and falls entirely in the margin. It is also translated as usual: it only appears once, and it does not appear again if it is repeated.
      established. It is very common to paste text at the bottom of PDFs with small margins. This criterion prevents accidental damage.
    """
    doc = fitz.open()
    header = "Under review as a conference paper at ICLR 2026"
    body = (
        "The body of the paper continues on every page so that the running head has no "
        "repeated text of its own to be compared with."
    )
    for index in range(4):
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        page.insert_text(fitz.Point(108.0, 36.0), header, fontname="helv", fontsize=8.0)
        _write_paragraph(page, LEFT_X, 90.0, body, lines=5)
        if index < 3:
            # The bottom edge of the page in PDF user space is y ≤ 842 × 6% ≈ 50.5, that is, the fitz coordinate y ≥ 791.5.
            page.insert_text(
                fitz.Point(LEFT_X, 818.0),
                f"Proceedings of the 42nd International Conference on Machine Learning, page {index + 1}",
                fontname="helv",
                fontsize=8.0,
            )
        else:
            _write_paragraph(
                page,
                LEFT_X,
                790.0,
                "Body text that reaches all the way to the bottom edge is still translated, "
                "because it never repeats on the pages that follow.",
                leading=12.0,
                lines=4,
            )

    doc.save(str(path))
    doc.close()
    return path


def build_two_sided_lineno_pdf(path: Path) -> Path:
    """A sample with line number columns on the left and right sides (the form of the ECCV submission template).

    The line number on the left has long been eliminated, but the column on the right will be merged into the main text line: the text becomes `… recently 005 shown promise`,
    The right border of the block bbox is nailed to the right edge of the page, `_align` then determines the entire paragraph to be centered, and the Chinese characters are centered line by line during backfill.
    This sample sticks to "eliminate both sides, and the bbox is not allowed to cross the line number column".
    """
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    title = "A Two Sided Line Number Sample"
    title_size = 14.0
    title_width = fitz.get_text_length(title, fontname="helv", fontsize=title_size)
    page.insert_text(
        fitz.Point((PAGE_W - title_width) / 2, 70.0),
        title,
        fontname="helv",
        fontsize=title_size,
    )
    lines = (
        "The detector runs about 385 times faster than the baseline and",
        "the difference is stable across three random seeds in our sweep.",
        "Each number below is reported without any post-hoc selection.",
        "We keep the protocol identical for every method in the table.",
        "All runs use the same preprocessing and the same fitting schedule.",
        "The margin numbers on both sides are decoration, not content.",
        "They must never be translated nor merged into the paragraph text.",
        "A right column was the one that used to survive the filter.",
    )
    for offset, text in enumerate(lines):
        baseline = 100.0 + offset * 13.0
        page.insert_text(fitz.Point(30.0, baseline), f"{offset + 1:03d}", fontname="helv", fontsize=7.0)
        page.insert_text(fitz.Point(520.0, baseline), f"{offset + 1:03d}", fontname="helv", fontsize=7.0)
        page.insert_text(fitz.Point(80.0, baseline), text, fontname="helv", fontsize=10.0)

    doc.save(str(path))
    doc.close()
    return path


def build_narrow_margin_lineno_pdf(path: Path) -> Path:
    """Sample of narrow margin line numbers: one column on each page, with only about 5pt between line numbers and text.

    The empty space of this type of layout is lower than `MIN_GUTTER_WIDTH`, but the line numbers are continuously arranged from the top of the page to the bottom of the page, and the font size and line spacing are exactly the same.
    If the criterion does not make use of these strong geometric evidences, the entire column of numbers will be merged into the main text, and the translation will be pressed back into a corner column only a dozen pt wide.
    """
    doc = fitz.open()
    lines = (
        "Semantic segmentation reconstructs object boundaries from dense pixels.",
        "The detector remains stable under noise and low contrast observations.",
        "We evaluate every method with the same preprocessing and seed.",
        "Margin numbers are decorative and must never enter translation.",
        "The paragraph keeps a normal reading width on both pages.",
        "A narrow gutter is common in compact conference templates.",
    )
    for page_index in range(2):
        page = doc.new_page(width=408.47, height=617.68)
        for row in range(24):
            number = f"{page_index * 24 + row + 1:03d}"
            baseline = 42.0 + row * 12.45
            if page_index == 0:
                page.insert_text(
                    fitz.Point(6.0, baseline), number, fontname="helv", fontsize=8.0
                )
            else:
                page.insert_text(
                    fitz.Point(387.4, baseline), number, fontname="helv", fontsize=8.0
                )
            page.insert_text(
                fitz.Point(25.2, baseline),
                lines[row % len(lines)],
                fontname="helv",
                fontsize=10.0,
            )

    doc.save(str(path))
    doc.close()
    return path


def build_indented_first_line_pdf(path: Path) -> Path:
    """Sample of indentation of the first line of a paragraph: the first line of a text paragraph is indented by one paragraph, and the second line from the second line onwards is indented to the left edge of the text.

    If the indentation criterion is based on the "first line of the paragraph", the first line will be cut into a separate block with only one font size; when backfilling, the translation will be arranged
    If you don’t go into such a short block, you can only reduce the font size. The first sentence of the translation is obviously smaller than the following. This sample nails the "first line and subsequent lines"
    Aggregate into the same block, and the block is left aligned."
    """
    doc = fitz.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    indent = 14.0
    lines = (
        "Translation quality depends on layout",
        "when the engine rebuilds paragraphs",
        "and keeps every block aligned with",
        "the original geometry of the page",
        "before any model sees the text.",
    )
    for offset, text in enumerate(lines):
        x = LEFT_X + (indent if offset == 0 else 0.0)
        page.insert_text(fitz.Point(x, 110.0 + offset * 13.0), text, fontname="helv", fontsize=10.0)
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture(scope="session")
def settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    workspace = tmp_path_factory.mktemp("workspace")
    base = Settings.from_env(workspace_dir=workspace)
    base.ensure_dirs()
    return base


@pytest.fixture(scope="session")
def two_column_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_two_column_pdf(tmp_path_factory.mktemp("fixtures") / "two_column.pdf")


@pytest.fixture(scope="session")
def submission_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_submission_pdf(tmp_path_factory.mktemp("fixtures") / "submission.pdf")


@pytest.fixture(scope="session")
def figure_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_figure_pdf(tmp_path_factory.mktemp("fixtures") / "figure.pdf")


@pytest.fixture(scope="session")
def table_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_table_pdf(tmp_path_factory.mktemp("fixtures") / "table.pdf")


@pytest.fixture(scope="session")
def header_footer_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_header_footer_pdf(tmp_path_factory.mktemp("fixtures") / "header_footer.pdf")


@pytest.fixture(scope="session")
def indented_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_indented_first_line_pdf(tmp_path_factory.mktemp("fixtures") / "indented.pdf")


@pytest.fixture(scope="session")
def two_sided_lineno_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_two_sided_lineno_pdf(
        tmp_path_factory.mktemp("fixtures") / "two_sided_lineno.pdf"
    )


@pytest.fixture(scope="session")
def narrow_margin_lineno_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_narrow_margin_lineno_pdf(
        tmp_path_factory.mktemp("fixtures") / "narrow_margin_lineno.pdf"
    )
