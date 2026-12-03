"""Study index offline single test: word segmentation, chapter level, BM25 sorting, focus selection, prompt word assembly.

All are pure functions, no Internet connection and no API Key required. Corresponds to `plan_up.md` §4 Study MVP after the third round
(Chapter Structure → Paragraph Index → BM25 Search → Explanation Paragraphs/Summary Sections).
"""

from __future__ import annotations

from app.pdf_engine import Block, DocumentLayout, PageLayout
from app.research import (
    SECTION_MAX_CHARS,
    SNIPPET_CHARS,
    bm25_search,
    build_focus_messages,
    build_index,
    build_outline,
    focus_targets,
    format_block_id,
    heading_level,
    parse_block_id,
    skip_reason_text,
    tokenize,
)


# --------------------------------------------------------------------------------------
# Fixture: same contract as `test_pipeline.py` (block number `page number:block order`, page number 0 base)
# --------------------------------------------------------------------------------------


def _block(block_id: str, text: str, *, kind: str = "paragraph", translatable: bool = True) -> Block:
    return Block(
        block_id=block_id,
        page=0,
        index=0,
        bbox=(0.0, 0.0, 200.0, 12.0),
        raw_text=text,
        masked_text=text if translatable else "",
        font_size=10.0,
        color=0,
        align="left",
        kind=kind,
        line_count=1,
        skip_translate=not translatable,
        skip_reason="" if translatable else "numeric",
    )


def _heading(block_id: str, title: str) -> Block:
    return _block(block_id, title, kind="heading")


def _layout(pages: list[list[Block]]) -> DocumentLayout:
    return DocumentLayout(
        doc_id="doc",
        pdf_path="doc.pdf",
        page_count=len(pages),
        pages=[
            PageLayout(page=index, width=595.0, height=842.0, blocks=blocks)
            for index, blocks in enumerate(pages)
        ],
        placeholders={},
        stats={},
    )


def _paper() -> DocumentLayout:
    """A two-page essay: a preface, an introduction, and a method. """
    return _layout(
        [
            [
                _block("0:0", "Before any heading."),
                _heading("0:1", "1 Introduction"),
                _block("0:2", "The layout engine keeps formulas intact."),
            ],
            [
                _heading("1:0", "2.1 Method"),
                _block("1:1", "BM25 ranks paragraphs; BM25 is cheap."),
            ],
        ]
    )


# --------------------------------------------------------------------------------------
# Participles and levels
# --------------------------------------------------------------------------------------


def test_tokenize_splits_latin_on_hyphen_and_cjk_into_bigrams():
    """Hyphens split Latin terms; Chinese text is indexed as overlapping bigrams."""
    assert tokenize("State-of-the-art BERT") == ["state", "of", "the", "art", "bert"]
    assert tokenize("版面引擎") == ["版面", "面引", "引擎"]


def test_tokenize_keeps_isolated_cjk_characters():
    """Standalone CJK characters in English text remain searchable."""
    assert tokenize("纯 CPU 式") == ["cpu", "纯", "式"]


def test_heading_level_counts_section_numbers():
    assert heading_level("1 Introduction") == 1
    assert heading_level("2.1 Method") == 2
    assert heading_level("3.1.4 Details") == 3
    assert heading_level("  5 Conclusion") == 1


def test_heading_level_caps_at_three_and_defaults_unnumbered_to_one():
    """Unnumbered titles such as abstracts and acknowledgments must be in the same font size as the main text sections and can only be counted as level 1; excessively deep numbering is cut off to level 3. """
    assert heading_level("Abstract") == 1
    assert heading_level("4.1.2.3 Too deep") == 3


# --------------------------------------------------------------------------------------
# Stable address (locator)
# --------------------------------------------------------------------------------------


def test_parse_block_id_roundtrips_with_format_block_id():
    """Parsing and assembly are inverse operations of each other. Both sections use 0 base, which is literally the same as `Block.block_id`. """
    for page, index in ((0, 0), (4, 3), (12, 105)):
        assert parse_block_id(format_block_id(page, index)) == (page, index)

    assert format_block_id(4, 3) == "4:3"
    assert parse_block_id(" 4 : 3 ") == (4, 3), "冒号两侧的空格不算错"


