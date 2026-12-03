"""Layout extraction: span → column → line → paragraph → skip criterion. """

from __future__ import annotations

import re
import math
import statistics
from collections import Counter
from pathlib import Path

import fitz

from ..config import Settings
from ..masking import (
    MATH_KIND,
    DocumentContext,
    has_distinctive_math_glyph,
    has_strong_math_symbol,
    is_formula_residue,
    is_math_font,
    is_noise_text,
    mask_text,
    math_char_ratio,
)

from .model import (
    ALIGN_MIN_SIDE_GAP_RATIO,
    APPENDIX_HEADING_RE,
    Block,
    CAPTION_RE,
    CJK_RE,
    COLUMN_BODY_TRIM,
    COLUMN_FILL_MAX,
    COLUMN_FILL_MIN,
    COLUMN_FILL_MIN_ROWS,
    COLUMN_Y_COVERAGE,
    DATA_ROW_MIN_NUMBERS,
    DATA_ROW_MIN_NUMBER_RATIO,
    DocumentLayout,
    EMAIL_RE,
    EXTRACT_ALGORITHM_VERSION,
    FIGURE_LABEL_BAND_GAP,
    FIGURE_LABEL_GAP,
    FIGURE_TEXT_SIZE_RATIO,
    FIRST_LINE_INDENT_MAX_RATIO,
    FORMULA_BLOCK_REASONS,
    FORMULA_FRAGMENT_REASON,
    FORMULA_PAD,
    GUTTER_COVERAGE_RATIO,
    HEADER_FOOTER_BAND_RATIO,
    HEADER_FOOTER_MIN_LETTERS,
    LINE_BAND_SIZE_RATIO,
    LineInfo,
    MARGIN_LINENO_INTRUSION_RATIO,
    MARGIN_LINENO_MAX_DIGITS,
    MARGIN_LINENO_MIN_COUNT,
    MARGIN_LINENO_NARROW_GAP,
    MARGIN_LINENO_NARROW_MIN_COUNT,
    MARGIN_LINENO_NARROW_Y_COVERAGE,
    MARGIN_LINENO_SIZE_TOLERANCE,
    MARGIN_LINENO_SPACING_TOLERANCE,
    MARGIN_LINENO_Y_COVERAGE,
    MATH_MERGE_GAP_RATIO,
    MIN_COLUMN_WIDTH,
    MIN_GUTTER_WIDTH,
    NATIVE_CJK_MIN_CHARS,
    NATIVE_CJK_MIN_RATIO,
    NUMBER_MERGE_MAX_GAP,
    NUMBER_MERGE_SIZE_TOLERANCE,
    NUMERIC_ONLY_RE,
    OCR_ENGINE_OFF,
    OCR_FONT_NAME,
    OCR_RENDER_DPI,
    OCR_SPAN_SIZE_RATIO,
    PageLayout,
    REFERENCE_HEADING_RE,
    SCRIPT_SHIFT_RATIO,
    STACKED_HEIGHT_RATIO,
    SUBSCRIPT_GAP_RATIO,
    SUBSCRIPT_LINE_RATIO,
    SUBSCRIPT_SIZE_RATIO,
    SpanInfo,
    URL_RE,
    WIDE_SPAN_RATIO,
    _HEADER_FOOTER_DIGITS_RE,
    _LATEX_COMMAND_RE,
    _NUMBER_END_RE,
    _NUMBER_HEAD_RE,
    _NUMBER_SEPARATOR_RE,
    _NUMBER_TAIL_RE,
    _SINGLE_VAR_RE,
    _covered_by_any,
    _inflate_rect,
    _inside_any,
    _normalize,
    _to_pdf_bbox,
)
from .tables import (
    _figure_rects,
    _figure_skip_rects,
    _graphics_bbox,
    _graphics_rects,
    _rects_touch,
    _table_rects,
)
from .io import (
    extract_fingerprint,
    layout_tier,
)
from .ocr_layout import _ocr_figure_zones

# In-process shared OCR engine instance (loaded only when used for the first time, see `_load_ocr_engine`)
_OCR_ENGINE = None

def _span_is_math(span: SpanInfo) -> bool:
    """Whether span is an inline formula.

    Alphanumeric spans are determined by font/strong symbol/density; pure symbol spans only recognize "sums, integrals, radicals, sets" and the like
    Operators that only appear in formulas. `. , = × ÷ − ± /` must be regarded as ordinary text: they can be found everywhere in prose and figures,
    In LaTeX math mode, even the decimal point of `0.52` comes from CMMI10. Once it is used as a formula, it will be masked and backfilled from the translation.
    is deleted (the decimal point is lost in the number), but the origin number remains in its original place, and `052` and a free point number appear in the product.
    """
    stripped = _normalize(span.text)
    if not stripped or len(stripped) > 40:
        return False
    if any(ch.isalnum() for ch in stripped):
        if is_math_font(span.font):
            return True
        if has_strong_math_symbol(stripped):
            return True
        return math_char_ratio(stripped) >= 0.5
    return has_distinctive_math_glyph(stripped)

def _is_margin_number(text: str) -> bool:
    stripped = text.strip()
    return stripped.isascii() and stripped.isdigit() and len(stripped) <= MARGIN_LINENO_MAX_DIGITS


def _is_strong_narrow_margin_column(
    column: list[SpanInfo],
    body: list[SpanInfo],
    *,
    side: str,
    content_height: float,
) -> bool:
    """Strong geometric criterion for narrow line number columns.

    Narrow columns are separated from the main text by only a few pts, and can no longer be distinguished by "≥ 9pt empty strips". Here the evidence is collected more strictly:
    At least 8 items, covering nearly half the page vertically, consistent font size, stable line spacing, numbering from top to bottom, and no indentation of the text at all
    The range of the line number itself. If you are not satisfied with any of them, give up. You would rather omit the decorative numbers than delete the content by mistake.
    """
    if len(column) < MARGIN_LINENO_NARROW_MIN_COUNT:
        return False

    ordered = sorted(column, key=lambda span: span.bbox[1])
    heights = [span.bbox[3] - span.bbox[1] for span in ordered]
    median_height = statistics.median(heights)
    if median_height <= 0:
        return False
    if max(heights) - min(heights) > MARGIN_LINENO_SIZE_TOLERANCE:
        return False

    covered = ordered[-1].bbox[3] - ordered[0].bbox[1]
    if content_height <= 0 or covered < MARGIN_LINENO_NARROW_Y_COVERAGE * content_height:
        return False

    centers = [(span.bbox[1] + span.bbox[3]) / 2 for span in ordered]
    gaps = [later - earlier for earlier, later in zip(centers, centers[1:]) if later - earlier > 1.0]
    if len(gaps) < len(ordered) - 2:
        return False
    median_gap = statistics.median(gaps)
    if median_gap <= 0:
        return False
    regular = sum(
        abs(gap - median_gap) <= max(1.0, MARGIN_LINENO_SPACING_TOLERANCE * median_gap)
        for gap in gaps
    )
    if regular < 0.75 * len(gaps):
        return False

    values = [int(span.text.strip()) for span in ordered]
    increasing = sum(later > earlier for earlier, later in zip(values, values[1:]))
    if increasing < 0.9 * (len(values) - 1):
        return False

    if side == "left":
        inner = max(span.bbox[2] for span in column)
        overlapping = [span for span in body if span.bbox[0] < inner + MARGIN_LINENO_NARROW_GAP]
    else:
        inner = min(span.bbox[0] for span in column)
        overlapping = [span for span in body if span.bbox[2] > inner - MARGIN_LINENO_NARROW_GAP]
    return not overlapping


def _margin_number_column(
    spans: list[SpanInfo], body: list[SpanInfo], *, side: str
) -> list[SpanInfo]:
    """The span of the line number column on a certain side of the page; if this side does not constitute a line number column, an empty list is returned.

    The line number column may have only one side (the left side of ICLR), or it may have both sides (the ECCV submission template prints one column of line numbers on the left and right).
    The criteria are all based on geometry and do not rely on specific templates:

    - First press "Outer Edge" to group the pure number spans into columns (take x0 on the left and x1 on the right): the line number column is printed on the edge of the page, and the outer edge must be
      Align into a straight line. The numbers in the text (year, `3×3`, `7001`) have different outer edges and do not form a row.
    - Try from the outermost column to the inside. The requirements are: enough number of columns, and an empty space of ≥ `MIN_GUTTER_WIDTH` between the text and the text.
      Covers most of the height of the content vertically. There are more stringent strong geometric criteria for the 4–6pt empty zone of the narrow paper, see
      `_is_strong_narrow_margin_column`.
    - "Empty zone" is judged by "the proportion of the text span pressed into the empty zone" instead of comparing it with the extreme boundary of the text: actual measurement 7001 No. 2
      There is an isolated period on the right side of the page at `x1=409.7`, which is further to the right than the row number column. According to the extreme value calculation, the entire column will be missed.
    """
    numbers = [span for span in spans if _is_margin_number(span.text)]
    if len(numbers) < MARGIN_LINENO_MIN_COUNT or not body:
        return []
    edge = (lambda span: span.bbox[0]) if side == "left" else (lambda span: span.bbox[2])
    clusters: dict[float, list[SpanInfo]] = {}
    for span in numbers:
        clusters.setdefault(round(edge(span) * 2) / 2, []).append(span)
    # The left column is tested from the leftmost to the outside, and the right column is tested from the rightmost to the outside: only the column on the side can be the line number column.
    ordered = sorted(clusters.items(), reverse=(side == "right"))
    content_height = max(span.bbox[3] for span in spans) - min(
        span.bbox[1] for span in spans
    )
    for _, column in ordered:
        if len(column) < MARGIN_LINENO_MIN_COUNT:
            continue
        if side == "left":
            inner = max(span.bbox[2] for span in column)
            intruders = [span for span in body if span.bbox[0] < inner + MIN_GUTTER_WIDTH]
        else:
            inner = min(span.bbox[0] for span in column)
            intruders = [span for span in body if span.bbox[2] > inner - MIN_GUTTER_WIDTH]
        covered = max(span.bbox[3] for span in column) - min(
            span.bbox[1] for span in column
        )
        if (
            len(intruders) <= MARGIN_LINENO_INTRUSION_RATIO * len(body)
            and content_height > 0
            and covered >= MARGIN_LINENO_Y_COVERAGE * content_height
        ):
            return column
        if _is_strong_narrow_margin_column(
            column, body, side=side, content_height=content_height
        ):
            return column
    return []

def _strip_margin_line_numbers(spans: list[SpanInfo]) -> list[SpanInfo]:
    """Remove the page margin line number column (check both left and right sides) and return the remaining content span.

    The submission template (ICLR / NeurIPS / ECCV, etc.) will arrange the line numbers in separate narrow columns on both sides of the text, and the font size will be smaller than the main text.
    There is an empty strip between it and the text. Line grouping only looks at vertical overlap, and will merge these line numbers into the same "line", so:
    - The line text becomes `… recently 005 shown promise…`, the model treats it as the main text, and the line number is included in the translation;
    - `_has_stacked_math` treats them as superscripts and subscripts according to the font size ratio, and the entire text is judged as an inline formula and the original text is retained;
    - The block bbox spans to the line number column, and the right border is nailed to the edge of the page. `_align` therefore judges the entire paragraph to be centered;
    - Erase rectangle covers line numbers when backfilling.

    The line number is layout decoration: after being removed from the content span, it neither participates in translation nor is it erased, and remains unchanged in the output PDF.
    The left and right sides are each judged once without interfering with each other - when only the left side is processed, right-side line numbers such as ECCV will be mixed into the main text.
    """
    body = [span for span in spans if not _is_margin_number(span.text)]
    if not body or len(body) == len(spans):
        return spans
    dropped = {
        id(span)
        for side in ("left", "right")
        for span in _margin_number_column(spans, body, side=side)
    }
    if not dropped:
        return spans
    return [span for span in spans if id(span) not in dropped]

def _dominant_size(spans: list[SpanInfo]) -> float:
    """The main font size of the page (the font size of the main text) weighted by the number of characters."""
    weighted: Counter[float] = Counter()
    for span in spans:
        weighted[round(span.size * 2) / 2] += max(len(span.text.strip()), 1)
    if not weighted:
        return 10.0
    return weighted.most_common(1)[0][0]

def _strip_figure_text(spans: list[SpanInfo], rects: list[fitz.Rect]) -> list[SpanInfo]:
    """Eliminate the text span that falls in the image area and return the text span.

    Figures and text are often placed side by side on the same page (the text is arranged around the figure, or the figure occupies a column), and the small text in the figure (panel title, axis scale,
    The font size of grouping tags is much smaller than that of the main text, but vertically overlaps the main text lines. Row grouping is only merged by vertical overlap, and they will be merged together.
    Text line: Fragmented translations such as `In Multi-class` and `measure-ex- Few-shot PromptAD` appear in the product.
    Figure titles may also be pulled into the middle of the text.

    These texts are an integral part of the figure: after being removed, they will neither participate in translation nor be erased, and will remain intact in the figure in the output PDF.
    (Same as the handling of margin line numbers, see `_strip_margin_line_numbers`). The criterion is purely geometric and does not recognize templates:
    - The font size does not exceed `FIGURE_TEXT_SIZE_RATIO` of the main font size of the page. This is to avoid accidental damage to the "large frame"
      "Enclosed text" - the text in the algorithm block diagram and color block quotation has the same font size as the text, not the text in the picture;
    - And the location of the picture area satisfies one of the following three conditions:
      ① The overlapping area with a certain figure area rectangle accounts for its own area up to `FIGURE_TEXT_COVERAGE` (`_inside_any`).
         The purpose of pressing the limit rather than strictly including the judgment is to block the part of the legend text that is close to or crosses the boundary of the figure frame;
      ② Does not overlap with the picture area, but is only separated by `FIGURE_LABEL_GAP` (`_flanks_any`). After the bottom frame of the picture is drawn, the layer name
         Annotations (`avg pool`, `fc 1000`) are often drawn a few tenths of a point below the frame and do not overlap with the frame: criterion ① all
         Out of reach, these annotations are then grouped into lines of text, resulting in blocks of text that span the entire page and are interspersed with legends (the translation is pressed back
         on the picture). It is the same as the block-level criterion with the same name in `_skip_reason` (marked in small fonts on the outside of the frame), except that it sinks here
         to span level, before row grouping. The requirement of "non-overlapping" is a must: it really touches the corner of the image area, but it doesn't reach it.
         The text span of `FIGURE_TEXT_COVERAGE` (the kind intentionally released by `_inside_any`) cannot be collected here;
      ③ It does not overlap with the picture area, it is only separated by `FIGURE_LABEL_BAND_GAP`, and it does not protrude so far out of the picture frame in the horizontal direction.
         (`_in_figure_band`). For structure diagrams such as ResNet, the layer names are arranged in a horizontal row and drawn a dozen pts above or below the frame.
         (`VGG-19`, `34-layer residual`), but each horizontally occupies exactly the width of a column of picture frames: 10pt of criterion ②
         Out of reach, they still merge into the main text line, and the entire width is stretched from the left column to the right column. Allows lateral protrusion of the `gap` without
         The requirement is to strictly fall within the picture frame because the starting point of the layer name is often slightly offset from the left edge of the picture frame (actually measured 2.11pt for one line);
         The title of the picture protrudes about 23 points from the border of the picture frame, but is still blocked by this barrier.
    """
    if not rects:
        return spans
    max_size = FIGURE_TEXT_SIZE_RATIO * _dominant_size(spans)
    stripped: list[SpanInfo] = []
    for span in spans:
        if span.size > max_size:
            stripped.append(span)
            continue
        rect = fitz.Rect(span.bbox)
        if _covered_by_any(rect, rects):
            continue
        if _flanks_any(rect, rects, FIGURE_LABEL_GAP):
            continue
        if _in_figure_band(rect, rects, FIGURE_LABEL_BAND_GAP):
            continue
        stripped.append(span)
    return stripped

