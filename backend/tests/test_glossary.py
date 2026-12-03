"""Glossary test: fingerprinting, hit filtering, cache key isolation, prompt injection, API reading and writing.

Corresponding to item 9 of process.md "Make a glossary first, then search and Q&A": The benefits of the glossary are realized through two independent paths.
One is to put only the terms hit in this paragraph into the prompt, and the other is to let the cache key have a fingerprint. Both must be verified offline.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.glossary import (
    Glossary,
    Term,
    glossary_payload,
    load_glossary,
    parse_entries,
    prompt_section,
    save_glossary,
)
from app.main import create_app
from app.masking import DocumentContext
from app.qa import QualityReport, _glossary_compliance
from app.pdf_engine import Block, DocumentLayout, PageLayout
from app.pipeline import TranslationCache, TranslationClient, TranslationPipeline, cache_key


# --------------------------------------------------------------------------------------
# Fixtures and Stake
# --------------------------------------------------------------------------------------


def _glossary(*pairs: tuple[str, str]) -> Glossary:
    return Glossary(entries=tuple(Term(source=s, target=t) for s, t in pairs))


def _block(block_id: str, masked_text: str) -> Block:
    return Block(
        block_id=block_id,
        page=0,
        index=0,
        bbox=(0.0, 0.0, 200.0, 12.0),
        raw_text=masked_text,
        masked_text=masked_text,
        font_size=10.0,
        color=0,
        align="left",
        kind="paragraph",
        line_count=1,
        skip_translate=False,
        skip_reason="",
    )


def _layout(text: str) -> DocumentLayout:
    return DocumentLayout(
        doc_id="unit",
        pdf_path="unit.pdf",
        page_count=1,
        pages=[PageLayout(page=0, width=595.0, height=842.0, blocks=[_block("p0-b0", text)])],
        placeholders={},
        stats={},
    )


class Stub:
    """Record the model side of the user prompt; the translation is echoed directly, and the placeholders are naturally consistent. """

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"][-1]["content"]
        self.prompts.append(prompt)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": f"译文：{prompt}"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5},
            },
        )


@pytest.fixture
def pipe_settings(settings: Settings, tmp_path: Path) -> Settings:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    return replace(settings, workspace_dir=workspace, api_key="test-key")


@pytest.fixture
def client(settings: Settings, tmp_path: Path) -> TestClient:
    resolved = replace(settings, workspace_dir=tmp_path / "api-workspace", api_key="test-key")
    resolved.ensure_dirs()
    with TestClient(create_app(resolved)) as test_client:
        yield test_client


# --------------------------------------------------------------------------------------
# Fingerprint: basis for cache key isolation
# --------------------------------------------------------------------------------------


def test_fingerprint_is_order_independent_and_content_sensitive():
    """The fingerprint only changes with the content: the order of entries, and the same empty table, should not be changed. """
    one = _glossary(("attention", "注意力"), ("Monte Carlo", "蒙特卡洛"))
    two = Glossary(entries=(one.entries[1], one.entries[0]))
    assert one.fingerprint == two.fingerprint
    assert one.fingerprint != _glossary(("attention", "关注度"), ("Monte Carlo", "蒙特卡洛")).fingerprint
    assert one.fingerprint != Glossary(
        entries=(Term("attention", "注意力", case_sensitive=True), one.entries[1])
    ).fingerprint
    assert one.fingerprint != Glossary(
        entries=(Term("attention", "注意力", note="固定译法"), one.entries[1])
    ).fingerprint


def test_empty_glossary_has_empty_fingerprint(settings: Settings):
    """The fingerprint of an empty table is an empty string, and `cache_key` skips this section accordingly: the cache of items without a glossary is not affected. """
    assert Glossary().fingerprint == ""
    assert cache_key("text", settings) == cache_key("text", settings, "")


def test_cache_key_changes_with_glossary_fingerprint(settings: Settings):
    base = cache_key("text", settings)
    assert cache_key("text", settings, "abc123") != base
    assert cache_key("text", settings, "abc123") != cache_key("text", settings, "def456")


# --------------------------------------------------------------------------------------
# Analysis: The glossary is maintained manually, and a bad line should not make the entire glossary unreadable.
# --------------------------------------------------------------------------------------


def test_parse_entries_tolerates_handwritten_shapes():
    entries = parse_entries(
        {
            "entries": [
                ["attention", "注意力"],
                {"source": "Monte Carlo", "target": "蒙特卡洛", "note": "固定译法"},
                {"source": "MoE", "target": "混合专家", "case_sensitive": True},
                {"source": "", "target": "无原文"},
                {"source": "无译文", "target": "   "},
                ["Attention", "注意力（重复）"],
                "坏行",
            ]
        }
    )
    assert [(term.source, term.target) for term in entries] == [
        ("attention", "注意力"),
        ("Monte Carlo", "蒙特卡洛"),
        ("MoE", "混合专家"),
    ]
    assert entries[1].note == "固定译法"
    assert entries[2].case_sensitive is True
    # Naked arrays are also recognized: glossaries generated by external tools are often given directly to an array.
    assert len(parse_entries([["a", "甲"]])) == 1
    assert parse_entries({"entries": "不是列表"}) == ()


def test_load_glossary_is_fail_open(tmp_path: Path):
    """Missing or damaged files should always be treated as empty tables: Optional enhancements should not drag down the entire document. """
    missing = tmp_path / "nope.json"
    assert load_glossary(missing).entries == ()

    broken = tmp_path / "broken.json"
    broken.write_text("{ 这不是 JSON", encoding="utf-8")
    assert load_glossary(broken).entries == ()


def test_save_and_load_round_trip(tmp_path: Path):
    path = tmp_path / "glossary.json"
    original = Glossary(entries=(Term("attention", "注意力", note="固定译法"), Term("MoE", "混合专家", True)))
    save_glossary(path, original)
    loaded = load_glossary(path)
    assert loaded == original
    assert loaded.fingerprint == original.fingerprint
    payload = glossary_payload(loaded)
    assert payload["fingerprint"] == original.fingerprint
    assert payload["entries"][1]["case_sensitive"] is True


# --------------------------------------------------------------------------------------
# Hit determination: only put the terms actually used in this paragraph into prompt
# --------------------------------------------------------------------------------------


def test_select_respects_word_boundaries():
    """`ion` should not hit `translation`: not doing boundary checking will pollute the entire document with short terms. """
    glossary = _glossary(("ion", "离子"), ("attention", "注意力"))
    assert [term.source for term in glossary.select("The translation is done.", 10)] == []
    assert [term.source for term in glossary.select("Multi-head attention helps.", 10)] == ["attention"]


def test_select_folds_whitespace_and_case():
    """The extracted text from PDF often breaks terms into lines: whitespace inside terms is folded by `\\s+`."""
    glossary = _glossary(("Monte Carlo", "蒙特卡洛"))
    assert [term.source for term in glossary.select("We run Monte\nCarlo sampling.", 10)] == ["Monte Carlo"]
    assert [term.source for term in glossary.select("monte carlo 方法", 10)] == ["Monte Carlo"]


def test_select_honours_case_sensitive_and_limit():
    sensitive = Glossary(entries=(Term("MoE", "混合专家", case_sensitive=True),))
    assert sensitive.select("the moe layer", 10) == ()
    assert [term.source for term in sensitive.select("the MoE layer", 10)] == ["MoE"]

    glossary = _glossary(("alpha", "甲"), ("beta", "乙"), ("gamma", "丙"))
    assert [term.source for term in glossary.select("alpha beta gamma", 2)] == ["alpha", "beta"]


def test_prompt_section_is_empty_without_hits():
    assert prompt_section(()) == ""
    section = prompt_section((Term("attention", "注意力", note="固定译法"),))
    assert "attention → 注意力" in section
    assert "固定译法" in section


# --------------------------------------------------------------------------------------
# Pipeline: Hit the term and enter prompt, change the term dictionary and change the cache key
# --------------------------------------------------------------------------------------


def _run(settings: Settings, text: str, glossary: Glossary, cache: TranslationCache | None = None):
    stub = Stub()
    client = TranslationClient(settings, transport=httpx.MockTransport(stub))
    pipeline = TranslationPipeline(settings, client=client, cache=cache or TranslationCache(settings.cache_db))
    result = asyncio.run(pipeline.run(_layout(text), DocumentContext(doc_id="unit"), glossary=glossary))
    return stub, result


def test_hit_terms_are_injected_into_prompt(pipe_settings: Settings):
    text = "Multi-head attention is all you need."
    stub, result = _run(pipe_settings, text, _glossary(("attention", "注意力"), ("tokenizer", "分词器")))
    assert len(stub.prompts) == 1
    assert "attention → 注意力" in stub.prompts[0]
    assert "tokenizer" not in stub.prompts[0], "未命中的术语不该占 prompt"
    assert result.stats.glossary_terms == 1
    assert result.stats.glossary_fingerprint != ""


def test_empty_glossary_leaves_prompt_untouched(pipe_settings: Settings):
    stub, result = _run(pipe_settings, "Plain sentence.", Glossary())
    assert stub.prompts == ["Plain sentence."]
    assert result.stats.glossary_terms == 0
    assert result.stats.glossary_fingerprint == ""


def test_changing_glossary_invalidates_cache_for_same_text(pipe_settings: Settings):
    """The same text must be re-requested when changing to another version of the glossary: otherwise the old translation will continue to be reused with the new terminology."""
    text = "Multi-head attention is all you need."
    cache = TranslationCache(pipe_settings.cache_db)
    _run(pipe_settings, text, _glossary(("attention", "注意力")), cache)
    stub, result = _run(pipe_settings, text, _glossary(("attention", "关注机制")), cache)
    assert len(stub.prompts) == 1, "术语表变了就不该再命中旧缓存"
    assert "attention → 关注机制" in stub.prompts[0]
    assert result.stats.cache_misses == 1

    # Run the same version of the glossary again: all must be hit, zero requests and zero tokens.
    again, cached = _run(pipe_settings, text, _glossary(("attention", "关注机制")), cache)
    assert again.prompts == []
    assert cached.stats.cache_hits == 1
    assert cached.stats.tokens_consumed == 0


# --------------------------------------------------------------------------------------
# Terminology compliance rate: whether the model complies with the requirements (`plan_up.md` §3 "Terminology compliance")
# --------------------------------------------------------------------------------------


def test_target_matches_bounds_only_latin_edges():
    """It is agreed that when the translation contains letters (such as `IoU`), the adjacent letters are not counted; no boundaries are added on the Chinese character side.

    The lack of boundaries on the Chinese character side is derived from actual measurements: `COCO target detection` This "abbreviation + terminology" writing method is very common. According to the original text
    The set of "no letters allowed on both sides" review is equivalent to judging the translation that has been followed as not followed (`double-column 0:11` /
    `scan 0:17` This is where both reds come from).
    """
    assert Term("IoU", "IoU").target_matches("两框的 IoU 达到 0.8") is True
    assert Term("IoU", "IoU").target_matches("myIoUx") is False
    assert Term("attention", "注意力").target_matches("多头注意力机制") is True
    sensitive = Term("MoE", "MoE", case_sensitive=True)
    assert sensitive.target_matches("MoE 层") is True
    assert sensitive.target_matches("moe 层") is False
    # The abbreviations/numbers/Latin letters on the side of Chinese characters must be followed: `COCO target detection`, `5 target detection`, `mAP target detection`.
    term = Term("object detection", "目标检测")
    assert term.target_matches("我们在COCO目标检测数据集上提升明显") is True
    assert term.target_matches("5目标检测") is True
    assert term.target_matches("mAP目标检测") is True
    # You can still tell if you really don’t follow the instructions (synonyms don’t count).
    assert term.target_matches("我们在COCO对象检测数据集上提升明显") is False
    # The line of defense against word root confusion is not loose: the Latin translation and the letters attached still do not count.
    assert Term("flops", "FLOPs").target_matches("xFLOPs") is False


def test_glossary_compliance_separates_followed_from_ignored():
    """When a term is hit in the source text, it creates an obligation: it is only complied with if it is written according to the agreed translation method in the translation. """
    glossary = _glossary(("attention", "注意力"), ("tokenizer", "分词器"))
    blocks = {"0:0": _block("0:0", "Multi-head attention helps.")}
    written = {"0:0"}

    assert _glossary_compliance(glossary, blocks, written, {"0:0": "多头注意力有用。"}) == (1, ())
    assert _glossary_compliance(
        glossary, blocks, written, {"0:0": "多头关注机制有用。"}
    ) == (1, ("0:0 attention→注意力",))


def test_glossary_compliance_skips_blocks_not_written():
    """The blocks that retain the original text have already been reported in the remaining English and untranslated rates. I will record them again here just to count the same question twice. """
    glossary = _glossary(("attention", "注意力"))
    blocks = {"0:0": _block("0:0", "Multi-head attention helps.")}

    assert _glossary_compliance(glossary, blocks, set(), {"0:0": "多头注意力有用。"}) == (0, ())
    # No glossary / None: There is no agreement to break, so don’t report it as “nothing is followed”.
    assert _glossary_compliance(Glossary(), blocks, {"0:0"}, {"0:0": "多头注意力有用。"}) == (
        0,
        (),
    )


def test_glossary_compliance_judges_hits_by_raw_text():
    """Click `raw_text` when hit: The mask will replace the inline formula with a placeholder, and the terms falling in the formula will not exist in the masked text.

    The glossary is a full-text asset. Once it is written in the source text, it should be translated according to the agreement - it is not based on "the upstream has sent this batch of terms to the model".
    That's exactly the readme that QA is trying to get around.
    """
    block = replace(
        _block("0:0", "The score is IoU based."),
        masked_text="The score is [[f0]] based.",
    )
    glossary = _glossary(("IoU", "交并比"))

    assert _glossary_compliance(glossary, {"0:0": block}, {"0:0"}, {"0:0": "分数按交并比算。"}) == (
        1,
        (),
    )


def test_report_compliance_is_one_when_nothing_expected():
    """The compliance rate is 1.0 when there is no term that should be used: there is no agreement to violate, which is not the same thing as "checked 0 items". """
    empty = QualityReport(source_pages=1, output_pages=1, translatable=1, written=1)
    assert empty.glossary_compliance == 1.0

    partial = QualityReport(
        source_pages=1,
        output_pages=1,
        translatable=1,
        written=1,
        glossary_terms_expected=4,
        glossary_violations=("0:0 attention→注意力",),
    )
    assert partial.glossary_compliance == 0.75


# --------------------------------------------------------------------------------------
# API：GET / PUT round trip
# --------------------------------------------------------------------------------------


def test_glossary_endpoints_round_trip(client: TestClient):
    empty = client.get("/api/glossary")
    assert empty.status_code == 200
    assert empty.json() == {"version": 1, "fingerprint": "", "entries": []}

    written = client.put(
        "/api/glossary",
        json={"entries": [["attention", "注意力"], {"source": "MoE", "target": "混合专家"}]},
    )
    assert written.status_code == 200
    payload = written.json()
    assert payload["fingerprint"] != ""
    assert client.get("/api/glossary").json() == payload


def test_put_glossary_rejects_broken_shape(client: TestClient):
    """If the shape is incorrect, 422 will result. You cannot clear the entire table - silently clearing the table is much more dangerous than reporting an error. """
    assert client.put("/api/glossary", json={"entries": "不是列表"}).status_code == 422
    assert client.get("/api/glossary").json()["entries"] == []


def test_put_glossary_drops_bad_entries(client: TestClient):
    payload = client.put(
        "/api/glossary",
        json={"entries": [["attention", "注意力"], ["", "无原文"], ["无译文", ""], "坏行"]},
    ).json()
    assert [entry["source"] for entry in payload["entries"]] == ["attention"]
