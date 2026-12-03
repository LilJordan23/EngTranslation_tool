"""Font loading, shuffling metrics, line wrapping and missing glyph checks. """

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import fitz

from ..config import FontPreset, Settings, font_preset, font_preset_options

from .model import (
    CJK_LATIN_GAP_RATIO,
    NO_LINE_END,
    NO_LINE_START,
    _CJK_RANGES,
    _LATIN_RANGE_MAX,
    _SYMBOL_PUA_RE,
    _TOKEN_RE,
    _normalize,
)


def _can_write_text(font: fitz.Font, text: str) -> bool:
    """Confirm that the font can not only be loaded and sizing, but also actually written into the PDF by TextWriter.

    Some TTC fonts that come with macOS (such as Songti.ttc) can be loaded and reported to contain Chinese glyphs, but
    PyMuPDF still needs to create alternative fonts and throw `FzErrorUnsupported` directly when writing PDF. Check only
    `has_glyph` is not enough to ensure that the product can be generated, so here is a minimum write probe that is the same as the backfill path.
    The probe also checks the representative characters of the target font to avoid a certain TTC surface that only has Latin glyphs but is regarded as a Chinese font.
    """
    if not all(font.has_glyph(ord(char)) for char in text if not char.isspace()):
        return False
    doc = None
    try:
        doc = fitz.open()
        page = doc.new_page()
        writer = fitz.TextWriter(page.rect)
        writer.append(fitz.Point(72.0, 72.0), text, font=font, fontsize=12.0)
        writer.write_text(page)
        return True
    except Exception:
        return False
    finally:
        if doc is not None:
            doc.close()


CJK_PROBE_TEXT = "中文，学术论文"
LATIN_PROBE_TEXT = "ABCabc123"
FALLBACK_FONTS = {
    "cjk": ("china-ss", "china-s", "china-ts"),
    "latin": ("tiro",),
}


@dataclass(frozen=True)
class LoadedFont:
    """The result of a font analysis; retain the default and path, and the settings page can explain "which one is actually effective"."""

    font: fitz.Font
    name: str
    source: str
    preset: str
    path: Path | None
    warnings: tuple[str, ...] = ()


def _kind_label(kind: str) -> str:
    return "中文" if kind == "cjk" else "西文"


def _probe_text(kind: str) -> str:
    return CJK_PROBE_TEXT if kind == "cjk" else LATIN_PROBE_TEXT


@lru_cache(maxsize=256)
def _probe_font_file(path_text: str, mtime_ns: int, kind: str) -> tuple[bool, str]:
    """Cache probe results by path and modification time to prevent the settings page from repeatedly writing temporary PDFs."""
    del mtime_ns
    path = Path(path_text)
    try:
        font = fitz.Font(fontfile=str(path))
    except Exception as exc:  # Font file is damaged / TTC surface is unavailable, etc.
        return False, f"无法读取字体文件：{exc}"
    sample = _probe_text(kind)
    missing = [char for char in sample if not char.isspace() and not font.has_glyph(ord(char))]
    if missing:
        return False, f"缺少{_kind_label(kind)}字形：{''.join(missing[:6])}"
    if not _can_write_text(font, sample):
        return False, f"PyMuPDF 无法把{_kind_label(kind)}字形写入 PDF"
    return True, ""


def _probe_font_path(path: Path, kind: str) -> tuple[bool, str]:
    if not path.is_file():
        return False, "字体文件不存在"
    try:
        mtime_ns = path.stat().st_mtime_ns
    except OSError as exc:
        return False, f"无法读取字体文件：{exc}"
    return _probe_font_file(str(path), mtime_ns, kind)


def validate_font_path(path: str | Path, kind: str) -> None:
    """Call before saving the custom font; if it fails, an error with reason will be thrown, and the API will return 422."""
    if kind not in {"cjk", "latin"}:
        raise ValueError(f"未知字体类型：{kind}")
    resolved = Path(path).expanduser()
    ok, reason = _probe_font_path(resolved, kind)
    if not ok:
        raise ValueError(f"{resolved.name or resolved} 不可用：{reason}")


def _preset_from_value(kind: str, value: str) -> FontPreset:
    selected = font_preset(kind, value)
    if selected is None:
        raise RuntimeError(f"未知{_kind_label(kind)}字体预设：{value}")
    return selected