def _flanks_any(rect: fitz.Rect, candidates: list[fitz.Rect], gap: float) -> bool:
    """Whether the rectangle is attached to the outer edge of a certain area: the two do not overlap, and the gap does not exceed `gap`.

    Only look at the "non-overlapping" ones: overlapping spans are returned to `_covered_by_any`, where `FIGURE_TEXT_COVERAGE`
    It is a deliberately left margin - the span that only touches the corner of the image area is counted as the main text and cannot be conveniently taken away by this outer edge criterion.
    """
    for candidate in candidates:
        if abs((rect & candidate).get_area()) > 0:
            continue
        if _rects_touch(rect, candidate, gap):
            return True
    return False

def _in_figure_band(rect: fitz.Rect, candidates: list[fitz.Rect], gap: float) -> bool:
    """Whether the rectangle falls within the "labeling zone" of a rectangle in a certain image area: it is only separated from the nearest edge of the image frame by `gap`, and it does not protrude that far out of the image frame in the horizontal direction.

    The column names and layer names of the picture (`VGG-19`, `34-layer residual`, `fc 1000`) are often arranged in a horizontal row and drawn outside the picture frame for more than ten pts.
    , but each horizontally only occupies the width of one column of picture frames. The horizontal level is a must: the title of the picture is also close to the bottom of the picture frame, and the font size is also possible.
    It is close to the text in the picture, but it spans the entire column - the actual picture title of a certain page is arranged from the left edge of the center of the page (x0 is 23.7pt outside the left border of the picture area),
    The title of another sample extends 23.2pt from the right edge of the frame, which is much further than the `gap` and should not be taken away by this point.
    """
    for candidate in candidates:
        if abs((rect & candidate).get_area()) > 0:
            continue
        if rect.x0 < candidate.x0 - gap or rect.x1 > candidate.x1 + gap:
            continue
        if _rects_touch(rect, candidate, gap):
            return True
    return False

def _page_spans(page: fitz.Page, *, visible_text: bool = False) -> list[SpanInfo]:
    flags = fitz.TEXTFLAGS_DICT | (getattr(fitz, "TEXT_IGNORE_ACTUALTEXT", 0) if visible_text else 0)
    data = page.get_text("dict", flags=flags)
    spans: list[SpanInfo] = []
    for block in data.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            if line.get("wmode", 0) != 0:  # Vertical text does not participate in horizontal layout reconstruction
                continue
            # The entire string of text is rotated 90° (horizontal component of `dir` ≈ 0): Layout reconstruction is still done horizontally (the vertical direction of the line
            # The extent will be clamped by font size by `_line_v_extent`), but it needs to be recognized at the block level, see `_is_rotated_block`.
            direction = line.get("dir", (1.0, 0.0))
            rotated = abs(float(direction[0])) < 0.5
            for span in line.get("spans", []):
                text = span.get("text", "")
                if not text.strip():
                    continue
                info = SpanInfo(
                    text=text,
                    bbox=tuple(float(v) for v in span["bbox"]),  # type: ignore[arg-type]
                    font=span.get("font", ""),
                    size=float(span.get("size", 10.0)),
                    color=int(span.get("color", 0)),
                    rotated=rotated,
                )
                info.is_math = _span_is_math(info)
                spans.append(info)
    return spans

def _page_needs_ocr(page: fitz.Page, char_count: int, settings: Settings) -> bool:
    """Whether the page is missing a text layer: there is no extractable text, but it is covered with non-text content.

    Two types of PDFs will hit: scans (full page bitmaps), and exports of text contortions (full page vector paths, e.g.
    `proj.pdf` has thousands of drawings per page, zero characters, and zero pictures). They will all cause the system to "successfully extract zero content",
    The user gets an untouched output but cannot see why, so it is explicitly marked as requiring OCR.
    """
    if char_count >= settings.ocr_max_chars_per_page:
        return False
    page_area = abs(page.cropbox.width * page.cropbox.height)
    if page_area <= 0:
        return False
    box = _graphics_bbox(page)
    if box is None or box.is_empty:
        return False
    return abs(box.width * box.height) >= settings.ocr_graphics_area_ratio * page_area

def _load_ocr_engine():
    """Lazy loading of RapidOCR singleton: model initialization takes hundreds of milliseconds, and creating a new page by page will multiply this overhead by the number of pages.

    Only import when you really encounter a page that is missing a text layer - most documents don't need OCR, and it shouldn't slow down startup,
    Nor should "this optional dependency is not installed" become a hard dependency.

    RapidOCR 3.x (`rapidocr`) is preferred and is compatible with the old `rapidocr-onnxruntime` 1.x;
    The recognition result of 3.x is not a tuple, and both sets of return structures in `_ocr_spans` are recognized.
    """
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        try:
            from rapidocr import RapidOCR
            engine_options = {"params": {"Global.text_score": 0.0}}
        except ImportError:
            try:
                from rapidocr_onnxruntime import RapidOCR  # 1.x old package
                engine_options = {"text_score": 0.0}
            except ImportError as exc:  # Clearly tell the user what is missing instead of throwing a naked ImportError
                raise RuntimeError(
                    "OCR_ENGINE=rapidocr 但未安装识别引擎，请先 pip install rapidocr onnxruntime"
                ) from exc
        try:
            # By default, the engine will discard the low-scoring identification lines first; pass them to the downstream to retain the original image and prompt for manual review.
            _OCR_ENGINE = RapidOCR(**engine_options)
        except Exception as exc:  # Common: only rapidocr is installed, but onnxruntime is not installed.
            raise RuntimeError(
                "RapidOCR 初始化失败，请确认已安装 onnxruntime："
                "pip install rapidocr onnxruntime"
            ) from exc
    return _OCR_ENGINE

def _mask_ocr_margins(pixmap: fitz.Pixmap) -> bytes:
    """Whiten the margin strips and then identify them.

    Common arXiv vertical stamps, page numbers, and headers are common in scanned pages; when they are on the same line as the text, OCR will merge the two paragraphs of text into
    One span (actual measurement `[cs.CV]prehensive...`, `01 Abstract`), which cannot be opened later by bbox.
    This is lossy processing: the text may also be close to the margin, and OCR_MARGIN_MASK can be turned off to avoid truncation.
    """
    try:
        import io

        from PIL import Image, ImageDraw

        image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        width, height = image.size
        draw = ImageDraw.Draw(image)
        # Conservative value: only enough to cover common arXiv vertical stamps/page numbers/narrow headers, and the text margin (usually ≥8%) does not move.
        # Scanned documents with particularly narrow page margins may still be cut off, so they will be filtered again according to geometry/pattern after OCR.
        left, right = int(width * 0.055), int(width * 0.98)
        top, bottom = int(height * 0.03), int(height * 0.925)
        draw.rectangle([0, 0, width, top], fill="white")
        draw.rectangle([0, bottom, width, height], fill="white")
        draw.rectangle([0, 0, left, height], fill="white")
        draw.rectangle([right, 0, width, height], fill="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    except Exception:
        # If Pillow is not available, return to the original image: the recognition result is just a little bit off, and the entire page cannot fail because of this.
        return pixmap.tobytes("png")


def _drop_ocr_margin_noise(spans: list[SpanInfo], page: fitz.Page) -> list[SpanInfo]:
    """Second insurance after whitening: discard margins/page numbers/arXiv logos according to geometry and pattern if they still remain.

    Remove only individual page numbers near the top or bottom of the page, and complete arXiv markup.
    Plain text immediately adjacent to the border and individual numbers in the main text must be retained.
    """
    cropbox = page.cropbox
    height = max(cropbox.height, 1.0)
    kept: list[SpanInfo] = []
    for span in spans:
        if span.ocr_uncertain:
            kept.append(span)
            continue
        _, y0, _, y1 = span.bbox
        text = span.text.strip()
        if text.isdigit() and len(text) <= 3 and (y1 <= 0.05 * height or y0 >= 0.95 * height):
            continue
        if re.fullmatch(r"arXiv:\s*\d{4}\.\d{4,5}(?:v\d+)?(?:\s*\[[^\]]+\])?", text, re.IGNORECASE):
            continue
        if re.fullmatch(r"\[cs\.[A-Za-z-]+\]", text):
            continue
        kept.append(span)
    return kept


def _ocr_spans(page: fitz.Page, settings: Settings) -> list[SpanInfo]:
    """Perform OCR on pages missing text layers and return spans in the same frame as `_page_spans`.

    Returning an empty list means that no text was recognized on this page (the image itself is blank). The caller leaves it unchanged and lets
    The ocr_required branch of `jobs.py` continues to fail and explains the reason, instead of changing to "successfully extracted zero content".

    Coordinates: `get_pixmap` follows /Rotate (width and height swap), and `_page_spans` gives the coordinates of the unrotated page frame.
    Before rendering, temporarily set /Rotate to zero, and press "Pixel/Zoom" on the recognition frame to return to the page frame (the measured pixel origin is the page frame
    The origin, the non-zero origin of CropBox does not require compensation - the page frame itself is the coordinate system "from the upper left corner of CropBox".
    Offsets are handled uniformly by downstream `_to_pdf_bbox`), within 2pt of the span box error of `get_text`.

    The recognized spans are all `is_math=False`: the protection method of inline formulas is "the original glyphs are left in place and not erased", and on this page
    The glyphs are bitmaps, and when backfilled, the entire area is filled with white, and there are holes left regardless of erasure. Full pages are more honest when translated as normal text.
    """
    engine = _load_ocr_engine()
    rotation = int(page.rotation)
    if rotation:
        page.set_rotation(0)
    try:
        scale = OCR_RENDER_DPI / 72.0
        pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
        image = (
            _mask_ocr_margins(pixmap)
            if settings.ocr_margin_mask
            else pixmap.tobytes("png")
        )
    finally:
        if rotation:  # The page object will continue to be read downstream, change it back
            page.set_rotation(rotation)

    result = engine(image)
    # 3.x returns RapidOCROutput (.boxes/.txts/.scores); 1.x returns (list, elapse),
    # Each item is [box, text, score]. Both sets of structures are normalized into (box, text, score) and then the same coordinate conversion is performed.
    if hasattr(result, "boxes") and hasattr(result, "txts"):
        boxes = getattr(result, "boxes", None)
        texts = getattr(result, "txts", None)
        scores = getattr(result, "scores", None)
        items = ([(box, text, scores[i] if scores is not None and i < len(scores) else None)
                  for i, (box, text) in enumerate(zip(boxes, texts))]
                 if boxes is not None and texts is not None else [])
    else:
        raw_items = (result[0] or []) if isinstance(result, tuple) else []
        items = [
            (item[0], item[1], item[2] if len(item) >= 3 else None)
            for item in raw_items
            if isinstance(item, (list, tuple)) and len(item) >= 2
        ]
    spans: list[SpanInfo] = []
    for box, text, score in items:
        normalized = _normalize(str(text or ""))
        try:
            confidence = float(score)
        except (TypeError, ValueError):
            confidence = float("nan")
        xs = [float(point[0]) for point in box]
        ys = [float(point[1]) for point in box]
        bbox = (min(xs) / scale, min(ys) / scale, max(xs) / scale, max(ys) / scale)
        if not all(math.isfinite(value) for value in bbox) or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            continue
        uncertain = (not normalized or not math.isfinite(confidence) or confidence < 0.35
                     or bbox[2] - bbox[0] < 6.0 or bbox[3] - bbox[1] < 6.0)
        spans.append(
            SpanInfo(
                text=normalized or "（OCR 未识别出文字）",
                bbox=bbox,
                font=OCR_FONT_NAME,
                # The box overestimates the font size: the overestimation is covered by the backfilled two-part reduced font size, and the underestimation means the translation will be too small all the way.
                size=max((bbox[3] - bbox[1]) * OCR_SPAN_SIZE_RATIO, settings.min_font_size),
                color=0,
                ocr_uncertain=uncertain,
            )
        )
    return _drop_ocr_margin_noise(spans, page)

def _page_spans_or_ocr(
    page: fitz.Page, settings: Settings
) -> tuple[list[SpanInfo], bool, bool]:
    """Page span, plus (missing text layer, whether OCR is used).

    "Missing text layer" is judged as the text layer is: the text recognized by OCR does not change the fact that "the original document does not have a text layer".
    It just gives the page something to translate (which makes the downstream decision to cover up the image rather than wipe out the text flow).
    """
    raw_spans = _page_spans(page)
    needs_ocr = _page_needs_ocr(
        page, sum(len(span.text.strip()) for span in raw_spans), settings
    )
    if not needs_ocr or settings.ocr_engine == OCR_ENGINE_OFF:
        return raw_spans, needs_ocr, False
    ocr_spans = _ocr_spans(page, settings)
    return (ocr_spans, True, True) if ocr_spans else (raw_spans, needs_ocr, False)

def _body_core(spans: list[SpanInfo]) -> list[SpanInfo]:
    """Crop the vertical outlier span according to the y center percentile, leaving only the main body of the text for column projection.

    Although the full-width graphics and table rows at the top/bottom of the page themselves have narrow spans (so they will not use the full-width segmentation of `_page_columns`),
    However, it often spans the empty band between columns and pushes the empty band below `MIN_GUTTER_WIDTH`, causing the double-column page to be misjudged as a single-column page.
    """
    if len(spans) < 5:
        return spans
    ordered = sorted(spans, key=lambda s: (s.bbox[1] + s.bbox[3]) / 2.0)
    last = len(ordered) - 1
    top = ordered[int(COLUMN_BODY_TRIM * last)].bbox[1]
    bottom = ordered[int((1.0 - COLUMN_BODY_TRIM) * last)].bbox[3]
    core = [s for s in ordered if top <= (s.bbox[1] + s.bbox[3]) / 2.0 <= bottom]
    return core or spans

def _ink_profile(
    spans: list[SpanInfo],
    x_min: float,
    x_max: float,
    y_min: float,
    y_max: float,
) -> list[int]:
    """Dyeing profile in the x direction: the number of rows with "spans passing through" on each integer column.

    Each column has an ink-dyed bitmap in the y direction, assigned by slice. The cost is of the order of "number of spans × height of spans", not
    "Width × Height". `_empty_runs` and the value of the band boundary (`_band_split`) are based on this profile.
    """
    col_count = int(x_max - x_min) + 2
    row_count = int(y_max - y_min) + 2
    inked = [bytearray(row_count) for _ in range(col_count)]
    for span in spans:
        start = max(0, min(col_count - 1, int(span.bbox[0] - x_min)))
        end = max(0, min(col_count - 1, int(span.bbox[2] - x_min)))
        top = max(0, min(row_count - 1, int(span.bbox[1] - y_min)))
        bottom = max(0, min(row_count - 1, int(span.bbox[3] - y_min)))
        ink = b"\x01" * (bottom - top + 1)
        for i in range(start, end + 1):
            inked[i][top : bottom + 1] = ink
    return [sum(column) for column in inked]

def _empty_runs(
    profile: list[int],
    x_min: float,
    x_max: float,
) -> list[tuple[float, float]]:
    """The continuous interval (page coordinates) where "vertical coverage is lower than the threshold" in the x direction, that is, the empty band candidate.

    The threshold is a fixed ratio of the peak coverage `GUTTER_COVERAGE_RATIO`: there are words in each line of the column, and the coverage is close to the full value.
    The sporadic ink across the column only takes up a small part of the page height, and the difference between the two is one order of magnitude.
    """
    col_count = int(x_max - x_min) + 2
    peak = max(profile) if profile else 0
    if peak <= 0:
        return [(x_min, x_max)]
    limit = GUTTER_COVERAGE_RATIO * peak

    runs: list[tuple[float, float]] = []
    i = 0
    while i < col_count:
        if profile[i] <= limit:
            j = i
            while j < col_count and profile[j] <= limit:
                j += 1
            runs.append((x_min + i, x_min + j - 1))
            i = j
        else:
            i += 1
    return runs

def _band_split(band: tuple[float, float], profile: list[int], x_min: float) -> float:
    """Boundary position in the empty band: Take the midpoint of the "strictly ink-free" subsection in the band. If there is no such subsection, return to the midpoint of the entire section.

    The empty band is only judged according to the coverage threshold (`GUTTER_COVERAGE_RATIO` lower than the peak coverage). The real empty band between the columns
    There is often a piece of edge material attached to the side that "only a few lines have been rubbed against". Actual measurement: The right edge of the text in the left column of a certain page is 286.4, starting from the right column.
    The vacuum zone between 308.9 is widened to 263.1–307.1 by this edge material, and the midpoint 285.1 falls back into the left column row: the end of the left column row
    The period (283.9–286.4, center 285.15) is assigned to the right column according to the center, and the bbox of the first segment in the right column starts from 283.9,
    Overlap the left column block horizontally by 2.5pt between columns. The midpoint of the vacuum subsection is taken to be near 297, and the spans on both sides are completely in place.
    """
    lo = max(0, int(band[0] - x_min))
    hi = min(len(profile) - 1, int(band[1] - x_min))
    best: tuple[int, int] | None = None
    i = lo
    while i <= hi:
        if profile[i] > 0:
            i += 1
            continue
        j = i
        while j <= hi and profile[j] == 0:
            j += 1
        if best is None or j - i > best[1] - best[0]:
            best = (i, j)
        i = j
    if best is None:
        return (band[0] + band[1]) / 2.0
    return x_min + (best[0] + best[1] - 1) / 2.0

def _overlap_band(
    lo: float,
    hi: float,
    bands: list[tuple[float, float]],
) -> tuple[float, float] | None:
    """`[lo, hi]` The widest intersection with the empty band set; no intersection returns `None`. """
    best: tuple[float, float] | None = None
    for band_lo, band_hi in bands:
        sub_lo = max(lo, band_lo)
        sub_hi = min(hi, band_hi)
        if sub_hi <= sub_lo:
            continue
        if best is None or sub_hi - sub_lo > best[1] - best[0]:
            best = (sub_lo, sub_hi)
    return best

def _side_occupied(
    rects: list[fitz.Rect],
    x0: float,
    x1: float,
    y_min: float,
    y_max: float,
) -> tuple[float, float, float]:
    """`[x0, x1]` The vertical interval covered by the picture area/table area on one side: `(lowest, highest, union height)`.

    Only count rectangles that overlap with the x interval on this side. Returns `(0, 0, 0)` when there is no override.
    """
    intervals = sorted(
        (max(rect.y0, y_min), min(rect.y1, y_max))
        for rect in rects
        if rect.x0 < x1 and rect.x1 > x0 and rect.y1 > y_min and rect.y0 < y_max
    )
    merged: list[tuple[float, float]] = []
    for item_lo, item_hi in intervals:
        if item_hi <= item_lo:
            continue
        if merged and item_lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], item_hi))
        else:
            merged.append((item_lo, item_hi))
    if not merged:
        return 0.0, 0.0, 0.0
    return (
        merged[0][0],
        max(item_hi for _, item_hi in merged),
        sum(item_hi - item_lo for item_lo, item_hi in merged),
    )

