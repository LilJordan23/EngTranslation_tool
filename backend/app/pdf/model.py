"""Shared data structures, constants and coordinate conversions. """

from __future__ import annotations

import re
from dataclasses import dataclass, field

import fitz

from ..masking import (
    MATH_KIND,
)

MIN_GUTTER_WIDTH = 9.0         # Minimum width of empty column (pt)

MIN_COLUMN_WIDTH = 40.0        # Minimum width of each column after column division (pt)

# Column-fill guard for multi-column detection. Table seams can look like gutters
# across a full page; real text columns have row widths close to their column width.
# If no column is full enough, fall back to a single-column layout.
COLUMN_FILL_MIN = 0.70         # The lower limit of "Median row width/column width" for each column

COLUMN_FILL_MAX = 1.15         # The upper limit of the same ratio

COLUMN_FILL_MIN_ROWS = 3       # If there are not so many rows in the column, it will not be measured (the sample is too small and the criterion is meaningless)

COLUMN_Y_COVERAGE = 0.5        # After column division, the vertical coverage of each column must be proportional to the height of the content

COLUMN_BODY_TRIM = 0.05        # The vertical outlier proportion (each end) cropped by the y center before column projection

GUTTER_COVERAGE_RATIO = 0.35   # The upper limit of vertical coverage of the space between columns (proportion of peak page coverage)

WIDE_SPAN_RATIO = 0.75         # When the ratio of span width to content width reaches this value, it is considered a "full-width element"

SUBSCRIPT_SIZE_RATIO = 0.85    # If the span is less than the ratio of the main font size in the line, it will be regarded as a superscript or a subscript.

STACKED_HEIGHT_RATIO = 1.35    # The ratio between the mathematical span and the median height in the row is regarded as fraction/sum limit class stacking

SUBSCRIPT_GAP_RATIO = 0.6      # The upper limit of the horizontal gap between superscript and subscript and the span of the main body of the same line (relative to the main font size in the line)

SCRIPT_SHIFT_RATIO = 0.06      # Superscript and subscript find out the lower limit of the vertical offset of the main font box (relative to the main font size in the line)

SUBSCRIPT_LINE_RATIO = 0.5     # Only when the proportion of lines with subscripts reaches this value can it be considered a formula typesetting block (otherwise it is just an accidental subscript in prose)

# The upper limit of the gap between adjacent math spans (relative font size). `[x1, y1, x2, y2]` This type of array has dozens of zero gaps in PDF
# span, if not merged, it will become a dozen placeholders and a dozen obstacle rectangles, and the model and layout will be chopped up.
MATH_MERGE_GAP_RATIO = 0.2

MARGIN_LINENO_MAX_DIGITS = 6   #The upper limit of the number of digits in the page margin line number (ICLR template is 6 digits padded with zeros)

MARGIN_LINENO_MIN_COUNT = 3    # At least this many items are recognized as the line number column to avoid accidentally deleting a single number in the text.

MARGIN_LINENO_Y_COVERAGE = 0.4 # The line number column must cover the content height vertically, excluding sporadic numbers.

# Narrow papers often push line numbers into the margins of the text, leaving only 4–6pt between the line numbers and the text. This distance is lower than the ordinary column empty zone,
# Can no longer use `MIN_GUTTER_WIDTH`; only if the numbering is continuous, the line spacing is stable, the font size is consistent, the edges are aligned and the text is not pressed at all
# Only enable the narrow column criterion to prevent the numbers in the table or the year in the text from being deleted as row numbers.
MARGIN_LINENO_NARROW_GAP = 1.0
MARGIN_LINENO_NARROW_MIN_COUNT = 8
MARGIN_LINENO_NARROW_Y_COVERAGE = 0.45
MARGIN_LINENO_SPACING_TOLERANCE = 0.22
MARGIN_LINENO_SIZE_TOLERANCE = 0.75

# The upper limit of the proportion of empty space in the number column of the text span. I use proportion instead of "text extreme value boundary" because there will be one or two in the text.
# The isolated glyph is detected to the right side of the line number column (actually measured, the period on page 2 of 7001 falls on x1=409.7), and the entire column will be missed based on extreme values.
MARGIN_LINENO_INTRUSION_RATIO = 0.05

