from __future__ import annotations

from dataclasses import replace

import fitz
import pytest

from app.config import font_preset_options
from app.pdf import fonts as fonts_module


def test_resolved_font_pair_can_write_mixed_text(settings):
    """It is not enough that the system font can be loaded. The font finally selected must be able to be written into PDF by TextWriter. """
    from app.pdf_engine import load_font_pair

    font, _font_name, _font_source, _warnings = load_font_pair(settings)
    doc = fitz.open()
    try:
        page = doc.new_page()
        writer = fitz.TextWriter(page.rect)
        cursor = 72.0
        for chunk, run_font, gap in font.runs("中文 ABC 123", 12.0):
            cursor += gap
            writer.append(
                fitz.Point(cursor, 72.0),
                chunk,
                font=run_font,
                fontsize=12.0,
            )
            cursor += run_font.text_length(chunk, 12.0)

        writer.write_text(page)

        assert "中文" in page.get_text()
        assert "ABC" in page.get_text()
    finally:
        doc.close()


def test_custom_font_path_must_be_a_writable_font(tmp_path):
    """Fake font files must be rejected before saving. You cannot wait until the task product is found to have no glyphs. """
    broken = tmp_path / "broken.ttf"
    broken.write_bytes(b"not a font")

    with pytest.raises(ValueError, match="不可用"):
        fonts_module.validate_font_path(broken, "cjk")


def test_explicit_font_preset_never_falls_back(settings, monkeypatch: pytest.MonkeyPatch):
    """When a font is explicitly selected but is unavailable, an error must be reported and it cannot be quietly replaced by an automatic link. """
    preset = next(
        item
        for item in font_preset_options("cjk")
        if item.value not in {"auto", "custom"}
    )
    selected = replace(settings, cjk_font_preset=preset.value, cjk_font_path=None)
    monkeypatch.setattr(
        fonts_module,
        "_probe_font_path",
        lambda _path, _kind: (False, "模拟不可写字体"),
    )

    with pytest.raises(RuntimeError, match="不可用"):
        fonts_module.load_cjk_font(selected)


def test_auto_font_fallback_is_reported(settings, monkeypatch: pytest.MonkeyPatch):
    """Only automatic mode allows falling back to built-in fonts, and the reason for falling back must be brought back to the settings page and task report. """
    selected = replace(settings, cjk_font_preset="auto", cjk_font_path=None)
    monkeypatch.setattr(
        fonts_module,
        "_probe_font_path",
        lambda _path, _kind: (False, "模拟缺少系统字体"),
    )
    monkeypatch.setattr(fonts_module, "_can_write_text", lambda _font, _text: True)

    loaded = fonts_module.load_cjk_font(selected)

    assert loaded.source == "builtin"
    assert loaded.preset == "auto"
    assert loaded.warnings
    assert "回退" in loaded.warnings[0]
