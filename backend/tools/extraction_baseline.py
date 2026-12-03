"""Extract baseline: solidify "what the current extraction result looks like" into comparable JSON.

`write` before refactoring/changing the rules, and after `check`, you can answer "Have the block divisions changed?" - without looking through the PDF with the naked eye.
Only record the **structural fingerprint** (block number, category, skip reason, integer bbox, masked text hash), do not record the text content,
Therefore, the baseline file can be entered into the repository without bringing in the original text of the paper.

Usage (in the backend directory):
    python tools/extraction_baseline.py write # Generate baseline/extraction-v<version>.json
    python tools/extraction_baseline.py check # Compare with the baseline block by block, if there is any difference, exit code 1
    python tools/extraction_baseline.py check --baseline ../baseline/extraction-v34.json
    python tools/extraction_baseline.py write --include-real #Additionally include workspace external samples (for local use)

The default material is `workspace/fixtures/*.pdf` (`acceptance.py fetch` can be re-downloaded),
So the baseline is reproducible on a clean machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from app.config import Settings  # noqa: E402
from app.masking import PLACEHOLDER_RE  # noqa: E402
from app.pdf_engine import EXTRACT_ALGORITHM_VERSION, extract_layout  # noqa: E402

DEFAULT_BASELINE = PROJECT_DIR / "baseline" / f"extraction-v{EXTRACT_ALGORITHM_VERSION}.json"
SETTINGS_KEYS = (
    "translate_tables",
    "skip_references",
    "skip_header_footer",
    "protect_inline_math",
    "center_align",
    "min_block_chars",
    "math_dominant_ratio",
    "min_font_size",
    "line_height_ratio",
    "space_gap_ratio",
    "ocr_engine",
    "ocr_margin_mask",
)


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def snapshot(pdf: Path, settings: Settings) -> dict:
    layout, _ = extract_layout(pdf, settings)
    blocks = []
    for block in layout.iter_blocks():
        blocks.append(
            {
                "id": block.block_id,
                "kind": block.kind,
                "skip": block.skip_reason,
                "not_translatable": not block.translatable,
                # Jitter within half a point comes from font metrics and does not count division changes.
                "bbox": [round(value * 2) / 2 for value in block.bbox],
                "text": _digest(block.raw_text),
                "masked": _digest(block.masked_text),
                "math": len(PLACEHOLDER_RE.findall(block.masked_text)),
                "protected": len(block.protected_rects),
            }
        )
    return {
        "pages": layout.page_count,
        "coordinate_space": layout.coordinate_space,
        "blocks": blocks,
    }


def collect(settings: Settings, include_real: bool) -> dict:
    fixture_dir = settings.workspace_dir / "fixtures"
    paths = sorted(fixture_dir.glob("*.pdf"))
    if include_real:
        for extra in sorted((settings.workspace_dir.parent / "build" / "dist" / "workspace" / "uploads").glob("*.pdf")):
            paths.append(extra)
    docs = {}
    for path in paths:
        if not path.exists():
            continue
        docs[path.name] = snapshot(path, settings)
    return {
        "algorithm_version": EXTRACT_ALGORITHM_VERSION,
        "settings": {key: getattr(settings, key) for key in SETTINGS_KEYS},
        "docs": docs,
    }


def compare(expected: dict, actual: dict) -> list[str]:
    problems: list[str] = []
    if expected.get("algorithm_version") != actual.get("algorithm_version"):
        problems.append(
            f"算法版本不同：基线 {expected.get('algorithm_version')} → 当前 {actual.get('algorithm_version')}"
        )
    for key, value in expected.get("settings", {}).items():
        if actual.get("settings", {}).get(key) != value:
            problems.append(f"配置不同：{key} {value!r} → {actual.get('settings', {}).get(key)!r}")
    old_docs = expected.get("docs", {})
    new_docs = actual.get("docs", {})
    for name in sorted(set(old_docs) | set(new_docs)):
        if name not in old_docs:
            problems.append(f"{name}: 新出现的文档")
            continue
        if name not in new_docs:
            problems.append(f"{name}: 文档消失")
            continue
        old, new = old_docs[name], new_docs[name]
        if old["pages"] != new["pages"]:
            problems.append(f"{name}: 页数 {old['pages']} → {new['pages']}")
        old_blocks, new_blocks = old["blocks"], new["blocks"]
        if len(old_blocks) != len(new_blocks):
            problems.append(f"{name}: 块数 {len(old_blocks)} → {len(new_blocks)}")
        for before, after in zip(old_blocks, new_blocks):
            if before == after:
                continue
            fields = [key for key in before if before[key] != after.get(key)]
            problems.append(f"{name} {before['id']}: 字段变化 {fields}")
            if len(problems) > 40:
                problems.append("……差异过多，仅列前 40 条")
                return problems
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抽取基线：固化与对比块划分")
    parser.add_argument("command", choices=("write", "check"))
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--include-real", action="store_true", help="额外收录打包工作区里的样本")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    settings.ensure_dirs()
    baseline_path = Path(args.baseline)

    if args.command == "write":
        payload = collect(settings, args.include_real)
        if not payload["docs"]:
            print("没有找到 PDF 样本；未写入基线。请先准备 workspace/fixtures 中的样本。")
            return 2
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        total = sum(len(doc["blocks"]) for doc in payload["docs"].values())
        print(f"已写入 {baseline_path}（{len(payload['docs'])} 篇 / {total} 块，v{EXTRACT_ALGORITHM_VERSION}）")
        return 0

    if not baseline_path.exists():
        print(f"基线不存在：{baseline_path}（先跑 write）")
        return 2
    expected = json.loads(baseline_path.read_text(encoding="utf-8"))
    actual = collect(settings, args.include_real)
    problems = compare(expected, actual)
    if problems:
        print(f"与基线不一致（{len(problems)} 条）：")
        for problem in problems:
            print("  - " + problem)
        return 1
    print(f"与基线一致：{len(actual['docs'])} 篇，v{actual['algorithm_version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