#Header and footer band: Only when the block as a whole falls within the proportional band at the top and bottom of the page can it be a header and footer. 0.06 is taken based on actual measurement——
# ICLR single-column template has a minimum line spacing of 7.5% from the bottom, 3.5% from the top of the header, and 5% from the bottom of the page number, leaving margins on both sides.
# (see `_apply_header_footer_skip`).
HEADER_FOOTER_BAND_RATIO = 0.06

# After normalizing the header and footer, at least this many letters must be left to be considered "meaningful content", which is used to block short sentences that incidentally fall into the sidebar of the main text.
HEADER_FOOTER_MIN_LETTERS = 4

FIGURE_RECT_AREA_RATIO = 0.01  # Only when the graphic rectangle takes up this proportion of the page area can it be used as a graphic container.

FIGURE_CLUSTER_GAP = 3.0       # The maximum gap allowed when clustering small graphic rectangles (pt)

FIGURE_LABEL_GAP = 10.0        # The maximum gap (pt) between the small font size on the outer edge of the picture area and the picture frame is still counted as the text in the picture

FIGURE_LABEL_BAND_GAP = 16.0   # The gap (pt) between the "column name/layer name label band" above and below the figure frame, see `_in_figure_band` for details

FIGURE_IMAGE_AREA_RATIO = 0.5  # Bitmaps that occupy this proportion of the page area are regarded as scanned base images, not counting the image area.

FIGURE_TEXT_SIZE_RATIO = 0.85  # The font size of the text in the image should not exceed the ratio of the main text size of the page

FIGURE_TEXT_COVERAGE = 0.5     # If the overlap of the span or the entire text and the rectangle of the image area accounts for this proportion of its own area, it will be regarded as the text in the image.

TABLE_FRAME_IOU = 0.9          # The rectangle that almost overlaps the table area is the outer frame of the table itself, not counting the picture area.

TABLE_FIGURE_COVERAGE = 0.5    # If the table area is covered by the rectangle of the picture area to this ratio, it is considered to be actually a picture.

TABLE_BODY_TEXT_RATIO = 0.3    # The text span in the table area must account for this ratio to be considered a true table (the graph panel grid is 0)

TABLE_RULE_MAX_THICKNESS = 1.5  # Upper limit of horizontal line thickness (pt): thicker is the color block/picture element, not the table line

TABLE_RULE_MIN_WIDTH = 40.0    # Minimum length of horizontal lines (pt): shorter ones are decorations such as underlines and arrowheads

TABLE_RULE_SAME_Y = 1.0        # Tolerance for the same y (pt): multiple horizontal lines on this line merge into one

TABLE_RULE_MIN_OVERLAP = 0.5   # The lower limit of the overlap ratio of x intervals between two adjacent horizontal lines (the relatively narrow one)

TABLE_RULE_MAX_GAP = 45.0      # Maximum vertical interval between adjacent horizontal lines in the same table (pt)

TABLE_RULE_MIN_COUNT = 3       # A pure horizontal line table must have at least this many horizontal lines (top line + middle line + bottom line)

FORMULA_PAD = 0.8              # Expand the formula reserved area (pt): leave a little more when erasing to avoid eating away the edge glyphs of the formula

ROW_CUT_OVERLAP_RATIO = 0.5    # The actual overlap between the formula reserved area and a certain line of text must reach this ratio to be considered as a gap in this line.

LINE_BAND_SIZE_RATIO = 1.3     # The upper limit of line band height (relative font size): if the font bbox is higher than this value, it will be clamped according to the font size to prevent it from adsorbing adjacent lines.

NUMBER_MERGE_MAX_GAP = 0.4     # Maximum horizontal gap (pt) when the same numeric literal is cut into multiple spans

NUMBER_MERGE_SIZE_TOLERANCE = 0.15  # The allowed font size difference (relatively larger) when merging number spans, used to exclude superscripts and subscripts

MIN_LINE_HEIGHT_RATIO = 1.15   # Lower limit of line spacing: If the line spacing cannot be ranked, first press the line spacing to maintain the original font size. If it is still not enough, reduce the font size.

