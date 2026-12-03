from app.glossary import Glossary, Term
from app.pdf_engine import Block, DocumentLayout, PageLayout
from app.research import build_index
from app.services.evidence import MAX_BLOCKS, evidence_digest, material_warnings, select_evidence, validate_citations


def _block(page, index, text, reason=""):
    return Block(block_id=f"{page}:{index}", page=page, index=index, bbox=(0, 0, 100, 10),
                 raw_text=text, masked_text=text, font_size=10, color=0, align="left",
                 kind="paragraph", line_count=1, skip_translate=bool(reason), skip_reason=reason)


def _layout():
    pages = [
        PageLayout(page=0, width=100, height=100, blocks=[_block(0, 0, "The model has an encoder.")]),
        PageLayout(page=1, width=100, height=100, blocks=[
            _block(1, 0, "The training loss is cross entropy."),
            _block(1, 1, "x squared (3)", "all-math"),
            _block(1, 2, "The following paragraph describes training.")]),
        PageLayout(page=2, width=100, height=100, blocks=[_block(2, 0, "Accuracy is measured on a test set.")]),
    ]
    return DocumentLayout(doc_id="x", pdf_path="x.pdf", page_count=3, pages=pages, placeholders={}, stats={})


def test_chinese_question_uses_matching_translation_only_for_ranking():
    layout = _layout()
    index = build_index(layout)
    translations = {"1:0": "梯度惩罚使用交叉熵"}
    selected, _, found = select_evidence(layout, index, "梯度惩罚是什么", translations, True, Glossary())
    assert found and selected[0].block_id == "1:0"
    assert selected[0].text == "The training loss is cross entropy."
    _, _, stale_found = select_evidence(layout, index, "梯度惩罚是什么", translations, False, Glossary())
    assert not stale_found
    selected, _, found = select_evidence(layout, index, "训练损失是什么", {}, False, Glossary())
    assert found and selected[0].block_id == "1:0"


def test_term_matching_and_explicit_page_and_formula_limits():
    layout = _layout()
    index = build_index(layout)
    glossary = Glossary((Term(source="accuracy", target="准确率"),))
    selected, _, found = select_evidence(layout, index, "准确率是多少", {}, False, glossary)
    assert found and selected[0].block_id == "2:0"
    selected, _, found = select_evidence(layout, index, "第2页说了什么", {}, False, glossary)
    assert found and all(item.page == 2 for item in selected)
    selected, _, found = select_evidence(layout, index, "第二页说了什么", {}, False, glossary)
    assert found and all(item.page == 2 for item in selected)
    selected, _, found = select_evidence(layout, index, "解释公式（3）", {}, False, glossary)
    assert found and all(item.page == 2 for item in selected)
    assert "x squared" not in evidence_digest(selected, [])
    assert material_warnings(layout, selected, "解释公式（3）") == []


def test_invalid_citations_are_not_clickable_and_only_sent_sources_are_allowed():
    layout = _layout()
    selected, _, _ = select_evidence(layout, build_index(layout), "第2页", {}, False, Glossary())
    text, invalid = validate_citations("已知 [[b1:0]] [[p2]] 未给 [[b0:0]] [[p9]]", selected)
    assert "[[b1:0]]" in text and "[[p2]]" in text
    assert "[[b0:0]]" not in text and "[[p9]]" not in text
    assert len(invalid) == 2


def test_selection_limits_blocks_and_does_not_cross_pages_for_neighbours():
    layout = _layout()
    layout.pages[0].blocks = [_block(0, i, f"training loss {i}") for i in range(30)]
    selected, truncated, _ = select_evidence(layout, build_index(layout), "第1页", {}, False, Glossary())
    assert len(selected) == MAX_BLOCKS and truncated


def test_explicit_figure_question_includes_caption_but_not_picture():
    layout = _layout()
    caption = _block(1, 3, "Figure 1: Model architecture.", "caption")
    caption.kind = "caption"
    layout.pages[1].blocks.append(caption)
    selected, _, _ = select_evidence(layout, build_index(layout), "第2页 Figure 1 说明什么？", {}, False, Glossary())
    assert "1:3" in [item.block_id for item in selected]
    assert material_warnings(layout, selected, "第2页 Figure 1 说明什么？") == []


def test_general_question_includes_abstract_but_explicit_page_stays_scoped():
    layout = _layout()
    heading = _block(0, 0, "Abstract")
    heading.kind = "heading"
    layout.pages[0].blocks = [heading, _block(0, 1, "The abstract describes the model.")]
    index = build_index(layout)
    selected, _, _ = select_evidence(layout, index, "训练损失是什么", {}, False, Glossary())
    assert {"0:0", "0:1", "1:0"} <= {item.block_id for item in selected}
    selected, _, _ = select_evidence(layout, index, "第2页训练损失是什么", {}, False, Glossary())
    assert selected and all(item.page == 2 for item in selected)


def test_fragmented_abstract_heading_and_following_fragments_are_available():
    layout = _layout()
    layout.pages[0].blocks = [
        _block(0, 0, "Abstract The paper introduces"),
        _block(0, 1, "a model called"),
        _block(0, 2, "BERT for language understanding."),
    ]
    selected, _, _ = select_evidence(layout, build_index(layout), "训练损失是什么", {}, False, Glossary())
    assert {"0:0", "0:1", "0:2", "1:0"} <= {item.block_id for item in selected}
