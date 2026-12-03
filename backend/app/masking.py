"""Placeholder mask: Physical isolation, corruption repair and consistency checking of formulas/references.

Design points:
- All states are hung on `PlaceholderRegistry` / `DocumentContext` instances, and there are no mutable globals in the module.
  Fundamentally eliminate the problem in the original design of "Worker singleton holding the registry leading to multiple document serial numbers" (plan.md correction item #3).
- `mask_text` / `unmask_text` are inverse operations of each other, and are used for acceptance self-test to directly assert `unmask(mask(x)) == x`.
- The large model output is first repaired and normalized, and then the placeholder multiset and mathematical placeholder order are verified for the pipeline to go through the fallback chain.
- Math font judgment is changed to "remove subset prefix + three-way judgment" and explicitly exclude text fonts (Correction #8).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

MATH_KIND = "MATH"
REF_KIND = "REF"
PLACEHOLDER_KINDS = (MATH_KIND, REF_KIND)

PLACEHOLDER_RE = re.compile(r"\[(MATH|REF)_(\d+)\]")
_TEMPLATE = "[{kind}_{idx}]"


def make_placeholder(kind: str, index: int) -> str:
    """Build a placeholder using a one-based index."""
    kind = kind.upper()
    if kind not in PLACEHOLDER_KINDS:
        raise ValueError(f"未知占位符类型：{kind}")
    if index < 1:
        raise ValueError("占位符索引必须从 1 开始")
    return _TEMPLATE.format(kind=kind, idx=index)


# --------------------------------------------------------------------------------------
# Pattern to be masked: LaTeX formula first, followed by quotation
# --------------------------------------------------------------------------------------

_MATH_ENVS = (
    "equation|align|gather|pmatrix|bmatrix|vmatrix|split|multline|eqnarray|displaymath|math"
)

_LATEX_MATH_PATTERNS = (
    rf"\\begin\{{(?:{_MATH_ENVS})\*?\}}.*?\\end\{{(?:{_MATH_ENVS})\*?\}}",
    r"\\\[.*?\\\]",
    r"\\\(.*?\\\)",
    r"\$\$.+?\$\$",
    r"(?<!\$)\$(?!\$)[^$\n]+?\$(?!\$)",
)

_AUTHOR = r"[A-Z][a-zA-Z\-]{2,}"
_AUTHOR_LIST = rf"{_AUTHOR}(?:\s*(?:,|&|and)\s*{_AUTHOR})*"

# Author string: single person, or multiple people connected by commas / & / and can be suffixed with et al.
_AUTHOR_GROUP = rf"{_AUTHOR_LIST}(?:\s+et\s+al\.?)?"

# Citation only recognizes strong forms: numbered citation, author-year with parentheses, author-year with et al.
# Bare `Smith 2019` no longer participates in masks: `WMT 2014`, `ISO 2022`, `Windows Server 2019`
# This type of "capital abbreviation + year" will be misjudged as a quotation. After masking it, the original text will disappear from the translation.
_CITATION_PATTERN = (
    r"(?:\[\s*\d{1,3}(?:\s*[,\-\u2013]\s*\d{1,3})*\s*\])"                 # [12] / [3-5] / [1, 2]
    rf"|(?:\(\s*{_AUTHOR_GROUP}\s*,?\s*\d{{4}}[a-z]?\s*\))"               # (Smith, 2019)
    rf"|(?:{_AUTHOR_LIST}\s+et\s+al\.?,?\s*\d{{4}}[a-z]?)"                # Smith et al. 2019
)

MASK_SOURCE_RE = re.compile(
    "|".join(f"(?:{p})" for p in (*_LATEX_MATH_PATTERNS, _CITATION_PATTERN)),
    re.DOTALL,
)

_LATEX_HINT_RE = re.compile(r"^\$|^\\|\\begin\{")


# --------------------------------------------------------------------------------------
# Registry and document context
# --------------------------------------------------------------------------------------


class PlaceholderRegistry:
    """Single document placeholder registry: value → placeholder (same value is deduplicated and reused), and the index is continuously incremented by type."""

    def __init__(self) -> None:
        self._values: dict[str, dict[str, int]] = {k: {} for k in PLACEHOLDER_KINDS}
        self._reverse: dict[str, dict[int, str]] = {k: {} for k in PLACEHOLDER_KINDS}
        self._counters: dict[str, int] = {k: 0 for k in PLACEHOLDER_KINDS}

    def register(self, kind: str, value: str) -> str:
        kind = kind.upper()
        if kind not in PLACEHOLDER_KINDS:
            raise ValueError(f"未知占位符类型：{kind}")
        existing = self._values[kind].get(value)
        if existing is not None:
            return make_placeholder(kind, existing)
        self._counters[kind] += 1
        index = self._counters[kind]
        self._values[kind][value] = index
        self._reverse[kind][index] = value
        return make_placeholder(kind, index)

    def resolve(self, placeholder: str) -> str | None:
        """Placeholder → raw text; returns None if not present."""
        match = PLACEHOLDER_RE.fullmatch(placeholder)
        if not match:
            return None
        return self._reverse[match.group(1)].get(int(match.group(2)))

    def lookup(self, kind: str, index: int) -> str | None:
        return self._reverse.get(kind.upper(), {}).get(index)

    def is_valid(self, placeholder: str) -> bool:
        return self.resolve(placeholder) is not None

    def count(self, kind: str) -> int:
        return self._counters[kind.upper()]

    def entries(self, kind: str | None = None) -> dict[str, str]:
        kinds = PLACEHOLDER_KINDS if kind is None else (kind.upper(),)
        out: dict[str, str] = {}
        for item in kinds:
            for index, value in sorted(self._reverse[item].items()):
                out[make_placeholder(item, index)] = value
        return out

    def counts(self) -> dict[str, int]:
        return {kind: self._counters[kind] for kind in PLACEHOLDER_KINDS}

    def non_contiguous(self) -> dict[str, tuple[int, ...]]:
        """Return the type with discontinuous numbers → missing number, which should be an empty dictionary normally."""
        gaps: dict[str, tuple[int, ...]] = {}
        for kind in PLACEHOLDER_KINDS:
            total = self._counters[kind]
            missing = tuple(i for i in range(1, total + 1) if i not in self._reverse[kind])
            if missing:
                gaps[kind] = missing
        return gaps


@dataclass
class DocumentContext:
    """Carrying all the variable states of a single document, it is created and discarded with the document."""

    doc_id: str
    registry: PlaceholderRegistry = field(default_factory=PlaceholderRegistry)

    def mask(self, text: str) -> str:
        return mask_text(text, self.registry)

    def unmask(self, text: str) -> str:
        return unmask_text(text, self.registry)

    def check(self, source_masked: str, translated: str) -> "PlaceholderCheck":
        return check_placeholders(source_masked, translated, self.registry)

    def placeholder_counts(self, text: str) -> Counter[str]:
        return placeholder_counts(text)

    def stats(self) -> dict[str, object]:
        return {
            "doc_id": self.doc_id,
            "counts": self.registry.counts(),
            "non_contiguous": self.registry.non_contiguous(),
        }


# --------------------------------------------------------------------------------------
# mask/restore
# --------------------------------------------------------------------------------------


def mask_text(text: str, registry: PlaceholderRegistry) -> str:
    """Replace formulas and references with placeholders. Reuse the same placeholder when the same original text appears repeatedly."""

    def _replace(match: re.Match[str]) -> str:
        value = match.group(0)
        kind = MATH_KIND if _LATEX_HINT_RE.match(value) else REF_KIND
        return registry.register(kind, value)

    return MASK_SOURCE_RE.sub(_replace, text)


def unmask_text(text: str, registry: PlaceholderRegistry) -> str:
    """Revert placeholders to their original text; unparsable placeholders are left intact."""

    def _replace(match: re.Match[str]) -> str:
        value = registry.resolve(match.group(0))
        return match.group(0) if value is None else value

    return PLACEHOLDER_RE.sub(_replace, text)


# --------------------------------------------------------------------------------------
# Damage repair and consistency check
# --------------------------------------------------------------------------------------

# Common morphological distortions of models: full-width brackets / full-width numbers / full-width underlines and hyphens
_FULLWIDTH_MAP = str.maketrans(
    {
        "［": "[", "］": "]", "【": "[", "】": "]", "〔": "[", "〕": "]",
        "（": "(", "）": ")", "＿": "_", "－": "-", "–": "-", "—": "-",
        **{chr(0xFF10 + i): str(i) for i in range(10)},
    }
)

# Tolerant matching: brackets can be full-width, type is not limited to upper and lower case, underscores can be missing or written as spaces/hyphens, right brackets can be missing
LOOSE_PLACEHOLDER_RE = re.compile(
    r"[\[【［〔(（]\s*(MATH|REF)\s*[_\-\s]{0,2}\s*(\d{1,3})\s*[\]】］〕)）]?",
    re.IGNORECASE,
)


def repair_placeholders(text: str, registry: PlaceholderRegistry | None = None) -> tuple[str, tuple[str, ...]]:
    """Normalize the placeholders that are suspected to be written by the model into the standard form and return (repaired text, repair record)."""
    normalized = text.translate(_FULLWIDTH_MAP)
    notes: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        kind = match.group(1).upper()
        index = int(match.group(2))
        canonical = make_placeholder(kind, index)
        if match.group(0) == canonical:
            return canonical
        if registry is not None and registry.lookup(kind, index) is None:
            # Index out-of-bounds: After normalization, it will still be captured by the unknown check, which facilitates the overall rollback chain.
            notes.append(f"越界占位符 {match.group(0)!r} → {canonical}")
        else:
            notes.append(f"修复 {match.group(0)!r} → {canonical}")
        return canonical

    return LOOSE_PLACEHOLDER_RE.sub(_replace, normalized), tuple(notes)


def placeholder_counts(text: str) -> Counter[str]:
    return Counter(match.group(0) for match in PLACEHOLDER_RE.finditer(text))


@dataclass(frozen=True)
class PlaceholderCheck:
    """Mask consistency reporting. `repaired_text` can only be used for backfilling when `ok` is true."""

    ok: bool
    expected: tuple[str, ...]
    actual: tuple[str, ...]
    missing: tuple[str, ...]
    extra: tuple[str, ...]
    unknown: tuple[str, ...]
    repairs: tuple[str, ...]
    repaired_text: str
    math_order_mismatch: bool = False

    def summary(self) -> str:
        if self.ok:
            suffix = f"，修复 {len(self.repairs)} 处" if self.repairs else ""
            return f"占位符一致（{len(self.expected)} 个）{suffix}"
        if self.math_order_mismatch:
            return "公式占位符顺序与原文不一致，请保持公式出现顺序"
        return (
            f"占位符不一致：缺失 {list(self.missing)}，"
            f"多余 {list(self.extra)}，越界 {list(self.unknown)}"
        )


def check_placeholders(
    source_masked: str,
    translated: str,
    registry: PlaceholderRegistry | None = None,
) -> PlaceholderCheck:
    """Verify placeholder frequency and formula order; quotations are allowed to be adjusted according to Chinese sentence patterns."""
    repaired_text, repairs = repair_placeholders(translated, registry)
    expected_counter = placeholder_counts(source_masked)
    actual_counter = placeholder_counts(repaired_text)

    missing = tuple(sorted((expected_counter - actual_counter).elements()))
    extra = tuple(sorted((actual_counter - expected_counter).elements()))
    unknown: tuple[str, ...] = ()
    if registry is not None:
        unknown = tuple(sorted({p for p in actual_counter if not registry.is_valid(p)}))

    def math_sequence(text: str) -> tuple[str, ...]:
        return tuple(m.group(0) for m in PLACEHOLDER_RE.finditer(text) if m.group(1) == MATH_KIND)

    math_order_mismatch = math_sequence(source_masked) != math_sequence(repaired_text)

    return PlaceholderCheck(
        ok=not missing and not extra and not unknown and not math_order_mismatch,
        expected=tuple(sorted(expected_counter.elements())),
        actual=tuple(sorted(actual_counter.elements())),
        missing=missing,
        extra=extra,
        unknown=unknown,
        repairs=repairs,
        repaired_text=repaired_text,
        math_order_mismatch=math_order_mismatch,
    )


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；!?;])\s*|(?<=\.)\s+(?=[A-Z(\u4e00-\u9fff])")


def split_sentences(text: str) -> list[str]:
    """Sentence segmentation is used for sentence splitting and re-translation fallback after the placeholder verification fails (the placeholder will not be cut off)."""
    if not text.strip():
        return []
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(text)]
    return [part for part in parts if part] or [text]


# --------------------------------------------------------------------------------------
# Mathematical fonts and mathematical character judgment (Correction #8)
# --------------------------------------------------------------------------------------

_SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")

# The exact font name after removing the subset prefix and separator: confirm it is a text font and exclude it directly
BODY_FONT_NAMES = frozenset(
    {
        "cmr", "cmb", "cmbx", "cmti", "cmss", "cmtt", "cmu", "cmuserif", "cmusansserif",
        "times", "timesnewroman", "timesroman", "nimbusroman", "nimbusromno9l",
        "arial", "arialmt", "helvetica", "helveticaneue", "liberationserif",
        "liberationsans", "dejavuserif", "dejavusans", "georgia", "verdana",
        "calibri", "cambria", "garamond", "bookman", "palatino", "charter",
        "serif", "sansserif", "sans", "courier", "couriernew", "monaco", "consolas",
    }
)

# Confirmed mathematical font family (remove the lowercase prefix); the hit is the mathematical font
MATH_FONT_FAMILY_PREFIXES = (
    "cmmi", "cmsy", "cmex", "cmbsy", "cmmib", "cmext",
    "msam", "msbm", "msa", "eufm", "eusm", "eurs", "euex",
    "rsfs", "wasy", "stmary",
    "mtmi", "mtsy", "mtex", "mtbold",
    "stixmath", "xitsmath", "latinmodernmath", "texgyremath", "cambriamath",
    "mathjax", "dejavumath", "asanamath", "neoeuler", "mnsymbol", "symbolmt",
    "lucidamath", "kpmath", "fourier", "textcompanion",
)

_MATH_RANGES = (
    (0x0300, 0x036F),  # Combine diacritical marks
    (0x0370, 0x03FF),  # Greek letters
    (0x2032, 0x2037),  # Apostrophe / arc minute second
    (0x2070, 0x209F),  # Superscript and subscript
    (0x2100, 0x214F),  # Alphabetic symbols
    (0x2150, 0x218F),  # Number form
    (0x2190, 0x21FF),  # arrow
    (0x2200, 0x22FF),  # Mathematical operators
    (0x2300, 0x23FF),  # Miscellaneous technical symbols
    (0x25A0, 0x25FF),  # Geometry
    (0x27C0, 0x27EF),  # Miscellaneous mathematical symbols A
    (0x2980, 0x29FF),  # Miscellaneous mathematical symbols B
    (0x2A00, 0x2AFF),  # Supplementary mathematical operators
    (0x2B00, 0x2BFF),  # Supplementary arrows
    (0x1D400, 0x1D7FF),  # Mathematical alphanumeric symbols
)

# Only include ASCII symbols with strong mathematical meaning to avoid counting hyphens and URL delimiters into density.
_ASCII_MATH_CHARS = frozenset("=+\u00b1\u00d7\u00f7\u2248\u2260\u2264\u2265\u2211\u220f\u222b\u221a\u221e\u2202\u2207")

# Strong symbols that "appear once are enough to determine that it is mathematics": glyphs that will not be used in the text (excluding symbols such as = + that may appear in prose)
_STRONG_MATH_CHARS = frozenset(
    "\u00b1\u00d7\u00f7\u2211\u220f\u222b\u222e\u221a\u221e\u2202\u2207"
    "\u2248\u2260\u2261\u2264\u2265\u2282\u2283\u2286\u2287\u2208\u2209\u2205\u2225\u2227\u2228\u2229\u222a"
)
_STRONG_MATH_RANGES = (
    (0x2200, 0x22FF),  # Mathematical operators
    (0x27C0, 0x27EF),  # Miscellaneous mathematical symbols A
    (0x2980, 0x29FF),  # Miscellaneous mathematical symbols B
    (0x2A00, 0x2AFF),  # Supplementary mathematical operators
)


def strip_subset_prefix(font_name: str) -> str:
    """Remove PyMuPDF / PDF common subset prefixes (such as `ABCDEF+Times`)."""
    return _SUBSET_PREFIX_RE.sub("", font_name or "").strip()


def is_math_font(font_name: str) -> bool:
    """Three ways to determine whether a font is a mathematical font: precise text blacklist → precise mathematical name → known mathematical family prefix."""
    normalized = strip_subset_prefix(font_name).replace(" ", "").replace("-", "").lower()
    if not normalized:
        return False
    if normalized in BODY_FONT_NAMES:
        return False
    if "math" in normalized:
        return True
    return normalized.startswith(MATH_FONT_FAMILY_PREFIXES)


def is_math_char(ch: str) -> bool:
    """Whether a single character is a mathematical/formula symbol - shares the same character table with `math_char_ratio`."""
    if ch in _ASCII_MATH_CHARS:
        return True
    code = ord(ch)
    return any(start <= code <= end for start, end in _MATH_RANGES)


def math_char_ratio(text: str) -> float:
    """The ratio of mathematical characters to non-whitespace characters is used to determine when the glyph layer is missing."""
    stripped = "".join(ch for ch in text if not ch.isspace())
    if not stripped:
        return 0.0
    return sum(1 for ch in stripped if is_math_char(ch)) / len(stripped)


# The "additional symbol" character category in the formula residue: modified letters (accents such as `ˆ` `˜`), combining marks (U+0301),
# Modifier (U+02DC). The `vflag` of upstream PDFMathTranslate combines `Lm/Mn/Sk/Sm/Zl/Zp/Zs`
# When mathematical characters, here are three that will really affect the judgment of "whether it is a formula".
_FORMULA_GLUE_CATEGORIES = frozenset({"Lm", "Mn", "Sk"})

# Adobe TeX mathematical fonts (such as CMEX10) put the largest delimiters in the private area `U+F8E5..U+F8FF`: `{` `}` `∑`
#Mapped to this section by Adobe after exceeding 8-bit encoding capacity. They are the formula ontology - actual measurement `holdout-dropout` page 14
#'s `\uf8eb` `\uf8f6` `\uf8ed` `\uf8f8` is a pair of super large curly braces (`\left\{ … \right\}`),
# It is not the same thing as "the fragments left by the failure of glyph mapping". It should be ignored when judging the formula residue.
_TEX_PRIVATE_USE = range(0xF8E5, 0xF900)


def is_formula_residue(text: str) -> bool:
    """Is there only "formula residue" left in the text: operators, brackets and commas, numbered numbers, accent marks, without any natural language semantics?

    Used to determine "the whole block is a formula": after masking the mathematical span into placeholders, what is left is a string of residue like this,
    Explain that there is not half a translatable word in the block.

    Letters (including CJK) are not leftover - the exception is accent marks such as `ˆ` (`Lm`), which are only attached to variables.
    Control characters and private areas (`Cc` / `Co` / `Cn`) do not count: they are fragments left by glyph mapping failure, and letting them go is equivalent to
    Let the criterion be fooled by noise. The only exception is the Adobe TeX private area (see `_TEX_PRIVATE_USE`), which is the formula body.
    """
    for ch in text:
        if ch.isspace() or ch.isdigit():
            continue
        category = unicodedata.category(ch)
        if category in ("Cc", "Co", "Cn"):
            if ord(ch) in _TEX_PRIVATE_USE:
                continue
            return False
        if category in _FORMULA_GLUE_CATEGORIES or is_math_char(ch):
            continue
        if ch.isalpha():
            return False
    return True


def is_noise_text(text: str) -> bool:
    """Excluding white space, only the control characters/private area (`Cc` / `Co` / `Cn`) remain in the whole block - the debris left by the failure of glyph mapping.

    Actual measurement `math-heavy` exclusively occupies 5 blocks (`\\x14 \\x15`, `\\x12 \\x13` and the like): none of them are in `raw_text`
    Translatable characters, but enter the translation chain as usual - the model can only be returned as it is, and the backfill is rearranged according to it, `6:7` even cannot be ranked
    Marked as overflow (`overflow` in acceptance). There is no "translate or not translate" choice for this type of block, just keep the original text as a whole.

    Division of labor with `is_formula_residue`: that one judges "only the residue is left except the mathematical span" (the block is the formula), and this one judges
    It is "the whole block is not even the residue" (the block is noise), so the TeX private area is also considered noise here - this criterion can be achieved
    There are no more mathematical spans left to discern in the block.
    """
    stripped = [ch for ch in text if not ch.isspace()]
    if not stripped:
        return False
    return all(unicodedata.category(ch) in ("Cc", "Co", "Cn") for ch in stripped)


def is_math_dominant(text: str, threshold: float = 0.35, min_chars: int = 2) -> bool:
    """Whether the entire block of text is dominated by mathematical content (used to determine whether the block should be retained as is, without erasure or translation). """
    stripped = "".join(ch for ch in text if not ch.isspace())
    if len(stripped) < min_chars:
        return False
    return math_char_ratio(text) >= threshold


def has_strong_math_symbol(text: str) -> bool:
    """Whether it contains strong mathematical symbols (∑ ∫ √ ∞ ≤ ∈ ...) has nothing to do with symbol density.

    The font clues of inline formulas are often missing (subset, font is renamed, CJK math is mixed). At this time, click "Does it appear?"
    The determination of "glyphs that cannot be used in the text" is more reliable than density: the proportion of mathematical characters in `∑ i x i` is only 1/7,
    The density method will miss the judgment, causing the model to be fed into the model as it is and reproducing the illusion.
    """
    for ch in text:
        if ch in _STRONG_MATH_CHARS:
            return True
        code = ord(ch)
        if any(start <= code <= end for start, end in _STRONG_MATH_RANGES):
            return True
    return False


# "One glyph alone is enough to determine that it is a formula" operators: summation/continuous multiplication/integration/radical sign/upper and lower bounds/set and relational operators.
# Common symbols such as `. , = × ÷ − ± / ( )` must be excluded here: the decimal point of `0.52` in LaTeX math mode comes from
# CMMI10, if judged by font, it will be masked as a formula, and then deleted from the translation when backfilled, so the decimal point (`052`) will be lost in the number.
# The origin number remains in place and becomes a free glyph. It is correct to treat these symbols as normal text.
_DISTINCTIVE_MATH_CHARS = frozenset(
    "\u2211\u220f\u222b\u222e\u221a\u221e\u2202\u2207"
    "\u2248\u2260\u2261\u2264\u2265"
    "\u2208\u2209\u2205\u2200\u2203"
    "\u2282\u2283\u2286\u2287\u2229\u222a\u2227\u2228"
    "\u22a5\u2225\u221d\u2205"
)


def has_distinctive_math_glyph(text: str) -> bool:
    """Whether it contains "operators that only appear in formulas" (∑ ∫ √ ∞ ≤ ∈ ∧ ⊥).

    Used for pure symbol spans: This type of span has no alphanumeric reference for font/density criteria and can only be identified by the glyph itself.
    """
    return any(ch in _DISTINCTIVE_MATH_CHARS for ch in text)


__all__ = [
    "MATH_KIND",
    "REF_KIND",
    "PLACEHOLDER_KINDS",
    "PLACEHOLDER_RE",
    "MASK_SOURCE_RE",
    "BODY_FONT_NAMES",
    "MATH_FONT_FAMILY_PREFIXES",
    "PlaceholderRegistry",
    "PlaceholderCheck",
    "DocumentContext",
    "make_placeholder",
    "mask_text",
    "unmask_text",
    "repair_placeholders",
    "check_placeholders",
    "placeholder_counts",
    "split_sentences",
    "strip_subset_prefix",
    "is_math_font",
    "math_char_ratio",
    "is_math_dominant",
    "has_strong_math_symbol",
    "has_distinctive_math_glyph",
]