# The first file that cannot be ranked: first widen the text area a little to the right (see `_right_widen_allowance`). Pressed line spacing, reduced font size
# These are all changes that readers can see at a glance. The cost of borrowing the space on the right is the smallest, so this position is ranked before the two.
WIDEN_MAX_RATIO = 0.06         # Expand the upper limit (relative to the original block width)

WIDEN_NEIGHBOUR_PAD = 2.0      # The minimum gap left between the widened block and the adjacent block on the right (pt)

INK_EXTENT_TOLERANCE_RATIO = 0.01  # Height tolerance (relative font size): the difference between the ink height of the absorption block bbox and "one font size"

ALIGN_MIN_SIDE_GAP_RATIO = 0.02  # Centering requires leaving gaps on the left and right sides (relative column width): the entire row aligned at both ends must be bordered on the left and right

FIRST_LINE_INDENT_MAX_RATIO = 3.0  # The upper limit of the indentation of the first line of a paragraph (relative to the text number): if the indentation does not exceed this value, it will be regarded as the first line of the same paragraph.

OCR_ENGINE_OFF = "off"         # Only mark pages that require OCR without recognition (default)

OCR_ENGINE_RAPIDOCR = "rapidocr"  # Built-in RapidOCR (onnxruntime, pure CPU)

OCR_RENDER_DPI = 200           # Rendering resolution sent to OCR: 150 loses small font size, 300 just slows down

OCR_FONT_NAME = "OCR"          # Pseudo font name of the recognition result: only to satisfy the SpanInfo contract and does not participate in mathematical determination

OCR_SPAN_SIZE_RATIO = 0.85     # The identification box is pasted with line height (including upper and lower extensions), and the font size is estimated according to the ratio of the box height.

# Extract quality tier (see `layout_tier`). The third gear is a factual description of "what was drawn this time", not an adjustable switch:
# The gear is calculated by the extraction itself. Whether to accept the low gear is left to the caller (gateway) to stop and ask the user, rather than quietly picking it here.
# A path that can be run through (the same orientation as the MinerU README "Local failure shall not fall back silently").
TIER_TEXT = "text"        # Each page has a text layer: characters, coordinates, and font sizes are all from the original, lossless

TIER_OCR = "ocr"          # Pages with missing text layers are topped by the built-in OCR: the content is complete, but the recognition may be wrong and the font size is estimated.

TIER_PARTIAL = "partial"  # Some pages have neither text layer nor OCR: the product will lack the content of these pages.

# Extract algorithm version. When changing the semantics of layout analysis/column/skip criteria **requires +1**: the download cache button of the extraction result
# Fingerprint (see `extract_fingerprint`) determines whether it can be reused. The fingerprint contains this version number. Once the rule becomes old, the cache will be automatically
# Invalid, no longer rely on manual labor. Remember to add `--refresh-layout`.
EXTRACT_ALGORITHM_VERSION = "36"

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

URL_RE = re.compile(r"(?:https?://|ftp://|www\.|doi:\s*|10\.\d{4,9}/)\S+", re.IGNORECASE)

# Email. In addition to a single local name on the left side of `@`, it also allows "a string of names linked by commas/semicolons" - the author's email address is often written as
# `{kahe, v-xiangz, v-shren, jiansun}@microsoft.com`, only the period immediately adjacent to `@` is not matched.
# One-tenth of the total block, the block is judged as "translatable" and sent to the model, but the model can only return English as it is (the mailbox cannot be translated), and finally in
# There is residual English in the quality inspection. Curly brackets/square brackets are not part of the mailbox itself, but are included in the matching length.
# The delimiter recognizes only commas and semicolons, not spaces or periods. Otherwise
# `The model is good. Contact kahe@microsoft.com` would be treated as one email expression.
EMAIL_RE = re.compile(
    r"[{\[<(]?(?:[\w.+-]+(?:\s*[,;]\s*[\w.+-]+)+|[\w.+-]+)[}\])>]?@[\w-]+(?:\.[\w-]+)+"
)

