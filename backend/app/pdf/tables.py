"""Geometric identification of tables and figure areas. """

from __future__ import annotations


import fitz


from .model import (
    FIGURE_CLUSTER_GAP,
    FIGURE_IMAGE_AREA_RATIO,
    FIGURE_RECT_AREA_RATIO,
    SpanInfo,
    TABLE_BODY_TEXT_RATIO,
    TABLE_FIGURE_COVERAGE,
    TABLE_FRAME_IOU,
    TABLE_RULE_MAX_GAP,
    TABLE_RULE_MAX_THICKNESS,
    TABLE_RULE_MIN_COUNT,
    TABLE_RULE_MIN_OVERLAP,
    TABLE_RULE_MIN_WIDTH,
    _covered_by_any,
    _inside_any,
)

def _graphics_rects(page: fitz.Page) -> list[tuple[fitz.Rect, bool]]:
    """Enclosed rectangles of non-text content on the page, with a "bitmap or not" flag. """
    rects: list[tuple[fitz.Rect, bool]] = []
    for image in page.get_images(full=True):
        try:
            rects.extend((rect, True) for rect in page.get_image_rects(image[0]))
        except Exception:
            continue
    try:
        rects.extend((fitz.Rect(d["rect"]), False) for d in page.get_drawings())
    except Exception:
        pass
    return rects

def _graphics_bbox(page: fitz.Page) -> fitz.Rect | None:
    """The enclosing rectangle of all non-text content (bitmap + vector path) on the page; returns None if there is no content. """
    rects = [rect for rect, _ in _graphics_rects(page)]
    if not rects:
        return None
    box = rects[0]
    for rect in rects[1:]:
        box |= rect
    return box

def _cluster_rects(rects: list[fitz.Rect], gap: float) -> list[fitz.Rect]:
    """Merge rectangles that are connected to each other or are no more than `gap` apart into connected clusters, and return the bounding rectangles of each cluster.

    After the input is sorted by x0 and scanned in a single pass, `clusters` always maintains x0 in ascending order, so it can be pruned in advance according to the x interval;
    After merging clusters, the circumscribed rectangle may encounter the previously skipped cluster, so the whole round is rerun until there is no change.
    """
    pending = sorted((fitz.Rect(rect) for rect in rects), key=lambda r: (r.x0, r.y0))
    while True:
        clusters: list[fitz.Rect] = []
        changed = False
        for rect in pending:
            target = -1
            for i, cluster in enumerate(clusters):
                if cluster.x0 - gap > rect.x1:  # The starting point of the following clusters is further to the right and cannot be connected anymore.
                    break
                if cluster.x1 + gap < rect.x0:
                    continue
                if _rects_touch(rect, cluster, gap):
                    target = i
                    break
            if target >= 0:
                clusters[target] = _union_rect(clusters[target], rect)
                changed = True
            else:
                clusters.append(rect)
        pending = clusters
        if not changed:
            return pending

def _union_rect(a: fitz.Rect, b: fitz.Rect) -> fitz.Rect:
    """Returns the bounding rectangle of the two rectangles.

    Cannot use `a | b`: The union of `fitz.Rect` directly discards the zero-width/zero-height rectangle as an empty rectangle, and the level of the architecture diagram
    The connecting line is exactly a zero-width line segment. Once swallowed, it cannot connect the upper and lower boxes into the same cluster. Illustrations such as VGG will be broken into a bunch of small clusters.
    """
    return fitz.Rect(min(a.x0, b.x0), min(a.y0, b.y0), max(a.x1, b.x1), max(a.y1, b.y1))

def _rects_touch(a: fitz.Rect, b: fitz.Rect, gap: float) -> bool:
    """Two rectangles are considered connected if the gap in both horizontal and vertical directions does not exceed `gap`. """
    return not (
        a.x1 + gap < b.x0 or b.x1 + gap < a.x0 or a.y1 + gap < b.y0 or b.y1 + gap < a.y0
    )