def _side_ok(
    side: list[SpanInfo],
    occupied: tuple[float, float, float] | None,
    min_side: float,
    content_height: float,
) -> bool:
    """Is this side qualified to be a column? The number of spans and vertical coverage both meet the standards.

    The height occupied by the picture area/table area does not count as "this column is empty": a column occupied by a full-page picture naturally has a short span of text and is also short vertically.
    If you ask for it with the whole page, the picture column will never be able to establish the boundary between the columns (actually measured Figure 3 occupied the left column of the 3rd page and was pressed into a single column.
    The text in the left and right columns is strung into the same paragraph). The threshold is scaled according to the "unoccupied proportion", and the occupied part is exempted from the requirements.
    """
    if not side:
        return False
    occupied_lo, occupied_hi, occupied_h = occupied or (0.0, 0.0, 0.0)
    free = max(0.0, 1.0 - occupied_h / content_height)
    if len(side) < max(3.0, min_side * free):
        return False
    lo = min(s.bbox[1] for s in side)
    hi = max(s.bbox[3] for s in side)
    if occupied_h > 0:
        lo = min(lo, occupied_lo)
        hi = max(hi, occupied_hi)
    return hi - lo >= COLUMN_Y_COVERAGE * content_height

def _project_columns(
    spans: list[SpanInfo],
    lo: float = float("-inf"),
    hi: float = float("inf"),
    proj: list[SpanInfo] | None = None,
    occupied: list[fitz.Rect] | None = None,
) -> list[tuple[float, float]]:
    """x projected empty band column: Recursively search for vertical empty bands running through the page, and return the x range of each column.

    The criterion for empty bands is **vertical coverage**, rather than "whether there is a span passing through this column": cross-column headers, wide table rows,
    The footer unit line will leave ink between the columns, but it only takes up a small part of the page height; there are words in each line of the column, and the coverage rate is close to
    Full value. There is an order of magnitude difference between the two. According to the proportion, the empty zone will not be pressed into a single column by one or two columns of text - the binary criterion
    "Is there any word in this column?" is not robust in real papers. As long as one character falls between the columns, the entire page will be reduced to a single column.

    Where the empty bands are located is determined by `proj`, which defaults to the same as `spans`. The text inside the tables and figures should be eliminated: full-width table
    The column separation seams and the panel gaps of multi-panel pictures are empty bands that run through the page. Therefore, the single-column page is divided into two columns and four columns (actually measured on a certain
    The wide table page of a single-column paper is cut into 28 fragmented columns). The text in the table is of the same magnitude as the main text, and the text in the figure is often not too small.
    `_strip_figure_text` may not be removed, it must be excluded by area here. `spans` is still a complete set and is only used in
    In the grouping after the empty bands are determined, it is ensured that the excluded spans are not lost.

    Coverage is only counted on the main body of the text (`_body_core`), and the outlier spans at the top/bottom of the page are not involved; but after splitting by empty bands,
    Each column is still merged from the complete span set to ensure that outlier spans are not lost.

    `occupied` is a rectangle of the picture area/table area, only used for candidate qualification determination (see `_side_ok`): a column occupied by the entire page
    The text span is naturally short and the vertical length is short. Without the reduction and exemption requirements according to the occupancy ratio, it will never be able to establish the boundaries between columns. The empty band position is still only viewed
    Text span and image area exclusion remain the same.

    The returned column range will always be clipped into the `[lo, hi]` cut out by the parent, ensuring that columns in the same layer **do not overlap** with each other. Column interval without clipping
    Taking the extreme value of the span within the group, the width span of the column (home page unit row, width table row) will extend into the adjacent column, and the intervals between the two columns will overlap;
    The distance between the span in the overlapping area (the `ap-` that is broken at the end of the left column) and the two columns is 0, leaving only the "distance to the midpoint of the column"
    Comparable, so it was assigned to the right column - the end-of-line fragments and the text in the right column were glued together, which is the direct source of column crosstalk. Crop to empty strip
    After the boundary, the fragments at the end of the row are closer to the column, and their ownership is self-evident.
    """
    if not spans:
        return []
    x_min = min(s.bbox[0] for s in spans)
    x_max = max(s.bbox[2] for s in spans)
    y_min = min(s.bbox[1] for s in spans)
    y_max = max(s.bbox[3] for s in spans)
    content_height = max(y_max - y_min, 1.0)

    source = proj if proj is not None else spans
    core = _body_core(source)

    gutters = _empty_runs(_ink_profile(core, x_min, x_max, y_min, y_max), x_min, x_max)
    if not gutters:
        return [_clamp_column(x_min, x_max, lo, hi)]
    # The empty band is derived from the span projection "after excluding the table area/image area", and the exclusion itself will create an empty band: the removed table area is projected
    # becomes empty, and the empty band is connected from the inside of the text in the left column to the real column space (actually measured p5 makes the 22.5pt column space
    # The empty band is drawn to 87pt, the midpoint falls into the left column 264.1, the end words in the column are assigned to the right column according to the center, and the two columns are serial).
    # The empty space between true columns is also empty on the **not excluded** span; the false empty space created in the table area is filled with the text in the table. Not used
    # Exclude the empty strips in the span and cut the candidate once. The cut section is the real empty strip between columns. The scoring and demarcation are all based on the cut.
    whole_profile = _ink_profile(spans, x_min, x_max, y_min, y_max)
    genuine = _empty_runs(whole_profile, x_min, x_max)

    min_side = max(3, 0.15 * len(core))
    best: tuple[float, float] | None = None
    for run_lo, run_hi in gutters:
        band = _overlap_band(run_lo, run_hi, genuine)
        if band is None:
            continue
        gutter = band[1] - band[0]
        if gutter < MIN_GUTTER_WIDTH:
            continue
        split_x = _band_split(band, whole_profile, x_min)
        left = [s for s in core if s.bbox[2] <= split_x]
        right = [s for s in core if s.bbox[0] >= split_x]
        left_occ = _side_occupied(occupied, lo, split_x, y_min, y_max) if occupied else None
        right_occ = _side_occupied(occupied, split_x, hi, y_min, y_max) if occupied else None
        if not _side_ok(left, left_occ, min_side, content_height):
            continue
        if not _side_ok(right, right_occ, min_side, content_height):
            continue
        if best is None or gutter > best[0]:
            best = (gutter, split_x)

    if best is None:
        return [_clamp_column(x_min, x_max, lo, hi)]

    split_x = best[1]
    left_spans = [s for s in spans if (s.bbox[0] + s.bbox[2]) / 2 < split_x]
    right_spans = [s for s in spans if (s.bbox[0] + s.bbox[2]) / 2 >= split_x]
    left_proj = [s for s in source if (s.bbox[0] + s.bbox[2]) / 2 < split_x]
    right_proj = [s for s in source if (s.bbox[0] + s.bbox[2]) / 2 >= split_x]
    columns: list[tuple[float, float]] = []
    for group, sub_lo, sub_hi, sub_proj in (
        (left_spans, lo, split_x, left_proj),
        (right_spans, split_x, hi, right_proj),
    ):
        if not group:
            continue
        for x0, x1 in _project_columns(group, sub_lo, sub_hi, sub_proj, occupied):
            if x1 - x0 >= MIN_COLUMN_WIDTH:
                columns.append((x0, x1))
    return columns or [_clamp_column(x_min, x_max, lo, hi)]

def _clamp_column(x_min: float, x_max: float, lo: float, hi: float) -> tuple[float, float]:
    """Clip the extreme value range of a column into `[lo, hi]`; after clipping, the degeneracy will return to the uncropped range, ensuring that no empty columns are returned."""
    x0 = max(x_min, lo)
    x1 = min(x_max, hi)
    return (x0, x1) if x0 < x1 else (x_min, x_max)

def _column_rank(center: float, column: tuple[float, float]) -> tuple[float, float]:
    """The attribution cost of the span center to a certain column: first compare to the distance to the column interval, and then compare to the distance to the midpoint of the column.

    When the intervals overlap, the "distance is 0" will be tied, and the midpoint of the column is used as the secondary criterion to select the unique attribute.
    """
    col_x0, col_x1 = column
    if center < col_x0:
        gap = col_x0 - center
    elif center > col_x1:
        gap = center - col_x1
    else:
        gap = 0.0
    return (gap, abs(center - (col_x0 + col_x1) / 2.0))

def _row_columns(row: list[SpanInfo], columns: list[tuple[float, float]]) -> int:
    """The span in a row will fall into several columns according to `_column_rank`.

    Single purpose: determine whether this row will be divided into columns. If it falls more than two columns, it means that it is a physical row that crosses the column (cross-column
    Captions, full-width titles) must be grouped into blocks, otherwise they will be split into two columns according to the center, and the bboxes will overlap each other.

    Here, the judgment is based on the column interval actually covered by the span, rather than just looking at the vector center. A single centered title may span exactly between columns
    On the boundary, the center is only a few tenths of a point larger than the border. If it is only larger than the center, the entire line will be placed in the right column, and subsequent centering will no longer be relative.
    Page center calculation.
    """
    if len(columns) < 2:
        return 1
    touched: set[int] = set()
    for span in row:
        for index, (col_x0, col_x1) in enumerate(columns):
            if span.bbox[0] < col_x1 and span.bbox[2] > col_x0:
                touched.add(index)
    return len(touched)

def _columns_hold_body_text(
    spans: list[SpanInfo],
    columns: list[tuple[float, float]],
) -> bool:
    """Is multi-column segmentation tenable? Each column should be like a text column, not fragments cut out from the table columns.

    Column by column, the spans are uniquely assigned according to `_column_rank`, and after being grouped into physical rows, the "median row width/column width" is obtained. Too few rows
    The column of (`COLUMN_FILL_MIN_ROWS`) does not participate in the judgment - when the sample is not enough, this ratio is meaningless and it is better to let it go.

    Only called when ≥2 columns have been cut out: this ratio will also be low when a single-column page contains tables (table rows and text in figures are not inherently
    into a row), but that is just a column and should not be rejected here.
    """
    if not spans or len(columns) < 2:
        return True
    for index, (col_x0, col_x1) in enumerate(columns):
        bucket = [
            s
            for s in spans
            if min(
                range(len(columns)),
                key=lambda i: _column_rank((s.bbox[0] + s.bbox[2]) / 2.0, columns[i]),
            )
            == index
        ]
        rows = _group_rows(bucket)
        if len(rows) < COLUMN_FILL_MIN_ROWS:
            continue
        widths = [max(s.bbox[2] for s in row) - min(s.bbox[0] for s in row) for row in rows]
        fill = statistics.median(widths) / max(col_x1 - col_x0, 1.0)
        if fill < COLUMN_FILL_MIN or fill > COLUMN_FILL_MAX:
            return False
    return True