NUMERIC_ONLY_RE = re.compile(r"^[\s\d.,;:%+\-=\u2013\u2014()\[\]/{}\\|<>]*$")

# LaTeX commands (`\begin` `\texttt` `\label` …). The entire source code is not layout text, see `_looks_like_latex_source`.
_LATEX_COMMAND_RE = re.compile(r"\\[A-Za-z]{2,}")

DATA_ROW_MIN_NUMBERS = 4     # The data row must have at least this many "tokens containing numbers"

DATA_ROW_MIN_NUMBER_RATIO = 0.4  # And the proportion of these tokens in the entire row is not less than this value

NATIVE_CJK_MIN_CHARS = 3     # The minimum number of CJK words required to determine "the original text is Chinese"

NATIVE_CJK_MIN_RATIO = 0.5   # And the proportion of CJK words in "CJK + Latin letters" is not less than this value

REFERENCE_HEADING_RE = re.compile(
    r"^(?:\d+\.?\s*|[IVXivx]+\.?\s*)?(references|bibliography|literature cited|参考文献)"
    r"(?:\s+and\s+notes)?$",
    re.IGNORECASE,
)

# Appendix/Supplementary Material titles: `Appendix A…`, `A PARAMETER COMPOSITION`, `6 Supplementary Material`.
# References are often followed by appendices or supplementary materials, which are used to delineate the right boundary of the reference area; when only `appendix` is recognized
# `6 Supplementary Material` will be missed, and the entire supplement section and subsequent pages will be concatenated into a reference.
APPENDIX_HEADING_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*\.?\s*)?(?:appendix|supplement(?:ary|al)?)\b"
    r"|[A-Z]\.?\s+[A-Z0-9])",
    re.IGNORECASE,
)

# Figure title/table title: `Figure 1: …`, `Table 2. …`, also recognize the form without spaces such as `Figure3.Example` in the scanned document.
# The number must be followed by a separator - the first quote of the text sentence has the same shape but no separator (`Table 8 shows the results...`,
# `Figure 4 shows the breakdown...`), judging it as a picture question will keep the entire text in English, which is a false positive worse than missing translation.
CAPTION_RE = re.compile(
    r"^(fig(?:ure)?\.?|tab(?:le)?\.?|algorithm|listing)\s*\d+\s*[:.\u2013\u2014\-]",
    re.IGNORECASE,
)

# The reason for retaining the formula in the entire block: the glyphs of these blocks will not be rewritten, and erasure of adjacent blocks is not allowed to intrude.
# `formula-fragment` is an afterthought of `_absorb_formula_fragments`: the fragments of formula lines cut out by ActualText.
FORMULA_BLOCK_REASONS = frozenset(
    {"latex-source", "all-math", "math-dominant", "inline-math", "formula-fragment"}
)

FORMULA_FRAGMENT_REASON = "formula-fragment"

# The layout of bbox will always be in PDF user space; for the contract, see plan.md §6.2.
# PyMuPDF’s page frame (unrotated, origin = CropBox top left, y downward) and PDF user space (origin = CropBox
#Bottom left, y upward) only one y flip + CropBox origin translation, both directions must go _to_pdf_bbox /
# to_mupdf_bbox, handwriting of this conversion is not allowed anywhere.
PDF_COORDINATE_SPACE = "pdf"

# The value when the old JSON is missing the `coordinate_space` key: means "don't know", not any coordinate system.
COORDINATE_SPACE_UNKNOWN = "unknown"

# Beginning of line prohibition / End of line prohibition
NO_LINE_START = frozenset("，。、；：？！）】》」』%”’,.;:?!)]}>")

NO_LINE_END = frozenset("（【《「『([{<“‘")

_TOKEN_RE = re.compile(
    r"\[(?:MATH|REF)_\d+\]|[A-Za-z0-9][A-Za-z0-9'’.\-/_@:#%&+]*|\s+|."
)

# Only match formula placeholders: their corresponding glyphs are retained in the PDF as they are during backfilling, and cannot be written again in the translation.
_MATH_PLACEHOLDER_RE = re.compile(rf"\[{MATH_KIND}_\d+\]")