def _figure_rects(page: fitz.Page) -> list[fitz.Rect]:
    """Graphic areas that may carry text in the figure: plot frame, plot panel, axes.

    **Collect one by one**, not the whole page union like `_graphics_bbox` - a scatter chart and a few sentences of text can make the union cover most of it
    A piece of paper, and pressing the union judgment will encircle the text together. Divided into two routes:
    - A single large rectangle: the graph panel, axes area, table frame, etc. are themselves a whole piece of non-text content;
    - Connected clusters of small rectangles: architecture diagrams, neural network diagrams, and flow charts are drawn with hundreds of short boxes and arrows.
      `get_drawings` returns items one by one. Any single item is much smaller than `FIGURE_RECT_AREA_RATIO`. Even if there is no clustering, all items will be returned.
      Unable to receive it, the entire illustration, along with the annotations within the image, was sent for translation as the text.

    Exclude bitmaps that cover the page separately: Scanned documents often have a full-page OCR text layer, and treating "falling within the image area" as text within the image will cause problems.
    Entire pages of text are no longer translated or erased.
    """
    page_area = abs(page.cropbox.width * page.cropbox.height)
    if page_area <= 0:
        return []
    min_area = FIGURE_RECT_AREA_RATIO * page_area
    max_image_area = FIGURE_IMAGE_AREA_RATIO * page_area
    rects: list[fitz.Rect] = []
    fragments: list[fitz.Rect] = []
    for rect, is_image in _graphics_rects(page):
        area = abs(rect.get_area())
        if is_image and area >= max_image_area:
            continue
        if area >= min_area:
            rects.append(rect)
        else:
            fragments.append(rect)
    for cluster in _cluster_rects(fragments, FIGURE_CLUSTER_GAP):
        if abs(cluster.get_area()) >= min_area:
            rects.append(cluster)
    return rects

def _table_rects(
    page: fitz.Page,
    figure_rects: list[fitz.Rect],
    spans: list[SpanInfo],
    figure_text_max_size: float,
) -> list[fitz.Rect]:
    """The real table area on the page; the "table" falling in the image area does not count.

    `find_tables()` only looks at lines: the card grid in the picture and the framed scatter chart panel will be recognized as tables, and the table area can even
    Expand from the picture frame to the header, and circle the header together into cells. Use these rectangles to exclude "the table content is not translated", which will cause accidental damage.
    Text - On page 8 of a submitted PDF, only the header was judged to be a table, while the remaining 15 pages were translated as usual.
    The figure area has been marked by `_figure_rects`, and the table area falling in the figure area is discarded directly.

    There is another way that `_covered_by_figure` deliberately lets go: it covers the figure area rectangle that almost coincides with the table area (IoU is nearly 1).
    As "the outer frame of the table itself", the fake table like "a box is a column of cells" in the architecture diagram remains.
    Later, it was used by `_figure_skip_rects` to remove its own figure area, and the annotation outside the figure frame (`output size: 224`)
    No one cares about it, it is sent to be translated and then pushed back into the small box - overflowing and losing numbers. The cells of a true table contain text of the same magnitude as the text.
    There are only fonts as small as the ones marked in the picture in the box of the picture. Use the font size to identify the fake table.

    Most of the "tables" recognized by `find_tables` are panel grids of graphs (each panel of a scatter plot has a border, row number
    The number of columns is more than a dozen). The only reliable signal to distinguish true from false is **the text composition in the table**: the table cells are filled with text-level text.
    Text and figure panels only contain 2~4pt in-figure annotations. According to the actual measurement of a paper, 8 out of 9 candidates are figure panels and text-level spans.
    0, and the other 1 is a fake table with "header + three panels" connected by an outer frame - it only has 1 text-level span (that line
    The header extends into the top edge of the table area), and the text ratio is 0.01. Therefore, the criterion is based on the proportion of text-level span, rather than "whether there is or not":
    Just looking at the presence or absence, a line of headers can put a whole page of fake tables in, and then `_figure_skip_rects` will use it to add three
    The real picture area was removed, and the annotations in the picture were sent for translation.
    """
    try:
        finder = page.find_tables()
    except Exception:
        return []
    rects = []
    for table in getattr(finder, "tables", []):
        try:
            rect = fitz.Rect(table.bbox)
        except Exception:
            continue
        rects.append(rect)
    # `find_tables()` only recognizes grids drawn by lines: booktabs style tables (only three or two horizontal lines, no vertical lines)
    # It always returns empty, and the entire table is sent for translation as text. This type of table can only be found by yourself by pressing the horizontal lines.
    rects.extend(_rule_table_rects(page))
    kept = []
    for rect in rects:
        if figure_text_max_size > 0.0:
            # Both criteria must be passed: the text should be of the main text level (real table vs picture panel), and it should not fall in the picture area.
            if not _holds_body_text(rect, spans, figure_text_max_size):
                continue
            # The outer frame of the table itself almost coincides with the table area (IoU is nearly 1), and it will also fall into `_figure_rects`. That's not
            # Evidence of "the table area is in the picture" - if you don't remove it, the real table with the outer frame will be judged as a picture because of its own frame.
            # Send the entire table for translation. `_covered_by_figure` already made the same exemption, `_covered_by_any` missed it.
            foreign = _foreign_figure_rects(rect, figure_rects)
            if _covered_by_figure(rect, figure_rects) or _covered_by_any(rect, foreign):
                continue
        kept.append(rect)
    return kept