def _page_columns(
    spans: list[SpanInfo],
    skip_rects: list[fitz.Rect] | None = None,
) -> list[tuple[float, float, list[SpanInfo]]]:
    """Return `(col_x0, col_x1, spans)` in reading order.

    Full-width elements (cross-column titles, cross-column chart descriptions) will cause the page-level projection to not be able to find the through empty band, causing double columns to be misjudged as single columns.
    The two columns of text are interlaced and serialized. Here we only divide the columns into "narrow span": confirm that there are ≥2 columns, and then divide the page into full-width rows.
    Cut into vertical strips, and separate columns within the strips; otherwise it will degenerate into a single column on the whole page.

    Only look at text other than `skip_rects` (table area, picture area) in columns: the column separation seams of the table and the panel gaps of the pictures are all through
    Using them as empty strips between columns will cut a single-column page into multiple columns and a double-column page into four columns. The excluded span is still
    Participate when grouping, but do not participate in the judgment of "where is the empty zone". When the exclusion is not clean enough (`table_rects` of a table without borders
    Always empty) There is also a `_columns_hold_body_text` trick: if the median row width of each column is not close to the column width, it will be returned to a single column.
    """
    if not spans:
        return []
    x_min = min(s.bbox[0] for s in spans)
    x_max = max(s.bbox[2] for s in spans)
    threshold = WIDE_SPAN_RATIO * (x_max - x_min)
    narrow = [s for s in spans if (s.bbox[2] - s.bbox[0]) < threshold]
    proj = narrow
    if skip_rects:
        proj = [s for s in narrow if not _inside_any(s, skip_rects)]
    body_columns = _project_columns(narrow, proj=proj, occupied=skip_rects) if narrow else []
    if len(body_columns) >= 2 and not _columns_hold_body_text(proj, body_columns):
        body_columns = []
    if len(body_columns) < 2:
        return [(x_min, x_max, spans)]

    # There are two types of full-width elements: a single span that is wide enough by itself, and a "full-width line" - a full line such as a cross-column caption or a column-wide table title.
    # Each span of the latter is only as wide as a word. The span width alone will never reach `WIDE_SPAN_RATIO`, so the entire line is
    # `_column_rank` Split into two columns according to the center: the title remains in the left column, the second half of the sentence falls into the right column, and the two paragraphs are between the columns
    # Overlap horizontally.
    #
    # The criterion is "the entire row has no empty strips continuously", not "there is a span riding on the boundary between the fences": the boundary is the midpoint of the empty strips, and the empty strips
    # The position is projected by `_project_columns` on the span excluding table areas, pages with more table areas (three tables on page 5)
    # will push the boundary to the inside of the text in the left column (264.1, the actual space between columns is 286.4–308.9). The left column extends to row 286.4
    # So they all "ride on the dividing line", and the entire page of text is misjudged as a column line, and the two columns are combined into one full-width paragraph.
    # On the other hand, the real double-column physical row is composed of one row segment in each left and right column, and the space between the columns (actual measurement 22.5–46pt) is stable
    # Higher than the word spacing (measured ≤10.3pt), use `MIN_GUTTER_WIDTH` to separate them from the banner lines.
    spanning: set[int] = set()
    for row in _group_rows(spans):
        ordered_row = sorted(row, key=lambda s: s.bbox[0])
        row_x0 = ordered_row[0].bbox[0]
        row_x1 = max(s.bbox[2] for s in ordered_row)
        # The width is not enough `threshold` and it is not necessarily a full width line: the banner title in a single column page only occupies 70% of the page width.
        # However, the false inter-column space created by the seams in the table was cut from the middle, leaving the left half of the sentence in the left column and the right half of the sentence falling into the right column.
        # The bboxes of the two segment blocks overlap horizontally between columns. This type of row has a more direct criterion - "will be cut by columns":
        # Each span in the row falls into more than one column according to `_column_rank`. Rows that really belong to a column only fall into one column.
        if row_x1 - row_x0 < threshold and _row_columns(ordered_row, body_columns) < 2:
            continue
        gaps = [
            ordered_row[i + 1].bbox[0] - ordered_row[i].bbox[2]
            for i in range(len(ordered_row) - 1)
        ]
        if any(gap >= MIN_GUTTER_WIDTH for gap in gaps):
            continue
        spanning.update(id(s) for s in row)
    wide_ids = {id(s) for s in spans if (s.bbox[2] - s.bbox[0]) >= threshold} | spanning
    wide = sorted(
        (s for s in spans if id(s) in wide_ids),
        key=lambda s: (round(s.bbox[1], 1), s.bbox[0]),
    )
    remaining = [s for s in spans if id(s) not in wide_ids]
    bands: list[tuple[str, list[SpanInfo]]] = []
    for group in _group_lines(wide):
        band_top = min(s.bbox[1] for s in group)
        head = [s for s in remaining if (s.bbox[1] + s.bbox[3]) / 2 <= band_top]
        remaining = [s for s in remaining if (s.bbox[1] + s.bbox[3]) / 2 > band_top]
        if head:
            bands.append(("body", head))
        bands.append(("wide", group))
    if remaining:
        bands.append(("body", remaining))

    ordered: list[tuple[float, float, list[SpanInfo]]] = []
    for kind, band_spans in bands:
        if kind == "wide":
            # The width of the full-width element itself is the column width, and centering cannot be determined based on this; instead, the width of the full-width element is used as a reference.
            ordered.append((x_min, x_max, band_spans))
            continue
        # The intervals in each column are given by the extreme values of the recursive projection, and may overlap each other (the right edge of the column span extends into the next column),
        # If you press "If the center falls within the interval, it will be classified into that column" to merge, the span of the overlapping area will be divided into two columns at the same time, and the entire paragraph will be copied.
        # Instead, assign a unique attribute to each span: first look at the distance from the center to the interval, and compare it to the distance to the midpoint of the column when juxtaposed.
        buckets: list[list[SpanInfo]] = [[] for _ in body_columns]
        for span in band_spans:
            center = (span.bbox[0] + span.bbox[2]) / 2.0
            target = min(
                range(len(body_columns)),
                key=lambda i: _column_rank(center, body_columns[i]),
            )
            buckets[target].append(span)
        for (col_x0, col_x1), column_spans in zip(body_columns, buckets):
            if column_spans:
                ordered.append((col_x0, col_x1, column_spans))
    return ordered

def _absorbs_number(run: list[SpanInfo], nxt: SpanInfo) -> bool:
    """Whether `nxt` continues after the number literal that has been merged into `run` (that is, the split point falls inside the number).

    The criterion looks at the spliced text and mathematical properties of the entire `run`, rather than the last span of `run`: `0.69` will be cut
    into three segments: `= 0`, `.`, `69`. The decimal point in the middle neither ends with a number nor is it a mathematical span. It only looks at
    `prev` will break the link here, and the entire run will not be successful.
    """
    prev = run[-1]
    if not (nxt.is_math or any(span.is_math for span in run)):
        return False  # When both sides are normal text, the mask result remains unchanged and there is no need to change it.
    if abs(prev.size - nxt.size) > NUMBER_MERGE_SIZE_TOLERANCE * max(prev.size, nxt.size):
        return False  # The difference in font size is the superscript and subscript, not the numbers being cut.
    if nxt.bbox[0] - prev.bbox[2] > NUMBER_MERGE_MAX_GAP:
        return False
    if not _NUMBER_TAIL_RE.search("".join(_normalize(span.text) for span in run)):
        return False
    head = _normalize(nxt.text)
    return bool(_NUMBER_HEAD_RE.match(head)) or bool(_NUMBER_SEPARATOR_RE.fullmatch(head))

def _merge_number_spans(spans: list[SpanInfo]) -> list[SpanInfo]:
    """Merge the same numeric literal split by PyMuPDF back into a span (the input parameter is the span in the row sorted by x).

    The entire math span is masked: the original glyph remains unchanged at the original coordinates, and only a `[MATH_n]` placeholder is left in the translation. Yes
    `0.69` in LaTeX is `0` (text Roman font) + `.` (mathematical font) + `69` (text Roman font)
    The span and gap are exactly 0: once the mask is broken in the middle of the number, the first half `= 0` is protected, and the second half `.69` falls in
    When the translation is rearranged, there will be a misalignment in the product: "leave the 0 in the formula where it is and write the translation again as .69" (P0-2).

    The criterion is pure geometry plus pure text, and the template is not recognized:
    - Horizontal gap ≤ `NUMBER_MERGE_MAX_GAP` from the previous span. The actual measured number gap that is cut is 0, while the normal word gap
      ≥ 3pt, there is no gray area between the two; the upper limit is also much smaller than `space_gap_ratio * size` (under 10pt font size
      2.2pt), so merging will not change the space determination of `_join_span_text`, and `raw_text` will remain unchanged word for word;
    - The relative difference in font size is ≤ `NUMBER_MERGE_SIZE_TOLERANCE`, excluding real superscripts and subscripts;
    - The two sides of the boundary are "End with a number (can have decimal point/thousandth place)" and "Start with a number or decimal point";
    - The entire string must end with a number: `= 1` The period immediately following is not a decimal point and cannot be incorporated into the formula (`math_rects`
      Supports one placeholder to hang multiple rectangles, and the glyphs will remain intact one by one after merging).
    """
    if len(spans) < 2:
        return spans
    merged: list[SpanInfo] = []
    index = 0
    while index < len(spans):
        run = [spans[index]]
        cursor = index + 1
        while cursor < len(spans) and _absorbs_number(run, spans[cursor]):
            run.append(spans[cursor])
            cursor += 1
        keep = len(run)
        while keep > 1 and not _NUMBER_END_RE.search("".join(_normalize(s.text) for s in run[:keep])):
            keep -= 1
        if keep > 1:
            kept = run[:keep]
            merged.append(
                SpanInfo(
                    text="".join(span.text for span in kept),
                    bbox=(
                        min(span.bbox[0] for span in kept),
                        min(span.bbox[1] for span in kept),
                        max(span.bbox[2] for span in kept),
                        max(span.bbox[3] for span in kept),
                    ),
                    font=kept[0].font,
                    size=kept[0].size,
                    color=kept[0].color,
                    is_math=True,  # `_absorbs_number` ensures that at least one side is a math span
                )
            )
        else:
            merged.append(spans[index])
        index += keep
    return merged

def _line_band(span: SpanInfo) -> tuple[float, float]:
    """Span of "line band": the vertical range clamped does not exceed `LINE_BAND_SIZE_RATIO × font size`.

    The bbox of some glyphs (`×`, `{`, `}`, `∑`, etc.) contains a lot of upper and lower white space, and the measured height is 17.3pt while the main text line height
    Only 10.0pt. When bbox is directly used as the vertical overlap criterion, it will adsorb two adjacent rows into the same row - cumulative
    After `cur_y1` is raised, each subsequent row (height 10pt) overlaps with this high band by more than half the row height, so 4
    The physical lines are merged into 1 line, and then sorted by x0 to serialize (`with withlutions.lutions...` this kind of disorder).
    Clamping the font size around the center of the bbox eliminates this snap anchor, and the font size itself is a reliable measure of line height.
    """
    y0, y1 = span.bbox[1], span.bbox[3]
    limit = LINE_BAND_SIZE_RATIO * span.size
    if limit <= 0 or y1 - y0 <= limit:
        return y0, y1
    center = (y0 + y1) / 2
    return center - limit / 2, center + limit / 2

def _group_rows(spans: list[SpanInfo]) -> list[list[SpanInfo]]:
    """Group spans into lines by vertical overlap, pure geometry, do not copy spans (the first half of `_group_lines`).

    Separate it for column use: judging "full width row" only cares about which spans fall on the same physical row, and returns the numeric literal value.
    Create a new `SpanInfo` object to separate the inline spans from the page's original span collection.
    """
    ordered = sorted(spans, key=lambda s: (round(s.bbox[1], 1), s.bbox[0]))
    lines: list[list[SpanInfo]] = []
    current: list[SpanInfo] = []
    cur_y0 = cur_y1 = 0.0
    for span in ordered:
        span_y0, span_y1 = _line_band(span)
        if not current:
            current = [span]
            cur_y0, cur_y1 = span_y0, span_y1
            continue
        overlap = min(cur_y1, span_y1) - max(cur_y0, span_y0)
        height = min(cur_y1 - cur_y0, span_y1 - span_y0)
        if height > 0 and overlap > 0.5 * height:
            current.append(span)
            cur_y0 = min(cur_y0, span_y0)
            cur_y1 = max(cur_y1, span_y1)
        else:
            lines.append(current)
            current = [span]
            cur_y0, cur_y1 = span_y0, span_y1
    if current:
        lines.append(current)
    return lines

def _recover_visible_text_equations(
    spans: list[SpanInfo], visible_spans: list[SpanInfo], drawings: list[fitz.Rect]
) -> list[SpanInfo]:
    """Restore ActualText is the source code and the visible glyphs are narrow scenarios of simple English equations.

    Only independent equal signs and trailing numbers are accepted, and no drawings, complex mathematical fonts, or other symbols on the entire line; equal signs and numbers are accepted as
    The mathematical anchor stays in place. Other ActualText and formulas with structures such as fractions/superscripts and subscripts maintain the existing protection strategy.
    """
    visible_rows = _group_rows(visible_spans)
    result: list[SpanInfo] = []
    for row in _group_rows(spans):
        ordered = sorted(row, key=lambda span: span.bbox[0])
        source = "".join(span.text for span in ordered)
        if not _looks_like_latex_source(source):
            result.extend(row)
            continue
        x0, y0 = min(s.bbox[0] for s in row), min(s.bbox[1] for s in row)
        x1, y1 = max(s.bbox[2] for s in row), max(s.bbox[3] for s in row)
        candidates = [
            sorted(candidate, key=lambda span: span.bbox[0]) for candidate in visible_rows
            if abs(min(s.bbox[1] for s in candidate) - y0) < 1.0
            and abs(max(s.bbox[3] for s in candidate) - y1) < 1.0
            and abs(min(s.bbox[0] for s in candidate) - x0) < 1.0
            and abs(max(s.bbox[2] for s in candidate) - x1) < 1.0
        ]
        if len(candidates) != 1:
            result.extend(row)
            continue
        candidate = candidates[0]
        pieces = [s.text.strip() for s in candidate if s.text.strip()]
        text = " ".join(pieces)
        equals = [s for s in candidate if s.text.strip() == "="]
        number = candidate[-1] if re.fullmatch(r"\(\d+\)", candidate[-1].text.strip()) else None
        permitted = all(
            re.fullmatch(r"[A-Za-z\s/.,;:\-]+", piece) or piece == "=" or re.fullmatch(r"\(\d+\)", piece)
            for piece in pieces
        )
        # Formula numbers, math font letters, and equal signs connected in the same span are not in the safe subset.
        plain_fonts = all(not is_math_font(s.font) or not any(ch.isalnum() for ch in s.text) for s in candidate)
        # Paths such as fractional lines may have zero height, and direct intersects will ignore them.
        clear = not any(_inflate_rect(rect, 0.5).intersects(fitz.Rect(x0, y0, x1, y1)) for rect in drawings)
        if (not 1 <= len(equals) <= 4 or number is None
                or sum(bool(re.fullmatch(r"\(\d+\)", piece)) for piece in pieces) != 1
                or not permitted or not plain_fonts
                or len(re.findall(r"\b[A-Za-z]{2,}\b", text)) < 4 or not clear):
            result.extend(row)
            continue
        for span in equals + [number]:
            span.is_math = True
        result.extend(candidate)
    return result