def _candidate_paths(settings: Settings, kind: str, preset: FontPreset) -> tuple[Path, ...]:
    value = settings.cjk_font_preset if kind == "cjk" else settings.latin_font_preset
    if value == "custom":
        path = settings.cjk_font_path if kind == "cjk" else settings.latin_font_path
        return (Path(path),) if path else ()
    return settings.font_candidates(kind)


def _load_font(
    settings: Settings,
    kind: str,
    *,
    allow_builtin: bool,
) -> LoadedFont:
    preset_value = (
        settings.cjk_font_preset if kind == "cjk" else settings.latin_font_preset
    ).strip() or "auto"
    preset = _preset_from_value(kind, preset_value)
    if preset_value == "custom":
        path = settings.cjk_font_path if kind == "cjk" else settings.latin_font_path
        if path is None:
            raise RuntimeError(f"{preset.label}需要指定字体文件")

    candidates = _candidate_paths(settings, kind, preset)
    errors: list[str] = []
    if not candidates:
        errors.append("没有可检查的字体文件")
    for path in candidates:
        ok, reason = _probe_font_path(path, kind)
        if not ok:
            errors.append(f"{path.name}: {reason}")
            continue
        try:
            font = fitz.Font(fontfile=str(path))
        except Exception as exc:
            errors.append(f"{path.name}: {exc}")
            continue
        return LoadedFont(
            font=font,
            name=path.name,
            source="file",
            preset=preset_value,
            path=path,
        )

    # Only automatic mode may fall back. An explicit preset that cannot be written must fail
    # instead of appearing saved while the PDF silently uses another font.
    if preset_value == "custom":
        raise RuntimeError(
            f"{preset.label}不可用：" + "; ".join(errors or ["未指定字体路径"])
        )
    if preset_value != "auto":
        raise RuntimeError(
            f"{preset.label}不可用：" + "; ".join(errors or ["未找到字体文件"])
        )
    if allow_builtin:
        for builtin in FALLBACK_FONTS[kind]:
            try:
                font = fitz.Font(fontname=builtin)
            except Exception as exc:
                errors.append(f"{builtin}: {exc}")
                continue
            if _can_write_text(font, _probe_text(kind)):
                warning = (
                    f"未找到可写的{_kind_label(kind)}字体文件，自动模式已回退到内建字体 "
                    f"{builtin}"
                )
                return LoadedFont(
                    font=font,
                    name=builtin,
                    source="builtin",
                    preset=preset_value,
                    path=None,
                    warnings=(warning,),
                )
            errors.append(f"{builtin}: PyMuPDF 无法写入{_kind_label(kind)}字形")
    raise RuntimeError(f"未找到可用{_kind_label(kind)}字体：" + "; ".join(errors))


def load_cjk_font(settings: Settings) -> LoadedFont:
    """Parse CJK fonts according to settings; only automatic mode allows the use of built-in fonts."""
    return _load_font(settings, "cjk", allow_builtin=True)


def load_latin_font(settings: Settings) -> LoadedFont:
    """Parse Western fonts according to settings; automatic mode only allows the use of built-in Times-Roman."""
    return _load_font(settings, "latin", allow_builtin=True)


def load_font_pair(
    settings: Settings,
) -> tuple["MixedFont", str, str, tuple[str, ...]]:
    """Loads the font pair and returns the font, display name, source, and any fallback warnings that need to be prompted."""
    cjk = load_cjk_font(settings)
    latin = load_latin_font(settings)
    return (
        MixedFont(cjk.font, latin.font),
        f"{cjk.name} + {latin.name}",
        f"{cjk.source} + {latin.source}",
        cjk.warnings + latin.warnings,
    )


def font_preset_statuses(kind: str, settings: Settings) -> list[dict[str, object]]:
    """Return to the availability and unavailability reasons of the font drop-down on the settings page."""
    current = (
        settings.cjk_font_preset if kind == "cjk" else settings.latin_font_preset
    ).strip() or "auto"
    custom_path = settings.cjk_font_path if kind == "cjk" else settings.latin_font_path
    statuses: list[dict[str, object]] = []
    for preset in font_preset_options(kind):
        reason = ""
        selected_path: Path | None = None
        if preset.value == "custom":
            if custom_path is None:
                available = False
                reason = "请选择字体文件"
            else:
                ok, reason = _probe_font_path(Path(custom_path), kind)
                available = ok
                selected_path = Path(custom_path)
        else:
            paths = settings.font_candidates(kind) if preset.value == current else preset.paths
            available = False
            for path in paths:
                ok, path_reason = _probe_font_path(path, kind)
                if ok:
                    available = True
                    selected_path = path
                    break
                reason = path_reason
            if preset.value == "auto" and not available:
                available = any(
                    _can_write_text(fitz.Font(fontname=fontname), _probe_text(kind))
                    for fontname in FALLBACK_FONTS[kind]
                )
                reason = "" if available else reason or "没有可用字体"
        statuses.append(
            {
                "value": preset.value,
                "label": preset.label,
                "available": available,
                "reason": reason,
                "path": str(selected_path) if selected_path is not None else "",
            }
        )
    return statuses


