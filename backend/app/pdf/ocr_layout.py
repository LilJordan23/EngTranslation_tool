"""Conservative layout geometry used together with scanned page extraction and backfill."""

import re

from .model import EMAIL_RE, PageLayout


def _ocr_figure_zones(page: PageLayout) -> list[tuple[float, float, float, float]]:
    """Estimate the protected area according to the picture title; when encountering the author's email address at the top of the page, it will be truncated below the email address.

    This is a heuristic scope, not a true graph detection. Continue conservative protection in the absence of reliable boundaries.
    Coordinates are PDF coordinates (y-up).
    """
    zones = []
    for caption in page.blocks:
        if caption.skip_reason != "caption":
            continue
        x0, _, x1, bottom = caption.bbox
        top = min(page.height, bottom + 140.0)
        for block in page.blocks:
            bx0, by0, bx1, _ = block.bbox
            if by0 <= bottom or by0 > top or by0 < page.height * 0.70:
                continue
            if min(x1, bx1) <= max(x0, bx0):
                continue
            if EMAIL_RE.search(re.sub(r"\s+", "", block.raw_text)):
                top = min(top, max(bottom, by0 - 2.0))
        zones.append((x0, bottom, x1, top))
    return zones
