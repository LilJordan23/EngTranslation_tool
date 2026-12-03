"""Erase backfill: typesetting solution, wrapping and writing back to PDF."""

from __future__ import annotations

import re
from pathlib import Path

import fitz

from ..config import Settings
from ..masking import (
    DocumentContext,
)

from .model import (
    Block,
    DocumentLayout,
    FORMULA_BLOCK_REASONS,
    FORMULA_PAD,
    INK_EXTENT_TOLERANCE_RATIO,
    MIN_LINE_HEIGHT_RATIO,
    ROW_CUT_OVERLAP_RATIO,
    RewriteReport,
    WIDEN_MAX_RATIO,
    WIDEN_NEIGHBOUR_PAD,
    _MATH_PLACEHOLDER_RE,
    _inflate_rect,
    _normalize,
    to_mupdf_bbox,
)
from .fonts import (
    MixedFont,
    _cjk_latin_gap,
    _missing_glyphs,
    _split_long_token,
    _strip_symbol_pua,
    _tokenize,
    load_font_pair,
    wrap_text,
)
from .ocr_layout import _ocr_figure_zones

def _block_height(count: int, size: float, ratio: float) -> float:
    """`count` is the actual height of the line of text: one character in the first line, and one line spacing in each subsequent line.

    The last line only takes up the font itself, no longer appending a whole leading. The line size of `_fill_lines`
    (`int((height - size) // pitch) + 1`) Only one `size` is deducted originally, and the two places must be consistent.
    """
    return size + max(count - 1, 0) * size * ratio

def _right_widen_allowance(box: fitz.Rect, others: list[fitz.Rect]) -> float:
    """How much space is left on the right side of the block can be borrowed for typesetting, and the width (≥ 0) that can be added to the original width is returned.

    The block width measures the range of the original text **glyph ink**: when the original English does not fill the entire column, the right side of the block box is originally empty - on a double-column page
    The space between columns and the margin to the right of the right column block all fall within this paragraph. It is normal for the translation to be longer than the original text. The blocks that are missing a few words and cannot fit in the text should be relied on
    Press the line spacing and reduce the font size, and readers can see these two things at a glance; borrowing the space on the right first and rearranging it is the least expensive
    The first file (hjfy's "automatically widening text area" method).

    The amount borrowed is determined by the smaller of the two gates:
    - The nearest left boundary of the adjacent block on the right, which is the same height vertically as the current block (leaving `WIDEN_NEIGHBOUR_PAD`): there is text in the adjacent block,
      There are also tables and illustrations that remain in the original text. As long as they occupy this paragraph x, they cannot be borrowed. Blocks with different heights vertically are irrelevant to each other horizontally.
      Does not participate in the constraints of this block.
    - `WIDEN_MAX_RATIO` of the original block width: There is often nothing on the right side of the right column block. Without this proportional gate, one block can
      All the way to the outer edge of the page, the layout is broken up and the lines are uneven.
    """
    if box.x1 <= box.x0:
        return 0.0
    limit = box.x0 + (box.x1 - box.x0) * (1.0 + WIDEN_MAX_RATIO)
    for other in others:
        if other.y0 >= box.y1 or other.y1 <= box.y0:
            continue
        if other.x0 >= box.x1:
            limit = min(limit, other.x0 - WIDEN_NEIGHBOUR_PAD)
    return max(0.0, limit - box.x1)