def _rule_table_rects(page: fitz.Page) -> list[fitz.Rect]:
    """In the table area of a table with only horizontal lines (booktabs style), click "Stacked string of horizontal lines" to find it.

    Top line + middle line + bottom line are all the lines of this kind of table, so `find_tables()` cannot recognize any of them. The criterion is geometry:
    Multiple horizontal lines on the same y are first merged into one (`cmidrule` in the table header will draw several segments on the same line), and then the vertical lines are
    Two horizontal lines whose adjacent and x intervals overlap each other are classified into the same table. Both constraints are indispensable - just pressing y adjacent will change the page
    The upper and lower unrelated horizontal lines are drawn into a table; just pressing x to overlap will merge the horizontal lines of the left and right columns together.

    Regardless of "whether there is a table area" here, the truth or falsehood is still determined by the caller's `_holds_body_text` and the picture area criterion: in the picture
    The grid panel also has horizontal lines, but there are only 2 to 4 points of in-figure annotations in the grid, and the text size ratio cannot exceed the line.
    """
    rules: list[tuple[float, float, float]] = []
    try:
        drawings = page.get_drawings()
    except Exception:
        return []
    for drawing in drawings:
        for item in drawing.get("items", []):
            if item[0] == "l":
                start, end = item[1], item[2]
                if abs(start.y - end.y) > 0.2:  # Slashes and vertical lines are not table horizontal lines
                    continue
                rules.append((min(start.x, end.x), max(start.x, end.x), (start.y + end.y) / 2))
            elif item[0] == "re":
                rect = item[1]
                if abs(rect.y0 - rect.y1) > TABLE_RULE_MAX_THICKNESS:
                    continue
                rules.append((min(rect.x0, rect.x1), max(rect.x0, rect.x1), (rect.y0 + rect.y1) / 2))
    rules = [rule for rule in rules if rule[1] - rule[0] >= TABLE_RULE_MIN_WIDTH]
    rules.sort(key=lambda rule: (round(rule[2], 1), rule[0]))

    bands: list[list[tuple[float, float, float]]] = []
    for rule in rules:
        if bands:
            band = bands[-1]
            prev = band[-1]
            overlap = min(prev[1], rule[1]) - max(prev[0], rule[0])
            narrow = min(prev[1] - prev[0], rule[1] - rule[0])
            if (
                narrow > 0
                and overlap >= TABLE_RULE_MIN_OVERLAP * narrow
                and rule[2] - prev[2] <= TABLE_RULE_MAX_GAP
            ):
                band.append(rule)
                continue
            if len(band) < TABLE_RULE_MIN_COUNT:
                bands.pop()
        bands.append([rule])

    rects: list[fitz.Rect] = []
    for band in bands:
        if len(band) < TABLE_RULE_MIN_COUNT:
            continue
        rects.append(
            fitz.Rect(
                min(rule[0] for rule in band),
                min(rule[2] for rule in band),
                max(rule[1] for rule in band),
                max(rule[2] for rule in band),
            )
        )
    return rects

