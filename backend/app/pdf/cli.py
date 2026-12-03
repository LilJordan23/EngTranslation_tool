"""Command line self-test entry (python -m app.pdf_engine --selftest). """

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


from ..config import Settings
from ..masking import (
    DocumentContext,
)

from .model import (
    DocumentLayout,
)
from .io import (
    save_layout,
)
from .extract import extract_layout

def selftest(
    layout_or_path: DocumentLayout | str | Path,
    ctx: DocumentContext | None = None,
    settings: Settings | None = None,
) -> dict:
    """Mask loopback self-test: count the number of hits of `unmask(masked_text) == raw_text` in the translatable block.

    You can pass in the extracted `(layout, ctx)` to avoid repeated parsing, or you can just pass in the PDF path.
    """
    if isinstance(layout_or_path, DocumentLayout):
        layout = layout_or_path
        context = ctx or DocumentContext(doc_id=layout.doc_id)
    else:
        layout, context = extract_layout(
            layout_or_path, settings or Settings.from_env()
        )

    checked = 0
    matched = 0
    mismatched: list[str] = []
    for block in layout.iter_blocks():
        if block.skip_translate:
            continue
        checked += 1
        if context.unmask(block.masked_text) == block.raw_text:
            matched += 1
        else:
            mismatched.append(block.block_id)

    report = {
        "doc_id": layout.doc_id,
        "pages": layout.page_count,
        "blocks": layout.stats["blocks"],
        "translatable": layout.stats["translatable"],
        "skip_reasons": layout.stats["skipped"],
        "registry": layout.stats["registry"],
        "non_contiguous": context.registry.non_contiguous(),
        "ocr_required_pages": layout.stats.get("ocr_required_pages", []),
        "roundtrip": {"checked": checked, "matched": matched, "mismatched": mismatched},
    }
    return report

def _main() -> int:
    # Windows may choose cp1252 when stdout is redirected; first fix it to UTF-8 to avoid triggering Chinese diagnostic information
    # UnicodeEncodeError instead of reporting the true PDF self-test results.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="PyMuPDF 版面引擎自检")
    parser.add_argument("pdf", help="待分析的 PDF 路径")
    parser.add_argument("--selftest", action="store_true", help="输出块统计与掩码回环自检")
    parser.add_argument("--dump", help="把抽取结果写入指定 JSON 路径")
    args = parser.parse_args()

    settings = Settings.from_env()
    layout, ctx = extract_layout(args.pdf, settings)
    if args.dump:
        save_layout(layout, args.dump)
    report = selftest(layout, ctx)
    print(json.dumps(report, ensure_ascii=False, indent=2))

    checked = report["roundtrip"]["checked"]  # type: ignore[index]
    matched = report["roundtrip"]["matched"]  # type: ignore[index]
    if checked and matched != checked:
        print(f"[FAIL] 掩码回环不一致：{matched}/{checked}")
        return 1
    if report["non_contiguous"]:
        print(f"[FAIL] 占位符编号不连续：{report['non_contiguous']}")
        return 1
    ocr_pages = report["ocr_required_pages"]  # type: ignore[index]
    if ocr_pages and not checked:
        print(f"[WARN] 该 PDF 没有可用文本层，以下页需要 OCR：{ocr_pages}")
        return 0
    print(f"[OK] 掩码回环 {matched}/{checked}")
    return 0
