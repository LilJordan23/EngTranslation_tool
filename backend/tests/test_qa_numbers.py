"""Normalization and differential behavior of number verification (`_number_tokens` / `number_gaps` in `app/qa.py`).

This section is the most prone to "false reporting" in the acceptance: the difference in the way the same number is written in both Chinese and English (negative sign, thousandths,
Magnitude suffixes, numerals, leading dots) will all be regarded as "the model has changed the number". Here, each identified writing difference is nailed into equivalence.
Assertion to avoid silent degradation when changing the normalization rules in the future.
"""

from __future__ import annotations

import pytest

from app.pdf_engine import Block
from app.qa import _number_tokens, _numbers_only, _units_missing, number_gaps


def _tokens(text: str) -> dict[tuple[str, str], int]:
    return dict(_number_tokens(text))


@pytest.mark.parametrize(
    ("english", "chinese"),
    [
        # Positive and negative signs: ASCII, printing negative signs, full-width, and spaces between printing negative signs and numerical values.
        ("the value is -5 units", "该值为 -5 个单位"),
        ("the value is \u22125 units", "该值为 -5 个单位"),
        ("the value is \u2212 5 units", "该值为 \u22125 个单位"),
        ("\uff0d5", "-5"),
        # Thousands are separated by commas in parentheses: the comma in `{224,256}` is not thousands.
        ("1,234 images", "1234 张图像"),
        ("{224,256,384}", "{224, 256, 384}"),
        # Scientific notation.
        ("1.5e3 samples", "1.5\u00d710^3 个样本"),
        # Leading decimal point.
        ("rate = .5", "速率为 0.5"),
        ("between .3 and .6%", "介于 0.3% 和 0.6% 之间"),
        # Magnitude suffix: single letter, whole word, Chinese magnitude word.
        ("2.5M parameters", "250 万参数"),
        ("4.5 million pairs", "约 450 万个句对"),
        ("19.6billionFLOPs", "196 亿 FLOPs"),
        ("15.3/19.6 billion FLOPs", "153/196 亿 FLOPs"),
        # Ordinal word.
        ("1st place", "第一名"),
        ("10th layer", "第十层"),
        # "Number + dimension".
        ("2-dimensional anti-deSitter spacetime", "二维反德西特时空"),
        # Range/parallel shared suffix.
        ("10-20% of pixels", "10%\u201320% 的像素"),
        # Placeholder numbers are not numbers.
        ("the metric[MATH_31] =[MATH_32](-1,-1,1)", "度规为[MATH_31]=[MATH_32](-1,-1,1)"),
    ],
)
def test_token_writing_variants_are_equivalent(english: str, chinese: str) -> None:
    assert _tokens(english) == _tokens(chinese)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The hyphen in `top-5` / `34-layer` is a word formation, not a minus sign.
        ("the top-5 results of a 34-layer net", {("5", ""): 1, ("34", ""): 1}),
        # When there is a space before the unit, a single letter does not count as a magnitude suffix (`k` belongs to `kg`/`km`, not "thousand").
        ("a 5 kg sample 5 km away", {("5", "kg"): 1, ("5", "km"): 1}),
        ("a 5 mm gap", {("5", "mm"): 1}),
        # Coordinating conjunctions do not share suffixes: the year in `VOC 2007 and 16ktrainval` should not be multiplied by the `k` on the right
        # `2007000` (The actual measurement comes from the source text that is glued in columns. If you really press the share processing, a missing part will be reported out of thin air).
        ("use 5ktrainvalimages in VOC 2007 and 16ktrain-", {("5000", ""): 1, ("2007", ""): 1, ("16000", ""): 1}),
        ("no digits here", {}),
    ],
)
def test_tokens_are_stable(text: str, expected: dict[tuple[str, str], int]) -> None:
    assert _tokens(text) == expected


def test_single_letter_magnitude_is_glued_only() -> None:
    """Single-letter magnitude suffixes must be closely followed by numbers to be recognized: `50k training images` and `50kWetraining` are both counted as 50,000.

    This is a deliberate choice - `kW` comes from the source text where the columns are glued together (`50 kW` was cut into `50kW`), and the translation sideways
    It is `50k`. Only if both sides are converted into "thousands" can it be correct; the price is that if the translation is written as `50 kilowatts` (without `k`), it will be
    A missing part is reported, and the adhesion of the columns itself is a partition defect to be reported.
    """
    assert _tokens("50kWetraining") == {("50000", ""): 1}
    assert _tokens("50k训练图像") == {("50000", ""): 1}
    assert _tokens("50 kW") == {("50", "kW"): 1}


def test_number_gaps_reports_written_out_literals() -> None:
    blocks = {
        "0:0": _block("0:0", "we use 3 stages and 128 filters"),
        "0:1": _block("0:1", "we use 3 stages"),
    }
    translations = {"0:0": "我们使用 3 个阶段", "0:1": "我们使用 3 个阶段"}
    assert number_gaps(blocks, translations) == {"0:0": ["128"]}


def test_number_gaps_skips_untranslatable_and_untranslated_blocks() -> None:
    skipped = _block("0:0", "we use 128 filters", skip_translate=True, skip_reason="table")
    untranslated = _block("0:1", "we use 128 filters")
    blocks = {"0:0": skipped, "0:1": untranslated, "0:2": _block("0:2", "we use 128 filters")}
    translations = {"0:2": "我们使用 128 个滤波器"}

    assert number_gaps(blocks, translations) == {}


def test_number_gaps_ignores_unit_only_change() -> None:
    """The value axis only cares about the numbers themselves: the units are changed and left for people to see. They are not reported here, otherwise the same place will be reported once in each of the two paragraphs. """
    blocks = {"0:0": _block("0:0", "a 5 mm gap")}
    translations = {"0:0": "5 厘米的间隙"}

    assert number_gaps(blocks, translations) == {}
    assert _units_missing(_number_tokens("a 5 mm gap"), _number_tokens("5 厘米的间隙")) == 1


def _block(
    block_id: str,
    masked_text: str,
    *,
    skip_translate: bool = False,
    skip_reason: str = "",
) -> Block:
    page, index = (int(part) for part in block_id.split(":"))
    return Block(
        block_id=block_id,
        page=page,
        index=index,
        bbox=(0.0, 0.0, 100.0, 20.0),
        raw_text=masked_text,
        masked_text=masked_text,
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=skip_translate,
        skip_reason=skip_reason,
    )