def _median_span_height(line: list[SpanInfo]) -> float:
    """Median box height for inline spans - `_has_stacked_math` The basis for the super-height criterion. """
    heights = sorted(span.bbox[3] - span.bbox[1] for span in line)
    return heights[len(heights) // 2] if heights else 0.0

def _promote_formula_residue(line: list[SpanInfo]) -> None:
    """Add the remaining span of the formula residue in the line to mathematics, so that its original glyph is preserved.

    The extractor marks `is_math` according to "spans are separated into words", so those operators in the text line are split into separate spans by PDF
    (`=`, `(`, `,`, numbers) fall outside the mathematical span and will be moved away one by one as translatable text during rearrangement - the upper and lower parts of the formula
    This is where the arrangement falls apart. The upstream `PDFMathTranslate` corresponds to `vflag`: every character in the formula run is counted
    Learn character processing and keep the entire run as it is. Here, the criterion is narrowed to "the existing mathematical span in the line" + "the residual span itself",
    It not only makes up for the calculations that have slipped through the net, but also does not touch the ordinary text lines that have nothing to do with the formula.

    Guardrails: Skip spans where the text box height exceeds `STACKED_HEIGHT_RATIO × row mid-height`. Isolation operator in `CMSY10`
    `×`/`→`/`−`/`∼`/`≫` The word box height is about 20.74pt, and the line median height is measured 11.96pt (ratio 1.73), which is much higher than the threshold
    1.35 - Once they are promoted to mathematics, they immediately ignite the super high criterion of `_has_stacked_math` and turn a
    Ordinary text paragraphs are misdiagnosed as formula typesetting blocks (in actual testing, 19 text blocks were misdiagnosed in a math-heavy article). But these operators themselves
    It is a mathematical glyph. The docstring of `_has_stacked_math` also states that "the multiplication sign of `385× faster` should not change the entire paragraph.
    Drag the text back to the original text." Missing them only saves one or two fonts that are a few pt wide, and the cost is much less than misunderstanding an entire paragraph.
    """
    if not any(span.is_math for span in line):
        return
    median = _median_span_height(line)
    for span in line:
        if span.is_math or not span.text.strip():
            continue
        if not is_formula_residue(span.text):
            continue
        if median > 0 and span.bbox[3] - span.bbox[1] > STACKED_HEIGHT_RATIO * median:
            continue
        span.is_math = True

def _group_lines(spans: list[SpanInfo]) -> list[list[SpanInfo]]:
    """Gather the spans into rows by vertically overlapping them, and merge the cut numeric literals back into one span."""
    lines = _group_rows(spans)
    for line in lines:
        line.sort(key=lambda s: s.bbox[0])
        line[:] = _merge_number_spans(line)
        _promote_formula_residue(line)
    return lines

def _join_span_text(spans: list[SpanInfo], settings: Settings, ctx: DocumentContext | None) -> str:
    """Inline splicing: fill in spaces according to the x gap between spans to avoid `Thisisabug`.

    When ctx is passed in, math spans are replaced with `[MATH_n]` placeholders, enabling inline formula isolation.

    The separation rules must be independent of whether to mask: `raw_text` and `masked_text` use the same set of geometric criteria to fill in spaces.
    Otherwise `unmask(masked_text) != raw_text`, the loopback self-test will fail immediately.
    """
    parts: list[str] = []
    prev_x1: float | None = None
    prev_size: float = 10.0
    prev_space = False
    for span in spans:
        raw = span.text
        text = _normalize(raw)
        if ctx is not None and span.is_math and text:
            text = ctx.registry.register(MATH_KIND, text)
        if not text:
            # A pure white span does not produce content, but it is itself a gap between words (the next paragraph will be filled with gaps accordingly).
            prev_space = prev_space or bool(raw)
            continue
        if parts and not parts[-1].endswith(" "):
            gap = span.bbox[0] - (prev_x1 if prev_x1 is not None else span.bbox[0])
            # Prefer explicit whitespace over geometric gaps: LaTeX often leaves interword spaces in the previous span of text
            # (`'we propose'` + `' EGVLR'`), two bboxes are connected end to end, and the gap is 0; just look at the gap and it will form
            # `proposeEGVLR`, the model treats it as a word, and spaces are lost in the translation.
            if (
                prev_space
                or raw[:1].isspace()
                or (prev_x1 is not None and gap > settings.space_gap_ratio * prev_size)
            ):
                parts.append(" ")
        parts.append(text)
        prev_x1 = span.bbox[2]
        prev_size = span.size
        prev_space = raw[-1:].isspace() if raw else False
    return _normalize("".join(parts))

def _line_v_extent(spans: list[SpanInfo]) -> tuple[float, float]:
    """The vertical range of the line: determined by the span of "the font height is commensurate with the font size".

    The bboxes of `×`, `{`, `}`, and `∑` contain a lot of upper and lower white space (actually measured 17.3pt and the text line is only 10.0pt), and in
    The bbox is not centered, and `_line_band` cannot be pressed even if it is clamped in the center. When the vertical extreme value is taken directly, the rows containing this type of glyph will
    It is about 5pt higher than the real word, and the segment bbox intersects with the adjacent segment blocks above and below - the highlighted boxes stacked at the front are suppressing each other.
    The span of the blank space has no say in the vertical occupancy of the line, so the height should not exceed `LINE_BAND_SIZE_RATIO × font size`
    span.

    When the entire line is of this type of glyph (pure formula line), there is no typical span available, and the clamped union of `_line_band` is returned.
    Ensure that the walking tape does not deteriorate.
    """
    typical = [
        (span.bbox[1], span.bbox[3])
        for span in spans
        if span.bbox[3] - span.bbox[1] <= LINE_BAND_SIZE_RATIO * span.size
    ]
    if not typical:
        typical = [_line_band(span) for span in spans]
    return min(band[0] for band in typical), max(band[1] for band in typical)

def _merge_math_spans(spans: list[SpanInfo], settings: Settings) -> list[SpanInfo]:
    """Combine **adjacent** mathematical spans on the same line into one span (one placeholder, one reserved area).

    Measured 7001 Page 6: `[x₁, y₁, x₂, y₂]` is cut into 4 placeholders, `I˜` is cut into 2 - model received
    `[MATH_7][MATH_8][MATH_9][MATH_10]` can only be copied, and when backfilled, it becomes a series of tiny obstacles, and the paragraphs are cut into pieces.
    There are large gaps between lines. After merging "a formula = a placeholder = a reserved rectangle", the model and typesetting only face one
    Object; `unmask(masked) == raw` still holds (the merged text is the original spanned text spelled together with the same word spacing).

    Only merge those that are really connected geometrically (horizontal gap ≤ `MATH_MERGE_GAP_RATIO × font size`, vertical overlap):
    The two formulas separated by the main text are counted separately, and the prose in the middle will not be swallowed up by the placeholder.
    """
    if len(spans) < 2:
        return spans
    merged: list[SpanInfo] = []
    group: list[SpanInfo] = []
    pending_space: list[SpanInfo] = []

    def flush() -> None:
        nonlocal group, pending_space
        if not group:
            return
        first = group[0]
        parts: list[str] = []
        previous: SpanInfo | None = None
        for member in group:
            text = _normalize(member.text)
            if not text:
                continue
            if parts and previous is not None:
                gap = member.bbox[0] - previous.bbox[2]
                # The leading spaces that come with spans must also be retained: otherwise the spaces between `and` and the italicized variable `B` will be lost.
                # Spelled into `andB` (`_join_span_text` relies on the starting and ending white space of the original text to determine the word spacing).
                if member.text[:1].isspace() or gap > MATH_MERGE_GAP_RATIO * max(member.size, 1.0):
                    parts.append(" ")
            parts.append(text)
            previous = member
        head = " " if group[0].text[:1].isspace() else ""
        tail = " " if group[-1].text[-1:].isspace() else ""
        merged.append(
            SpanInfo(
                text=head + "".join(parts) + tail,
                bbox=(
                    min(member.bbox[0] for member in group),
                    min(member.bbox[1] for member in group),
                    max(member.bbox[2] for member in group),
                    max(member.bbox[3] for member in group),
                ),
                font=first.font,
                size=max(member.size for member in group),
                color=first.color,
                is_math=True,
                rotated=first.rotated,
            )
        )
        merged.extend(pending_space)
        group = []
        pending_space = []

    for span in spans:
        if not span.text.strip():
            if group:
                pending_space.append(span)
            else:
                merged.append(span)
            continue
        if span.is_math:
            if group:
                last = group[-1]
                gap = span.bbox[0] - last.bbox[2]
                overlap = min(last.bbox[3], span.bbox[3]) - max(last.bbox[1], span.bbox[1])
                if (
                    overlap > 0
                    and gap <= MATH_MERGE_GAP_RATIO * max(span.size, 1.0)
                ):
                    group.append(span)
                    continue
                flush()
            group = [span]
            continue
        flush()
        merged.append(span)
        pending_space = []
    flush()
    return _demote_single_letter_math(merged)

def _demote_single_letter_math(spans: list[SpanInfo]) -> list[SpanInfo]:
    """Restore **isolated** single italicized letters in prose to normal text.

    `Here, e is the visual evidence, l is the logic, a is the answer` In this type of sentence, e/l/a is mathematics
    After the variables displayed in the font are masked into three placeholders: the model sees "Here, [MATH_1] is..." - the variable name is lost;
    When backfilling, it has to be placed paragraph by paragraph between the three formula reserved areas. The Chinese text is cut into pieces and large blanks appear between the lines (actual measurement 7001 No. 6
    The entire page falls apart).

    Only single letters that are downgraded to "individual segments": `f(x)=2x` This adjacent mathematical span has been turned into a multi-character placeholder during the merge phase.
    It won't hit; Greek letters and subscripted symbols won't move either.
    """
    for span in spans:
        if span.is_math and _SINGLE_VAR_RE.fullmatch(_normalize(span.text)):
            span.is_math = False
    return spans

def _make_line(spans: list[SpanInfo], settings: Settings, ctx: DocumentContext | None) -> LineInfo:
    spans = _merge_math_spans(spans, settings)
    x0 = min(s.bbox[0] for s in spans)
    x1 = max(s.bbox[2] for s in spans)
    y0, y1 = _line_v_extent(spans)
    sizes = Counter(round(s.size * 2) / 2 for s in spans)
    return LineInfo(
        spans=spans,
        bbox=(x0, y0, x1, y1),
        text=_join_span_text(spans, settings, ctx),
        size=sizes.most_common(1)[0][0],
        color=Counter(s.color for s in spans).most_common(1)[0][0],
    )

def _assemble_paragraphs(lines: list[LineInfo], body_size: float, settings: Settings) -> list[list[LineInfo]]:
    """Lines are merged into paragraphs: five conditions: spacing/font size/color/alignment and indentation/short line at the end of paragraph.

    "Short line at the end of paragraph" is only judged on justified layouts: first count how many lines have their right borders aligned with the columns
    On the right border, the column is considered to be justified only if the alignment ratio is high enough. At this time, the paragraph ends when the previous line does not occupy the full width of the column.
    Each line in the ragged right layout is of different lengths. This signal is unavailable and can be disabled directly to avoid excessive segmentation.

    The comparison criterion for indentation is the "left edge of the text" rather than the first line of the paragraph: the first line of a LaTeX paragraph is indented by one paragraph, followed by
    The second line returns to the left edge of the text. Using the first line as a reference will cut the first line into a separate piece - that kind of block is only one line high (= one
    Font size). When backfilling, the translation cannot be ranked and the font size can only be reduced. The first sentence of the translation is obviously smaller than the following.
    """
    if not lines:
        return []
    lines = sorted(lines, key=lambda ln: ln.y0)
    gaps = [lines[i + 1].y0 - lines[i].y1 for i in range(len(lines) - 1)]
    positive_gaps = [g for g in gaps if g > 0]
    base_gap = statistics.median(positive_gaps) if positive_gaps else 0.0
    gap_threshold = base_gap + 0.45 * body_size

    right_edge = max(ln.x1 for ln in lines)
    edge_tolerance = max(2.0, 0.02 * body_size)
    at_edge = sum(1 for ln in lines if ln.x1 >= right_edge - edge_tolerance)
    justified = len(lines) <= 2 or at_edge >= 0.6 * len(lines)

    paragraphs: list[list[LineInfo]] = [[lines[0]]]
    body_x0 = lines[0].x0
    for prev, line in zip(lines, lines[1:]):
        current = paragraphs[-1]
        gap = line.y0 - prev.y1
        break_reason = None
        if gap > gap_threshold:
            break_reason = "gap"
        elif abs(line.size - prev.size) > 0.6:
            break_reason = "size"
        elif line.color != prev.color:
            break_reason = "color"
        elif abs(line.x0 - body_x0) > 0.9 * body_size:
            # Only recognize the direction "new line runs to the left of the base": that is when the first line of the paragraph is indented and the second line returns to the left edge of the text.
            # Belongs to the same paragraph; the reverse direction (the new line moves to the right relative to the baseline) is the indented first line of the next paragraph, and it is still disconnected.
            # The aligned layout also requires that the indented line occupy the full column width: the first indented line is aligned on both ends and must reach the right edge;
            # A short line that is less than one line is an "independent line" rather than the first line of a paragraph. It cannot be used to annex the beginning of the next paragraph.
            outdent = body_x0 - line.x0
            full_line = not justified or prev.x1 >= right_edge - edge_tolerance
            if len(current) == 1 and full_line and 0.0 < outdent <= FIRST_LINE_INDENT_MAX_RATIO * body_size:
                body_x0 = line.x0
                current.append(line)
                continue
            break_reason = "indent"
        elif justified and prev.x1 < right_edge - edge_tolerance:
            break_reason = "short-previous"
        if break_reason:
            paragraphs.append([line])
            body_x0 = line.x0
        else:
            current.append(line)
    return paragraphs

def _block_kind(lines: list[LineInfo], body_size: float, text: str) -> str:
    if CAPTION_RE.match(text):
        return "caption"
    if lines and max(ln.size for ln in lines) >= body_size * 1.15 and len(text) <= 160:
        return "heading"
    return "paragraph"

def _align(lines: list[LineInfo], column_x0: float, column_x1: float) -> str:
    """Center according to "whether the centers of each row are consistent and fall in the center of the column" to avoid the entire width block being misjudged as left-aligned.

    Centering also requires leaving gaps on both sides: the text lines that are aligned at both ends are bordered on the left and right sides. Just relying on "the center is closer to the center of the column" will make the entire paragraph
    The text is judged to be centered - in this way, when backfilling, the translation will be horizontally centered line by line, with uneven line ends, and the numbers in the translation will also deviate from their original positions.

    What is judged here is the alignment of the original surface. How to actually arrange the translation by `rewrite_pdf` according to `settings.center_align`
    Decision (default on = keep centering from original page): Center titles and "indented entry lines" when leaving space on both sides of a single-line block
    Geometrically indistinguishable, always left-aligned when the switch is explicitly turned off.
    """
    if not lines:
        return "left"
    width = max(column_x1 - column_x0, 1.0)
    tolerance = 0.06 * width
    column_center = (column_x0 + column_x1) / 2
    centers = [(ln.x0 + ln.x1) / 2 for ln in lines]
    if max(centers) - min(centers) > tolerance:
        return "left"
    side_gap = min(
        min(ln.x0 for ln in lines) - column_x0,
        column_x1 - max(ln.x1 for ln in lines),
    )
    if side_gap <= ALIGN_MIN_SIDE_GAP_RATIO * width:
        return "left"
    if all(abs(center - column_center) <= tolerance for center in centers):
        return "center"
    return "left"

def _link_ratio(text: str) -> float:
    """The proportion of "link/email" characters in the whole block. If it exceeds half, the `link` block will be skipped.

    See `EMAIL_RE` for email: the name fragments in the author's email list are also included, otherwise those blocks cannot pass the line and will be modeled as they are.
    Return to English. Known price: `Please contact us, kahe@microsoft.com` This type of sentence is sent to the mailbox with commas
    It also crosses the line and leaves the whole block in English - it is the contact information itself, and the loss of leaving the original text is limited, which is more cost-effective than accidentally flipping the email address.
    """
    hits = sum(len(m.group(0)) for m in URL_RE.finditer(text))
    hits += sum(len(m.group(0)) for m in EMAIL_RE.finditer(text))
    return hits / max(len(text), 1)

def _hugs_body_span(ordered: list[SpanInfo], index: int, line_size: float) -> bool:
    """Whether the small font size span is close to the superscript and subscript of the main body of the text.

    The real superscripts and subscripts stick to the main character row, and the baseline is vertically offset relative to the main body - the subscripts stick out from the lower edge of the main character frame, and the superscripts
    Probe the upper edge. Just looking at the font size ratio will misjudge three types of things as superscripts and subscripts:

    - Margin line number column: separated from the main text by a whole empty strip (see `_strip_margin_line_numbers`);
    - Small caps typography: `REFERENCES` is split into 11.9pt of `R` and 9.6pt of `EFERENCES`, both
      Sharing the baseline, the small font size completely falls within the main font frame in the vertical direction;
    - Pure punctuation in mathematical fonts: `…`, `§` are drawn in the center position in symbolic fonts such as CMSY, and the entire frame floats on the baseline
      Above, geometrically indistinguishable from superscript. Measured size list (`RAD 512→448…`) and footnotes of a submitted PDF
      Therefore, the entire block was judged as an inline formula and returned to the original English text.

    Therefore, it is required that horizontally adjacent **and** vertically protrude the main text box **and** itself carry alphanumeric content.
    """
    if line_size <= 0:
        return False
    span = ordered[index]
    if not any(ch.isalnum() for ch in span.text):
        return False
    limit = SUBSCRIPT_GAP_RATIO * line_size
    shift = SCRIPT_SHIFT_RATIO * line_size
    for neighbour in (ordered[index - 1] if index > 0 else None, ordered[index + 1] if index + 1 < len(ordered) else None):
        if neighbour is None or neighbour.size < SUBSCRIPT_SIZE_RATIO * line_size:
            continue
        gap = max(neighbour.bbox[0] - span.bbox[2], span.bbox[0] - neighbour.bbox[2])
        if gap > limit:
            continue
        # In the page frame, y is downward: bbox[3] is the lower edge, and bbox[1] is the upper edge.
        below = span.bbox[3] - neighbour.bbox[3] > shift
        above = neighbour.bbox[1] - span.bbox[1] > shift
        if below or above:
            return True
    return False

def _math_span_share(lines: list[LineInfo]) -> float:
    """The proportion of characters within the block that fall within the mathematical span - `inline-math` skips the guardrail of the criterion.

    The extracted original mathematical span (characters in non-masked text) can reflect the density of the formula structure: in `raw_text`
    `D^{SFT}_{train}` has collapsed into `DtrainSFT`, `math_char_ratio` can only see symbols such as `∈`/`⊤`,
    This collapse cannot be measured. The same actual measurement (9 `inline-math` blocks starting from page 4 of a3) prose paragraph is 0.008–0.085,
    The formula line is 0.365–0.771.
    """
    total = 0
    math_chars = 0
    for line in lines:
        for span in line.spans:
            text = span.text.strip()
            if not text:
                continue
            total += len(text)
            if span.is_math:
                math_chars += len(text)
    return math_chars / total if total else 0.0

def _has_stacked_math(lines: list[LineInfo]) -> bool:
    """Whether there is a formula structure in the line that "plain text backfill cannot reproduce".

    Superscripts, subscripts, fractions, radicals, and sums are typed in small font sizes and baseline offsets; after erasing Redaction, rewriting them in normal characters will
    Collapse into a sequence of characters with the same baseline, and the semantics of the formula are lost. Only inline variables that change font or italics (`f(x)`,
    `n = 10`) If there is no such structure, translate as usual, otherwise the entire paper will be largely returned to the original text.

    The criterion for superscript and subscript requires that the proportion of "lines with subscripts" exceeds the line (`SUBSCRIPT_LINE_RATIO`): an accidental occurrence in a prose paragraph
    `T_total` is not enough to indicate that the whole block is formula typesetting. Actual measurement of the entire paragraph of `Deployment metrics.` on page 4 of a submission
    (8 lines, 709 characters) Because of this subscript, it was judged as a formula block and the entire paragraph was left in English - the subscript was flattened just for typesetting
    Small flaws in the text, and the entire paragraph not being translated are functional losses. Fraction/sum limit (`STACKED_HEIGHT_RATIO`) is still the same as the strong sign
    Triggered everywhere: they can't afford to lose a single character.
    """
    script_lines = 0
    for line in lines:
        heights = sorted(span.bbox[3] - span.bbox[1] for span in line.spans)
        median_height = heights[len(heights) // 2] if heights else 0.0
        ordered = sorted(line.spans, key=lambda s: s.bbox[0])
        hugging = False
        for index, span in enumerate(ordered):
            # Strong symbols count only when paired with alphanumeric text. An isolated
            # operator or table sign is preserved by its placeholder and should not
            # force the whole paragraph back to the source.
            if span.is_math and has_strong_math_symbol(span.text):
                if any(ch.isalnum() for ch in span.text):
                    return True
            if line.size > 0 and span.size < SUBSCRIPT_SIZE_RATIO * line.size:
                if _hugs_body_span(ordered, index, line.size):
                    hugging = True
            if span.is_math and median_height > 0:
                if span.bbox[3] - span.bbox[1] > STACKED_HEIGHT_RATIO * median_height:
                    return True
        if hugging:
            script_lines += 1
    return bool(lines) and script_lines >= SUBSCRIPT_LINE_RATIO * len(lines)

def _is_all_math(lines: list[LineInfo]) -> bool:
    """Whether the paragraph is **clear** except for white space is a mathematical span - the entire block is a formula.

    The masked text of such a block consists only of a concatenated string of placeholders (`[MATH_12][MATH_13] [MATH_14][MATH_13]`), with no
    Half of the natural language words can be translated. Measured figure-heavy `i=0 j=0` on page 3: It escapes `math-dominant`
    —— `math_char_ratio('i=0 j=0')` = 0.3333 < 0.35, only two `=` —— Escaped `inline-math` again
    ——No superscripts or subscripts and no strong symbols. After being sent for translation, the backfill cannot be queued, and `rewrite_pdf` is discarded in its entirety, so it has no translation.
    Writable and recorded as "untranslated blocks", `untranslated_ratio` counts 4 more blocks in vain. It is only right to keep the original text in its entirety.
    """
    seen = False
    for line in lines:
        for span in line.spans:
            if not span.text.strip():
                continue
            if not span.is_math:
                return False
            seen = True
    return seen

def _is_formula_only(lines: list[LineInfo]) -> bool:
    """There is nothing in the non-mathematical span but formula residue - the whole block is a formula, or fragments of a formula.

    `_is_all_math` requires **every** span to be a mathematical span, missing the operators and characters that are listed as ordinary characters in the formula
    Number: `=`, `(`, `)`, `, (6)` of `xˆ=V(Mx), (6)` are not mathematical spans, so the whole block is sent to the translation chain as usual.
    This type of block does not have half a translatable word, so the model can only return it as is, backfilling but still rearranging the residue according to placeholders - the numbering is separated.
    Right-aligned, `ˆ` falls back to the baseline `^`, and the Chinese text below overlaps with the original text (actual measurement FlowSE page 3 `(3)`–`(6)` four numbers
    All formulas are like this). The approach of upstream PDFMathTranslate is to not translate pure formula paragraphs (`re.match(r"^\\{v\\d+\\}$", s)`),
    The criterion is moved forward here, the block is classified from "untranslated" to "keep as original text", and `untranslated_ratio` is no longer hindered by it.

    The only difference with `_is_all_math` is "whether the residue counts": `i=0 j=0` both hit; `xˆ=V(Mx), (6)` only
    This hit. Requires at least one mathematical span - a lump of total residue is not a formula, it is noise.
    """
    seen_math = False
    residue: list[str] = []
    for line in lines:
        for span in line.spans:
            text = span.text.strip()
            if not text:
                continue
            if span.is_math:
                seen_math = True
            else:
                residue.append(text)
    return seen_math and is_formula_residue("".join(residue))

def _split_formula_and_prose_lines(lines: list[LineInfo], settings: Settings) -> list[list[LineInfo]]:
    """Only separate the complete formula lines and complete English description lines that were mistakenly merged; do not separate the rows for mixing.

    The true span of a formula glyph may exceed the normalized line box, and the gap must be checked against the actual font box. Mixed lines, source code,
    Including mathematical span instructions, any adjacent rows are returned as they are, allowing the original block-level protection to continue to take effect.
    """
    if len(lines) < 2 or _looks_like_latex_source(_join_paragraph_text(lines)):
        return [lines]
    if not (math_char_ratio(_join_paragraph_text(lines)) >= settings.math_dominant_ratio or
            (_has_stacked_math(lines) and _math_span_share(lines) >= settings.math_dominant_ratio)):
        return [lines]
    kinds: list[str] = []
    for line in lines:
        if _is_formula_only([line]):
            kinds.append("formula")
        elif (not any(s.is_math for s in line.spans)
              and len(re.findall(r"\b[A-Za-z]{2,}\b", line.text)) >= 3
              and not _looks_like_latex_source(line.text)):
            kinds.append("prose")
        else:
            return [lines]
    if len(set(kinds)) != 2:
        return [lines]
    for prev, current, prev_kind, current_kind in zip(lines, lines[1:], kinds, kinds[1:]):
        if prev_kind == current_kind:
            continue
        previous_bottom = max(s.bbox[3] for s in prev.spans)
        current_top = min(s.bbox[1] for s in current.spans)
        if current_top - previous_bottom < 2 * FORMULA_PAD:
            return [lines]
    groups: list[list[LineInfo]] = []
    previous_kind = ""
    for line, kind in zip(lines, kinds):
        if not groups or kind != previous_kind:
            groups.append([line])
        else:
            groups[-1].append(line)
        previous_kind = kind
    return groups

def _is_rotated_block(lines: list[LineInfo]) -> bool:
    """The entire block is text rotated 90° - the entire block will be skipped and the original text will remain in place.

    Horizontal layout reconstruction has no say in the vertical extent of this type of text (`_line_v_extent` only recognizes "the font height is commensurate with the font size"
    span), the measured single-column arXiv sidebar imprint on page 0 is a 20pt, 341pt high rotated span, with rows
    Clamp it to `LINE_BAND_SIZE_RATIO × 20 = 26pt` high, block bbox so only 26×26pt is left. Backfill, click here to take it
    Erase the original text, and only erase the 341pt mark in the middle section (remaining `arXiv:1706.03762v`), and then press 26pt to widen the Chinese text.
    Both the right edge and the bottom edge go beyond the original frame - this is the `overflow` in auditing. 8/8 articles in the entire corpus have this mark (plus
    Rotated axis labels), the geometry is completely isomorphic, only the two places where the overflow was large enough to be caught alerted the police.

    Criteria do not look at textual content (`holdout-bert` on page 15 of `MNLI Dev Accuracy` also rotates, but not arXiv
    imprint), only requires that every non-white span within the block comes from a rotated line - vertical writing mode (`wmode`) in `_page_spans`
    has been eliminated, so the rotation here is only "the entire string is rotated 90°". Asking for "all" instead of "majority": Horizontal
    Squeezing into the same block as rotation is a grouping exception. For that kind of block, it is better to follow the original process as usual than to apply one-size-fits-all here.
    """
    seen = False
    for line in lines:
        for span in line.spans:
            if not span.text.strip():
                continue
            if not span.rotated:
                return False
            seen = True
    return seen

def _is_data_row(text: str) -> bool:
    """Whether it is a table data row of "model name + a string of indicators", there is no translatable natural language.

    Typical forms: `SubspaceAD CVPR’26 0.979 0.975 0.936…`, `MambaAD 256→256 MoEAD 224→224`.
    This type of line has no sentences, and there are only two results when handed to the model: return it as it is (QA records it as "residual English"), or copy the wrong number.
    It is safer to keep the original text directly and save tokens.

    The criterion is "at least 4 tokens containing numbers, and the proportion is not less than 0.4" + "all lowercase words are zero". Block the front half
    Numbered chapter headings like `1 INTRODUCTION`, `4.1 MULTI-CLASS UNIFIED DETECTION` - they are also
    There are no lowercase words, but the numbers are nowhere near as dense; the second half blocks an all-caps title like `RELATED WORK`.
    """
    tokens = text.split()
    numbered = sum(1 for token in tokens if any(ch.isdigit() for ch in token))
    if numbered < DATA_ROW_MIN_NUMBERS or numbered < DATA_ROW_MIN_NUMBER_RATIO * len(tokens):
        return False
    # The rows with URL/email are not data rows, but real content such as "title + link + date":
    # `Google 2026 Gemma 4 Hackathon (https://…) 05/2026 – 07/2026` has 4 tokens with numbers,
    # If there is no whole word in all lowercase, it will be judged as a data line and the whole line will be left in English (there is one in the actual test resume). Such lines should be translated as usual.
    if URL_RE.search(text) or EMAIL_RE.search(text):
        return False
    # Only recognize words with "the whole word is in lowercase letters": `256→none` with numbers, `AnomalyMoE` with uppercase letters, are not counted.
    return not any(len(token) > 1 and all(ch.islower() for ch in token) for token in tokens)

def _looks_like_latex_source(text: str) -> bool:
    """The entire block is the LaTeX source code/prompt word list, not the formatted text.

    The extraction result may be the actual printed source code, or the ActualText of the PDF replaces the visible glyphs with the source code.
    When the latter category cannot be safely identified, the original text is retained according to the source code; see also the visible glyph restoration of simple English equations
    `_recover_visible_text_equations`.
    """
    commands = len(_LATEX_COMMAND_RE.findall(text))
    if commands >= 2:
        return True
    stripped = text.strip()
    if not stripped:
        return False
    # Formula fragments: text that starts with a backslash or curly braces and does not form a sentence.
    return stripped[0] in ("\\", "{") and " " not in stripped

def _is_native_cjk(text: str) -> bool:
    """Whether the "original text is Simplified Chinese" block: the "English to Chinese" prompt word should no longer be sent.

    The system prompt word assumes that the input is an English paper fragment. Take the Chinese original (such as the Chinese export of text conversion) and feed it into the model.
    Either refuse - "Please provide fragments of English papers that need to be translated" - this sentence will be backfilled on the page as a translation - or put
    Chinese back-translation into English (`Collaboration mechanism of the Vite frontend` → `Collaboration mechanism of the Vite frontend`).
    Both results are bad, and the latter one will also be included in the "residual English" of quality inspection. Such block tags `native` are left as is, unlike
    `data-row` / `reference` is the same way.

    The criterion only looks at the character composition: the number of CJK words accounts for more than half of "CJK + Latin letters", and the number of CJK words is not less than the lower limit. Tried it
    Adding a "Latin word without any whole word" will distribute the plug-in tool for the Cordis microkernel of `)...`
    `SQLite caching mechanism based on content addressing` This kind of "Chinese words with English terms" blocks missed 92 (accounting for all hits)
    two-thirds), so don’t add it. On the contrary, a few Chinese characters in the English block cannot support half of the text and will not be misjudged.
    """
    cjk = len(CJK_RE.findall(text))
    if cjk < NATIVE_CJK_MIN_CHARS:
        return False
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return cjk >= NATIVE_CJK_MIN_RATIO * (cjk + latin)

def _skip_reason(
    block: Block,
    figure_rects: list[fitz.Rect],
    table_rects: list[fitz.Rect],
    settings: Settings,
    stacked_math: bool = False,
    math_span_share: float = 1.0,
    all_math: bool = False,
    formula_only: bool = False,
    figure_text_max_size: float = 0.0,
    rotated: bool = False,
) -> str:
    """The block level skips the criterion and returns an empty string to indicate normal translation.

    The order is the priority: figure title, table title (`Figure 1:` This type of explanatory text, like the accompanying figure, belongs to the illustration part of the manuscript, and together
    Keep the original text) → Content (values, links, data rows, original text in Chinese, formulas) → Layout ownership (table area, picture area) →
    Get the bottom of it (rotated text, pure noise).
    """
    text = block.raw_text
    if block.kind == "caption":
        return "caption"
    if len(text) < settings.min_block_chars:
        return "too-short"
    if _looks_like_latex_source(text):
        return "latex-source"
    if NUMERIC_ONLY_RE.match(text):
        return "numeric"
    if _link_ratio(text) > 0.5:
        return "link"
    if _is_data_row(text):
        return "data-row"
    if _is_native_cjk(text):
        return "native"
    if math_char_ratio(text) >= settings.math_dominant_ratio:
        return "math-dominant"
    # `stacked_math` only means "there is a formula structure in the block that cannot be reproduced by plain text backfilling", which does not mean "the whole block is a formula".
    # Each line of the prose paragraph that defines the symbol mentions `D^{SFT}_{train}`. Symbols with subscripts such as this will still ignite `stacked_math`:
    # Actual measurement a3 Page 4 `Formally, each failure case in MAAD…` (777 characters, 7 lines) and
    # `For failure cases with anomalous prompts…` (658 characters, 7 lines) therefore the entire paragraph remains in English,
    # And the six blocks in the same article that are really formulas only have one line. Therefore: the single-line blocks are retained according to the formula (the fragments of the formula that are cut in the narrow column,
    #Formula lines are of this type), multi-line blocks look at the proportion of math span characters - the proportion is less than `math_dominant_ratio`
    # is a prose paragraph, translated as usual. The inline formula itself has placeholders + `math_rects` wrapping (see `rewrite_pdf`)
    # Keep the original text vector without skipping the entire block.
    if stacked_math and settings.protect_inline_math:
        if block.line_count <= 1 or math_span_share >= settings.math_dominant_ratio:
            return "inline-math"
    # Block formulas (see `_is_all_math` / `_is_formula_only`) are placed after `math-dominant`/`inline-math`:
    # The two blocks that can hit keep the original skip reasons, this one only includes the blocks that they missed "do not even have a word".
    # Two criteria belong to the same `all-math`: for downstream (`label.py` belongs to `formula`, QA statistics, front-end display)
    # "The whole piece is a formula" is the same thing. The only difference is whether the residue counts or not. There is no need to add a reason name.
    if all_math or formula_only:
        return "all-math"
    if not settings.translate_tables and table_rects:
        rect = fitz.Rect(block.bbox)
        for table_rect in table_rects:
            inter = rect & table_rect
            if inter.get_area() > 0.5 * max(rect.get_area(), 1e-6):
                return "table"
    # The picture area will not be translated: the blocks here are the text in the picture (the architecture diagram annotation, framed pseudocode) with "the font size is the same as the main text" -
    # The part with small font size has been removed from the span by `_strip_figure_text`, and it cannot stop anything that can get here.
    # The criterion is pure geometry, regardless of font size: leaving the original text together with the "text enclosed by a large border" is a known cost of this trade-off, and the opposite is true
    # If released according to font size, the architecture diagram annotation will be translated into Chinese and then pressed back onto the diagram, and the product will be unavailable directly.
    if figure_rects and _covered_by_any(fitz.Rect(block.bbox), figure_rects):
        return "figure"
    # The small font labels on the outer edge of the frame (`output size: 224` and the like) are close to the frame but do not overlap with it, and are out of reach for span-level elimination.
    # will be sent for translation: Chinese is longer than English, it overflows the small box when backfilled, and the numbers in the block are also lost in the rearrangement. Here is a block-level criterion——
    # If the font size does not exceed the upper limit of the text in the figure and is only separated from a certain figure area rectangle by `FIGURE_LABEL_GAP`, the text in the figure will also be calculated.
    # Font size is a must: tables with small fonts at the same level as the main text will not be affected. Only those marked in the figure that are one size smaller than the main text will be included.
    if figure_rects and block.font_size <= figure_text_max_size:
        rect = fitz.Rect(block.bbox)
        if any(_rects_touch(rect, figure, FIGURE_LABEL_GAP) for figure in figure_rects):
            return "figure"
    # Rotate the entire block of text 90° (see `_is_rotated_block`): backfill can only be horizontal, falling into the line and clipping to a font size
    # A high bbox will inevitably overflow, and the original text cannot be wiped clean. It is placed after the table area/figure area to allow the rotation labels in the table and figures to
    # Keep the original `table` / `figure` reasons, and the downstream classification and auditing standards will not be affected.
    if rotated:
        return "rotated"
    # Bottom line: The entire block except for whitespace contains only control characters/private areas (see `is_noise_text`) - no translatable content, and no
    # The layout ownership can be judged, and the original text should be kept as a whole. Put it at the end and let the previous criteria claim their own blocks first.
    if is_noise_text(text):
        return "noise"
    return ""

def _append_ocr_uncertain_blocks(page_layout: PageLayout, page: fitz.Page, spans: list[SpanInfo]) -> None:
    """Low confidence recognition does not participate in segmentation and translation, but the original page coordinates are retained for positioning and backfill protection."""
    next_index = max((block.index for block in page_layout.blocks), default=-1) + 1
    for span in spans:
        block_id = f"{page_layout.page}:{next_index}"
        bbox = _to_pdf_bbox(page, span.bbox)
        page_layout.blocks.append(Block(
            block_id=block_id, page=page_layout.page, index=next_index, bbox=bbox,
            raw_text=span.text, masked_text=span.text, font_size=span.size, color=span.color,
            align="left", kind="paragraph", line_count=1, skip_translate=True,
            skip_reason="ocr-low-confidence", protected_rects=[bbox],
        ))
        next_index += 1


def extract_layout(
    pdf_path: str | Path,
    settings: Settings,
    ctx: DocumentContext | None = None,
    doc_id: str | None = None,
) -> tuple[DocumentLayout, DocumentContext]:
    """Geometry extraction: Returns the document layout structure and the mask context specific to the document."""
    pdf_path = Path(pdf_path)
    context = ctx or DocumentContext(doc_id=doc_id or pdf_path.stem)

    pages: list[PageLayout] = []
    with fitz.open(str(pdf_path)) as doc:
        for page_index, page in enumerate(doc):
            raw_spans, ocr_required, ocr_applied = _page_spans_or_ocr(page, settings)
            figure_rects = _figure_rects(page)
            if ocr_applied:
                # The whole page of the scanned page is a bitmap (or a bunch of turning paths): removing the text in the picture will remove the whole page just recognized
                # The text is blank, and the table area detection can only be guessed on the picture, and both are skipped.
                figure_rects = []
            uncertain_spans = [span for span in raw_spans if span.ocr_uncertain] if ocr_applied else []
            clear_spans = [span for span in raw_spans if not span.ocr_uncertain]
            spans = _strip_margin_line_numbers(_strip_figure_text(clear_spans, figure_rects))
            if not ocr_applied and getattr(fitz, "TEXT_IGNORE_ACTUALTEXT", 0) and any("\\" in s.text for s in spans):
                visible = _strip_margin_line_numbers(
                    _strip_figure_text(_page_spans(page, visible_text=True), figure_rects)
                )
                spans = _recover_visible_text_equations(
                    spans, visible, [rect for rect, _ in _graphics_rects(page)]
                )
            figure_text_max_size = FIGURE_TEXT_SIZE_RATIO * _dominant_size(raw_spans)
            # Both the page size and bbox take the unrotated CropBox frame: `page.rect` will change the width and height with /Rotate.
            # Different frames from the extracted bbox, mixing them will make the coordinates of the rotating page contradictory.
            cropbox = page.cropbox
            page_layout = PageLayout(
                page=page_index,
                width=cropbox.width,
                height=cropbox.height,
                rotation=int(page.rotation),
                ocr_required=ocr_required,
                ocr_applied=ocr_applied,
            )
            if not spans:
                _append_ocr_uncertain_blocks(page_layout, page, uncertain_spans)
                pages.append(page_layout)
                continue

            table_rects = (
                [] if ocr_applied else _table_rects(page, figure_rects, raw_spans, figure_text_max_size)
            )
            # Figure area determination should exclude graphics in the table area: the table frame and table header shading are all large rectangles, and the table is mixed into the image area collection
            # The cell will be judged as "text in the picture", and the `translate_tables` switch will be disabled.
            figure_skip_rects = _figure_skip_rects(figure_rects, table_rects)
            # Only look at the text outside the table area and picture area when dividing columns: the column separation gaps of full-width tables and the panel gaps of multi-panel diagrams are all through
            # If the empty band on the page is mistakenly used as the empty band between columns, the single-column page will be cut into multiple columns, and the double-column page will be cut into four columns.
            column_skip_rects = figure_skip_rects + table_rects
            lines_all: list[LineInfo] = []
            column_blocks: list[tuple[float, float, list[LineInfo]]] = []
            for col_x0, col_x1, col_spans in _page_columns(spans, column_skip_rects):
                column_lines = [
                    _make_line(line_spans, settings, None)
                    for line_spans in _group_lines(col_spans)
                ]
                if not column_lines:
                    continue
                column_blocks.append((col_x0, col_x1, column_lines))
                lines_all.extend(column_lines)

            body_size = _body_size(lines_all)

            # Reading order = band order → column order → row order; first aggregate paragraphs according to the original text to determine the skip strategy, and then generate mask text for the blocks that need to be translated
            for col_x0, col_x1, column_lines in column_blocks:
                paragraphs = _assemble_paragraphs(column_lines, body_size, settings)
                if not ocr_applied:
                    paragraphs = [part for para in paragraphs for part in _split_formula_and_prose_lines(para, settings)]
                for para in paragraphs:
                    index = len(page_layout.blocks)
                    block_id = f"{page_index}:{index}"
                    bbox = (
                        min(ln.x0 for ln in para),
                        min(ln.y0 for ln in para),
                        max(ln.x1 for ln in para),
                        max(ln.y1 for ln in para),
                    )
                    raw_text = _join_paragraph_text(para)
                    block = Block(
                        block_id=block_id,
                        page=page_index,
                        index=index,
                        bbox=bbox,
                        raw_text=raw_text,
                        masked_text="",
                        font_size=max(ln.size for ln in para),
                        color=para[0].color,
                        align=_align(para, col_x0, col_x1),
                        kind=_block_kind(para, body_size, raw_text),
                        line_count=len(para),
                        skip_translate=False,
                        skip_reason="",
                    )
                    reason = _skip_reason(
                        block,
                        figure_skip_rects,
                        table_rects,
                        settings,
                        _has_stacked_math(para),
                        _math_span_share(para),
                        _is_all_math(para),
                        _is_formula_only(para),
                        figure_text_max_size,
                        _is_rotated_block(para),
                    )
                    if reason:
                        block.skip_translate = True
                        block.skip_reason = reason
                        block.masked_text = raw_text
                        if reason in {"inline-math", "math-dominant", "all-math", "latex-source"}:
                            block.protected_rects = [
                                _to_pdf_bbox(page, span.bbox) for line in para for span in line.spans
                            ]
                    else:
                        masked_para = [_make_line(ln.spans, settings, context) for ln in para]
                        block.masked_text = mask_text(_join_paragraph_text(masked_para), context.registry)
                        # The mask has already registered these mathematical spans in reading order. If you register again here, you will definitely get the same span.
                        # Placeholder (the same value in the registry is removed), so "placeholder → original bbox" can be accurately matched.
                        for line in masked_para:
                            for span in line.spans:
                                value = _normalize(span.text) if span.is_math else ""
                                if not value:
                                    continue
                                placeholder = context.registry.register(MATH_KIND, value)
                                block.math_rects.setdefault(placeholder, []).append(
                                    _to_pdf_bbox(page, span.bbox)
                                )
                    # Skipping the judgment requires comparing the PyMuPDF page frame with the table rectangle, so the frame is changed after the judgment.
                    block.bbox = _to_pdf_bbox(page, block.bbox)
                    page_layout.blocks.append(block)
            _append_ocr_uncertain_blocks(page_layout, page, uncertain_spans)
            _merge_ocr_paragraphs(page_layout)
            _skip_ocr_figure_labels(page_layout)
            _absorb_formula_fragments(page_layout)
            pages.append(page_layout)

    _apply_header_footer_skip(pages, settings)
    _apply_reference_skip(pages, settings)

    stats: dict[str, object] = Counter(
        block.skip_reason or "translatable" for page in pages for block in page.blocks
    )
    ocr_pages = [page.page for page in pages if page.ocr_required]
    ocr_done = [page.page for page in pages if page.ocr_applied]
    layout = DocumentLayout(
        doc_id=context.doc_id,
        pdf_path=str(pdf_path),
        page_count=len(pages),
        pages=pages,
        placeholders=context.registry.entries(),
        stats={
            "pages": len(pages),
            "blocks": sum(len(page.blocks) for page in pages),
            "translatable": sum(1 for p in pages for b in p.blocks if b.translatable),
            "skipped": dict(stats),
            "registry": context.registry.counts(),
            "ocr_required_pages": ocr_pages,
            "ocr_pages": ocr_done,
            "ocr_uncertain_blocks": [b.block_id for p in pages for b in p.blocks
                                     if b.skip_reason == "ocr-low-confidence"],
            # Quality tier: Calculated from the above two lists (see `layout_tier`). Dropping into stats is to let the drop product
            # To self-certify "How was this PDF extracted?", still press `layout_tier(stats)` on the gateway side to calculate.
            # In this way, the lack of this key in the old cache will not be regarded as an exception.
            "tier": layout_tier({"ocr_required_pages": ocr_pages, "ocr_pages": ocr_done}),
            # Note down the OCR configuration used for this extraction to facilitate troubleshooting;
            "ocr_engine": settings.ocr_engine,
            "ocr_margin_mask": settings.ocr_margin_mask,
            # When reading back after placing the disk, judge whether it can be reused according to the fingerprint (see `layout_stale_reason`): algorithm version, original content,
            # Any change in OCR configuration, chart/formula/reference strategy will render the old layout invalid.
            "extract_algorithm_version": EXTRACT_ALGORITHM_VERSION,
            "extract_fingerprint": extract_fingerprint(pdf_path, settings),
        },
    )
    return layout, context

def _body_size(lines: list[LineInfo]) -> float:
    weighted: Counter[float] = Counter()
    for line in lines:
        weighted[round(line.size * 2) / 2] += max(len(line.text), 1)
    if not weighted:
        return 10.0
    return weighted.most_common(1)[0][0]

def _join_paragraph_text(lines: list[LineInfo]) -> str:
    """Cross-line splicing: Hyphen segmentation restoration, no spaces between CJK, and spaces for the rest."""
    out = ""
    for line in lines:
        text = line.text.strip()
        if not text:
            continue
        if not out:
            out = text
            continue
        if out.endswith("-") and text[:1].islower():
            out = out[:-1] + text
        elif CJK_RE.match(out[-1]) and CJK_RE.match(text[0]):
            out += text
        else:
            out += " " + text
    return _normalize(out)

def _rect_overlap_ratio(inner, outer) -> float:
    """inner is the ratio of the area covered by outer to its own area."""
    inner_rect = fitz.Rect(inner)
    own = abs(inner_rect.get_area())
    if own <= 0:
        return 0.0
    return abs((inner_rect & fitz.Rect(outer)).get_area()) / own

def _vertical_gap(a, b) -> float:
    """The vertical gap between two bboxes; if there is overlap, 0 is returned."""
    if b[1] > a[3]:
        return b[1] - a[3]
    if a[1] > b[3]:
        return a[1] - b[3]
    return 0.0

def _touches_any_zone(
    bbox: tuple[float, float, float, float],
    zones: list[tuple[float, float, float, float]],
) -> bool:
    for x0, y0, x1, y1 in zones:
        if min(bbox[2], x1) > max(bbox[0], x0) and min(bbox[3], y1) > max(bbox[1], y0):
            return True
    return False


def _merge_ocr_paragraphs(page: PageLayout) -> None:
    """Merge the broken lines cut out by OCR back into paragraphs.

    The span of OCR is a line-level frame, and `_assemble_paragraphs` is segmented according to font size/indentation/short lines; the font size of each line of the scan page is
    It is estimated that there is jitter, and the result often becomes "one line and one block". If you translate line by line and then fill in line boxes, the sentences will be cut off and the line width will be reduced to
    Half column. Here, translatable paragraphs that are adjacent above and below, aligned horizontally, and spaced less than one line apart are merged in columns; the block number follows the first block,
    The merged block is removed from the page.
    """
    if not page.ocr_applied or len(page.blocks) < 2:
        return
    width = max(page.width, 1.0)

    def column_of(block: Block) -> int:
        if block.bbox[2] - block.bbox[0] > 0.55 * width:
            return -1  #Title/author and other full width blocks
        center = (block.bbox[0] + block.bbox[2]) / 2
        return 0 if center < width / 2 else 1

    groups: dict[int, list[Block]] = {}
    for block in page.blocks:
        groups.setdefault(column_of(block), []).append(block)
    figure_zones = _ocr_figure_zones(page)

    merged: list[Block] = []
    for key in sorted(groups):
        # PDF coordinate y upward: y decreases from top to bottom.
        items = sorted(groups[key], key=lambda block: -block.bbox[3])
        output: list[Block] = []
        for block in items:
            previous = output[-1] if output else None
            if (
                previous is not None
                and previous.translatable
                and block.translatable
                and not previous.skip_reason
                and not block.skip_reason
                and previous.kind == "paragraph"
                and block.kind == "paragraph"
                and not _touches_any_zone(previous.bbox, figure_zones)
                and not _touches_any_zone(block.bbox, figure_zones)
            ):
                gap = previous.bbox[1] - block.bbox[3]
                overlap = min(previous.bbox[2], block.bbox[2]) - max(
                    previous.bbox[0], block.bbox[0]
                )
                narrowest = min(
                    previous.bbox[2] - previous.bbox[0],
                    block.bbox[2] - block.bbox[0],
                )
                font = max(previous.font_size, block.font_size, 8.0)
                merged_height = max(previous.bbox[3], block.bbox[3]) - min(
                    previous.bbox[1], block.bbox[1]
                )
                merged_chars = len(previous.raw_text) + len(block.raw_text) + 1
                left_aligned = abs(previous.bbox[0] - block.bbox[0]) <= 1.2 * font
                right_aligned = abs(previous.bbox[2] - block.bbox[2]) <= 2.5 * font
                if (
                    -2.0 <= gap <= 1.1 * font
                    and overlap >= 0.5 * max(narrowest, 1.0)
                    and left_aligned
                    and right_aligned
                    and merged_height <= 0.55 * page.height
                    and merged_chars <= 2200
                ):
                    previous.bbox = (
                        min(previous.bbox[0], block.bbox[0]),
                        min(previous.bbox[1], block.bbox[1]),
                        max(previous.bbox[2], block.bbox[2]),
                        max(previous.bbox[3], block.bbox[3]),
                    )
                    previous.raw_text = f"{previous.raw_text} {block.raw_text}".strip()
                    previous.masked_text = (
                        f"{previous.masked_text} {block.masked_text}".strip()
                    )
                    previous.line_count += block.line_count
                    previous.font_size = max(previous.font_size, block.font_size)
                    previous.math_rects.update(block.math_rects)
                    continue
            output.append(block)
        merged.extend(output)
    page.blocks = merged


def _skip_ocr_figure_labels(page: PageLayout) -> None:
    """The text in the figure on the scanned page: Do not send the coordinate axis/legend above the figure title for translation.

    There is no drawings area available when scanning the whole page. `_figure_rects` will treat the whole page as a drawing and cannot be reused directly.
    The short block near the figure title may also be text: the complete sentence is retained as a translatable block; its backfilling still needs to bypass the suspected figure area.
    """
    if not page.ocr_applied:
        return
    captions = [block for block in page.blocks if block.skip_reason == "caption"]
    if not captions:
        return
    zones = _ocr_figure_zones(page)
    for block in page.blocks:
        if not block.translatable or block.kind not in {"paragraph", "heading"}:
            continue
        if block.line_count > 3 or len(block.raw_text) > 120:
            continue
        # When recognizing a complete sentence, it cannot be used as a legend just by being close to the picture title. The picture area is still protected by the backfill stage,
        # So even if this sentence is indeed in the picture, it will not be covered by whitewash.
        words = re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)?", block.raw_text)
        if (len(words) >= 7 or len(CJK_RE.findall(block.raw_text)) >= 8
                or (len(words) >= 4 and re.search(r"[.!?。！？][\"'’”）)]*\s*$", block.raw_text))):
            continue
        block_width = block.bbox[2] - block.bbox[0]
        for caption, zone in zip(captions, zones):
            overlap = min(block.bbox[2], caption.bbox[2]) - max(
                block.bbox[0], caption.bbox[0]
            )
            caption_width = max(caption.bbox[2] - caption.bbox[0], 1.0)
            center_x = (block.bbox[0] + block.bbox[2]) / 2
            center_y = (block.bbox[1] + block.bbox[3]) / 2
            inside_zone = zone[0] <= center_x <= zone[2] and zone[1] <= center_y <= zone[3]
            if (
                inside_zone
                and overlap >= 0.5 * max(block_width, 1.0)
                and block_width <= 1.1 * caption_width
            ):
                block.skip_translate = True
                block.skip_reason = "figure"
                block.masked_text = block.raw_text
                break


def _absorb_formula_fragments(page: PageLayout) -> int:
    """Merge the cut fragments of the same formula back into the formula block (labeled `formula-fragment`, keep the original text).

    Actual measurement 7001 Page 8: `\\hat{A}\\frac{...}` This line is cut into two pieces by ActualText - the main block is judged
    `latex-source`, the remaining `}_ i = _i-` is a translatable block, which is translated into the same string of characters and written back, and the erasure rectangle is just right
    Covering the denominator of the formula `σ_R+ε`, the product becomes `1_i - 1_i`; the other piece `hca` is translated as "liver cancer", covering the sum
    The symbol is at the subscript `i=1`. There is nothing wrong with the formula itself, it is written in fragments.

    The criteria only recognize geometry: obvious overlap with any formula block on this page (≥20% of its own area), or "narrow, short, upper and lower edges"
    Small fragments. Normal body paragraphs do not satisfy both of these conditions.
    """
    zones = [block for block in page.blocks if block.skip_reason in FORMULA_BLOCK_REASONS]
    if not zones:
        return 0
    page_width = max(page.width, 1.0)
    absorbed = 0
    for block in page.blocks:
        if block.skip_translate:
            continue
        text = block.raw_text.strip()
        if not text:
            continue
        overlap = max((_rect_overlap_ratio(block.bbox, zone.bbox) for zone in zones), default=0.0)
        # Overlap itself is not enough to determine fragmentation: text paragraphs will also intersect with the block boxes of superscript and subscript formulas (actual measurement math-heavy
        # `4:2` is a whole sentence of prose with a formula). One more thing: the text is very short, or it is dominated by formula characters.
        fragment_like = len(text) <= 40 or math_char_ratio(text) >= 0.2
        width = block.bbox[2] - block.bbox[0]
        short = len(text) <= 12
        glued = width <= 0.25 * page_width and short and any(
            _vertical_gap(block.bbox, zone.bbox) <= 6.0
            and min(block.bbox[2], zone.bbox[2]) > max(block.bbox[0], zone.bbox[0])
            for zone in zones
        )
        if not ((overlap >= 0.2 and fragment_like) or glued):
            continue
        block.skip_translate = True
        block.skip_reason = FORMULA_FRAGMENT_REASON
        block.masked_text = block.raw_text
        # The fragmented area also enters the full page protection area, otherwise adjacent block erasure will still eat the formula glyphs.
        block.protected_rects = [block.bbox]
        absorbed += 1
    return absorbed

def _apply_header_footer_skip(pages: list[PageLayout], settings: Settings) -> None:
    """Headers and footers are not translated.

    The conference name/journal name/page number are not the content of the paper, and translating it into Chinese will only break the format convention (it is even more wrong if the page number is translated).

    The criteria are "falling within the upper and lower margins"** and** "repeat across pages", both of which are indispensable, and neither template is recognized:

    - Only looking at the geometric position, text blocks at the top or bottom of PDFs with small margins will be accidentally damaged;
    - Only look at repetitions. Repeated sentence patterns that appear in pairs in the text (each section starts with the same sentence) will be accidentally missed.

    Before cross-page comparison, erase the numbers into `#`: the page number increases page by page (`1`→`17`), and the chapter name has a serial number (`Chapter 3`).
    If you don't erase it, you will never be able to make "repetitions". The header and footer must appear on at least two pages - this also blocks the one-page
    Conference name block (such as `Anonymous authors` on the home page, which is not originally in the sideband).

    The call point is before `_apply_reference_skip`: Each page in the reference area also has a header, which is first marked
    `header-footer` is closer to reality than having them concatenated by `reference`.
    """
    if not settings.skip_header_footer:
        return
    candidates: list[tuple[Block, str]] = []
    seen: Counter[str] = Counter()
    for page in pages:
        band = page.height * HEADER_FOOTER_BAND_RATIO
        for block in page.blocks:
            if not block.translatable:
                continue
            y0, y1 = block.bbox[1], block.bbox[3]
            if y0 < page.height - band and y1 > band:
                continue
            key = _header_footer_key(block.raw_text)
            if not key:
                continue
            seen[key] += 1
            candidates.append((block, key))
    for block, key in candidates:
        if seen[key] < 2:
            continue
        block.skip_translate = True
        block.skip_reason = "header-footer"
        block.masked_text = block.raw_text

def _header_footer_key(text: str) -> str:
    """Cross-page comparison key for header and footer; returning an empty string indicates that this block is not qualified as a header or footer.

    The length threshold only blocks "meaningful letters": pure page number (`12`) After erasing the numbers, nothing is left, so accept it as usual——
    The text number threshold `min_block_chars` only blocks up to two digits, and page numbers above three digits are all blocked by this pocket.
    """
    normalized = _HEADER_FOOTER_DIGITS_RE.sub("#", text).strip().lower()
    letters = re.sub(r"[\W#]+", "", normalized)
    if letters:
        return normalized if len(letters) >= HEADER_FOOTER_MIN_LETTERS else ""
    return normalized if "#" in normalized else ""

def _apply_reference_skip(pages: list[PageLayout], settings: Settings) -> None:
    """The blocks in the reference area are not translated and will be unblocked when the next chapter title is encountered.

    References are often followed by appendices (supplementary materials such as `A PARAMETER COMPOSITION` and `Table 2`), which are also
    Translatable scientific content. Early implementations hit `References` once and mark the remaining blocks of the entire document as references.
    The appendix is retained in English along with the entire header section of each page. Here a chapter title is used as the right border.
    """
    if not settings.skip_references:
        return
    in_references = False
    for page in pages:
        for block in page.blocks:
            stripped = block.raw_text.strip()
            if not in_references:
                if not REFERENCE_HEADING_RE.match(stripped):
                    continue
                in_references = True
            elif block.kind == "heading" and APPENDIX_HEADING_RE.match(stripped):
                in_references = False
                continue
            if block.translatable:
                block.skip_translate = True
                block.skip_reason = "reference"
                block.masked_text = block.raw_text