def font_runtime_status(kind: str, settings: Settings) -> dict[str, object]:
    """The currently effective font; when reading settings, the entire settings page will not be marked as 500 due to a bad path."""
    requested = (
        settings.cjk_font_preset if kind == "cjk" else settings.latin_font_preset
    ).strip() or "auto"
    try:
        loaded = load_cjk_font(settings) if kind == "cjk" else load_latin_font(settings)
    except Exception as exc:
        return {
            "requested_preset": requested,
            "available": False,
            "name": "",
            "source": "",
            "path": "",
            "warnings": [],
            "error": str(exc),
        }
    return {
        "requested_preset": requested,
        "available": True,
        "name": loaded.name,
        "source": loaded.source,
        "path": str(loaded.path) if loaded.path is not None else "",
        "warnings": list(loaded.warnings),
        "error": "",
    }

def _is_cjk_char(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _CJK_RANGES)

def _is_latin_alnum(char: str) -> bool:
    return char.isascii() and char.isalnum()

def _cjk_latin_gap(prev: str, nxt: str, size: float) -> float:
    """How much extra x should be pushed when `prev` is adjacent to `nxt`: only give gaps on the "Chinese characters ↔ half-width alphanumeric" boundary. """
    if not prev or not nxt:
        return 0.0
    if _is_cjk_char(prev) == _is_cjk_char(nxt):
        return 0.0
    if not (_is_latin_alnum(prev) or _is_latin_alnum(nxt)):
        return 0.0
    return size * CJK_LATIN_GAP_RATIO

class MixedFont:
    """Mixed Chinese and English font pairs: Chinese uses CJK fonts, and Spanish uses serif fonts.

    Only `ascender` / `text_length` / `has_glyph` are exposed to the outside world - exactly the line breaks, font sizes and wraps.
    Backfill all interfaces used by helper functions so they don't have to be aware of double fonts; use `runs` to cut a line into pieces when actually dropping characters
    For consecutive fragments with the same font, change the font one paragraph at a time. Measurement and falling characters share the same set of divisions, and the measured width is the drawn width.
    """

    def __init__(self, cjk: fitz.Font, latin: fitz.Font) -> None:
        self.cjk = cjk
        self.latin = latin
        # Chinese and English on the same line must share the baseline: use the larger ascender as offset, otherwise the two fonts will be based on their own
        # ascender For falling characters, Chinese will be a bit higher than Western (imitation Song Dynasty 0.86 / Times 0.89).
        self.ascender = max(cjk.ascender, latin.ascender)

    def _font_for(self, char: str) -> fitz.Font:
        code = ord(char)
        if code < _LATIN_RANGE_MAX and self.latin.has_glyph(code):
            return self.latin
        return self.cjk

    def runs(self, text: str, fontsize: float) -> list[tuple[str, fitz.Font, float]]:
        """Cut into (text, font, extra x to be pushed before the segment) segments, and merge adjacent characters with the same font into one segment.

        Even if both sides fall into the same font (the letters that come with the CJK font) at the junction of Chinese and English, they must be disconnected here: the gap is
        "Push an extra section of
        """
        runs: list[tuple[str, fitz.Font, float]] = []
        prev = ""
        for char in text:
            font = self._font_for(char)
            gap = _cjk_latin_gap(prev, char, fontsize)
            if runs and runs[-1][1] is font and not gap:
                runs[-1] = (runs[-1][0] + char, font, runs[-1][2])
            else:
                runs.append((char, font, gap))
            prev = char
        return runs

    def text_length(self, text: str, fontsize: float) -> float:
        return sum(
            font.text_length(chunk, fontsize) + gap
            for chunk, font, gap in self.runs(text, fontsize)
        )

    def has_glyph(self, code: int) -> bool:
        return self.cjk.has_glyph(code) or self.latin.has_glyph(code)

def _missing_glyphs(text: str, font: fitz.Font | MixedFont) -> set[str]:
    return {ch for ch in text if not ch.isspace() and not font.has_glyph(ord(ch))}

