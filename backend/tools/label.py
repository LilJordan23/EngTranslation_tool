"""Small annotation set scaffolding: export the page to be annotated → manually fill in the TSV → rescore according to the current rules.

Usage (in `backend` directory):

    python tools/label.py export # Export four articles with a total of 20 pages according to the default page plan
    python tools/label.py export --case double-column --pages 3,4,5
    python tools/label.py status # Only watch the labeling progress, no redrawing, no money
    python tools/label.py score # Resume the layout according to the current rules and compare it with the label
    python tools/label.py score --refresh-layout # Re-extract even the layout cache (when the extraction rules are changed)

Why do we need this script?
------------------
`acceptance.py` compares "whether this round is similar to the previous round", but cannot compare "whether this round is correct". When there is no artificial benchmark,
No matter how wrong the rules are, as long as you are consistent every round, you will pass all the way. plan_up.md The second round requires exactly that benchmark, and the roll call
Let’s pin down the two things that are most likely to break quietly:

    Text coverage = number of text characters that should be translated successfully / number of text characters that should be translated manually
    False skip rate = number of text characters that should be translated by skipping rules / total number of text characters that should be translated

The latter is especially important: when the main text is skipped by mistake, a Chinese paragraph is missing from the product, and indicators such as "untranslation rate" look better.

The label file is TSV (`workspace/labels/<case>.tsv`), which can be modified in batches by opening it directly in Excel:

    page block_id reviewed gold_cat gold_skip auto_cat auto_skip chars text
    3 3:12 1 body 0 body 0 421 We propose...

- `gold_cat` / `gold_skip` are pre-filled according to the current rules when exporting, and only the wrong lines are manually corrected;
- `reviewed` is exported as `0`, and the manually confirmed rows are changed to `1` - without this column, it is impossible to distinguish between "reviewed and approved" and "reviewed"
  "Didn't read it at all", and `score` only counts rows with `reviewed=1` (`--include-unreviewed` can be forced to count all,
  But that kind of scoring is just "comparing the rules with yourself", which always equals a full score and is only used for self-examination);
- `auto_*` retains the judgment at the moment of export and does not change it. After the rules are changed, re-run `score`, and you will know the difference once you compare the two.
  You can also tell whether the change is "fixed" or "conveniently breaks something else."
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent
BACKEND_DIR = TOOLS_DIR.parent
for _path in (TOOLS_DIR, BACKEND_DIR):  # Allow `python tools/label.py` to run directly
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import fitz  # noqa: E402

from acceptance import CASES, Case, describe_pdf, fetch_case  # noqa: E402
from app.config import Settings, apply_workspace_settings  # noqa: E402
from app.pdf_engine import (  # noqa: E402
    DocumentLayout,
    extract_layout,
    layout_stale_reason,
    load_layout,
    save_layout,
)

# Each article will have 5 pages, and the four articles will have 20 pages in total (plan_up.md Round 2: "Select about 20 pages from existing materials"). Page numbers start from 0,
# Cover the categories of "title page/text page/formula page/chart page/reference page", so that the entire book is pure text:
# The misjudgment of skipping rules occurs precisely at the boundaries of the picture area, table area, and picture title.
PAGE_PLAN: dict[str, tuple[int, ...]] = {
    "single-column": (1, 2, 3, 5, 7),
    "double-column": (2, 3, 4, 6, 7),
    "math-heavy": (0, 1, 2, 3, 5),
    "figure-heavy": (0, 1, 2, 3, 4),
}

# Manually labeled categories. `gold_skip` is pre-filled by default according to "Should this category remain the original text", with the exception of manual modification.
CATEGORY_LABELS: dict[str, str] = {
    "body": "正文",
    "heading": "章节标题",
    "caption": "图题表题",
    "figure": "图区内文字",
    "table": "表区内文字",
    "reference": "参考文献",
    "formula": "公式",
    "other": "其他（页眉页脚页码等）",
}
# Default expectation for this category: 1 = keep original text, 0 = should be translated. The user's statement is that "chart areas and chart titles will not be translated."
CATEGORY_DEFAULT_SKIP: dict[str, int] = {
    "body": 0,
    "heading": 0,
    "caption": 1,
    "figure": 1,
    "table": 1,
    "reference": 1,
    "formula": 1,
    "other": 1,
}

COLUMNS = (
    "page",
    "block_id",
    "reviewed",
    "gold_cat",
    "gold_skip",
    "auto_cat",
    "auto_skip",
    "chars",
    "text",
)

# When scoring, you can only list a few question blocks at most, which are sufficient for positioning; you can filter the complete list by yourself in TSV.
MAX_LISTED = 12


# --------------------------------------------------------------------------------------
# Layout: Share the same download cache with acceptance.py to avoid repeated OCR for more than ten seconds
# --------------------------------------------------------------------------------------


def _layout_path(case: Case, settings: Settings) -> Path:
    return settings.workspace_dir / "acceptance" / "layout" / f"{case.name}.json"


def _layout_for(
    case: Case, settings: Settings, *, refresh: bool = False
) -> tuple[Path, DocumentLayout, bool]:
    """Return `(source file, layout, whether cache is reused)`.

    The reuse conditions are exactly the same as `acceptance.py` (`layout_stale_reason` criterion), so the extraction rules are changed.
    After replacing the original document and changing the chart/formula/reference strategy, it will be invalid and redrawn - the one used for scoring must be the current one.
    When judging the rules, it is meaningless to use the scores from the old version.
    """
    source = fetch_case(case, settings)
    layout_file = _layout_path(case, settings)
    if layout_file.exists() and not refresh:
        layout, _ctx = load_layout(layout_file)
        if not layout_stale_reason(layout, source, settings):
            return source, layout, True
    layout, _ctx = extract_layout(source, settings)
    save_layout(layout, layout_file)
    return source, layout, False


# --------------------------------------------------------------------------------------
# export
# --------------------------------------------------------------------------------------


def _auto_category(block) -> str:
    """Assign the block to a category according to the current rules as a pre-filled value for manual annotation.

    This is "if the rule is correct, how will it be scored?" It is an object to be tested, so it is only pre-filled and does not participate in scoring.
    """
    reason = block.skip_reason
    if block.kind == "caption":
        return "caption"
    if reason in ("figure", "table", "reference"):
        return reason
    if reason in (
        "math-dominant",
        "inline-math",
        "all-math",
        "latex-source",
        "formula-fragment",
    ):
        return "formula"
    if reason in (
        "too-short",
        "numeric",
        "link",
        "data-row",
        "native",
        "rotated",
        "noise",
        "header-footer",
    ):
        # Values, links, data lines, the original text is Chinese, rotated text, headers and footers, and pure noise: none of them are "text that should be translated".
        # Nor does it fall into any of the above categories.
        return "other"
    if block.kind == "heading":
        return "heading"
    return "body"


def _one_line(text: str) -> str:
    """Press to a single line: A tab character or newline in TSV will split the entire line into the wrong column."""
    return " ".join(text.split())


def _export_png(source: Path, pages: list[int], target_dir: Path, stem: str) -> list[Path]:
    """Render the page to be annotated into PNG so that you can manually judge "whether this is the main text or the text in the picture" by looking at the layout. """
    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with fitz.open(str(source)) as doc:
        for page_index in pages:
            pixmap = doc[page_index].get_pixmap(matrix=fitz.Matrix(150 / 72, 150 / 72))
            path = target_dir / f"{stem}-p{page_index + 1:02d}.png"
            pixmap.save(str(path))
            written.append(path)
    return written


def _case_by_name(name: str) -> Case:
    for case in CASES:
        if case.name == name:
            return case
    raise SystemExit(f"清单里没有这篇素材：{name}；可选 {[c.name for c in CASES]}")


def export_case(
    case: Case, settings: Settings, pages: tuple[int, ...] | None, *, refresh: bool = False
) -> None:
    source, layout, reused = _layout_for(case, settings, refresh=refresh)
    planned = pages if pages is not None else PAGE_PLAN.get(case.name, ())
    if not planned:
        raise SystemExit(f"[{case.name}] 没有页面计划，用 --pages 指定")

    wanted = sorted({p for p in planned if 0 <= p < layout.page_count})
    dropped = [p + 1 for p in planned if p not in wanted]  # Display page numbers starting with 1
    if dropped:
        print(f"[{case.name}] 这些计划页超出范围（共 {layout.page_count} 页），已跳过：{dropped}")

    label_dir = settings.workspace_dir / "labels"
    label_dir.mkdir(parents=True, exist_ok=True)
    tsv_path = label_dir / f"{case.name}.tsv"

    rows: list[list[object]] = []
    for page_layout in layout.pages:
        if page_layout.page not in wanted:
            continue
        for block in page_layout.blocks:
            category = _auto_category(block)
            rows.append(
                [
                    page_layout.page + 1,
                    block.block_id,
                    0,
                    category,
                    CATEGORY_DEFAULT_SKIP[category],
                    category,
                    int(not block.translatable),
                    len(block.raw_text),
                    _one_line(block.raw_text),
                ]
            )

    with tsv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(rows)

    images = _export_png(source, wanted, label_dir / "pages", case.name)
    print(
        f"[{case.name}] {'复用版面缓存' if reused else '重新抽取'} | "
        f"{len(wanted)} 页 / {len(rows)} 块 → {str(tsv_path).replace(chr(92), '/')}"
    )
    print(f"{'':<{len(case.name) + 4}}参考图 {len(images)} 张 → {str(images[0].parent).replace(chr(92), '/')}")


# --------------------------------------------------------------------------------------
# Read annotations
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class LabelRow:
    page: int
    block_id: str
    reviewed: bool
    gold_cat: str
    gold_skip: int
    auto_cat: str
    auto_skip: int
    chars: int
    text: str


def read_labels(path: Path) -> list[LabelRow]:
    """Read TSV and do basic verification: if the category is incorrectly written, or if gold_skip is not 0/1, report it on the spot.

    Silently treating illegal values as default values will cause "a typo in the label" to appear as "the indicator is inexplicably low", and it will take a long time to check.
    """
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        missing = [name for name in COLUMNS if name not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"{path.name} 缺列 {missing}，重新 export 一次")
        rows: list[LabelRow] = []
        for line_no, raw in enumerate(reader, start=2):
            category = (raw.get("gold_cat") or "").strip()
            if category not in CATEGORY_LABELS:
                raise SystemExit(
                    f"{path.name} 第 {line_no} 行 gold_cat={category!r} 不认识，"
                    f"可选 {list(CATEGORY_LABELS)}"
                )
            skip = (raw.get("gold_skip") or "").strip()
            if skip not in ("0", "1"):
                raise SystemExit(f"{path.name} 第 {line_no} 行 gold_skip={skip!r}，只能是 0 或 1")
            reviewed = (raw.get("reviewed") or "").strip()
            if reviewed not in ("0", "1"):
                raise SystemExit(f"{path.name} 第 {line_no} 行 reviewed={reviewed!r}，只能是 0 或 1")
            rows.append(
                LabelRow(
                    page=int(raw["page"]),
                    block_id=str(raw["block_id"]).strip(),
                    reviewed=reviewed == "1",
                    gold_cat=category,
                    gold_skip=int(skip),
                    auto_cat=(raw.get("auto_cat") or "").strip(),
                    auto_skip=int((raw.get("auto_skip") or "0").strip() or 0),
                    chars=int(raw.get("chars") or 0),
                    text=raw.get("text") or "",
                )
            )
    return rows


# --------------------------------------------------------------------------------------
# rate
# --------------------------------------------------------------------------------------


@dataclass
class Stats:
    """Confusion matrix of skip rules on a certain block (weighted by the number of characters and weighted by the number of blocks).

    Positive category = "should be skipped": `tp` is really skipped (the original text is retained), `fp` is mistakenly skipped (the translated text is not translated -
    The most expensive mistake), `fn` is a missed skip (the chart document is translated into Chinese).
    """

    tp_blocks: int = 0
    fp_blocks: int = 0
    fn_blocks: int = 0
    tn_blocks: int = 0
    tp_chars: int = 0
    fp_chars: int = 0
    fn_chars: int = 0
    tn_chars: int = 0

    def add(self, *, gold_skip: bool, actual_skip: bool, chars: int) -> None:
        if gold_skip and actual_skip:
            self.tp_blocks += 1
            self.tp_chars += chars
        elif not gold_skip and actual_skip:
            self.fp_blocks += 1
            self.fp_chars += chars
        elif gold_skip and not actual_skip:
            self.fn_blocks += 1
            self.fn_chars += chars
        else:
            self.tn_blocks += 1
            self.tn_chars += chars

    @property
    def precision(self) -> float | None:
        denominator = self.tp_blocks + self.fp_blocks
        return self.tp_blocks / denominator if denominator else None

    @property
    def recall(self) -> float | None:
        denominator = self.tp_blocks + self.fn_blocks
        return self.tp_blocks / denominator if denominator else None


@dataclass
class CaseScore:
    case: str
    reviewed: int
    total: int
    # Blocks extracted from the annotation page but not in the annotation table (mostly because the rules have changed the block division and cut one piece into two pieces)
    missing_rows: int = 0
    overall: Stats = field(default_factory=Stats)
    per_category: dict[str, Stats] = field(default_factory=lambda: defaultdict(Stats))
    disappeared: list[LabelRow] = field(default_factory=list)
    false_skips: list[tuple[LabelRow, str]] = field(default_factory=list)
    missed_skips: list[tuple[LabelRow, str]] = field(default_factory=list)
    changed: list[tuple[LabelRow, str]] = field(default_factory=list)
    body_chars_total: int = 0
    body_chars_translated: int = 0

    @property
    def body_coverage(self) -> float | None:
        return (
            self.body_chars_translated / self.body_chars_total
            if self.body_chars_total
            else None
        )

    @property
    def body_false_skip_ratio(self) -> float | None:
        """The proportion of characters that "should be translated but were skipped" in the text. It is complementary to coverage, but when viewed separately, you can clearly see whether it is a missed translation or a misjudgement. """
        body = self.per_category.get("body")
        if body is None or not self.body_chars_total:
            return None
        return body.fp_chars / self.body_chars_total


def score_case(
    case: Case,
    settings: Settings,
    *,
    refresh: bool = False,
    include_unreviewed: bool = False,
) -> CaseScore | None:
    label_path = settings.workspace_dir / "labels" / f"{case.name}.tsv"
    if not label_path.exists():
        return None
    rows = read_labels(label_path)
    used = [row for row in rows if row.reviewed or include_unreviewed]
    score = CaseScore(case=case.name, reviewed=sum(1 for r in rows if r.reviewed), total=len(rows))
    if not used:
        return score

    _source, layout, _reused = _layout_for(case, settings, refresh=refresh)
    blocks = layout.blocks_by_id()
    seen: set[str] = set()

    for row in used:
        block = blocks.get(row.block_id)
        if block is None:
            # The block disappeared during extraction (the rules changed the block division, or the original page was changed). This situation is treated as worst case scenario:
            # "The entire paragraph that should be translated disappears" means that it is not translated, and the characters are included in the denominator but not the numerator.
            score.disappeared.append(row)
            if row.gold_skip == 0:
                score.body_chars_total += row.chars
            continue
        seen.add(row.block_id)
        chars = len(block.raw_text)
        actual_skip = not block.translatable
        score.overall.add(
            gold_skip=bool(row.gold_skip), actual_skip=actual_skip, chars=chars
        )
        score.per_category[row.gold_cat].add(
            gold_skip=bool(row.gold_skip), actual_skip=actual_skip, chars=chars
        )
        if row.gold_cat == "body" and not row.gold_skip:
            score.body_chars_total += chars
            if not actual_skip:
                score.body_chars_translated += chars
        if not row.gold_skip and actual_skip:
            score.false_skips.append((row, block.skip_reason or "?"))
        elif row.gold_skip and not actual_skip:
            score.missed_skips.append((row, block.kind))
        # It is inconsistent with the judgment at the moment of export - this is where this rule change actually affects.
        if row.auto_skip != int(actual_skip):
            was = "跳过" if row.auto_skip else "翻译"
            now = "跳过" if actual_skip else "翻译"
            score.changed.append((row, f"{was} → {now}（{block.skip_reason or 'translatable'}）"))

    # Count only the extra blocks on the "marked pages". Most of the blocks in the entire document that are not included in the annotation table are just **unplanned pages**
    # (Each article only marks 5 pages), counting them together will make the number always one or two hundred, and every time it runs, it will prompt "It may be a block division."
    #Changed"——A warning that is always on means there is no warning.
    # `row.page` is the page number starting from 1 in TSV, `Block.page` is starting from 0, it must be changed back to the same caliber: mix and match
    # Count in a batch of unplanned pages (the numbers just hit) and get a seemingly reasonable error number.
    labeled_pages = {row.page - 1 for row in used}
    score.missing_rows = sum(
        1 for block in blocks.values() if block.page in labeled_pages and block.block_id not in seen
    )
    return score


def _pct(value: float | None) -> str:
    return "?" if value is None else f"{value * 100:.1f}%"


def _ratio(value: float | None) -> str:
    return "?" if value is None else f"{value:.2f}"


def print_score(score: CaseScore, case: Case) -> None:
    overall = score.overall
    print(
        f"[{case.name}] 已标注 {score.reviewed}/{score.total} 行 | "
        f"正文覆盖率 {_pct(score.body_coverage)}（{score.body_chars_translated}/"
        f"{score.body_chars_total} 字符） | 正文误跳过 {_pct(score.body_false_skip_ratio)} | "
        f"跳过 P {_ratio(overall.precision)} / R {_ratio(overall.recall)}"
    )
    if score.disappeared:
        print(f"  抽取里找不到的块 {len(score.disappeared)} 个（按「没译出来」计）：", end="")
        print("、".join(f"{r.block_id}({CATEGORY_LABELS[r.gold_cat]})" for r in score.disappeared[:MAX_LISTED]))
    if score.missing_rows:
        print(f"  已标注页上多出来的块 {score.missing_rows} 个（标注表里没有，多半是块划分改了）")

    print(f"  {'类别':<16}{'块数':>6}{'真跳过':>7}{'误跳过':>7}{'漏跳过':>7}{'P':>7}{'R':>7}")
    for category, label in CATEGORY_LABELS.items():
        stats = score.per_category.get(category)
        if stats is None:
            continue
        print(
            f"  {label:<16}{stats.tp_blocks + stats.fp_blocks + stats.fn_blocks + stats.tn_blocks:>6}"
            f"{stats.tp_blocks:>7}{stats.fp_blocks:>7}{stats.fn_blocks:>7}"
            f"{_ratio(stats.precision):>7}{_ratio(stats.recall):>7}"
        )

    if score.false_skips:
        print(f"  ⚠ 误跳过（该译却被跳）{len(score.false_skips)} 处：")
        for row, reason in score.false_skips[:MAX_LISTED]:
            print(f"      p{row.page} {row.block_id:<8} skip_reason={reason:<14} {row.text[:60]}")
    if score.missed_skips:
        print(f"  漏跳过（该留原文却被译）{len(score.missed_skips)} 处：")
        for row, kind in score.missed_skips[:MAX_LISTED]:
            print(f"      p{row.page} {row.block_id:<8} kind={kind:<10} {row.text[:60]}")
    if score.changed:
        print(f"  相比导出时判定有变化 {len(score.changed)} 处（本次规则改动动到的地方）：")
        for row, note in score.changed[:MAX_LISTED]:
            print(f"      p{row.page} {row.block_id:<8} {note:<22} {row.text[:50]}")


# --------------------------------------------------------------------------------------
# Command
# --------------------------------------------------------------------------------------


def _status(settings: Settings) -> int:
    """Read only TSV, no redraw: mark which step you have reached."""
    label_dir = settings.workspace_dir / "labels"
    paths = sorted(label_dir.glob("*.tsv")) if label_dir.is_dir() else []
    if not paths:
        print(f"还没有标注文件：先跑 `python tools/label.py export`（目录 {label_dir}）")
        return 0
    total = reviewed = 0
    for path in paths:
        rows = read_labels(path)
        done = sum(1 for row in rows if row.reviewed)
        total += len(rows)
        reviewed += done
        mark = "完成" if done == len(rows) and rows else "待标注"
        print(f"{path.stem:<16}{done:>5}/{len(rows):<5}{_pct(done / len(rows) if rows else None):>8}  {mark}")
    print(f"{'合计':<16}{reviewed:>5}/{total:<5}{_pct(reviewed / total if total else None):>8}")
    print("\n在 TSV 里改 gold_cat / gold_skip，并把确认过的行 reviewed 改成 1。")
    return 0


def _parse_pages(raw: str | None) -> tuple[int, ...] | None:
    if not raw:
        return None
    try:
        return tuple(int(part) - 1 for part in raw.split(",") if part.strip())  # Enter the page number starting with 1
    except ValueError:
        raise SystemExit(f"--pages 只接受逗号分隔的页号，例如 3,4,5；收到 {raw!r}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="小标注集：导出 / 打分")
    sub = parser.add_subparsers(dest="command", required=True)

    export = sub.add_parser("export", help="导出待标注 TSV 与参考页图")
    export.add_argument("--case", action="append", default=[], help="只导出某篇，可重复")
    export.add_argument("--pages", help="复写页面计划，用 1 起页号：--pages 3,4,5")
    export.add_argument("--refresh-layout", action="store_true", help="强制重新抽取版面")

    sub.add_parser("status", help="只看标注进度")

    score = sub.add_parser("score", help="按当前规则重抽，与标注比对")
    score.add_argument("--case", action="append", default=[], help="只打分某篇，可重复")
    score.add_argument("--refresh-layout", action="store_true", help="强制重新抽取版面")
    score.add_argument(
        "--include-unreviewed",
        action="store_true",
        help="连没标注的行一起算（只是规则自比，恒等于满分，用于自检）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    settings = apply_workspace_settings(Settings.from_env())
    settings.ensure_dirs()

    if args.command == "status":
        return _status(settings)

    if args.command == "export":
        names = args.case or list(PAGE_PLAN)
        pages = _parse_pages(args.pages)
        for name in names:
            case = _case_by_name(name)
            # Scanned documents and Chinese-converted documents are not included in the annotation plan: their judgment criteria are OCR text, not skip rules.
            source = fetch_case(case, settings)
            print(f"== {case.name} ({case.kind}) | {describe_pdf(source)}")
            export_case(case, settings, pages, refresh=args.refresh_layout)
        return 0

    names = args.case or [c.name for c in CASES]
    scored = 0
    for name in names:
        case = _case_by_name(name)
        score = score_case(
            case,
            settings,
            refresh=args.refresh_layout,
            include_unreviewed=args.include_unreviewed,
        )
        if score is None:
            continue
        if score.reviewed == 0 and not args.include_unreviewed:
            print(f"[{case.name}] 还没有标注过的行（{score.total} 行待标注），跳过打分")
            continue
        print_score(score, case)
        scored += 1
    if not scored:
        print("\n没有可打分的标注：先 `python tools/label.py export`，填完 TSV 再 score。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
