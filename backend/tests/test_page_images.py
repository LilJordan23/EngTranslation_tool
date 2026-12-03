"""Original-page rendering tests for multimodal paper analysis."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import fitz

from app.services import page_images


def _pdf_with_pages(path: Path, count: int) -> Path:
    document = fitz.open()
    for page_number in range(1, count + 1):
        page = document.new_page(width=595.0, height=842.0)
        page.insert_text((72, 72), f"Original page {page_number}", fontsize=12)
    path.write_bytes(document.tobytes())
    document.close()
    return path


def test_renders_every_original_page_when_the_document_fits(tmp_path: Path):
    source = _pdf_with_pages(tmp_path / "seventeen-pages.pdf", 17)

    batch = page_images.render_page_images(source)

    assert batch.pages == list(range(1, 18))
    assert batch.total_pages == 17
    assert len(batch.parts) == 17
    assert batch.omitted_pages == []
    assert batch.failed_pages == []
    assert batch.source_failed is False
    assert batch.truncated is False
    assert all(
        str(part["image_url"]["url"]).startswith("data:image/jpeg;base64,")
        for part in batch.parts
    )


def test_reports_pages_omitted_by_the_single_request_cap(tmp_path: Path):
    source = _pdf_with_pages(tmp_path / "twenty-one-pages.pdf", 21)

    batch = page_images.render_page_images(source)

    assert len(batch.pages) == page_images.MAX_PROMPT_PAGES == 20
    assert len(set(batch.omitted_pages)) == 1
    assert set(batch.pages).isdisjoint(batch.omitted_pages)
    assert batch.truncated is True
    assert any("单次最多分析 20 页" in warning for warning in batch.warnings)


def test_one_broken_page_does_not_discard_the_other_pages(
    tmp_path: Path, monkeypatch
):
    class FakePage:
        rect = SimpleNamespace(width=600.0, height=800.0)

        def __init__(self, page_number: int):
            self.page_number = page_number

        def get_pixmap(self, **_kwargs):
            if self.page_number == 2:
                raise ValueError("damaged page")
            return SimpleNamespace(tobytes=lambda *_args, **_kwargs: b"jpeg")

    class FakeDocument:
        page_count = 3

        def load_page(self, index: int):
            return FakePage(index + 1)

        def close(self):
            return None

    monkeypatch.setattr(page_images.fitz, "open", lambda _path: FakeDocument())

    batch = page_images.render_page_images(tmp_path / "not-read.pdf")

    assert batch.pages == [1, 3]
    assert batch.failed_pages == [2]
    assert batch.truncated is True
    assert any("第 2 页原始图像渲染失败" in warning for warning in batch.warnings)


def test_broken_pdf_returns_coverage_error_instead_of_raising(tmp_path: Path):
    source = tmp_path / "broken.pdf"
    source.write_bytes(b"not a PDF")

    batch = page_images.render_page_images(source)

    assert batch.parts == []
    assert batch.source_failed is True
    assert batch.truncated is True
    assert any("无法渲染原始 PDF 页面" in warning for warning in batch.warnings)