def _foreign_figure_rects(rect: fitz.Rect, figure_rects: list[fitz.Rect]) -> list[fitz.Rect]:
    """Check out the ones that almost overlap with `rect` from the list of figure areas - that's the outline of the table itself, not the figure.

    The criterion is consistent with the exemption in `_covered_by_figure` (IoU ≥ `TABLE_FRAME_IOU`), here it is an independent one
    function, because there are two entrances to "whether the table area falls in the picture area", and both of them must be eliminated in the same step first.
    """
    area = abs(rect.get_area())
    kept: list[fitz.Rect] = []
    for figure in figure_rects:
        inter = abs((rect & figure).get_area())
        union = area + abs(figure.get_area()) - inter
        if union > 0 and inter / union >= TABLE_FRAME_IOU:
            continue
        kept.append(figure)
    return kept

def _holds_body_text(rect: fitz.Rect, spans: list[SpanInfo], floor: float) -> bool:
    """Whether the text in the area is **mainly text-level**, it is used to distinguish the real table from the panel grid in the picture.

    Don't just look at "whether there is a span of text magnitude": the header line often penetrates into the upper edge of the table area (actually measured, only 1 span is penetrated,
    0.6% of the 165 spans in the area), a true table might also have only one line of text pressed on the outer edge. After taking the proportion, both misjudgments are
    Disappears - the text-level proportion of the figure panel grid is measured to be 0.00, and the true table is 1.00, with no samples in between.
    """
    inside = [span for span in spans if _inside_any(span, [rect])]
    if not inside:
        return False
    body = sum(1 for span in inside if span.size > floor)
    return body >= TABLE_BODY_TEXT_RATIO * len(inside)

def _covered_by_figure(rect: fitz.Rect, figure_rects: list[fitz.Rect]) -> bool:
    """Is this table area actually a picture? If most of it is covered by a rectangle in a certain picture area, it counts.

    The outer frame of the table itself is also a rectangle and almost coincides with the table area (IoU is close to 1). It cannot be regarded as "the table area is in the picture"
    Evidence, otherwise the entire page of the real table with frames will be regarded as a picture, and the table content will be translated.

    Only look at **single** rectangles instead of their union: the row shading and color blocks in the table are also several small rectangles, which can be stacked to make up the proportions.
    But that is the decoration of the table itself, not the picture.
    """
    area = abs(rect.get_area())
    if area <= 0:
        return False
    foreign = _foreign_figure_rects(rect, figure_rects)
    if not foreign:
        return False
    best = max(abs((rect & figure).get_area()) for figure in foreign)
    return best >= TABLE_FIGURE_COVERAGE * area

def _figure_skip_rects(
    figure_rects: list[fitz.Rect], table_rects: list[fitz.Rect]
) -> list[fitz.Rect]:
    """"Nothing in the picture area will be translated." Picture area used for determination: graphics that have fallen into the table area are not considered pictures.

    The outer frame and header shading of the table are both large rectangles, and they will fall into `_figure_rects`. Without excluding them, the text in the cell
    You will first hit "In the picture area", the `translate_tables` switch will be useless - check "Translate Tables", cell
    The text in the picture is still the same, and the original text is still maintained, and the reason for skipping has also changed from `table` to `figure`, and the quality inspection distribution does not match.
    """
    kept: list[fitz.Rect] = []
    for figure in figure_rects:
        area = abs(figure.get_area())
        if area <= 0:
            continue
        if any(
            abs((figure & table).get_area()) >= TABLE_FIGURE_COVERAGE * area
            for table in table_rects
        ):
            continue
        kept.append(figure)
    return kept