def fit_block(
    text: str,
    font: fitz.Font | MixedFont,
    width: float,
    height: float,
    max_size: float,
    min_size: float,
    line_height_ratio: float,
    widen: float = 0.0,
) -> tuple[float, float, list[str], bool]:
    """Format according to the original text size. If it cannot fit, first widen it, then reduce the line spacing, and finally reduce the font size; return (font size, line spacing ratio, line list, whether it still overflows).

    Decreasing the font size by two blocks one by one will cause the text on the same page to appear 10.0 / 9.2 / 9.5. Mixed arrangement: each block is solved separately, and the blocks that cannot be arranged
    The font size will drop by half, making it visually larger and smaller. Font size is the most sensitive indicator of consistency for readers, line spacing is not, so here
    Line spacing is the only adjustment amount: the font size is fixed to the original block font size, and the line spacing is continuously pressed from `line_height_ratio` to
    `MIN_LINE_HEIGHT_RATIO`; only when the lower limit is pressed and still cannot be ranked (Chinese is too many blocks longer than English), the font size will be reduced.

    `widen` is the first slot before the line spacing: the width of the gap available on the right side of the block (specified by the caller
    `_right_widen_allowance` is found). If you can put it down, you shouldn’t change the line spacing and font size. First, borrow the full width. If you still can’t put it down after borrowing it to the full width,
    Then the subsequent gears will be arranged according to the relaxed width, and the compression range will also be one gear smaller. When `widen <= 0`, the entire section is skipped, and the behavior is the same as
    Completely consistent without widening.

    Always use `_block_height` when calculating height. Earlier we used `count * size * ratio`: that is equivalent to leaving a whole portion for the last line
    Line spacing, a single-line block whose bbox height is exactly the font size (this is the case with the first line block of a paragraph in the source PDF) is always judged as "cannot be placed" and is
    Press in half to `height / MIN_LINE_HEIGHT_RATIO` ≈ 0.87 times the original font size. The first line of the same paragraph of text is
    The rest of the lines are smaller - what the reader sees is "the first words of each sentence are smaller."

    Leave a little tolerance when comparing the height: the height of the block bbox is the range of **glyph ink**, and Chinese glyphs are only 0.996 em high.
    A single-line block's bbox height is therefore four thousandths shorter than its font size. What is to be placed is "a line of one font size", and bbox measures
    "Ink", there is such a small difference between the two. If no tolerance is given, the single-line block that is just right will be judged as unable to be placed, and it will be downgraded by one level in vain.
    Font size (10pt blocks dropped to 9.75pt). The tolerance only absorbs this ink gap and does not change the "if it's really not high enough, just reduce the font size".
    """
    ceiling = max(max_size, min_size)
    tolerance = INK_EXTENT_TOLERANCE_RATIO * ceiling
    lines = wrap_text(text, font, ceiling, width)
    count = len(lines)
    if _block_height(count, ceiling, line_height_ratio) <= height + tolerance:
        return ceiling, line_height_ratio, lines, False
    if widen > 0.0:
        wide_lines = wrap_text(text, font, ceiling, width + widen)
        if _block_height(len(wide_lines), ceiling, line_height_ratio) <= height + tolerance:
            return ceiling, line_height_ratio, wide_lines, False
        width, lines, count = width + widen, wide_lines, len(wide_lines)
    floor_ratio = min(line_height_ratio, MIN_LINE_HEIGHT_RATIO)
    if count > 1:
        # Line spacing is the only adjustment amount: find the line spacing ratio that just fits, and the font size does not change.
        allowed = (height - ceiling) / ((count - 1) * ceiling)
        if allowed >= floor_ratio:
            return ceiling, allowed, lines, False
    low, high = min_size, ceiling
    best: tuple[float, list[str]] | None = None
    for _ in range(8):
        middle = (low + high) / 2
        lines = wrap_text(text, font, middle, width)
        if _block_height(len(lines), middle, floor_ratio) <= height + INK_EXTENT_TOLERANCE_RATIO * middle:
            best = (middle, lines)
            low = middle
        else:
            high = middle
        if high - low <= 0.25:
            break
    if best is None:
        lines = wrap_text(text, font, min_size, width)
        return min_size, floor_ratio, lines, True
    return best[0], floor_ratio, best[1], False

def _color_tuple(color: int) -> tuple[float, float, float]:
    return (((color >> 16) & 255) / 255.0, ((color >> 8) & 255) / 255.0, (color & 255) / 255.0)

def _subtract_rects(rect: fitz.Rect, cuts: list[fitz.Rect]) -> list[fitz.Rect]:
    """Remove cuts from rect and return a number of non-overlapping rectangles (possibly empty).

    Erase can only be issued by rectangles, so "retaining formulas" depends on splitting the rectangle into several pieces without formulas.
    """
    pieces = [rect]
    for cut in cuts:
        remaining: list[fitz.Rect] = []
        for piece in pieces:
            ix0, iy0 = max(piece.x0, cut.x0), max(piece.y0, cut.y0)
            ix1, iy1 = min(piece.x1, cut.x1), min(piece.y1, cut.y1)
            if ix0 >= ix1 or iy0 >= iy1:
                remaining.append(piece)
                continue
            if piece.y0 < iy0:
                remaining.append(fitz.Rect(piece.x0, piece.y0, piece.x1, iy0))
            if iy1 < piece.y1:
                remaining.append(fitz.Rect(piece.x0, iy1, piece.x1, piece.y1))
            if piece.x0 < ix0:
                remaining.append(fitz.Rect(piece.x0, iy0, ix0, iy1))
            if ix1 < piece.x1:
                remaining.append(fitz.Rect(ix1, iy0, piece.x1, iy1))
        pieces = remaining
    return [piece for piece in pieces if piece.x1 - piece.x0 > 0.5 and piece.y1 - piece.y0 > 0.5]

