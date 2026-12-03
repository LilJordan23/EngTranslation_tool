"""Formula sequence diagnosis: Quantify how many blocks may be accidentally damaged by "strict sequence inspection".

Read only existing `extracted/*.json` (layout) and `<stem>.translations.json` (translation), no model call, zero cost.
Output three types of numbers:

- `multi`: the number of blocks in which the masked text in the translatable block contains ≥2 `[MATH_n]` (the only scope of the sequence check);
- `translated`: the number of blocks that actually contain translations;
- `order_bad`: The number of blocks with the same translation placeholder ** frequency but different order ** - these are what v28 strict inspection will reject,
  In the new version, "suspected accidental injury" will be implemented by retrying/splitting sentences/retaining the original text;
- `stale`: Blocks whose frequency does not match (mostly because the layout and the translation are not of the same generation, so it cannot be considered as accidental damage).

Usage (in the backend directory):
    python tools/formula_order_report.py --workspace ..
    python tools/formula_order_report.py --workspace .. --json formula-report.json
    python tools/formula_order_report.py --doc 7001
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

# The Windows console defaults to GBK. There are often characters such as `•` in documents. Direct printing will cause UnicodeEncodeError.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app.config import Settings  # noqa: E402
from app.masking import MATH_KIND, PLACEHOLDER_RE  # noqa: E402
from app.pdf_engine import load_layout, load_translations_payload  # noqa: E402

FORMULA_SKIPS = ("math-dominant", "inline-math", "all-math", "latex-source")


@dataclass
class DocReport:
    doc: str
    pages: int = 0
    blocks: int = 0
    translatable: int = 0
    formula_skipped: int = 0
    multi: int = 0
    translated: int = 0
    order_bad: int = 0
    stale: int = 0
    examples: list[dict[str, str]] = field(default_factory=list)

    @property
    def risk_ratio(self) -> float:
        return self.order_bad / self.translated if self.translated else 0.0


def math_count(text: str) -> int:
    return sum(1 for match in PLACEHOLDER_RE.finditer(text) if match.group(1) == MATH_KIND)


def analyse(layout_path: Path) -> DocReport:
    layout, ctx = load_layout(layout_path)
    report = DocReport(doc=layout_path.stem, pages=layout.page_count)
    translations_path = layout_path.with_name(f"{layout_path.stem}.translations.json")
    translations: dict[str, str] = {}
    if translations_path.exists():
        translations, _ = load_translations_payload(translations_path)

    blocks = list(layout.iter_blocks())
    report.blocks = len(blocks)
    report.translatable = sum(1 for block in blocks if block.translatable)
    report.formula_skipped = sum(1 for block in blocks if block.skip_reason in FORMULA_SKIPS)

    for block in blocks:
        if not block.translatable:
            continue
        if math_count(block.masked_text) < 2:
            continue
        report.multi += 1
        translated = translations.get(block.block_id)
        if not translated:
            continue
        report.translated += 1
        check = ctx.check(block.masked_text, translated)
        if check.ok:
            continue
        if check.math_order_mismatch and not (check.missing or check.extra or check.unknown):
            report.order_bad += 1
            if len(report.examples) < 5:
                report.examples.append(
                    {
                        "block_id": block.block_id,
                        "source": block.masked_text[:120],
                        "translated": translated[:120],
                    }
                )
        else:
            report.stale += 1
    return report


def job_counters(workspace: Path) -> list[dict[str, object]]:
    """Read the formula sequence count in the new version of statistics from jobs.db (old tasks do not have these keys). """
    import sqlite3

    db = workspace / "jobs.db"
    if not db.exists():
        return []
    rows: list[dict[str, object]] = []
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        for filename, raw in conn.execute("select filename, stats from jobs order by created_at desc"):
            try:
                stats = json.loads(raw or "{}")
            except ValueError:
                continue
            translate = stats.get("translate") or {}
            if not translate.get("math_multi_blocks"):
                continue
            rows.append(
                {
                    "filename": filename,
                    "math_multi_blocks": translate.get("math_multi_blocks", 0),
                    "math_order_cached_rejects": translate.get("math_order_cached_rejects", 0),
                    "math_order_rejected": translate.get("math_order_rejected", 0),
                    "math_order_recovered": translate.get("math_order_recovered", 0),
                    "math_order_failed": translate.get("math_order_failed", 0),
                }
            )
    except sqlite3.Error:
        return []
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="公式顺序检查的影响面统计（只读、零成本）")
    parser.add_argument("--workspace", default=str(BACKEND_DIR.parent / "workspace"))
    parser.add_argument("--doc", default="", help="只统计文件名包含该子串的文档")
    parser.add_argument("--json", default="", help="把结果写入 JSON")
    args = parser.parse_args(argv)

    workspace = Path(args.workspace).resolve()
    settings = Settings.from_env(workspace_dir=workspace)
    extract_dir = settings.extract_dir
    if not extract_dir.is_dir():
        print(f"没有抽取目录：{extract_dir}")
        return 1

    layout_files = sorted(
        path for path in extract_dir.glob("*.json") if not path.name.endswith(".translations.json")
    )
    if args.doc:
        layout_files = [path for path in layout_files if args.doc in path.stem]
    if not layout_files:
        print("没有可统计的版面 JSON")
        return 1

    reports = [analyse(path) for path in layout_files]
    print(f"{'文档':<40}{'页':>3}{'块':>5}{'可译':>5}{'公式跳过':>6}{'多公式':>6}{'有译文':>6}{'顺序不符':>7}{'风险率':>7}")
    for report in reports:
        print(
            f"{report.doc[:39]:<40}{report.pages:>3}{report.blocks:>5}{report.translatable:>5}"
            f"{report.formula_skipped:>6}{report.multi:>6}{report.translated:>6}"
            f"{report.order_bad:>7}{report.risk_ratio:>6.1%}"
        )

    total = DocReport(doc="合计")
    for report in reports:
        total.pages += report.pages
        total.blocks += report.blocks
        total.translatable += report.translatable
        total.formula_skipped += report.formula_skipped
        total.multi += report.multi
        total.translated += report.translated
        total.order_bad += report.order_bad
        total.stale += report.stale
    print(
        f"{'合计':<40}{total.pages:>3}{total.blocks:>5}{total.translatable:>5}"
        f"{total.formula_skipped:>6}{total.multi:>6}{total.translated:>6}"
        f"{total.order_bad:>7}{total.risk_ratio:>6.1%}"
    )

    for report in reports:
        if report.examples:
            print(f"\n{report.doc} 的顺序不符样例：")
            for example in report.examples:
                print(f"  {example['block_id']}: {example['source']!r}")
                print(f"        → {example['translated']!r}")

    counters = job_counters(workspace)
    if counters:
        print("\n新版本任务里的顺序计数（v29+）：")
        for row in counters:
            print("  " + "  ".join(f"{key}={value}" for key, value in row.items()))

    if args.json:
        payload = {
            "workspace": str(workspace),
            "docs": [
                {**asdict(report), "risk_ratio": round(report.risk_ratio, 4)} for report in reports
            ],
            "job_counters": counters,
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