def _strip_symbol_pua(text: str) -> str:
    """Replace bullet/decorative glyphs in private areas with spacers.

    If not processed, `_missing_glyphs` will judge the entire block as a "missing glyph" due to this single character and retain the original English text - actual measurement
    There are two bulleted items in the resume, so the entire paragraph is not translated. Replacing it with `·` not only retains its original separation function, but also makes any CJK
    All fonts have glyphs.
    """
    if not _SYMBOL_PUA_RE.search(text):
        return text
    return _normalize(_SYMBOL_PUA_RE.sub(" · ", text))

def _tokenize(text: str) -> list[tuple[str, bool]]:
    """ is cut into (token, leading space) sequences; placeholders and Latin words are atomic units. """
    items: list[tuple[str, bool]] = []
    pending_space = False
    for raw in _TOKEN_RE.findall(text):
        if not raw:
            continue
        if raw.isspace():
            pending_space = bool(items)
            continue
        items.append((raw, pending_space))
        pending_space = False
    return items

def _split_long_token(
    token: str, font: fitz.Font | MixedFont, size: float, max_width: float
) -> list[str]:
    if font.text_length(token, size) <= max_width or len(token) <= 1:
        return [token]
    chunks: list[str] = []
    current = ""
    for ch in token:
        if current and font.text_length(current + ch, size) > max_width:
            chunks.append(current)
            current = ch
        else:
            current += ch
    if current:
        chunks.append(current)
    return chunks

def wrap_text(
    text: str,
    font: fitz.Font | MixedFont,
    fontsize: float,
    max_width: float,
    no_start: frozenset[str] = NO_LINE_START,
    no_end: frozenset[str] = NO_LINE_END,
) -> list[str]:
    """CJK-perceived greedy line breaks: word breaks + Latin word boundaries + first and last line prohibitions.

    When accumulating the width, you must include the "Chinese-English boundary gap" (`_lead`): the gap is not a space character in the string.
    It is an extra section of x pushed at the junction when the word is placed. Only by accumulating according to the same set of rules, the measured line width will be equal to the drawn line width.
    """
    if max_width <= 1:
        return [text]
    space_width = font.text_length(" ", fontsize)
    items: list[tuple[str, float, bool]] = []
    for token, space_before in _tokenize(text):
        for chunk in _split_long_token(token, font, fontsize, max_width):
            width = font.text_length(chunk, fontsize)
            items.append((chunk, width, space_before))
            space_before = False

    lines: list[list[tuple[str, float, bool]]] = []
    current: list[tuple[str, float, bool]] = []
    current_width = 0.0

    def _lead(space_before: bool, token: str) -> float:
        """How many x (including the gaps between Chinese and English) need to be pushed before connecting `token` to the end of the current line. """
        if not current:
            return 0.0
        if space_before:
            return space_width
        return _cjk_latin_gap(current[-1][0][-1], token[0], fontsize)

    def _add(item: tuple[str, float, bool]) -> None:
        nonlocal current_width
        token, width, space_before = item
        current_width += _lead(space_before, token)
        current.append(item)
        current_width += width

    def _render(group: list[tuple[str, float, bool]]) -> str:
        out = ""
        for token, _, space_before in group:
            if out and space_before:
                out += " "
            out += token
        return out

    for item in items:
        token, width, space_before = item
        extra = _lead(space_before, token)
        if not current or current_width + extra + width <= max_width:
            _add(item)
            continue
        if token[0] in no_start:
            _add(item)  # Punctuation is not allowed to appear at the beginning of the line, slight overflow is allowed
            lines.append(current)
            current, current_width = [], 0.0
            continue
        if len(current) > 1 and _render(current)[-1] in no_end:
            moved = current.pop()
            # The one that bounces must be the one at the end of the line. The token in front of it has not changed, so ask again at this time `_lead`
            # What you get is the section you pushed when you added it (including the gap between Chinese and English), and subtracting it back just offsets it.
            current_width -= moved[1] + _lead(moved[2], moved[0])
            lines.append(current)
            current, current_width = [], 0.0
            _add(moved)
            extra = _lead(space_before, token)
            if current_width + extra + width <= max_width:
                _add(item)
                continue
            lines.append(current)
            current, current_width = [], 0.0
            _add(item)
            continue
        lines.append(current)
        current, current_width = [], 0.0
        _add(item)

    if current:
        lines.append(current)
    return [_render(group) for group in lines] or [text]