# Number literals are merged across spans (see `_merge_number_spans`): `0.69` is `0` in LaTeX (text Roman
# font) + `.` (mathematical font) + `69` (text Roman font) three spans, the gap is 0, if the mask is broken from the middle of the number,
# The first half is kept at the original coordinates, and the second half is rearranged with the translation.
_NUMBER_TAIL_RE = re.compile(r"\d[.,]?$")     # The previous span ends with a number (can have decimal point/thousandth place)

_NUMBER_HEAD_RE = re.compile(r"^[.,]?\d")     # The next span starts with a number or `.number`

_NUMBER_SEPARATOR_RE = re.compile(r"^[.,]+$")  # It only consists of decimal point/thousandth place. Whether it can be continued depends on the next span.

_NUMBER_END_RE = re.compile(r"\d$")           # The merged result must still end with a number

@dataclass
class SpanInfo:
    text: str
    bbox: tuple[float, float, float, float]
    font: str
    size: float
    color: int
    is_math: bool = False
    # The line is vertical text rotated 90° (the `dir` given by PyMuPDF on the line is not horizontal). Vertical writing mode
    # (`wmode != 0`) is eliminated in `_page_spans`, so the rotation mentioned here is only the whole string of text being rotated 90°.
    rotated: bool = False
    # Only used in the OCR staging stage; low-confidence or abnormally small boxes are reserved for user verification and cannot be backfilled.
    ocr_uncertain: bool = False

@dataclass
class LineInfo:
    spans: list[SpanInfo]
    bbox: tuple[float, float, float, float]
    text: str
    size: float
    color: int

    @property
    def x0(self) -> float:
        return self.bbox[0]

    @property
    def x1(self) -> float:
        return self.bbox[2]

    @property
    def y0(self) -> float:
        return self.bbox[1]

    @property
    def y1(self) -> float:
        return self.bbox[3]

@dataclass
class Block:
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
    # Reserved area for inline formulas within a block: placeholder → all bboxes (PDF user space) where this placeholder appears within this block.
    # These areas are not erased when backfilling (the original formula glyphs remain in place), and the translation bypasses them for typesetting.
    math_rects: dict[str, list[tuple[float, float, float, float]]] = field(default_factory=dict)
    # There are no placeholders for skipped formula blocks, and the glyph range that is not truncated by the line box must be retained for full-page erasure protection.
    protected_rects: list[tuple[float, float, float, float]] = field(default_factory=list)

    @property
    def translatable(self) -> bool:
        return not self.skip_translate

@dataclass
class PageLayout:
    """Single page layout.

    `width/height` and `blocks[].bbox` are in the same coordinate system: **unrotated page frame**. Only in this way can we
    `/Rotate` describes the layout independently, `rotation` is given separately and left to the viewport of PDF.js for processing.
    """

    page: int
    width: float
    height: float
    blocks: list[Block] = field(default_factory=list)
    rotation: int = 0
    # The page has large images but almost no text layer: the content only exists in the image and requires OCR to get the translatable text.
    ocr_required: bool = False
    # This page has actually been OCRed and the text has been obtained (the fact that `ocr_required` is a "missing text layer" is not affected by this).
    ocr_applied: bool = False

@dataclass
class DocumentLayout:
    doc_id: str
    pdf_path: str
    page_count: int
    pages: list[PageLayout]
    placeholders: dict[str, str]
    stats: dict[str, object]
    # Coordinate space markers of all bboxes: `pdf` = PDF user space (origin is at the bottom left of CropBox, y-axis upward).
    coordinate_space: str = PDF_COORDINATE_SPACE

    def iter_blocks(self):
        for page in self.pages:
            yield from page.blocks

    def blocks_by_id(self) -> dict[str, Block]:
        return {block.block_id: block for block in self.iter_blocks()}

