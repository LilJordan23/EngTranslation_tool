"""Reading views never alter saved translations or invent formula structure."""

from app.pdf_engine import Block, DocumentLayout, PageLayout
from app.services.comparison import comparison_views


def _layout():
    block = Block(
        block_id="0:0", page=0, index=0, bbox=(0, 0, 100, 10),
        raw_text="x before y", masked_text="[MATH_1] then [MATH_2] [REF_1]",
        font_size=10, color=0, align="left", kind="paragraph", line_count=1,
        skip_translate=False, skip_reason="",
    )
    return DocumentLayout(
        doc_id="sample", pdf_path="sample.pdf", page_count=1,
        pages=[PageLayout(page=0, width=100, height=100, blocks=[block])],
        placeholders={"[MATH_1]": "x₁", "[MATH_2]": "[0,1000]", "[REF_1]": "[12]"},
        stats={"extract_fingerprint": "same"},
    )


def test_comparison_resolves_each_formula_in_translated_order_without_changing_source():
    source = {"0:0": "在[MATH_2]中表示为[MATH_1]，见[REF_1]。"}
    compatibility, views = comparison_views(_layout(), source, "same")
    assert compatibility == "matched"
    assert views["0:0"] == [
        {"kind": "text", "text": "在"}, {"kind": "formula", "text": "[0,1000]"},
        {"kind": "text", "text": "中表示为"}, {"kind": "formula", "text": "x₁"},
        {"kind": "text", "text": "，见"}, {"kind": "reference", "text": "[12]"},
        {"kind": "text", "text": "。"},
    ]
    assert "[MATH_2]" in source["0:0"]


def test_comparison_never_resolves_unknown_stale_or_damaged_symbols():
    layout = _layout()
    layout.placeholders["[MATH_1]"] = "\ue000"
    source = {"0:0": "[MATH_1] [MATH_2] [MATH_99]", "4:0": "[MATH_2]"}
    status, views = comparison_views(layout, source, "same")
    assert status == "matched"
    assert [s["kind"] for s in views["0:0"] if s["kind"] != "text"] == ["unresolved", "formula", "unresolved"]
    assert views["4:0"][0]["kind"] == "unresolved"
    _, duplicate = comparison_views(_layout(), {"0:0": "[MATH_1] [MATH_1]"}, "same")
    assert all(s["kind"] != "formula" for s in duplicate["0:0"])
    for fingerprint, expected in [("old", "mismatch"), ("", "unknown")]:
        status, views = comparison_views(layout, source, fingerprint)
        assert status == expected
        assert all(s["kind"] != "formula" for segments in views.values() for s in segments)
