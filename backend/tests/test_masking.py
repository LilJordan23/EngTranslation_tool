"""Mask single test: strong/weak boundaries of reference patterns, and mask-reduction loops. """

from __future__ import annotations

import pytest

from app.masking import (
    DocumentContext,
    is_formula_residue,
    is_noise_text,
    mask_text,
)


@pytest.fixture()
def ctx() -> DocumentContext:
    return DocumentContext(doc_id="masking-test")


@pytest.mark.parametrize(
    "text",
    (
        "see [12]",
        "see [3-5]",
        "see [3\u20135]",
        "see [1, 2]",
        "as shown by (Smith, 2019)",
        "as shown by (Smith et al., 2019)",
        "as shown by (Smith & Jones, 2019)",
        "as shown by Johnson et al. 2020",
        "as shown by Johnson et al., 2021a",
    ),
)
def test_strong_citation_forms_are_masked(ctx: DocumentContext, text: str):
    """The strong reference form is replaced by REF placeholder, and can be restored without loss."""
    masked = mask_text(text, ctx.registry)
    assert "[REF_" in masked
    assert ctx.unmask(masked) == text


@pytest.mark.parametrize(
    "text",
    (
        "trained on WMT 2014",
        "compliant with ISO 2022",
        "runs on Windows Server 2019",
        "the Smith 2019 survey",
        "the ResNet 2015 backbone",
    ),
)
def test_year_like_phrases_are_not_masked(ctx: DocumentContext, text: str):
    """"Capital word + year" is not a quotation and cannot be masked, otherwise the original text will disappear in the translation. """
    assert mask_text(text, ctx.registry) == text
    assert ctx.registry.counts()["REF"] == 0


def test_masked_citation_is_reused_for_same_value(ctx: DocumentContext):
    """The same reference reuses the same placeholder repeatedly to avoid number expansion. """
    first = mask_text("see [12]", ctx.registry)
    second = mask_text("again [12]", ctx.registry)
    assert first.split()[-1] == second.split()[-1]


def test_latex_and_citation_coexist(ctx: DocumentContext):
    """When the formula and the reference are present at the same time, they each become placeholders, and the loopback is still lossless. """
    text = r"we compute $x_i$ as in [12] and (Smith, 2019)"
    masked = mask_text(text, ctx.registry)
    assert "[MATH_" in masked and "[REF_" in masked
    assert ctx.unmask(masked) == text


def test_formula_order_must_match_but_citations_may_move(ctx: DocumentContext):
    first = ctx.registry.register("MATH", "x_i")
    second = ctx.registry.register("MATH", "y_j")
    ref = ctx.registry.register("REF", "[12]")
    source = f"{first} then {second}, as in {ref}; again {first}"
    assert ctx.check(source, f"{ref} 中 {first} 与 {second}，再见 {first}").ok
    check = ctx.check(source, f"{second} 与 {first}，再见 {first} {ref}")
    assert not check.ok and check.math_order_mismatch
    assert "顺序" in check.summary()


@pytest.mark.parametrize("text", ("\uf8eb\uf8f6", "\uf8ed \uf8f8", "\uf8eb \u2211 \uf8f6"))
def test_adobe_tex_private_use_glyphs_are_formula_material(text: str):
    """The large delimiter in the Adobe TeX private area is the formula itself and cannot be rejected as glyph fragments.

    Mathematical fonts such as CMEX10 place the largest delimiters in `U+F8E5..U+F8FF` (`{` that exceeds the 8-bit encoding capacity
    `}` `∑` is mapped here by Adobe). The pair of super-large curly braces on page 14 of `holdout-dropout` actually measured is
    `\\uf8eb` `\\uf8f6`, after being rejected as a fragment, the whole block is no longer `all-math`, so there is an extra "untranslated" in the translation
    record.
    """
    assert is_formula_residue(text)


def test_private_use_outside_the_tex_range_stays_residue():
    """The non-Adobe TeX section (`U+E000`) in the private area is still fragmented: the glyphs should not be protected as formulas if they cannot be retrieved. """
    assert not is_formula_residue("\ue000")


@pytest.mark.parametrize("text", ("\u0014 \u0015", "\u0003\u0004", "\ue000 ", "\uf8eb"))
def test_control_and_private_use_only_text_is_noise(text: str):
    """Only control characters/private areas are left in the whole block, which is noise, and the original text remains (`math-heavy` measured 5 `'\\x14 \\x15'').

    The division of labor with `is_formula_residue`: that one judges "only the residue is left except the mathematical span" (the block is the formula), and this one judges "the whole block is connected
    The residue doesn’t even count” (the block is noise). So the TeX private area is also considered noise here - there is no block that can reach this criterion.
    Math spans are now identifiable.
    """
    assert is_noise_text(text)


@pytest.mark.parametrize("text", ("\u0014 x", "1 2", " ", ""))
def test_noise_does_not_cover_translatable_or_empty_text(text: str):
    """Translatable characters mixed in, or text that is originally empty are not noise: the former should be translated, and the latter should not be counted as "skip". """
    assert not is_noise_text(text)