def _free_intervals(x0: float, x1: float, cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """[x0, x1] The remaining horizontal interval (left to right) after removing cuts. """
    merged: list[list[float]] = []
    for left, right in sorted((max(x0, a), min(x1, b)) for a, b in cuts):
        if left >= right:
            continue
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    out: list[tuple[float, float]] = []
    cursor = x0
    for left, right in merged:
        if left - cursor > 1.0:
            out.append((cursor, left))
        cursor = max(cursor, right)
    if x1 - cursor > 1.0:
        out.append((cursor, x1))
    return out

def _fill_lines(
    parts: list[str],
    font: fitz.Font | MixedFont,
    size: float,
    x0: float,
    x1: float,
    y_top: float,
    height: float,
    line_height_ratio: float,
    obstacles: list[fitz.Rect],
    floors: list[float] | None = None,
    anchors: list[fitz.Rect | None] | None = None,
) -> tuple[list[tuple[float, float, str]], bool]:
    """Fill the translation into the rectangle and avoid obstacles, and return (each line (starting point x, top of line y, text), whether there is still text that cannot fit).

    `parts` is the translation cut into several segments based on formula placeholders. The segments are separated by gaps in the formula reserved area: the line spacing is fixed.
    When encountering a formula reserved area, the horizontal intervals cut into the line are filled one by one, and **two paragraphs of tokens are not allowed to be mixed in the same line**. formula
    The text on both sides must be placed on both sides of the formula. Once the two paragraphs are allowed to be mixed, the `(` of `Few-shot detection (K = 1)` and
    `)` will be squeezed into the same gap on the left side of the formula to form an empty bracket. If it cannot be filled in, it will be moved to the next line.

    A certain formula reserved area only counts the gaps of "which rows it is actually pressed on": `FORMULA_PAD` expands the reserved area a little above and below,
    The formula immediately above the previous row will be inserted into the row height of the previous row. If it is judged by "any intersection with the row grid", it will be drawn out of the previous row.
    Cut a false gap and split the text and punctuation on that line to both sides of the false gap.

    `floors` gives each segment a vertical lower bound (one-to-one correspondence with `parts`, top coordinate system of the same row): the kth segment is the kth
    The text after the formula can only be arranged downward from the line where the formula is located. Without this item, the segments will just be laid down in token order.
    If the translation of the previous paragraph is too short, the subsequent paragraph will be laid **above** the formula before it, and the vertical order will be reversed (note by the upstream `vfix`
    "The vertical offset of the formula relative to the adjacent text" makes up for this link).

    The lower bound is relative to the bottom of the row rather than the top of the row: the top edge of the formula rectangle falls within a certain row (the top edge of the formula within a row is usually lower than the top edge of the row)
    Top of row), the paragraph is allowed to be arranged starting from this row; only the entire row is above this lower bound is it considered inverted. The line spacing should not be smaller than the font size.
    Therefore, "the entire row is above the lower bound" is equivalent to "above the row of the formula", which means that you will block what you want to block and let go of the ones in the same row.

    `anchors` gives each paragraph an anchor point (one-to-one correspondence with `parts`, which is the reserved area for the formula instance before the kth paragraph.
    None when the formula is not within the available height): The beginning of the paragraph must not be placed to the left of the anchor point formula. The length of the Chinese translation is different from that of the English translation
    Similarly, the beginning of a paragraph often needs to be on a new line, and `floors` will put it on the same line as the formula - if the horizontal direction is ignored, it will fall into the formula
    In the gap on the left, the pronunciation becomes "the words after the formula" and are arranged in front of the formula. The formula looks like it has been moved (a reader reported that "the numbers are a little bit...
    deviation"). The anchor point only takes effect on the lines where the formula itself is pressed: when the top of the line is already below the bottom of the formula, the entire left side is this paragraph.
    There is no limit on the wrapping space, so this constraint will not leave the paragraph head nowhere to be arranged.

    Symmetrical to the anchor point, there is also a right boundary: the text of the k-th paragraph must not be placed behind the formula (the anchor point of the k+1-th paragraph).
    Go to the right. The position of the formula is fixed in the original text. If the text in paragraph k goes beyond it, it will read as the formula in the same line.
    After my own post, the formula seems to have moved. The two constraints are combined, and the text of paragraph k is sandwiched between the two formulas before and after itself.
    In between, the left and right order of the formulas and text are consistent with the original text.

    Line breaks at paragraph boundaries must be broken only when the formula is on this line: when the formula is on another line, the two paragraphs of text are originally one above and one below.
    The relationship between sequential reading and arrangement prevents short paragraphs such as "to" and "promoting to" that are cut out by formulas from occupying a whole line in isolation.

    The rows are laid out from the top of the block to the bottom according to the row spacing. The last row is reserved as long as the row height can fit: the space at the end that is less than one row spacing can still be used.
    Put another line, `height // pitch` and discard it will make the "lower bound falls on the last line" segment nowhere to be arranged.
    """
    pitch = max(size * line_height_ratio, 1.0)
    space_width = font.text_length(" ", size)
    max_width = max(x1 - x0, 1.0)
    items: list[tuple[str, float, bool, bool, int]] = []
    for order, part in enumerate(parts):
        first_of_part = True
        for token, space_before in _tokenize(part):
            for chunk in _split_long_token(token, font, size, max_width):
                items.append(
                    (
                        chunk,
                        font.text_length(chunk, size),
                        space_before,
                        order > 0 and first_of_part,
                        order,
                    )
                )
                first_of_part = False
                space_before = False

    def start_blocked(order: int, top: float, left: float, row_bottom: float) -> bool:
        """Whether the beginning of the paragraph (or the starting point of the continuation within the paragraph) falls in (left, top) violates the vertical lower bound or anchor point constraint. """
        if floors is not None and row_bottom < floors[order]:
            # This entire line falls above the vertical lower bound of the paragraph: leave it blank and wait for the next line to put its first token.
            return True
        if anchors is not None:
            anchor = anchors[order]
            if (
                anchor is not None
                and top < anchor.y1
                and row_bottom > anchor.y0
                and left < anchor.x1
            ):
                # The beginning of the paragraph falls on the line where the anchor point formula is pressed and to the left of the formula: this gap is skipped.
                # Wait for a gap on the right side of the formula in this row, or wait for the next row before arranging.
                return True
            if order + 1 < len(anchors):
                following = anchors[order + 1]
                if following is not None and top >= following.y1:
                    # The text before the formula cannot be placed on the next line of the formula.
                    return True
        return False

    def row_right_limit(order: int, right: float, top: float, row_bottom: float) -> float:
        """Right boundary of this line: When the formula after paragraph k is also pressed on this line, the text is not allowed to cross it.

        The formula is left behind by the original text and has a fixed position, and the translation can only be arranged around it. Once the text of paragraph k is arranged to the right of formula k+1,
        What readers see is that "the words after the formula are arranged before the formula", and the formula seems to have been moved (the reader reported that "the numbers are a bit off").
        `anchors` only prevents the beginning of the paragraph from falling to the left of the formula. This one prevents the end of the paragraph from crossing the right side of the formula. Both are indispensable.
        """
        if anchors is None or order + 1 >= len(anchors):
            return right
        following = anchors[order + 1]
        if following is not None and top < following.y1 and row_bottom > following.y0:
            return min(right, following.x0)
        return right

    def may_continue_part(order: int, top: float, row_bottom: float) -> bool:
        """Whether the paragraph boundary can be connected: Only if you confirm that the formula in front of the paragraph is not on this line, the row will not reverse the left and right order.

        When the formula is on this line, the two paragraphs must be on both sides of the formula (see `test_fill_lines_keeps_formula_sides_apart`);
        When the position of the formula is unknown (`anchors` is the default or the formula is not within the available height), it cannot be determined and will be treated as disconnected.
        """
        if anchors is None:
            return False
        anchor = anchors[order]
        if anchor is None:
            return False
        if top < anchor.y1 and row_bottom > anchor.y0:
            return False
        return floors is None or row_bottom >= floors[order]

    placed: list[tuple[float, float, str]] = []
    cursor = 0
    for band in range(max(1, int((height - size) // pitch) + 1)):
        top = y_top + band * pitch
        row_bottom = top + size
        cuts = [
            (ob.x0, ob.x1)
            for ob in obstacles
            if min(ob.y1, row_bottom) - max(ob.y0, top)
            >= ROW_CUT_OVERLAP_RATIO * min(ob.y1 - ob.y0, size)
        ]
        for left, right in _free_intervals(x0, x1, cuts):
            if cursor >= len(items):
                return placed, False
            if start_blocked(items[cursor][4], top, left, row_bottom):
                continue
            line = ""
            width = 0.0
            while cursor < len(items):
                token, token_width, space_before, starts_part, order = items[cursor]
                if line and starts_part and start_blocked(order, top, left + width, row_bottom):
                    break
                if line and starts_part and not may_continue_part(order, top, row_bottom):
                    # Paragraph boundary: When the formula presses this line, this line can only accommodate text on the same side of the formula. The formula is on another line
                    #, the two paragraphs of text are originally read up and down, and they can be arranged consecutively - otherwise "to" and "promote to" will be used
                    # The short segments cut out by the formula will occupy a whole line in isolation.
                    break
                if not line:
                    lead = 0.0
                elif space_before:
                    lead = space_width
                else:
                    # Connect without spaces: still leave a gap between Chinese and English, and have the same caliber as `wrap_text`.
                    lead = _cjk_latin_gap(line[-1], token[0], size)
                if width + lead + token_width > row_right_limit(order, right, top, row_bottom) - left:
                    break
                line += (" " if line and space_before else "") + token
                width += lead + token_width
                cursor += 1
            if line:
                placed.append((left, top, line))
    return placed, cursor < len(items)

def fit_block_around(
    parts: list[str],
    font: fitz.Font | MixedFont,
    x0: float,
    x1: float,
    y_top: float,
    height: float,
    max_size: float,
    min_size: float,
    line_height_ratio: float,
    obstacles: list[fitz.Rect],
    floors: list[float] | None = None,
    anchors: list[fitz.Rect | None] | None = None,
) -> tuple[float, float, list[tuple[float, float, str]], bool]:
    """The maximum available font size outside the formula reserved area; returns (font size, line spacing ratio, line position, whether it still overflows).

    Same as `fit_block`: the font size is given priority to keep the original block font size, and if it cannot be ranked, the line spacing is pressed first (not less than
    `MIN_LINE_HEIGHT_RATIO`), lower the font size only if it still cannot be ranked after reaching the lower limit.

    `floors` / `anchors` are passed unchanged to `_fill_lines`. The vertical lower bound cannot be canceled to preserve the font size: otherwise, after the formula
    The translation of may be ranked above the formula. If it cannot be arranged, a failure is returned, and the caller retains the entire original text.
    """
    return _fit_block_around_once(
        parts, font, x0, x1, y_top, height, max_size, min_size, line_height_ratio, obstacles,
        floors, anchors,
    )

def _fit_block_around_once(
    parts: list[str],
    font: fitz.Font | MixedFont,
    x0: float,
    x1: float,
    y_top: float,
    height: float,
    max_size: float,
    min_size: float,
    line_height_ratio: float,
    obstacles: list[fitz.Rect],
    floors: list[float] | None,
    anchors: list[fitz.Rect | None] | None,
) -> tuple[float, float, list[tuple[float, float, str]], bool]:
    """To find the font size and line position based on a set of vertical lower bounds (`floors` or its absence), see `fit_block_around`."""
    ceiling = max(max_size, min_size)
    floor_ratio = min(line_height_ratio, MIN_LINE_HEIGHT_RATIO)
    low_ratio, high_ratio = floor_ratio, line_height_ratio
    squeezed: tuple[float, list[tuple[float, float, str]]] | None = None
    for _ in range(4):
        middle_ratio = (low_ratio + high_ratio) / 2
        lines, is_overflow = _fill_lines(
            parts, font, ceiling, x0, x1, y_top, height, middle_ratio, obstacles, floors, anchors
        )
        if lines and not is_overflow:
            squeezed = (middle_ratio, lines)
            low_ratio = middle_ratio
        else:
            high_ratio = middle_ratio
        if high_ratio - low_ratio <= 0.02:
            break
    if squeezed:
        return ceiling, squeezed[0], squeezed[1], False
    low, high = min_size, ceiling
    best: tuple[float, list[tuple[float, float, str]]] | None = None
    for _ in range(8):
        middle = (low + high) / 2
        lines, is_overflow = _fill_lines(
            parts, font, middle, x0, x1, y_top, height, floor_ratio, obstacles, floors, anchors
        )
        if not is_overflow and lines:
            best = (middle, lines)
            low = middle
        else:
            high = middle
        if high - low <= 0.25:
            break
    if best is None:
        return 0.0, floor_ratio, [], True
    return best[0], floor_ratio, best[1], False

def rewrite_pdf(
    src_path: str | Path,
    dst_path: str | Path,
    layout: DocumentLayout,
    ctx: DocumentContext,
    translations: dict[str, str],
    settings: Settings,
) -> RewriteReport:
    """Erase the original text and backfill with the Chinese translation.

    The key of `translations` is `block_id` and the value is the translation with placeholders; blocks not provided remain in the original text.
    """
    font, font_name, font_source, font_warnings = load_font_pair(settings)
    written: list[str] = []
    kept_missing_glyph: list[str] = []
    overflow: list[str] = []
    min_size_hits: list[str] = []
    font_shrink_hits: list[str] = []
    untranslated: list[str] = []
    formula_layout_failed: list[str] = []
    order_blocked: list[str] = []
    ocr_layout_failed: list[str] = []
    written_bottom: dict[str, float] = {}

    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    pages_by_index = {page.page: page for page in layout.pages}

    with fitz.open(str(src_path)) as doc:
        for page_index, page in enumerate(doc):
            page_layout = pages_by_index.get(page_index)
            if page_layout is None:
                continue
            # Layout bbox is the PDF user space; erasing, measuring width and height, and placing characters are all done in the PyMuPDF page frame of this page.
            # Therefore, we convert it back here first, and all geometric operations on the page maintain the same coordinate system.
            boxes = {b.block_id: to_mupdf_bbox(page, b.bbox) for b in page_layout.blocks}
            block_rects = {block_id: fitz.Rect(box) for block_id, box in boxes.items()}
            block_rect_list = list(block_rects.values())
            ocr_figure_zones = [fitz.Rect(to_mupdf_bbox(page, box)) for box in _ocr_figure_zones(page_layout)] if page_layout.ocr_applied else []
            if page_layout.ocr_applied:
                # The expansion or borrowing of adjacent translations cannot cover the recognition area that requires manual verification.
                ocr_figure_zones.extend(block_rects[b.block_id] for b in page_layout.blocks
                                        if b.skip_reason == "ocr-low-confidence")
            # The formula reserved area for **all** blocks on this page (including external expansion). Erase is performed in blocks, but the entire page is erased in one go.
            # `apply_redactions`; blocks will overlap slightly vertically (`bottom_limit` will also frame the blocks downwards
            # Borrow a section), then the erasing rectangle of the adjacent block will cut into the formula protection area of ​​this block, and the formula glyph will be erased - only press this block
            #'s `obstacles` can't be blocked by digging holes. Each fragment of a block deducts a full page of reserved area.
            page_formula_zones = [
                _inflate_rect(fitz.Rect(to_mupdf_bbox(page, box)), FORMULA_PAD)
                for block in page_layout.blocks
                for rects in block.math_rects.values()
                for box in rects
            ]
            # The skipped formula block has no math_rects, but erasure of adjacent blocks still must not invade its text box.
            page_formula_zones.extend(
                _inflate_rect(block_rects[block.block_id], FORMULA_PAD)
                for block in page_layout.blocks
                if block.skip_reason in FORMULA_BLOCK_REASONS
            )
            page_formula_zones.extend(
                _inflate_rect(fitz.Rect(to_mupdf_bbox(page, box)), FORMULA_PAD)
                for block in page_layout.blocks for box in block.protected_rects
            )

            # (block, font size, line spacing ratio, (starting point x, top of line y, text) of each line, reserved area not to be erased)
            page_plans: list[
                tuple[Block, float, float, list[tuple[float, float, str]], list[fitz.Rect]]
            ] = []
            blocks_sorted = sorted(page_layout.blocks, key=lambda b: boxes[b.block_id][1])
            for position, block in enumerate(blocks_sorted):
                masked = translations.get(block.block_id)
                if not block.translatable or masked is None or not masked.strip():
                    if block.translatable:
                        untranslated.append(block.block_id)
                    continue
                # When the vertical stamp on the page margin is mixed into the beginning of the text, OCR may have lost or misspelled the word. The translation is retained for verification,
                # But you cannot cover the original image with this incomplete text.
                if page_layout.ocr_applied and re.match(r"\s*(?:arxiv:|\[cs\.[^\]]*\])", block.raw_text, re.IGNORECASE):
                    ocr_layout_failed.append(block.block_id)
                    continue
                check = ctx.check(block.masked_text, masked)
                if not check.ok:
                    # The frequency is the same, only the formula order is different: the translation is available but cannot be backfilled in place (corresponding to the rectangle in the order of appearance)
                    # will write the formula relationship incorrectly). Note it separately, keep the original text, and leave the translation in translations.json for review.
                    if check.math_order_mismatch and not (
                        check.missing or check.extra or check.unknown
                    ):
                        order_blocked.append(block.block_id)
                    else:
                        # Missing/excessive/out-of-bounds placeholders: refuse to write, retain the original text (the last link of the rollback chain)
                        untranslated.append(block.block_id)
                    continue
                final_text = ctx.unmask(check.repaired_text)
                final_text = _normalize(_strip_symbol_pua(final_text))
                if not final_text:
                    untranslated.append(block.block_id)
                    continue
                # The missing glyph check is done in two branches: when there is a formula reserved area, the formula glyph remains on the PDF as it is;
                # We don’t have to rewrite it. Use the entire paragraph after unmask (including formula characters) to check for misjudgments (`I˜` and the like)
                # Mathematical characters are not available in CJK fonts, but that glyph does not go through this font at all).

                x0, y0, x1, y1 = boxes[block.block_id]
                bottom_limit = y1
                if position + 1 < len(blocks_sorted):
                    next_box = boxes[blocks_sorted[position + 1].block_id]
                    bottom_limit = max(y1, next_box[1] - 2.0)
                width = max(x1 - x0, 8.0)
                height = max(bottom_limit - y0, 8.0)
                # Automatically widen only left-aligned blocks: the center is the title, and borrowing space from one side will push its center away as a whole.
                # It is better to maintain the original status and suppress the line spacing. The borrowed width only affects line wrapping, and the erasing rectangle is still the original block ——
                # The borrowed space is by definition a place where there is no original text, so there is no need and should not be erased more.
                # By default, the center block of the original page is used; only when `center_align` is explicitly turned off will the entire article be left aligned.
                centered = settings.center_align and block.align == "center"
                widen = 0.0
                if not centered:
                    widen = _right_widen_allowance(block_rects[block.block_id], block_rect_list)

                # Keep the fonts of inline formulas in place and not erase them: remove the formula placeholders in the translation and bypass these areas for typesetting.
                # Otherwise, the formula will be rewritten as ordinary characters, and superscripts, subscripts, fractions and mathematical fonts will be lost.
                clip = fitz.Rect(x0, y0, x1, bottom_limit)
                # Placeholder → The rectangle in which the formula appears each time in this block: append in reading order when extracting (see append
                # `extract_layout`), so they are taken one by one in order of appearance, which is the position of each formula instance.
                formula_rects = {
                    placeholder: [
                        _inflate_rect(fitz.Rect(to_mupdf_bbox(page, box)), FORMULA_PAD)
                        for box in rects
                    ]
                    for placeholder, rects in block.math_rects.items()
                }
                obstacles = [
                    rect
                    for rects in formula_rects.values()
                    for rect in rects
                    if rect.intersects(clip)
                ]
                cuts: list[fitz.Rect] = []
                segments: list[tuple[float, float, str]] = []
                size = 0.0
                ratio = settings.line_height_ratio
                if obstacles:
                    # There are too many formulas to a certain extent, and the Chinese text will be broken up section by section (actual measurement 7001 page 8 7:14:
                    # 8 inline formulas, Chinese are cut into "...abnormal samples of spatial supervision / supervision" "Rbox / = 1, otherwise -1"
                    # This is unreadable). The threshold value is "≥6 formula instances and an average of ≥1 per row": common
                    # Paragraphs with two or three inline formulas are not affected, the original text is retained in the product, and the translation is readable in the comparison column.
                    instances = sum(len(rects) for rects in formula_rects.values())
                    if _formula_density_blocked(instances, block.line_count):
                        formula_layout_failed.append(block.block_id)
                        continue
                    # The translation is first cut into segments according to the formula placeholder. Each segment corresponds to a gap on one side of the formula: the positioning is bounded by the gap.
                    # You cannot delete the placeholder and rearrange the entire block, otherwise the text on both sides of the formula will be squeezed to the same side.
                    # Give each segment a vertical lower bound and a horizontal starting point at the same time: the kth segment follows the kth formula instance,
                    # can only be placed on the line of the formula or below (lower bound), and the beginning of the paragraph cannot fall to the left of the formula (starting point).
                    # If the lower bound is not given, if the translation of the previous paragraph is too short, the next paragraph will be placed above the formula; if the starting point is not given, the previous paragraph will be
                    # After the line where the formula is located is filled, the beginning of the next paragraph will fall into the gap to the left of the formula, and the reading will become the value after the formula.
                    # The words are listed before the formula, and the formula looks like it has been moved.
                    pending = {name: list(rects) for name, rects in formula_rects.items()}
                    occurrence_rects: list[fitz.Rect | None] = []
                    for match in _MATH_PLACEHOLDER_RE.finditer(check.repaired_text):
                        queue = pending.get(match.group(0))
                        rect = queue.pop(0) if queue else None
                        occurrence_rects.append(
                            rect if rect is not None and rect.intersects(clip) else None
                        )
                    parts: list[str] = []
                    floors: list[float] = []
                    anchors: list[fitz.Rect | None] = []
                    for index, raw in enumerate(_MATH_PLACEHOLDER_RE.split(check.repaired_text)):
                        text = _normalize(ctx.unmask(raw))
                        preceding = index - 1
                        rect = (
                            occurrence_rects[preceding]
                            if 0 <= preceding < len(occurrence_rects)
                            else None
                        )
                        floors.append(rect.y0 if rect is not None else y0)
                        anchors.append(rect)
                        parts.append(text)
                    if not any(parts):
                        # The entire content is one (or several) formulas: leave the original text as is the entire content.
                        untranslated.append(block.block_id)
                        continue
                    # Only the fragments that are actually written are checked (the formula instance itself is not among them).
                    if any(_missing_glyphs(part, font) for part in parts if part):
                        kept_missing_glyph.append(block.block_id)
                        continue
                    size, ratio, segments, is_overflow = fit_block_around(
                        parts,
                        font,
                        x0,
                        x1,
                        y0,
                        height,
                        block.font_size,
                        settings.min_font_size,
                        settings.line_height_ratio,
                        obstacles,
                        floors,
                        anchors,
                    )
                    if not segments:
                        # The formula cannot fit outside the reserved area: the original text is retained in the entire block (not erased or written), and the formula remains as it is.
                        #In the product. You must not go back to "Block Erase + Ordinary Line Break Backfill" - that will erase the formulas together.
                        # Rewrite it into ordinary characters and lose superscripts, subscripts, fractions and mathematical fonts, which is worse than not translating.
                        formula_layout_failed.append(block.block_id)
                        continue
                    # It doesn’t necessarily look good even if it’s arranged: when there are many formulas and there are only a few words left in each paragraph, the Chinese text will be broken into more than a dozen pieces.
                    # There are gaps between lines (actual measurement 7001 page 8 7:14). This kind of "can be discharged but broken into pieces" block is also the same
                    # Keep the original text and leave the translation in the comparison column, which is more readable than breaking up the paragraphs.
                    lengths = [len(text) for _, _, text in segments if text]
                    if _fragmented_layout(lengths):
                        formula_layout_failed.append(block.block_id)
                        continue
                    cuts = obstacles
                else:
                    # No formula: block erase + regular newline backfill.
                    if _missing_glyphs(final_text, font):
                        kept_missing_glyph.append(block.block_id)
                        continue
                    size, ratio, lines, is_overflow = fit_block(
                        final_text,
                        font,
                        width,
                        height,
                        block.font_size,
                        settings.min_font_size,
                        settings.line_height_ratio,
                        widen,
                    )
                    centered = settings.center_align and block.align == "center"
                    for offset, line in enumerate(lines):
                        left = x0
                        if centered:
                            left = x0 + max(0.0, (width - font.text_length(line, size)) / 2)
                        segments.append((left, y0 + offset * size * ratio, line))
                if is_overflow:
                    overflow.append(block.block_id)
                if size <= settings.min_font_size:
                    min_size_hits.append(block.block_id)
                # `fit_block` / `fit_block_around` The calculated font size will not exceed the original block font size, so the ratio r ≤ 1;
                # Remember only if it is significantly reduced. If the original font size is missing or is 0, the ratio cannot be calculated and skipped.
                if block.font_size > 0 and size / block.font_size < settings.qa_font_shrink_ratio:
                    font_shrink_hits.append(block.block_id)

                # The scanned page does not have an erasable text layer: once the whiteout covers the curves/formulas/adjacent text, it will be irreversibly damaged.
                # When it cannot be ranked or the font size is pressed below the QA threshold, it is better to keep the original image and leave the translation in the comparison column.
                if page_layout.ocr_applied and (
                    is_overflow
                    or (
                        block.font_size > 0
                        and size / block.font_size < settings.qa_font_shrink_ratio
                    )
                ):
                    ocr_layout_failed.append(block.block_id)
                    continue
                if page_layout.ocr_applied:
                    # Widening and borrowing down can also break into the chart: the final white background must be checked, not just the original block box.
                    cover = fitz.Rect(block_rects[block.block_id])
                    if segments:
                        cover.y1 = max(cover.y1, max(top for _, top, _ in segments) + size * ratio)
                        cover.x1 = max(cover.x1, max(left + font.text_length(line, size) for left, _, line in segments))
                    if any(cover.intersects(zone) for zone in ocr_figure_zones):
                        ocr_layout_failed.append(block.block_id)
                        continue
                page_plans.append((block, size, ratio, segments, cuts))

            if not page_plans:
                continue

            if page_layout.ocr_applied:
                # The original text of the scanned page is a bitmap (or curved path), and the erasure deliberately preserves the image and lines (see the following two
                # PDF_REDACT_*_NONE), it cannot be erased at all; you can only cover the original text with a white background and then write Chinese. block bbox
                # It is the union of the recognition boxes, which exactly fits the area where the original text is located.
                for block, size, ratio, segments, _ in page_plans:
                    x0, y0, x1, y1 = boxes[block.block_id]
                    cover = fitz.Rect(x0, y0, x1, y1)
                    if segments:
                        # The translation continues to be arranged along the lower edge of the block box (backfilling allows borrowing blank lines downwards), and the white space must be covered together.
                        # Otherwise, there will be a seam at the bottom of the block that is not covered by the original text.
                        last_top = max(top for _, top, _ in segments)
                        cover.y1 = max(cover.y1, last_top + size * ratio)
                        # When automatically widening, the translation moves into the gap on the right side of the block frame, and the white background must also follow: scan the original text of the page
                        # is a bitmap, and the part of the Chinese text that cannot be covered will fall on the paper-colored background, and there will be a dirty edge hanging at the end of the line.
                        cover.x1 = max(
                            cover.x1,
                            max(
                                left + font.text_length(line, size)
                                for left, _top, line in segments
                            ),
                        )
                    page.draw_rect(cover, color=None, fill=(1, 1, 1), overlay=True)
            else:
                for block, _, _, _, cuts in page_plans:
                    rect = fitz.Rect(boxes[block.block_id])
                    # Reserved area of this block + full page reserved area: The latter is used to block the erasure rectangle of adjacent blocks that cross the boundary and press into the formula of this block.
                    keep = cuts + page_formula_zones
                    for piece in _subtract_rects(rect, keep) if keep else [rect]:
                        page.add_redact_annot(piece)
                page.apply_redactions(
                    images=fitz.PDF_REDACT_IMAGE_NONE,
                    graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                    text=fitz.PDF_REDACT_TEXT_REMOVE,
                )

            writer = fitz.TextWriter(page.rect)
            for block, size, ratio, segments, _ in page_plans:
                for left, top, line in segments:
                    # Chinese and English characters are placed separately in one line: the baseline is shared (MixedFont.ascender), x is pushed to the right section by section,
                    # The advancement amount uses the same set of run splits used to measure the width; `gap` is an additional step at the junction of Chinese and English.
                    # For the pushed paragraph (see `CJK_LATIN_GAP_RATIO`), neither the measurement width nor the wording must be missed.
                    baseline = top + size * font.ascender
                    cursor = left
                    for chunk, run_font, gap in font.runs(line, size):
                        cursor += gap
                        writer.append(
                            fitz.Point(cursor, baseline),
                            chunk,
                            font=run_font,
                            fontsize=size,
                        )
                        cursor += run_font.text_length(chunk, size)
                written.append(block.block_id)
                if segments:
                    written_bottom[block.block_id] = (
                        max(top for _, top, _ in segments) + size * ratio
                    )
            writer.write_text(page, color=_color_tuple(0))

        subset_applied = False
        try:
            doc.subset_fonts()
            subset_applied = True
        except Exception:
            subset_applied = False
        doc.save(str(dst_path), garbage=3, deflate=True)

    return RewriteReport(
        font_name=font_name,
        font_source=font_source,
        written=tuple(written),
        kept_missing_glyph=tuple(kept_missing_glyph),
        overflow=tuple(overflow),
        min_size_hits=tuple(min_size_hits),
        font_shrink_hits=tuple(font_shrink_hits),
        untranslated=tuple(untranslated),
        subset_applied=subset_applied,
        formula_layout_failed=tuple(formula_layout_failed),
        order_blocked=tuple(order_blocked),
        ocr_layout_failed=tuple(ocr_layout_failed),
        written_bottom=written_bottom,
        font_warnings=font_warnings,
    )


def _formula_density_blocked(instances: int, line_count: int) -> bool:
    """When there are so many in-line formulas that "arranging them paragraph by paragraph will inevitably break the Chinese text into pieces", keep the original text in its entirety.

    Actual measurement 7001 Page 8 `7:14` (8 formulas / 5 lines) will be cut into "...abnormal samples of space supervision / supervision"
    "Rbox / = 1, otherwise -1" is unreadable; `7:15` (13/6) cannot be ranked directly.
    The threshold value is "≥6 instances and an average of ≥1 per line": ordinary paragraphs containing two or three in-line formulas are not affected.
    """
    return instances >= 6 and instances >= max(line_count, 1)


def _fragmented_layout(lengths: list[int]) -> bool:
    """It has been sorted but broken into pieces: there are many paragraphs and each paragraph only has a few words, which shows that the Chinese language has been cut into pieces by formulas. """
    return bool(lengths) and len(lengths) >= 6 and sum(lengths) / len(lengths) < 12