@dataclass
class RewriteReport:
    font_name: str
    font_source: str
    written: tuple[str, ...]
    kept_missing_glyph: tuple[str, ...]
    overflow: tuple[str, ...]
    # In order to fit into the original block, the height is reduced to the minimum font size; a large number indicates that the layout is not friendly to Chinese
    min_size_hits: tuple[str, ...]
    untranslated: tuple[str, ...]
    subset_applied: bool
    # The output font size is less than the original block font size `settings.qa_font_shrink_ratio` (default 0.75) block. with `min_size_hits`
    # Deliberately separated: The one only focuses on the extreme of "shrinking to 6pt and bottoming out", while the other one shrinks from 10pt to 8pt. Readers also feel that the fonts are too small.
    # is not on the list at all. Note here in proportion to see how common "the layout is compressed".
    font_shrink_hits: tuple[str, ...] = ()
    # Inline formulas cannot be wrapped around, and the entire block of original text is retained. Note separately from `untranslated`: these block models have been translated,
    # The placeholder also passed the verification, but it cannot be placed on the layout. The problem lies in typesetting rather than translation, and the processing method is also different (manual work is required)
    # Adjust the version or provide a sidebar translation instead of retranslation).
    formula_layout_failed: tuple[str, ...] = ()
    # The translation passes the frequency check, but the order of the formula placeholders is different from the original text: If you press the subscript corresponding to the formula rectangle, the wrong relationship will be written.
    # So it is not written; the translation is still in `translations.json` and the sidebar is readable. Separate from `untranslated`,
    # Because this is not "the model is not translated", but "it is translated but cannot be backfilled in place".
    order_blocked: tuple[str, ...] = ()
    # Scan page OCR block: When the translation cannot be arranged or the font size is reduced below the qa threshold, the original image is retained and backfilled without white space;
    # The translation is still in translations.json and the sidebar is readable. Same as formula_layout_failed for "translated but unsafe backfilling".
    ocr_layout_failed: tuple[str, ...] = ()
    # The vertical bottom edge of each block of **actual falling characters** (MuPDF page frame coordinates, the key is the block number). Backfilling allows borrowing down blank lines, words
    # Often written outside the block box (especially when overflowing); if the quality inspection only reads the reading area according to the original block box `get_text(clip=...)`,
    # will read the written number as "falling into product". Note down the actual bottom edge and use it for quality inspection.
    written_bottom: dict[str, float] = field(default_factory=dict)
    # When the automatic font chain cannot find a writable file, it will fall back to the built-in font prompt. Explicitly selected presets do not allow fallback, so here
    # Will only appear in `auto` mode; it must be displayed in both the setting interface and task statistics.
    font_warnings: tuple[str, ...] = ()

def rewrite_summary(report: RewriteReport) -> dict[str, object]:
    """Backfill report → JSON serializable summary. Task statistics are shared with CLI reports to avoid field drift on both sides."""
    return {
        "font": report.font_name,
        "font_source": report.font_source,
        "font_warnings": list(report.font_warnings),
        "written": len(report.written),
        "kept_missing_glyph": list(report.kept_missing_glyph),
        "overflow": list(report.overflow),
        "untranslated": list(report.untranslated),
        "formula_layout_failed": list(report.formula_layout_failed),
        "order_blocked": list(report.order_blocked),
        "ocr_layout_failed": list(report.ocr_layout_failed),
    }

def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()

def _cropbox_origin(page: fitz.Page) -> tuple[float, float]:
    """The coordinates of the lower left corner of the CropBox in PDF user space, that is, the origin difference between the two page frames."""
    box = page.cropbox
    return float(box.x0), float(box.y1)

