"""Independent quality inspection (QA): Review the product after backfilling, and converge "what may be wrong" into a state.

Corresponds to item 8 of process.md: Don’t just put `overflow` and other data on the interface, but give it in the task status
`quality` - residual English ratio, minimum font size hit ratio, overflow block ratio, untranslated block ratio, formula/reference placeholder
Completeness rate, whether the number of output pages is consistent, blank pages and file expansion, whether non-target areas have changed, whether in-line formula reserved areas
As-is, term compliance rate. If any item crosses the boundary, mark the task as `done_with_warnings`: the product is still downloadable, but the front-end
Can directly point the problem to the specific block.

The above indicators all use "written blocks" as the denominator, and it cannot be seen that "the entire page is not included in the translatable collection" - the extraction stage is judged to be skipped
Blocks do not participate in translation and backfilling, so the number of failures and the number of untranslations are both 0. `untranslated_pages` performs page-level recalculation alone to fill this blind spot.

This layer deliberately does not reuse the memory state during the backfill process. It only reads the **downloaded output PDF** and adds several independent recalculations, so it can
Caught problems that cannot be seen in the readme (corresponding to GUI project bug #18) such as "the backfill report said it was written successfully, but it is not in the product."
"The log says it's successful, but the product is actually wrong.")

"Whether the non-target area has changed" uses **internal and external word set difference** instead of page-by-page raster comparison: erasure only affects the original rectangle.
Vectors and bitmaps have been preserved according to `PDF_REDACT_LINE_ART_NONE / PDF_REDACT_IMAGE_NONE`, so they will really
Only neighbor text is accidentally damaged; word-level difference not only saves one full-page rendering (pure CPU, no numpy dependency), but also directly
Indicate which page the problem is on. The word frequency difference only looks at the **number**: when the entire line is moved in place or misaligned up and down, the number can be the same.
So in the same page cycle, press **same coordinate word center** again to compare the position, and fill in the blind spot of "invisible movement".

The inline formula reserved area (`Block.math_rects`: **deliberately not erased** when backfilling, leaving the formula glyphs in place in the product) falls into blocks
Within the "allowed change area", the upper two layers are not covered - the formulas are covered by translations and mistakenly erased, and the upstream reports are all green. this place
Separately check the source and product with the same coordinates and check the characters: if the character set or position does not match, record the block number.

The numbers are individually checked in three sections (source → model translation → final PDF), because "wrong numbers" have two root causes: the model itself
The numbers were changed (the translation was already wrong and the product copied them faithfully), and the numbers were lost by backfilling (the translation was correct but not in the product).
Only half of the results can be seen if you only check the product or only the translation, while the latter is all green in the upstream report. Before comparing, compare the various forms of "the same number"
Notation normalization: thousandth place, Unicode sign, scientific notation, magnitude suffix (`4.5 million` ≡"4.5 million"), ordinal words
(`1st` ≡"first"); and tie the value to the unit immediately following it into a pair: `5 mm` is written as `5` to lose the unit.

**Term compliance rate** is another independent calculation: the translation stated in the glossary is a hard requirement, but "has the model complied with it?" was previously only available in
There is a "how many items injected" in the extraction statistics, and the number of injections is not equal to the number of compliance. Check here by block - it will be generated if the source text hits a certain term
An obligation is only complied with if the agreed translation of the article appears in the translation. The division between the two is the compliance rate. Just press `raw_text` to determine the hit,
Comply with translations and do not look at masked text (terms may cross mask markers).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import fitz

from .config import Settings
from .glossary import Glossary, load_glossary
from .masking import PLACEHOLDER_RE, DocumentContext
from .pdf_engine import Block, DocumentLayout, RewriteReport, to_mupdf_bbox

_LATIN_RE = re.compile(r"[A-Za-z]")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_WS_RE = re.compile(r"\s+")

# The lower limit for determining "this block is still in English after backfilling": short fragments (page number, `e.g.`, unit) do not participate in the determination.
# Otherwise almost every block will be falsely reported as residual English.
_RESIDUAL_MIN_LETTERS = 10

# On the other hand, "how many Chinese characters are left in the block" is the boundary: the real missing translation is **no Chinese characters in the whole block**,
# Instead of "proper nouns sandwiched in Chinese". See `_looks_english`.
_RESIDUAL_MAX_CJK = 4

# The volume ratio has no reference value when the source file is smaller than 32KB: the fixed overhead of font subsetting is enough to multiply it several times.
_GROWTH_MIN_SOURCE_BYTES = 32 * 1024

# The minimum number of letters required to determine "This page does contain text": small annotations such as page numbers, table numbers, and `A B C` are not involved in the determination.
# Otherwise, blank pages and purely digital table pages will be mistakenly reported as "the whole page is not translated".
_PAGE_CONTENT_MIN_LETTERS = 20

#Adsorption grid for position drift (unit: points). Rewriting the content stream will reserialize unerased text, and floating point coordinates may be
# Sub-point jitter; the real misalignment (the entire row is squeezed out, misaligned up and down) is usually dozens of points. Adsorbed to the 2-point grid, two
# Situations are not confused. The capacity is also adjusted to ±1 division during calibration, see `_zone_chars_changed`.
_POSITION_QUANTUM = 2.0

# The allowed out-of-bounds amount (unit: points) of the protected area when selecting the word "whole words are within the area". Unerased glyphs will be reserialized, sub-point level
# The measured jitter is ≤0.01 points; while the adjacent text lines pressed on the boundary of the reserved area cross the boundary by 4.8 points (the difference between the text line height and the formula span is only half a line),
# There is a margin of two orders of magnitude between the two, see `_chars_in`.
_MATH_ZONE_CONTAIN = 0.5

# Unicode/full-width sign → ASCII: `−5`, `–5`, `-5` and `-5` are the same number. If there is no unity, the
# "The model writes the minus sign as ASCII" falsely reports as a numeric change.
_MINUS_TRANS = str.maketrans({"−": "-", "–": "-", "—": "-", "－": "-", "＋": "+"})

# There is often a space between the negative sign and the numerical value when printing (`2[MATH_33] − 1`). The space between the ASCII hyphen and the value is mostly a bullet,
# Range or line-breaking hyphens (`pages 3 - 5`, `- 15 apples`) cannot be glued together. Only collapse **non-ASCII**
# Mathematical sign: The source and translation of the same place are written as `−1` on one side and `−1` on the other. If they are not closed, a missing place will be reported out of thin air.
# `–`/`—` is not included: when they contain spaces, they are range numbers (`pages 3 – 5`). Gluing will turn the number on the right into a negative number.
_TYPESET_SIGN_GAP_RE = re.compile(r"[−－＋]\s+(?=\d)")

# Leading decimal: `.5` and `0.5` are the same number, and both writing methods are common in papers. It is required that the period is not preceded by letters/numbers/
# Underline/dot: The leading dot in `Fig.5` is an abbreviation, `3..5` is a clerical error, and zeros cannot be added.
_LEADING_DOT_RE = re.compile(r"(?<![\w.])\.(?=\d)")

# Scientific notation: `1.5e3` and `1.5×10^3` are the same number. First unify them into the latter and then extract them.
_E_NOTATION_RE = re.compile(r"(?<=\d)\s*[eE]\s*([-+]?\d+)")

# Value: optional sign + mantissa (thousandths allowed) + optional `×10^n` exponent.
#
# A minus sign counts only when it does not follow a letter, digit, or unit.
# Hyphens in `top-5`, `34-layer`, and `3-5` are word forms or ranges; so are
# dashes in `10%–20%`. A second hyphen in `--34` is not a minus sign either.
_NUMBER_RE = re.compile(
    r"(?P<sign>(?<![A-Za-z0-9_.,+\-%‰°])[-+])?"
    r"(?P<mantissa>\d+(?:,\d{3})*(?:\.\d+)?)"
    # Ordinal suffixes: `1`, `2`, `3`, `10` in `1st`/`2nd`/`3rd`/`10th` are numerical values, and "st" is just
    # Notation. If you don’t eat it here, it will be used as a unit (`st`) and attached to the numerical value. Once the writing methods on both sides of the Chinese and English are inconsistent,
    # (`1st` vs "first") doesn't match up.
    r"(?:st|nd|rd|th)?"
    r"(?:\s*[×xX*]\s*10\s*(?:\^|\*\*)?\s*\{?\s*(?P<exp>[-+]?\d+)\s*\}?)?"
)

# Magnitude suffix: `36M`, `4.5 million` are the same number as "36 million" and "4.5 million", but the notation is different - converted to
# Compare again with the same value, otherwise "about 4.5 million sentence pairs" will be judged as "lost 4.5". Lowercase `m`/`b`/`t` and lowercase `t`
# None will be accepted: `5 m` is meters, `5 mb` is megabytes, written in uppercase or `k` is the common abbreviation of magnitude in papers.
# A single letter must be close to the number (`36M`) and cannot be followed by `B`/`b` (that is already a storage unit of `MB`/`kb`,
# The concatenated text copied from the table `50kWetraining` has no spaces. Relaxing it to "no letters" will make the source and text in the same place
# One side of the translation is calculated as 50,000, and the other side is calculated as 50, reporting missing out of thin air); one space is allowed for whole words and Chinese, Japanese and Korean magnitude words.
# Use `(?![a-z_])` after the whole word instead of `\b`: in papers, magnitude words are often written directly with units (`19.6billionFLOPs`),
# `\b` is not true between `n` and `F`, the source side misses the conversion, but the translation side does the conversion, and the two sides do not match up.
_MAGNITUDE_RE = re.compile(
    r"(?:\s?(?:[Tt]housand|[Mm]illion|[Bb]illion)(?![a-z_])|\s?[万亿]|[KMBk](?![Bb]))"
)
_MAGNITUDE_SCALE = {
    "thousand": 3, "million": 6, "billion": 9,
    "k": 3, "K": 3, "M": 6, "B": 9,
    "万": 4, "亿": 8,
}

# How to write ordinal numbers in Chinese: The ranking in Chinese usually does not have Arabic numerals ("won the first place", "won the championship for the first time"), but the English side has
# Classify `1st` as `1`. If it is not filled in here, it will become a false deletion of "it is present in the source but not in the translation". Only covers single words one to ten and
# "For the first time/first time": Once Chinese numerals are combined (twenty-one, three hundred), they almost only appear in independent numerals. Expanding to the full number will cause the opposite.
# It is easy to misunderstand other uses of words such as "one" and "ten" as numbers.
_CJK_ORDINAL_RE = re.compile("第[一二三四五六七八九十]|首[次度]")
_CJK_ORDINAL_VALUE = {
    "第一": "1", "第二": "2", "第三": "3", "第四": "4", "第五": "5",
    "第六": "6", "第七": "7", "第八": "8", "第九": "9", "第十": "10",
    "首次": "1", "首度": "1",
}

# "Numerical + dimension": `2-dimensional` is often translated as "two-dimensional". The Chinese side does not write Arabic numerals, but the English side has been classified as `2`.
# If you don’t fill it in here, it’s a false missing. Only recognize the combination of "dimensional": expanding to "two stages" and "three types" will lead to "one stage" and "consistent"
# Treat ordinary words as numbers, and the potential for accidental damage will be greater than the benefits.
_CJK_DIM_RE = re.compile("[一两二三四五六七八九十]维")
_CJK_DIM_VALUE = {
    "一维": "1维", "两维": "2维", "二维": "2维", "三维": "3维", "四维": "4维",
    "五维": "5维", "六维": "6维", "七维": "7维", "八维": "8维", "九维": "9维",
    "十维": "10维",
}

# Parallel values share the suffix: "billion" in `15.3/19.6 billion` manages two numbers at the same time, and is written in Chinese as "153/196 billion"
# The same is true. The suffix is only attached to the number on the right, and the one on the left becomes the unconverted `15.3`, which is converted from the one on the right
# `19600000000` is not correct, and a missing point is reported out of thin air. The connector must be exactly between two values, with no other words in between:
# `100 apples and 5 mg` do not come in (septum `apples`).
#
# Divided into two categories: symbolic connections (`/`, `~`, `-`, `, `). The whole is a ratio/range expression, and the suffix is shared unconditionally; parallel
# Connectives (`and`/`to`/`or`/` and `/`to`/`to`) are two quantities that are juxtaposed, and the suffixes are shared (`between .3 and .6%`,
# `20 to 30 million`), but **not sharing the one-letter abbreviation** that follows the number** - the `k` of `16k` keeps to itself, otherwise
# The year in `VOC 2007 and 16ktrainval` will be multiplied to `2007000`, and a missing part will be reported out of thin air.
_SHARED_SUFFIX_GAP_RE = re.compile(r"\s*(?:/|~|-|、)\s*")
_JOINT_GAP_RE = re.compile(r"\s*(?:and|to|or|和|至|到)\s*")

# The comma in the pure numeric string enclosed in brackets (`{224,256,384,480,640}`, `[41, 13]`, `(1, 2, 3)`) is
# separator, not thousands. Once the product is line-wrapped at this comma, the entire string will be cut into "first half + second half",
# The source is a continuous thousandth place. If the two sides don't match up, it will be reported as missing - so first spread these commas into spaces before extracting.
# Only look at strings "with brackets consisting only of numbers, commas, dots, and spaces": `(a, b)`, `[Figure 1, 2]` are not touched.
_BRACKET_LIST_RE = re.compile(r"[\{\(\[]\d[\d\s,.]*[\}\)\]]")

# Unit literal: Only recognize the longest match of the following writing methods. If you can't recognize it, just assume "there is no unit" - it is better to check less,
# Nor can the letters in `3` or `5 miles` be regarded as units, as this will cause patches of false deletions.
_CJK_UNITS = (
    "毫秒", "微秒", "纳秒", "分钟", "小时", "赫兹", "分贝", "像素", "摩尔",
    "厘米", "毫米", "千米", "公里", "纳米", "微米", "千克", "公斤", "毫克",
    "秒", "天", "米", "克", "吨", "伏", "安", "瓦", "焦", "帕", "开", "牛",
)
# Line breaks are allowed within Chinese units: `224 pixels` are backfilled into `224 pixels` + `pixels` (Chinese can be between any two characters
# line break), read back as `224 pixels`. If you don't let it pass, "the unit is still there, but it was cut by a line break" and it will be reported as a lost unit.
# Long units are ranked first, ensuring that `milliseconds` is hit before `seconds`.
_UNIT_RE = re.compile(
    r"\s*(%|‰|℃|℉|°[CFcf]?|[A-Za-zμµ][A-Za-zμµ]{0,3}|"
    + "|".join(r"\s*".join(unit) for unit in sorted(_CJK_UNITS, key=len, reverse=True))
    + r")"
)

# Different ways of writing units are grouped into the same token: when Chinese and English are mixed, `5 mm` and `5 mm` are the same "value + unit".
# It's only a problem if you lose the unit as well.
_UNIT_ALIASES: dict[str, str] = {
    "%": "%", "‰": "‰", "°": "°", "°c": "°C", "℃": "°C", "°f": "°F", "℉": "°F",
    "s": "s", "sec": "s", "秒": "s", "ms": "ms", "毫秒": "ms", "us": "us", "μs": "us",
    "微秒": "us", "ns": "ns", "纳秒": "ns",
    "min": "min", "分钟": "min", "h": "h", "hr": "h", "hour": "h", "小时": "h",
    "day": "day", "天": "day",
    "m": "m", "米": "m", "cm": "cm", "厘米": "cm", "mm": "mm", "毫米": "mm",
    "km": "km", "千米": "km", "公里": "km", "nm": "nm", "纳米": "nm",
    "um": "um", "μm": "um", "微米": "um",
    "g": "g", "克": "g", "kg": "kg", "千克": "kg", "公斤": "kg", "mg": "mg", "毫克": "mg",
    "t": "t", "吨": "t",
    "hz": "Hz", "赫兹": "Hz", "khz": "kHz", "mhz": "MHz", "ghz": "GHz",
    "db": "dB", "分贝": "dB", "dbm": "dBm", "dpi": "dpi", "ppi": "ppi",
    "px": "px", "像素": "px", "bit": "bit", "kb": "KB", "mb": "MB", "gb": "GB", "tb": "TB",
    "v": "V", "伏": "V", "kv": "kV", "mv": "mV",
    "a": "A", "安": "A", "ma": "mA", "w": "W", "瓦": "W", "kw": "kW", "mw": "MW",
    "j": "J", "焦": "J", "kj": "kJ", "pa": "Pa", "帕": "Pa", "kpa": "kPa", "mpa": "MPa",
    "k": "K", "开": "K", "n": "N", "牛": "N", "mol": "mol", "摩尔": "mol",
    "ev": "eV", "kev": "keV", "mev": "MeV", "gev": "GeV", "fps": "FPS",
    "flops": "FLOPs", "macs": "MACs", "rpm": "rpm",
}


@dataclass(frozen=True)
class QualityReport:
    """The quality index of a round of backfilling. `*_ratio` is always based on "the number of blocks that are truly meaningful in the denominator".

    Page number caliber: `blank_pages` / `untranslated_pages` is consistent with the rest of the contract page numbers and is **0 base** (`block_id`
    The prefix is also base 0); `warnings` is a copy for people to read, and the "Nth page" inside is written in base **1. The difference between the two is 1
    This is done deliberately, do not convert them into each other.
    """

    source_pages: int
    output_pages: int
    translatable: int
    written: int
    untranslated: tuple[str, ...] = ()
    overflow: tuple[str, ...] = ()
    missing_glyph: tuple[str, ...] = ()
    min_size_hits: tuple[str, ...] = ()
    # The output font size is less than the original block font size `settings.qa_font_shrink_ratio` block. `min_size_hits` only catches "shrunk to
    #The minimum font size bottoms out" is the extreme, and we cannot see the more common and more harmful situation of "generally being reduced by one step", which also hurts readability.
    font_shrink_hits: tuple[str, ...] = ()
    # Inline formulas cannot be wrapped around, and the entire block of original text is retained. Separate from `untranslated`: these chunks are "untranslated" rather than
    # "Not translated", the model translation and placeholder are both good, and retaining the original text in the product is a deliberate safe fallback.
    formula_layout_failed: tuple[str, ...] = ()
    # The glyphs in the formula retention area (`Block.math_rects`: deliberately not erased when backfilled, leaving the formula glyphs in place in the product) are no longer
    # Blocks left in the product as is. `formula_layout_failed` only covers the safety of "cannot be arranged, keep the original text in its entirety"
    # Fallback, when the formula is covered by the translation or erased by mistake, it turns green - this is an independent evidence collection.
    math_zone_drift: tuple[str, ...] = ()
    residual_english: tuple[str, ...] = ()
    placeholder_mismatch: tuple[str, ...] = ()
    # Three-paragraph number verification (source → model translation → final PDF). Remember the block number rather than the number itself: there may be several numbers,
    # What the frontend really wants is "which block to look at".
    numbers_rewrite_lost: tuple[str, ...] = ()
    numbers_output_lost: tuple[str, ...] = ()
    numbers_units_lost: tuple[str, ...] = ()
    blank_pages: tuple[int, ...] = ()
    untranslated_pages: tuple[int, ...] = ()
    non_target_drift: float | None = None
    # Compare with `non_target_drift` the "same coordinate word center" of the same batch of words: when the entire line is squeezed out and the upper and lower positions are misaligned, the word frequency can be one
    # Not bad, this item is only visible. Both together are None (the source file cannot be read).
    position_drift: float | None = None
    # Terminology compliance: `glossary_terms_expected` is "the number of terms that should use the agreed translation method" (the block that is actually written into the product this round
    # × The terms hit by `raw_text` in this block), `glossary_violations` are the details where the translation is not written according to the agreed translation method.
    # Don’t go with the `residual_english` kind of "you can’t judge it if it exists": Failure to comply with a few terms and failure to translate the entire block are two different things.
    # Ratios tell the story (`plan_up.md` §3 "Terminology Compliance").
    glossary_terms_expected: int = 0
    glossary_violations: tuple[str, ...] = ()
    file_growth: float = 1.0
    warnings: tuple[str, ...] = ()

    @property
    def page_count_match(self) -> bool:
        return self.source_pages == self.output_pages

    @property
    def untranslated_ratio(self) -> float:
        return _ratio(len(self.untranslated), self.translatable)

    @property
    def overflow_ratio(self) -> float:
        return _ratio(len(self.overflow), self.written)

    @property
    def min_size_ratio(self) -> float:
        return _ratio(len(self.min_size_hits), self.written)

    @property
    def font_shrink_ratio(self) -> float:
        return _ratio(len(self.font_shrink_hits), self.written)

    @property
    def formula_layout_failed_ratio(self) -> float:
        # Use the number of translatable blocks in the denominator: these blocks are not written at all, and using `written` as the denominator will underestimate the proportion.
        return _ratio(len(self.formula_layout_failed), self.translatable)

    @property
    def residual_english_ratio(self) -> float:
        return _ratio(len(self.residual_english), self.written)

    @property
    def placeholder_ok_ratio(self) -> float:
        return 1.0 - _ratio(len(self.placeholder_mismatch), self.written)

    @property
    def glossary_compliance(self) -> float:
        # When there is no term that should be used, it is 1.0: there is no agreement to violate, which is not the same as "checked 0 items", and should not be reported as 0.
        return 1.0 - _ratio(len(self.glossary_violations), self.glossary_terms_expected)

    def as_dict(self) -> dict[str, object]:
        return {
            "source_pages": self.source_pages,
            "output_pages": self.output_pages,
            "page_count_match": self.page_count_match,
            "translatable": self.translatable,
            "written": self.written,
            "untranslated": list(self.untranslated),
            "untranslated_ratio": round(self.untranslated_ratio, 4),
            "overflow": list(self.overflow),
            "overflow_ratio": round(self.overflow_ratio, 4),
            "missing_glyph": list(self.missing_glyph),
            "min_size_hits": list(self.min_size_hits),
            "min_size_ratio": round(self.min_size_ratio, 4),
            "font_shrink_hits": list(self.font_shrink_hits),
            "font_shrink_ratio": round(self.font_shrink_ratio, 4),
            "formula_layout_failed": list(self.formula_layout_failed),
            "formula_layout_failed_ratio": round(self.formula_layout_failed_ratio, 4),
            "math_zone_drift": list(self.math_zone_drift),
            "residual_english": list(self.residual_english),
            "residual_english_ratio": round(self.residual_english_ratio, 4),
            "placeholder_mismatch": list(self.placeholder_mismatch),
            "placeholder_ok_ratio": round(self.placeholder_ok_ratio, 4),
            "numbers_rewrite_lost": list(self.numbers_rewrite_lost),
            "numbers_output_lost": list(self.numbers_output_lost),
            "numbers_units_lost": list(self.numbers_units_lost),
            "blank_pages": list(self.blank_pages),
            "untranslated_pages": list(self.untranslated_pages),
            "non_target_drift": (
                None if self.non_target_drift is None else round(self.non_target_drift, 4)
            ),
            "position_drift": (
                None if self.position_drift is None else round(self.position_drift, 4)
            ),
            "file_growth": round(self.file_growth, 3),
            "glossary_terms_expected": self.glossary_terms_expected,
            "glossary_violations": list(self.glossary_violations),
            "glossary_compliance": round(self.glossary_compliance, 4),
            "warnings": list(self.warnings),
        }


def _ratio(count: int, total: int) -> float:
    return count / total if total > 0 else 0.0


def _file_size(path: str | Path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def _looks_english(text: str) -> bool:
    """"Almost no Chinese characters can be seen" in the backfilled block is considered residual English.

    In the early days, `latin / (latin + cjk) > 0.5` was used to determine, which would cause systematic false positives in technical texts:
    "When K=1, SubspaceAD, AnomalyDINO and FoundAD achieve I-AUROC of MVTec-AD with 0.979,
    "0.970 and 0.966 are ahead." The entire sentence is in Chinese, but the model name and indicator abbreviation make up 58% of the Latin letters, so it was sentenced to
    "Remaining English". This is the case for 25 of the 35 "residual English" blocks in the actual test, and the residual rate was raised to 24% and crossed the line.

    The characteristic of the blocks that have not been translated is that there is no Chinese in the whole block (the model returns the original text as it is), so the Chinese characters are counted directly here.
    """
    latin = len(_LATIN_RE.findall(text))
    if latin < _RESIDUAL_MIN_LETTERS:
        return False
    return len(_CJK_RE.findall(text)) <= _RESIDUAL_MAX_CJK


def _words_outside(page: fitz.Page, changed: list[fitz.Rect]) -> list[str]:
    """Words on the page that are "not within the allowed variation area".

    Erase takes effect according to the entire rectangle, and words that partially overlap with the rectangle will also be cleared together, so `intersects` is used here.
    instead of `contains`, otherwise half a word on the boundary will be misjudged as a drift.
    """
    words: list[str] = []
    for x0, y0, x1, y1, text, *_ in page.get_text("words"):
        rect = fitz.Rect(x0, y0, x1, y1)
        if any(rect.intersects(box) for box in changed):
            continue
        words.append(text)
    return words


def _tokens_outside(page: fitz.Page, changed: list[fitz.Rect]) -> list[tuple[str, int, int]]:
    """Same as `_words_outside`, but each word band is quantized to the word center coordinates of the `_POSITION_QUANTUM` grid.

    The position is used for drifts such as "the number of words is exactly the same, but the position has moved" (the entire line is squeezed out, misaligned up and down). Quantification is for
    Absorb sub-point jitter from rewritten content streams: true misalignment is often dozens of points, and the two are not confused.
    """
    tokens: list[tuple[str, int, int]] = []
    for x0, y0, x1, y1, text, *_ in page.get_text("words"):
        rect = fitz.Rect(x0, y0, x1, y1)
        if any(rect.intersects(box) for box in changed):
            continue
        tokens.append((text, _quantize((x0 + x1) / 2), _quantize((y0 + y1) / 2)))
    return tokens


def _quantize(value: float) -> int:
    return round(value / _POSITION_QUANTUM)


def _chars(page: fitz.Page) -> list[tuple[str, fitz.Rect]]:
    """Each character on the page and its bbox.

    The protected area is checked by **character** instead of by word: there are often no spaces in the formula, and PyMuPDF will extract the entire formula into one word.
    Once the heart of the word falls outside the reserved area, the entire paragraph cannot be retrieved; each character has its own bbox, which matches the typesetting unit.
    """
    found: list[tuple[str, fitz.Rect]] = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            for span in line.get("spans", ()):
                for char in span.get("chars", ()):
                    x0, y0, x1, y1 = char["bbox"]
                    found.append((char["c"], fitz.Rect(x0, y0, x1, y1)))
    return found


def _chars_in(chars: list[tuple[str, fitz.Rect]], rect: fitz.Rect) -> list[tuple[str, int, int]]:
    """Non-whitespace characters whose entire character falls within a rectangle (outside the boundary does not exceed `_MATH_ZONE_CONTAIN`), the coordinates are quantized into a grid.

    The criterion is "the whole word is within the area", not "the center of the word is within the area": the reserved area is a tight bounding box spanning the formula, and adjacent text lines will be
    On its boundary - the formula spans about one and a half lines high, the text shape crosses the boundary by 4.8 points, but the center of the word is still within the area; after the translation is rearranged, these words
    They will definitely change accordingly, and judging by the word center will treat them as "formulas being erased". The formula's own glyphs fit perfectly with the bounding box
    (The actual measured out-of-bounds value is 0.0). It is required that the entire character will not miss any truly erased glyph in the area.
    """
    tokens: list[tuple[str, int, int]] = []
    for char, box in chars:
        if not char.strip():
            continue
        overrun = max(rect.x0 - box.x0, rect.y0 - box.y0, box.x1 - rect.x1, box.y1 - rect.y1)
        if overrun > _MATH_ZONE_CONTAIN:
            continue
        center = fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
        tokens.append((char, _quantize(center.x), _quantize(center.y)))
    return tokens


def _page_coverage(layout: DocumentLayout) -> dict[int, str]:
    """Page-level translatability coverage: Pages with "text but zero translatable blocks" → the main reason why these blocks are skipped.

    Only the blocks in `written` cannot see the real lesions: once the block is judged as `skip_translate` in the extraction phase,
    It does not participate in translation and backfilling at all, so "Failed 0 / Untranslated 0" is all green, and there is not even half a Chinese sentence on the page.
    Page-level coverage is independently recalculated here, changing the situation from silent to pointing to a specific page.

    Attached is the skip reason instead of just giving the page number: when the whole page is a reference, the skip is after `skip_references` is opened
    Normal result; the reason is placed in the alarm, so that the user can distinguish between "this is what I want" and "this is a misjudgment".
    """
    zero_coverage: dict[int, str] = {}
    for page in layout.pages:
        has_content = False
        translatable = 0
        reasons: Counter[str] = Counter()
        for block in page.blocks:
            if block.translatable:
                translatable += 1
            else:
                reasons[block.skip_reason or "unknown"] += 1
            if len(_LATIN_RE.findall(block.raw_text)) >= _PAGE_CONTENT_MIN_LETTERS:
                has_content = True
        if has_content and translatable == 0 and reasons:
            zero_coverage[page.page] = reasons.most_common(1)[0][0]
    return zero_coverage


def _measure_region_drift(
    source_doc: fitz.Document | None,
    output_doc: fitz.Document,
    written_by_page: dict[int, list[Block]],
) -> tuple[float | None, float | None]:
    """Text changes in non-target areas (places not rewritten in this round): word frequency drift rate, same-coordinate word center drift rate.

    This is a diagnostic item: the source file cannot be read, which only makes these two items "untestable" (returns None), and cannot in turn make a copy that has been generated.
    A good product is judged as a failure.

    The two things are done in the same page cycle, because they are two sides of the same blind spot: the word frequency difference only looks at the **number**, and the entire line remains in place
    When moving, the number can be exactly the same; only by comparing the words with the same coordinates can you see that "the words are still there, but the position has changed." Caliber and word frequency difference
    Consistently, according to the multi-set difference calculation, a moved word is recorded once on both sides of "the original position is missing" and "the new position is more".
    """
    if source_doc is None:
        return None, None
    before: Counter[str] = Counter()
    after: Counter[str] = Counter()
    before_at: Counter[tuple[str, int, int]] = Counter()
    after_at: Counter[tuple[str, int, int]] = Counter()
    for page_number in range(min(source_doc.page_count, output_doc.page_count)):
        source_page = source_doc[page_number]
        # Allowed change area = blocks that have been actually rewritten in this round; once erasure affects neighboring text, it can be seen immediately here.
        changed = [
            fitz.Rect(to_mupdf_bbox(source_page, block.bbox))
            for block in written_by_page.get(page_number, [])
        ]
        before.update(_words_outside(source_page, changed))
        after.update(_words_outside(output_doc[page_number], changed))
        before_at.update(_tokens_outside(source_page, changed))
        after_at.update(_tokens_outside(output_doc[page_number], changed))
    total = sum(before.values())
    if not total:
        return 0.0, 0.0
    drift = sum((before - after).values()) + sum((after - before).values())
    moved = sum((before_at - after_at).values()) + sum((after_at - before_at).values())
    return drift / total, moved / total


def _zone_chars_changed(
    before: list[tuple[str, int, int]], after: list[tuple[str, int, int]]
) -> bool:
    """Whether the characters in the reserved area are still intact (the coordinate jitter of ±1 grid after quantization is allowed).

    Relaxing one frame is for rewriting the content flow: the unerased glyphs will be reserialized, and the floating point coordinates will have sub-point jitter, just under the
    Just flip one square on the grid line. If the formula is covered or removed by the translation, the entire set of characters will not match, and there will be no confusion between the two situations. In the product
    The extra characters (the translation is pushed into the reserved area) are also counted as changes.
    """
    remaining = Counter(after)
    for char, qx, qy in before:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                key = (char, qx + dx, qy + dy)
                if remaining[key]:
                    remaining[key] -= 1
                    break
            else:
                continue
            break
        else:
            return True
    return any(remaining.values())


def _math_zone_drift(
    source_doc: fitz.Document | None,
    output_doc: fitz.Document,
    written_by_page: dict[int, list[Block]],
) -> tuple[str, ...]:
    """The "glyphs are no longer left intact in the product" block in the inline formula retention area.

    The reserved area (`Block.math_rects`) is deliberately not erased in `rewrite_pdf`, so that the formula glyphs remain in place in the product, and the translation
    Around the row. It falls within the "allowed change area" of the block, and both word frequency and position drift regard it as one of its own and skip it - the formula is translated
    When covered or accidentally wiped, the upstream report is all green. Here, check by **character** alone: there are often no spaces in the formula, and the entire formula will be extracted by words.
    As a word, once the heart of the word falls outside the area, the entire paragraph cannot be retrieved; each character has its own bbox, which matches the typesetting unit.

    If the source side cannot get the reserved area of readable characters (vector formulas, embedded images), skip it directly: there are no verifiable glyphs there, so it’s hard to compare.
    Only the adjacent text that wraps to the side will be counted as "extra words in the protected area". If the source file cannot be read, empty will be returned - "untestable" caused by
    The None expression of `_measure_region_drift` is not reported repeatedly here.
    """
    if source_doc is None:
        return ()
    drifted: list[str] = []
    for page_number in range(min(source_doc.page_count, output_doc.page_count)):
        blocks = [b for b in written_by_page.get(page_number, []) if b.math_rects]
        if not blocks:
            continue
        source_page = source_doc[page_number]
        source_chars = _chars(source_page)
        output_chars = _chars(output_doc[page_number])
        for block in blocks:
            changed = False
            for rects in block.math_rects.values():
                if changed:
                    break
                for rect in rects:
                    # The source and product pages are geometrically consistent (backfilling does not change the page frame and rotation), use the mapping of the source page to convert the same
                    # PDF user space rectangles are placed in the same set of coordinates.
                    box = fitz.Rect(to_mupdf_bbox(source_page, rect))
                    before = _chars_in(source_chars, box)
                    if not before:
                        continue
                    if _zone_chars_changed(before, _chars_in(output_chars, box)):
                        changed = True
                        break
            if changed:
                drifted.append(block.block_id)
    return tuple(drifted)


# The product reads back the character form of the text: ToUnicode embedded in TTF will extract ASCII `-` back to U+00AD (soft hyphen),
# If it is not mapped back, `2-3%` will be read as `23%`, and a missing number will be reported out of thin air.
_SOFT_HYPHEN_TRANS = str.maketrans({"\u00ad": "-"})


def _layout_text(text: str) -> str:
    """Normalize text into a format-independent form: map soft hyphens, and remove all whitespace.

    This is the second readback method of digital verification, which is complementary to "read as is". `TextWriter` subparagraph text
    `get_text("text")` inserts `\\n` between paragraphs (`arXiv:1506.02640v5` is read as `arX\\niv:\\n150\\n6.02640v5`),
    And it is indistinguishable from the real spaces in the original text in the read-back result; just folding into a single space is not enough - folding the numbers separated by line breaks
    Finally, there are still two mismatched tokens (`150 6.02640v5`). After deleting all the blank spaces, no matter how many paragraphs are split into the same place,
    All spell back the same sequence of characters. The cost is that two unrelated numbers at the line break will be glued into one large number (`8`, `2` will be glued into
    `82`), so it is only used as a reference caliber: if both calibers are not read correctly, it will be recognized as missing.
    """
    return _WS_RE.sub("", text.translate(_SOFT_HYPHEN_TRANS))


def _strip_placeholders(text: str) -> str:
    """Remove the formula/reference **placeholder itself**, and unify the writing of positive and negative signs, leading decimals, commas and numerals in bracket lists.

    The placeholder is in the shape of `[MATH_1]`, and the number is the serial number we issued ourselves. It is neither content nor a number; if not deleted, it will be
    "Which formula" is pretended to be a number in the text. The real numbers in the formula are guaranteed by "the formula retains the original font shape" and does not fall under this control.
    ——Otherwise, each protected formula will report a bunch of false deficiencies.
    """
    text = _TYPESET_SIGN_GAP_RE.sub(lambda m: _MINUS_TRANS[ord(m.group(0)[0])], text)
    text = PLACEHOLDER_RE.sub(" ", text).translate(_MINUS_TRANS)
    text = _LEADING_DOT_RE.sub("0.", text)
    text = _BRACKET_LIST_RE.sub(lambda m: m.group(0).replace(",", " "), text)
    text = _CJK_ORDINAL_RE.sub(lambda m: _CJK_ORDINAL_VALUE[m.group(0)], text)
    text = _CJK_DIM_RE.sub(lambda m: _CJK_DIM_VALUE[m.group(0)], text)
    return _WS_RE.sub(" ", text).strip()


def _unit_after(text: str, pos: int) -> str:
    match = _UNIT_RE.match(text[pos : pos + 8])
    if not match:
        return ""
    raw = _WS_RE.sub("", match.group(1)).lower().replace("μ", "u").replace("µ", "u")
    return _UNIT_ALIASES.get(raw, "")


def _magnitude(text: str, pos: int) -> tuple[int, int, bool]:
    """The magnitude suffix after the reading value returns `(magnitude index, the end position of the suffix, whether it is a single-letter abbreviation that follows the number)`.

    The third value is only used for "shared suffixes": `16k` This abbreviation only belongs to itself and cannot be lent to the number on the left by the coordinating conjunction.
    """
    match = _MAGNITUDE_RE.match(text, pos)
    if not match:
        return 0, pos, False
    raw = match.group(0).strip()
    return _MAGNITUDE_SCALE.get(raw) or _MAGNITUDE_SCALE[raw.lower()], match.end(), len(raw) == 1


def _scaled(number: str, scale: int) -> str:
    """Convert mantissas such as `4.5` into literals of the same value (`4500000`) according to `10**scale`.

    Use `Decimal` instead of floating point: acceptance must be compared based on strings, and the floating point result of `4.5 * 10**6` will have errors.
    Can't match the integers on the Chinese side.
    """
    value = Decimal(number).scaleb(scale)
    if value == value.to_integral_value():
        return str(value.quantize(Decimal(1)))
    return format(value, "f")


def _number_tokens(text: str) -> Counter[tuple[str, str]]:
    """The "value + unit" multiset in the text: `1,234` is classified as `1234`, `−5` is classified as `-5`, `4.5 million` is classified as `4500000`.

    The numerical value and the unit are tied into a pair: if `5 mm` becomes `5`, the unit is lost; if `5 mm` is written as `5 cm`, the unit is changed.
    Neither should be overshadowed by "the numbers are still there". When you want to report "which number is missing", use `_numbers_only` to remove the value axis.
    """
    cleaned = _E_NOTATION_RE.sub(lambda m: "×10^" + m.group(1), _strip_placeholders(text))
    # Whether the numerical value, magnitude index, unit, starting point, end point, and suffix are "single-letter abbreviations that closely follow the numbers"
    found: list[tuple[str, int, str, int, int, bool]] = []
    for match in _NUMBER_RE.finditer(cleaned):
        number = match.group("mantissa").replace(",", "")
        scale = 0
        glued = False
        if match.group("exp"):
            number = f"{number}e{match.group('exp').lstrip('+')}"
            end = match.end()
        else:
            # The magnitude suffix must be eaten before finding the unit, otherwise the `M` in `2.5M` will be pasted as "meter".
            scale, end, glued = _magnitude(cleaned, match.end())
        if match.group("sign") == "-":
            number = "-" + number
        found.append((number, scale, _unit_after(cleaned, end), match.start(), end, glued))

    tokens: Counter[tuple[str, str]] = Counter()
    # Go from right to left, and let the number on the left borrow the suffix of the number on the right. After borrowing it once, you still have to pass to the left (`1/2/3 mm`).
    # So what is recorded is "the final suffix used for the number on the right", not the one written by itself.
    inherited: tuple[int, str, bool] | None = None
    right_start = -1
    for number, scale, unit, start, end, glued in reversed(found):
        if inherited is not None:
            gap = cleaned[end:right_start]
            # Symbolic connections are shared unconditionally; coordinating connectives are shared, but single-letter abbreviations are not borrowed (see `_JOINT_GAP_RE`).
            if _SHARED_SUFFIX_GAP_RE.fullmatch(gap) or (
                _JOINT_GAP_RE.fullmatch(gap) and not inherited[2]
            ):
                scale, unit = inherited[0], inherited[1]
        tokens[(_scaled(number, scale) if scale else number, unit)] += 1
        inherited = (scale, unit, glued)
        right_start = start
    return tokens


def _numbers_only(tokens: Counter[tuple[str, str]]) -> Counter[str]:
    numbers: Counter[str] = Counter()
    for (number, _unit), count in tokens.items():
        numbers[number] += count
    return numbers


def _missing(before: Counter[str], after: Counter[str]) -> int:
    """There is a quantity in `before` and an incomplete quantity in `after` (multiple set differences, only look at the missing side)."""
    return sum(max(0, count - after.get(key, 0)) for key, count in before.items())


def _units_missing(before: Counter[tuple[str, str]], after: Counter[tuple[str, str]]) -> int:
    """The quantity where the value is still there but the unit is missing. The missing value itself is reported to `_missing`, and the number is not repeated here."""
    total = 0
    for (number, unit), count in before.items():
        if unit:
            total += max(0, count - after.get((number, unit), 0))
    return total


def number_gaps(blocks: dict[str, Block], translations: dict[str, str]) -> dict[str, list[str]]:
    """The first paragraph checks: whether the model has changed the number. Compare the **mask text** and the translation, and return "block number → lost value".

    Use `masked_text` instead of `raw_text`: formulas and references have been replaced by placeholders, and the placeholders on both sides are one-to-one,
    Here we only focus on the text and figures. Skipped blocks (tables, references, formula blocks) should not be rewritten in the first place and are not involved.

    The value itself is separated using `_numbers_only` (`5 mm` and `5` both count as "5 is still there"): This paragraph only answers "The model has
    "No moving numbers." The unit relationship is left to be checked in the translation → product section, otherwise the same unit issue will be reported once in each of the two sections.

    Keep the literal value instead of just returning the block number: the alarm only cares about the block number, and the acceptance report also tells people which number was lost.
    """
    gaps: dict[str, list[str]] = {}
    for block_id, block in blocks.items():
        if not block.translatable:
            continue
        translated = translations.get(block_id)
        if not translated:
            continue
        missing = _numbers_only(_number_tokens(block.masked_text)) - _numbers_only(
            _number_tokens(translated)
        )
        if missing:
            gaps[block_id] = sorted(missing.elements())
    return gaps


def _model_number_loss(blocks: dict[str, Block], translations: dict[str, str]) -> list[str]:
    """The first paragraph only needs the block number for verification (alarms are reported in blocks), and the literal value is given to the caller of `number_gaps`. """
    return list(number_gaps(blocks, translations))


def _glossary_compliance(
    glossary: Glossary,
    blocks: dict[str, Block],
    written: set[str],
    translations: dict[str, str],
) -> tuple[int, tuple[str, ...]]:
    """Term compliance: return `(number of items that should use the agreed translation, violation details)`.

    "Should be used" = the block actually written into the product in this round * the term hit by the original text of the block. Both calibers were chosen deliberately:

    - Press `raw_text` to determine hit, do not look at `masked_text`. The mask will replace the inline formula with a placeholder, and the term will fall into the formula
      When nearby, it does not exist in the mask text at all; the glossary is a full-text asset, and if it is written in the source text, it should be translated according to the agreement. For the same reason, it is not reused.
      The batch of terms selected by the upstream - that is the readme to be avoided when "the log says it is successful, but the product is actually wrong" (`plan_up.md`
      §2②). The cost is that the truncated terms in `glossary_max_terms` will also be included, which is something that should be changed in the pipeline.
    - Only look at blocks in `written`. Blocks that retain the original text (`untranslated`) have been reported in residual English and untranslated rates.
      Remember again here just counting the same question twice.

    Whether it is adhered to or not depends only on whether `Term.target` appears in the translation as it is. Synonymous variants are not supported: what is written in the agreed translation method?
    That is, to relax it into a "list of allowed translations", you must first have that list (see `plan_up.md` §3 "Terminology Compliance").
    """
    expected = 0
    violations: list[str] = []
    for block_id in sorted(written):
        block = blocks.get(block_id)
        translation = translations.get(block_id, "")
        if block is None or not translation:
            continue
        for term in glossary.entries:
            if not term.matches(block.raw_text):
                continue
            expected += 1
            if not term.target_matches(translation):
                violations.append(f"{block_id} {term.source}→{term.target}")
    return expected, tuple(violations)


def audit(
    source_pdf: str | Path,
    output_pdf: str | Path,
    layout: DocumentLayout,
    ctx: DocumentContext,
    translations: dict[str, str],
    rewrite: RewriteReport,
    settings: Settings,
    glossary: Glossary | None = None,
) -> QualityReport:
    """Review the output PDF and backfill report, and return the quality indicators and alarm list.

    When the output PDF cannot be read, an `OSError` will be thrown directly - that is a real exception (backfilling the file just finished),
    The caller should log rather than treat it as "no problem".

    `glossary` reads from `settings.glossary_path` by default, which is the same set of loading logic as `pipeline.run`.
    Deliberately not to take the glossary in memory from the upstream: the term compliance rate answers "whether the translation in the product is followed", use
    Eliminating the batch of terms selected by the upstream is equivalent to letting it score itself.
    """
    blocks = {block.block_id: block for block in layout.iter_blocks()}
    translatable = sum(1 for block in blocks.values() if block.translatable)
    written = set(rewrite.written)
    zero_coverage = _page_coverage(layout)
    untranslated_pages = tuple(sorted(zero_coverage))

    # Placeholder completeness rate: only check blocks that have been "written into the product". If writing is rejected due to inconsistent placeholders during the backfill phase, those blocks will fall into
    # `untranslated`, not repeated here. This item is an independent recalculation and is used to detect the failure of the backfill's own verification.
    placeholder_mismatch = tuple(
        block_id
        for block_id in rewrite.written
        if (block := blocks.get(block_id)) is not None
        and not ctx.check(block.masked_text, translations.get(block_id, "")).ok
    )

    # Terminology compliance: Only recognize the translations that are actually included in the product. `glossary` reads once according to the configured path by default - the same as `pipeline`
    # The same file is read before translation starts, but the reading timing is independent (QA does not rely on the upstream to send this batch of terms to the model).
    if glossary is None:
        glossary = load_glossary(settings.glossary_path)
    glossary_terms_expected, glossary_violations = _glossary_compliance(
        glossary, blocks, written, translations
    )

    source_bytes = _file_size(source_pdf)
    output_bytes = _file_size(output_pdf)
    file_growth = output_bytes / source_bytes if source_bytes else 1.0

    written_by_page: dict[int, list[Block]] = {}
    for block_id in written:
        block = blocks.get(block_id)
        if block is not None:
            written_by_page.setdefault(block.page, []).append(block)

    residual_english: list[str] = []
    blank_pages: list[int] = []
    # The first paragraph of verification (source → model translation) does not need to open the product, it is calculated first; the last two paragraphs are calculated against the product in the page loop.
    numbers_rewrite_lost = _model_number_loss(blocks, translations)
    numbers_output_lost: list[str] = []
    numbers_units_lost: list[str] = []

    output_doc = fitz.open(str(output_pdf))
    try:
        source_doc = fitz.open(str(source_pdf))
    except Exception:
        # If the source file cannot be read, it only makes the drift item "untestable" (None), and cannot conversely judge the generated product as a failure.
        source_doc = None
    try:
        output_pages = output_doc.page_count
        for page_number, page in enumerate(output_doc):
            page_blocks = written_by_page.get(page_number, [])
            if page_blocks and not page.get_text("text").strip():
                blank_pages.append(page_number)
            for block in page_blocks:
                clip = fitz.Rect(to_mupdf_bbox(page, block.bbox))
                # Backfilling may borrow space from lower blank lines (see `rewrite_pdf.bottom_limit`),
                # so read down to the actual bottom edge of the written text rather than only the original bbox.
                # Older layout data has no `written_bottom`; fall back to the original block box in that case.
                bottom = rewrite.written_bottom.get(block.block_id)
                if bottom is not None:
                    clip.y1 = max(clip.y1, bottom)
                # `landed` means "actual landing": not what is written in the backfill report, but what can actually be read in the product.
                landed = page.get_text("text", clip=clip)
                if _looks_english(landed):
                    residual_english.append(block.block_id)
                # The second and third paragraphs: compare the "predicted written text" (model translation) with the "actual written text". The model was lost by itself
                # The numbers have been reported in the first paragraph. Here we only answer "Have the numbers in the translation actually been included in the product?"
                # Read both sides in two calibers (see `_layout_text`). Only if the two calibers are not read correctly is it really lost.
                # It’s not accurate to look at either side: under the original caliber, the number separated by lines (`1506` is read as `150\n6`) will be deceived into
                # False missing; under the blank removal method, two unrelated numbers (`8`, `2`) at the line break will be glued into a large number `82`.
                # In turn, false reports are missing. Only if the numbers are really lost will the conclusions on both sides be consistent.
                expected_text = translations.get(block.block_id, "")
                readings = (
                    (_number_tokens(expected_text), _number_tokens(landed)),
                    (_number_tokens(_layout_text(expected_text)), _number_tokens(_layout_text(landed))),
                )
                if all(_missing(_numbers_only(e), _numbers_only(a)) for e, a in readings):
                    numbers_output_lost.append(block.block_id)
                elif all(_units_missing(e, a) for e, a in readings):
                    # If the whole number is lost, it has already been reported above. Reporting the unit again is just saying the same thing twice.
                    numbers_units_lost.append(block.block_id)
        non_target_drift, position_drift = _measure_region_drift(
            source_doc, output_doc, written_by_page
        )
        math_zone_drift = _math_zone_drift(source_doc, output_doc, written_by_page)
    finally:
        if source_doc is not None:
            source_doc.close()
        output_doc.close()

    warnings = _collect_warnings(
        settings=settings,
        source_pages=layout.page_count,
        output_pages=output_pages,
        translatable=translatable,
        written=len(written),
        untranslated=rewrite.untranslated,
        overflow=rewrite.overflow,
        missing_glyph=rewrite.kept_missing_glyph,
        min_size_hits=rewrite.min_size_hits,
        font_shrink_hits=rewrite.font_shrink_hits,
        formula_layout_failed=rewrite.formula_layout_failed,
        order_blocked=rewrite.order_blocked,
        residual_english=tuple(residual_english),
        placeholder_mismatch=placeholder_mismatch,
        numbers_rewrite_lost=tuple(numbers_rewrite_lost),
        numbers_output_lost=tuple(numbers_output_lost),
        numbers_units_lost=tuple(numbers_units_lost),
        blank_pages=tuple(blank_pages),
        untranslated_pages=untranslated_pages,
        untranslated_page_reasons=zero_coverage,
        non_target_drift=non_target_drift,
        position_drift=position_drift,
        math_zone_drift=math_zone_drift,
        glossary_terms_expected=glossary_terms_expected,
        glossary_violations=glossary_violations,
        file_growth=file_growth,
        source_bytes=source_bytes,
    )
    if rewrite.ocr_layout_failed:
        warnings += (f"{len(rewrite.ocr_layout_failed)} 个扫描页文本块因识别或排版存在风险保留原图，译文可在对照栏核对",)
    uncertain = tuple(block.block_id for block in blocks.values() if block.skip_reason == "ocr-low-confidence")
    if uncertain:
        warnings += (f"{len(uncertain)} 处 OCR 识别不确定，已保留原图，请在问题列表定位核对",)
    if any(page.ocr_applied for page in layout.pages) and layout.stats.get("ocr_margin_mask", settings.ocr_margin_mask):
        warnings += ("扫描页启用了固定页边遮罩，可能漏掉贴边正文；请对照原文核查，必要时关闭 OCR_MARGIN_MASK 后重新抽取",)

    return QualityReport(
        source_pages=layout.page_count,
        output_pages=output_pages,
        translatable=translatable,
        written=len(written),
        untranslated=rewrite.untranslated,
        overflow=rewrite.overflow,
        missing_glyph=rewrite.kept_missing_glyph,
        min_size_hits=rewrite.min_size_hits,
        font_shrink_hits=rewrite.font_shrink_hits,
        formula_layout_failed=rewrite.formula_layout_failed,
        math_zone_drift=math_zone_drift,
        residual_english=tuple(residual_english),
        placeholder_mismatch=placeholder_mismatch,
        numbers_rewrite_lost=tuple(numbers_rewrite_lost),
        numbers_output_lost=tuple(numbers_output_lost),
        numbers_units_lost=tuple(numbers_units_lost),
        blank_pages=tuple(blank_pages),
        untranslated_pages=untranslated_pages,
        non_target_drift=non_target_drift,
        position_drift=position_drift,
        glossary_terms_expected=glossary_terms_expected,
        glossary_violations=glossary_violations,
        file_growth=file_growth,
        warnings=warnings,
    )


def _collect_warnings(
    *,
    settings: Settings,
    source_pages: int,
    output_pages: int,
    translatable: int,
    written: int,
    untranslated: tuple[str, ...],
    overflow: tuple[str, ...],
    missing_glyph: tuple[str, ...],
    min_size_hits: tuple[str, ...],
    font_shrink_hits: tuple[str, ...],
    formula_layout_failed: tuple[str, ...],
    order_blocked: tuple[str, ...],
    math_zone_drift: tuple[str, ...],
    residual_english: tuple[str, ...],
    placeholder_mismatch: tuple[str, ...],
    numbers_rewrite_lost: tuple[str, ...],
    numbers_output_lost: tuple[str, ...],
    numbers_units_lost: tuple[str, ...],
    blank_pages: tuple[int, ...],
    untranslated_pages: tuple[int, ...],
    untranslated_page_reasons: dict[int, str],
    non_target_drift: float | None,
    position_drift: float | None,
    glossary_terms_expected: int,
    glossary_violations: tuple[str, ...],
    file_growth: float,
    source_bytes: int,
) -> tuple[str, ...]:
    """Convert out-of-bounds indicators into alarms for people to see. Include proportions and thresholds in the copy, so the frontend doesn't have to calculate it again."""
    warnings: list[str] = []
    if output_pages != source_pages:
        warnings.append(f"输出页数与原文不一致（{source_pages} → {output_pages}）")
    # The page numbers in the following two alarms are written in base 1 for human viewing (`page + 1`); the page number field of `QualityReport` is base 0,
    # See the page number specification of `QualityReport`.
    if blank_pages:
        pages = "、".join(str(page + 1) for page in blank_pages)
        warnings.append(f"第 {pages} 页回填后没有任何文本")
    if untranslated_pages:
        # These pages retain the original text in the product, but the number of failures and the number of untranslations are both 0 - only the page-level recalculation can be seen.
        # Bring the skip reason: `reference` is the normal result after opening `skip_references`, and the rest are mostly misjudgments.
        pages = "、".join(str(page + 1) for page in untranslated_pages)
        reasons = "、".join(sorted({untranslated_page_reasons[page] for page in untranslated_pages}))
        warnings.append(
            f"第 {pages} 页没有任何块进入可译集合，整页保持原文（跳过原因：{reasons}）"
        )
    if placeholder_mismatch:
        warnings.append(
            f"{len(placeholder_mismatch)} 个已写入块的占位符校验不通过，公式/引用可能错位"
        )

    untranslated_ratio = _ratio(len(untranslated), translatable)
    if untranslated_ratio > settings.qa_max_untranslated_ratio:
        warnings.append(
            f"未翻译块 {len(untranslated)}/{translatable}（{untranslated_ratio:.0%}）"
            f"，超过阈值 {settings.qa_max_untranslated_ratio:.0%}"
        )

    overflow_ratio = _ratio(len(overflow), written)
    if overflow_ratio > settings.qa_max_overflow_ratio:
        warnings.append(
            f"溢出块 {len(overflow)}/{written}（{overflow_ratio:.0%}）"
            f"，超过阈值 {settings.qa_max_overflow_ratio:.0%}"
        )

    min_size_ratio = _ratio(len(min_size_hits), written)
    if min_size_ratio > settings.qa_max_min_size_ratio:
        warnings.append(
            f"有 {len(min_size_hits)}/{written} 个块缩到最小字号"
            f"（{min_size_ratio:.0%}，阈值 {settings.qa_max_min_size_ratio:.0%}）"
        )

    font_shrink_ratio = _ratio(len(font_shrink_hits), written)
    if font_shrink_ratio > settings.qa_max_font_shrink_ratio:
        warnings.append(
            f"有 {len(font_shrink_hits)}/{written} 个块的字号缩到原字号"
            f" {settings.qa_font_shrink_ratio:.0%} 以下（{font_shrink_ratio:.0%}，"
            f"阈值 {settings.qa_max_font_shrink_ratio:.0%}）"
        )

    residual_ratio = _ratio(len(residual_english), written)
    if residual_ratio > settings.qa_max_residual_english_ratio:
        warnings.append(
            f"残留英文块 {len(residual_english)}/{written}（{residual_ratio:.0%}）"
            f"，超过阈值 {settings.qa_max_residual_english_ratio:.0%}"
        )

    #Term compliance rate: when `glossary_terms_expected` is 0 (there is no glossary, or none of the hit terms are included in the product)
    # The compliance rate is always 1.0, and there is no warning - there is no agreement to violate and "0 items checked" are not the same thing.
    if glossary_violations:
        compliance = 1.0 - _ratio(len(glossary_violations), glossary_terms_expected)
        if compliance < settings.qa_min_glossary_compliance:
            sample = "、".join(glossary_violations[:3])
            warnings.append(
                f"术语遵守率 {compliance:.0%}"
                f"（{len(glossary_violations)}/{glossary_terms_expected} 项没按约定译法写，"
                f"如 {sample}），低于阈值 {settings.qa_min_glossary_compliance:.0%}"
            )

    if missing_glyph:
        # The translation of these blocks contains glyphs that cannot be covered by CJK fonts, so only the original text can be retained; the small number is still conspicuous, and there is no threshold.
        warnings.append(f"{len(missing_glyph)} 个块的译文出现缺字形，已保留原文")

    if formula_layout_failed:
        # The Chinese characters cannot be placed on both sides of the in-line formula, and the original text is retained as a whole (the formula remains in the product as it is). No threshold: this is intentional
        # Safe rollback, but there is indeed a piece of translation missing from the product, and the user needs to know which pieces it is.
        warnings.append(
            f"{len(formula_layout_failed)} 个块的公式绕排失败，整块保留原文（公式未受影响）"
        )

    if order_blocked:
        # The translation itself passes the frequency check, but the order of the formula placeholders is different from the original text: the rectangle corresponding to the formula in the order of appearance will
        # The relationship is written incorrectly, so the original text is retained in its entirety; the translation can still be read in the "Contrast" column. Report separately from "Untranslated",
        # Otherwise, users will think that the model has not been translated.
        warnings.append(
            f"{len(order_blocked)} 个块的公式顺序与原文不同，无法原位回填（保留原文，译文见对照栏）"
        )

    if math_zone_drift:
        # The inline formula font should remain in place (the backfill is deliberately not erased). If the product surface does not match, it will be covered by the translation or moved away.
        # No threshold: This is a hard damage, and there should not be a single block.
        warnings.append(
            f"{len(math_zone_drift)} 个块的行内公式字形没有原样留在产物里（可能被覆盖或移位）"
        )

    if numbers_rewrite_lost:
        # The model has changed the numbers on its own: the product will faithfully copy the wrong number, and you cannot find it out by just checking the product. You must compare it with the original text.
        warnings.append(f"{len(numbers_rewrite_lost)} 个块的数字与原文对不上（模型改过数字）")

    if numbers_output_lost:
        # The "estimated text" is inconsistent with the "actual written text". This type of failure is all green in the upstream report, so there is no threshold:
        # If a number does not fall in, the user will get the wrong number.
        warnings.append(f"{len(numbers_output_lost)} 个块的数字没有落进产物（回填丢了数字）")

    if numbers_units_lost:
        # The value is still there, but the unit is lost: `5 mm` becomes `5`.
        warnings.append(f"{len(numbers_units_lost)} 个块的数值还在、单位丢了")

    if non_target_drift is not None and non_target_drift > settings.qa_max_non_target_drift:
        warnings.append(
            f"非目标区域文本变化 {non_target_drift:.1%}"
            f"，超过阈值 {settings.qa_max_non_target_drift:.0%}，可能有相邻内容被误擦"
        )

    if position_drift is not None and position_drift > settings.qa_max_position_drift:
        # The number of words is exactly the same, but the position has moved: the entire line has been squeezed out, and the upper and lower misalignments all fall on this one item, and the word frequency difference is invisible.
        warnings.append(
            f"非目标区域文字位置漂移 {position_drift:.1%}"
            f"，超过阈值 {settings.qa_max_position_drift:.0%}，可能有相邻内容被挤走或错位"
        )

    if source_bytes >= _GROWTH_MIN_SOURCE_BYTES and file_growth > settings.qa_max_file_growth:
        warnings.append(
            f"输出体积是原文的 {file_growth:.1f} 倍，超过阈值 {settings.qa_max_file_growth:.1f} 倍"
        )

    return tuple(warnings)