def test_parse_block_id_rejects_malformed_addresses():
    """The format is incorrect and None is returned: the gateway layer returns 422 accordingly, which is separate from "The format is correct but not in the layout" (409). """
    assert parse_block_id("") is None
    assert parse_block_id("abc") is None
    assert parse_block_id("4") is None, "只有一截"
    assert parse_block_id("4:3:2") is None, "多了一截"
    assert parse_block_id("-1:0") is None, "页码只有非负十进制"
    assert parse_block_id("4:") is None
    assert parse_block_id(":3") is None
    assert parse_block_id("4.5:3") is None


# --------------------------------------------------------------------------------------
# Index and chapter structure
# --------------------------------------------------------------------------------------


def test_build_index_tracks_sections_and_skips_untranslatable_blocks():
    layout = _layout(
        [
            [
                _block("0:0", "Before any heading."),
                _heading("0:1", "1 Introduction"),
                _block("0:2", "Body of intro."),
                _block("0:3", "Fig. 1. Accuracy.", translatable=False),
            ],
            [_heading("1:0", "2.1 Method"), _block("1:1", "We use BM25.")],
        ]
    )

    index = build_index(layout)

    assert [item.block_id for item in index] == ["0:0", "0:1", "0:2", "1:0", "1:1"], "图题不进索引"
    assert index[0].section_id == "", "标题之前的段落自成一组"
    assert index[1].section_id == "0:1", "标题块自己指向自己，总结本节才从标题开始"
    assert index[2].section_id == "0:1" and index[2].section_title == "1 Introduction"
    assert index[3].level == 2 and index[3].section_title == "2.1 Method"
    assert index[4].page == 1, "页码取自版面页，与块号前缀同口径"


def test_build_index_can_keep_untranslatable_blocks_for_native_documents():
    """Native Chinese documents also need non-translatable blocks in the index."""
    layout = _layout([[_block("0:0", "本文提出一种方法。", translatable=False)]])

    assert build_index(layout) == []
    assert [item.block_id for item in build_index(layout, translatable_only=False)] == ["0:0"]


def test_build_index_drops_blank_blocks():
    assert build_index(_layout([[_block("0:0", "   ")]])) == []


def test_build_outline_counts_paragraphs_per_section():
    sections = build_outline(build_index(_paper()))

    assert [(item.block_id, item.level, item.title, item.paragraphs) for item in sections] == [
        ("0:1", 1, "1 Introduction", 2),  # The title block itself counts as a section.
        ("1:0", 2, "2.1 Method", 2),
    ]


# --------------------------------------------------------------------------------------
# BM25
# --------------------------------------------------------------------------------------


def test_bm25_search_returns_hits_with_page_section_and_snippet():
    hits = bm25_search(build_index(_paper()), "BM25", limit=3)

    assert [hit.block_id for hit in hits] == ["1:1"]
    assert hits[0].page == 1
    assert hits[0].section == "2.1 Method"
    assert hits[0].score > 0
    assert "BM25" in hits[0].snippet


def test_bm25_search_matches_chinese_bigrams():
    index = build_index(
        _layout([[_block("0:0", "本文提出一种版面引擎。"), _block("0:1", "与主题无关。")]])
    )

    assert [hit.block_id for hit in bm25_search(index, "版面引擎")] == ["0:0"]


def test_bm25_search_breaks_ties_by_document_order_and_caps_at_limit():
    """In document order when juxtaposed: the result is stable and will not change every time it is refreshed."""
    index = build_index(
        _layout([[_block("0:0", "alpha"), _block("0:1", "alpha"), _block("0:2", "alpha")]])
    )

    assert [hit.block_id for hit in bm25_search(index, "alpha", limit=5)] == ["0:0", "0:1", "0:2"]
    assert len(bm25_search(index, "alpha", limit=2)) == 2


def test_bm25_search_returns_nothing_for_blank_query_or_missing_term():
    index = build_index(_layout([[_block("0:0", "alpha beta")]]))

    assert bm25_search(index, "   ") == []
    assert bm25_search(index, "gamma") == []
    assert bm25_search([], "alpha") == []