def _to_pdf_bbox(page: fitz.Page, bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """PyMuPDF page frame bbox → PDF user space bbox (y-axis flipped, the returned rectangle is still in ascending order)."""
    x0, y0, x1, y1 = bbox
    origin_x, origin_y = _cropbox_origin(page)
    return (x0 + origin_x, origin_y - y1, x1 + origin_x, origin_y - y0)

def to_mupdf_bbox(page: fitz.Page, bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """The inverse of `_to_pdf_bbox`: erasure/dropping during backfilling is done in the PyMuPDF page frame.

    Independent QA (qa.py) also clips page text into chunks, so this is the public name.
    """
    x0, y0, x1, y1 = bbox
    origin_x, origin_y = _cropbox_origin(page)
    return (x0 - origin_x, origin_y - y1, x1 - origin_x, origin_y - y0)

# A single Latin letter (can be combined with diacritical marks): a variable in prose, not a formula.
_SINGLE_VAR_RE = re.compile(r"^[A-Za-z][\u0300-\u036f\u02dc]*$")

# Header and footer normalization: all numbers are wiped with `#` (see `_header_footer_key`).
_HEADER_FOOTER_DIGITS_RE = re.compile(r"\d+")

# The upper bound of judgment of Spanish run: starting from 0x2E80 is the CJK radical supplement. Previous ASCII / Latin Extended / Greek / Cyrillic
# / Commonly used punctuation / mathematical symbols are given priority to Western fonts. When the font is missing characters, has_glyph returns the CJK font.
_LATIN_RANGE_MAX = 0x2E80

# General rules for interactive typesetting between China, Japan and Korea: insert a little gap when Chinese characters are adjacent to half-width English/numbers ("Pangu's White" in "Chinese Copywriting Typesetting Guide").
# If not inserted, "rate" and "9" in "accuracy rate 95%" will be close to each other. The left and right sides of the Chinese glyphs themselves are full, and the spacing between English words is visually smaller than that of English words.
# It’s still tight, the whole paragraph reads like “Chinese is squashed by numbers and abbreviations.” Value 0.25 em: approximately equal to the width of one Western space
# One-quarter is enough to separate the borders without making the Chinese lines look loose.
CJK_LATIN_GAP_RATIO = 0.25

# The code points involved in determining "Chinese characters" remain the same as `CJK_RE`: only ideograms count, full-width punctuation does not count——
# There should be no space before and after the brackets of "in (ab)", otherwise the brackets will drift away from the words they modify.
_CJK_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))

# The bullet points of symbol font (Wingdings/Symbol) fall in the private area U+F000–U+F0FF: no Unicode semantics,
# CJK fonts will not have corresponding glyphs. The TeX math private area (U+F8E5–U+F8FF) is not included here - that's the formula body.
_SYMBOL_PUA_RE = re.compile(r"[\uf000-\uf0ff]")


def _inside_any(span: SpanInfo, rects: list[fitz.Rect]) -> bool:
    """Whether the span is counted in the figure area: the overlapping area with a certain figure area rectangle accounts for its own area by `FIGURE_TEXT_COVERAGE`.

    Cannot use `rect in candidate` (strictly included): the legend text is often close to or even pressed against the border of the figure frame, as measured in a certain paper
    The rotation axis label x0 on page 6 is exactly equal to the plot area x0, the lower edge of the panel title only protrudes 0.05pt from the plot area, and `in` is the same
    If not, these fragments are then grouped into line groups and merged into the main text line. After translation, they are pressed back into the picture area, and "Chinese legend is superimposed on the picture" appears in the product.
    It is not sensitive to boundaries based on the overlap ratio, and it also retains the protection of the text span that "only erases the corner of the image area".
    """
    return _covered_by_any(fitz.Rect(span.bbox), rects)


def _covered_by_any(rect: fitz.Rect, candidates: list[fitz.Rect]) -> bool:
    """Whether the rectangle is counted as falling into these areas: the overlap area with one of the rectangles accounts for its own area by `FIGURE_TEXT_COVERAGE`.

    Span-level elimination (`_strip_figure_text`) and block-level skipping (`_skip_reason`’s `figure` criterion) share the same set
    Geometric caliber, the only difference between the two is whether it is a span or an aggregated block: the text in the picture is pressed on the frame line and protrudes a few tenths outside the frame.
    All points are normal and can only be judged according to the upper limit ratio and cannot be strictly included.
    """
    area = abs(rect.get_area())
    if area <= 0:
        return False
    for candidate in candidates:
        inter = abs((rect & candidate).get_area())
        if inter > 0 and inter >= FIGURE_TEXT_COVERAGE * area:
            return True
    return False


def _inflate_rect(rect: fitz.Rect, pad: float) -> fitz.Rect:
    return fitz.Rect(rect.x0 - pad, rect.y0 - pad, rect.x1 + pad, rect.y1 + pad)