def test_search_snippet_centres_on_the_hit_and_marks_both_ends():
    long_text = "z" * 400 + " needle " + "z" * 400

    hits = bm25_search(build_index(_layout([[_block("0:0", long_text)]])), "needle")

    snippet = hits[0].snippet
    assert "needle" in snippet
    assert snippet.startswith("…") and snippet.endswith("…")
    assert len(snippet) == SNIPPET_CHARS + 2


# --------------------------------------------------------------------------------------
# Focus material: explain a paragraph/summarize a paragraph
# --------------------------------------------------------------------------------------


def test_focus_targets_explain_returns_the_selected_block_only():
    index = build_index(_paper())

    targets, truncated = focus_targets(index, "0:2", "explain")

    assert [item.block_id for item in targets] == ["0:2"]
    assert truncated is False


def test_focus_targets_summarize_returns_the_whole_section_from_its_heading():
    index = build_index(_paper())

    from_body, _ = focus_targets(index, "0:2", "summarize")
    from_heading, _ = focus_targets(index, "0:1", "summarize")

    assert [item.block_id for item in from_body] == ["0:1", "0:2"]
    assert [item.block_id for item in from_heading] == ["0:1", "0:2"]


def test_focus_targets_returns_empty_for_unknown_block():
    """If the block number cannot be found, go back empty-handed, and the gateway layer will forward 409 - silently putting other paragraphs on top is worse than reporting an error."""
    assert focus_targets(build_index(_paper()), "9:9", "explain") == ([], False)


def test_focus_summarize_keeps_the_selected_block_when_section_is_oversized():
    """In a very long section, the selected section must be included in the context: missing it will result in the summary of "the half section not selected by the user". """
    index = build_index(
        _layout(
            [
                [
                    _heading("0:0", "1 Introduction"),
                    _block("0:1", "x" * SECTION_MAX_CHARS),
                    _block("0:2", "the selected paragraph"),
                ]
            ]
        )
    )

    targets, truncated = focus_targets(index, "0:2", "summarize")

    assert truncated is True
    assert "0:2" in [item.block_id for item in targets]


def test_focus_summarize_marks_truncated_only_when_something_was_dropped():
    index = build_index(
        _layout(
            [
                [
                    _heading("0:0", "1 Introduction"),
                    _block("0:1", "x" * SECTION_MAX_CHARS),
                    _block("0:2", "tail"),
                ]
            ]
        )
    )

    targets, truncated = focus_targets(index, "0:0", "summarize")

    assert truncated is True
    assert [item.block_id for item in targets] == ["0:0", "0:2"], "装不下的段落被跳过，不是整段截断"


# --------------------------------------------------------------------------------------
# Prompt word assembly
# --------------------------------------------------------------------------------------


def test_build_focus_messages_put_source_in_the_user_turn():
    """In the original text, put user instead of system: this content is different for each request, and there is no cache benefit from putting the prefix. """
    index = build_index(_paper())
    targets, _ = focus_targets(index, "0:2", "explain")

    messages = build_focus_messages(targets, "explain")

    assert [message["role"] for message in messages] == ["system", "user"]
    assert "用你自己的知识讲" in messages[0]["content"], "提示词要允许模型补领域背景，不再限定只依据原文"
    assert "单个变量或极短表达式才写成行内 `$...$`" in messages[0]["content"]
    assert "必须单独成行，写成 `$$...$$`" in messages[0]["content"]
    assert messages[1]["content"].startswith("[[b0:2]] The layout engine keeps formulas intact.")
    assert "请解释下面这一段原文" in messages[1]["content"]


def test_build_focus_messages_switch_instruction_by_mode_and_fall_back_to_explain():
    index = build_index(_paper())
    targets, _ = focus_targets(index, "0:2", "summarize")

    assert "请总结下面这一节" in build_focus_messages(targets, "summarize")[1]["content"]
    assert "请解释下面这一段原文" in build_focus_messages(targets, "bogus")[1]["content"]


def test_skip_reason_text_falls_back_to_translatable():
    assert skip_reason_text(_block("0:0", "123", translatable=False)) == "numeric"
    assert skip_reason_text(_block("0:1", "text")) == "translatable"
