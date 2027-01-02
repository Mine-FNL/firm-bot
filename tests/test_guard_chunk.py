"""Tests for citation-guard verdict handling and chunker edge cases."""

from __future__ import annotations

import json

import respx
from httpx import Response

from firm_bot.answer.guard import (
    AnnotatedAnswer,
    Issue,
    _parse_verdict,
    stream_answer_with_ollama,
)
from firm_bot.chunk import (
    Chunk,
    _merge_tiny_in_section,
    _split_into_sections,
    _split_long_section,
    chunk_documents,
)
from firm_bot.ingest.common import Document

OLLAMA_HOST = "http://mock-host:11434"


# ---- citation guard -----------------------------------------------------


def test_issue_to_dict_includes_all_fields() -> None:
    issue = Issue(
        claim="Cap is $5M",
        marker="[a.pdf:p.4]",
        verdict="contradicted",
        note="source says $1M",
    )
    assert issue.to_dict() == {
        "claim": "Cap is $5M",
        "marker": "[a.pdf:p.4]",
        "verdict": "contradicted",
        "note": "source says $1M",
    }


def test_annotated_answer_needs_review_and_to_dict() -> None:
    supported = AnnotatedAnswer(
        answer="The cap is $1M [a.pdf:p.4].",
        issues=[Issue("cap is $1M", "[a.pdf:p.4]", "supported")],
        summary="ok",
        judge_model="judge-x",
    )
    assert supported.needs_review is False

    contradicted = Issue("cap is $5M", "[a.pdf:p.4]", "contradicted", "wrong")
    flagged = AnnotatedAnswer(
        answer="The cap is $5M [a.pdf:p.4].",
        issues=[contradicted],
        summary="ok",
        judge_model="judge-x",
    )
    assert flagged.needs_review is True
    assert flagged.to_dict() == {
        "answer": "The cap is $5M [a.pdf:p.4].",
        "issues": [contradicted.to_dict()],
        "summary": "ok",
        "judge_model": "judge-x",
        "needs_review": True,
    }

    # A "needs_review" summary forces review even with only supported issues.
    summary_only = AnnotatedAnswer(
        answer="ok [a.pdf:p.1]",
        issues=[Issue("ok", "[a.pdf:p.1]", "supported")],
        summary="needs_review",
    )
    assert summary_only.needs_review is True


def test_parse_verdict_handles_empty_raw() -> None:
    assert _parse_verdict("   \n\t ") == ([], "ok", False)


def test_parse_verdict_skips_non_object_candidate() -> None:
    issues, summary, ok = _parse_verdict("[1, 2, 3]")
    assert issues == []
    assert summary == "needs_review"
    assert ok is False


def test_parse_verdict_skips_non_dict_issues_and_normalises_fields() -> None:
    raw = json.dumps(
        {
            "issues": [
                "not-an-issue",
                {
                    "claim": " Cap ",
                    "marker": " [a.pdf:p.1] ",
                    "verdict": " CONTRADICTED ",
                    "note": " n ",
                },
            ],
            "summary": " NEEDS_REVIEW ",
        }
    )
    issues, summary, ok = _parse_verdict(raw)
    assert ok is True
    assert summary == "needs_review"
    assert len(issues) == 1
    assert issues[0].claim == "Cap"
    assert issues[0].marker == "[a.pdf:p.1]"
    assert issues[0].verdict == "contradicted"
    assert issues[0].note == "n"


def test_stream_answer_yields_deltas_skips_bad_lines_and_stops_on_done() -> None:
    body = (
        b"\n"
        b'{"message": {"content": "Hello"}, "done": false}\n'
        b"not-json\n"
        b'{"message": {"content": " world"}, "done": false}\n'
        b'{"message": {"content": ""}, "done": false}\n'
        b'{"message": {"content": "ignored"}, "done": true}\n'
        b'{"message": {"content": "after done"}, "done": false}\n'
    )
    with respx.mock(base_url=OLLAMA_HOST, assert_all_called=True) as mock:
        route = mock.post("/api/chat").mock(return_value=Response(200, content=body))
        deltas = list(
            stream_answer_with_ollama(
                OLLAMA_HOST + "/",
                "answer-model",
                [{"role": "user", "content": "q"}],
                timeout_s=5.0,
            )
        )

    assert deltas == ["Hello", " world"]
    assert route.call_count == 1
    sent = json.loads(route.calls[0].request.content)
    assert sent == {
        "model": "answer-model",
        "messages": [{"role": "user", "content": "q"}],
        "stream": True,
    }


def test_stream_answer_ends_cleanly_without_done_line() -> None:
    body = b'{"message": {"content": "part"}, "done": false}\n{"done": false}\n'
    with respx.mock(base_url=OLLAMA_HOST, assert_all_called=True) as mock:
        mock.post("/api/chat").mock(return_value=Response(200, content=body))
        deltas = list(
            stream_answer_with_ollama(
                OLLAMA_HOST,
                "answer-model",
                [{"role": "user", "content": "q"}],
            )
        )
    assert deltas == ["part"]


# ---- chunker ------------------------------------------------------------


def test_chunk_to_dict_round_trips_fields() -> None:
    chunk = Chunk(chunk_id="d1:0", text="hello", metadata={"page": 2})
    assert chunk.to_dict() == {
        "chunk_id": "d1:0",
        "text": "hello",
        "metadata": {"page": 2},
    }


def test_split_into_sections_handles_blank_text() -> None:
    assert _split_into_sections("   \n\t  ") == []
    assert chunk_documents([Document(doc_id="blank", text=" \n\t")]) == []


def test_split_into_sections_skips_whitespace_only_prefix() -> None:
    text = (
        "\n\n"
        "Article I — Definitions\n"
        "Confidential Information means non-public information.\n\n"
        "Article II — Services\n"
        "Provider shall deliver the services.\n"
    )
    sections = _split_into_sections(text)
    assert len(sections) == 2
    assert sections[0].startswith("Article I")
    assert sections[1].startswith("Article II")


def test_split_long_section_falls_back_to_space_boundary_without_sentences() -> None:
    section = "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda"
    parts = _split_long_section(section, chunk_size=40, overlap=0)
    assert parts == [
        "alpha beta gamma delta epsilon zeta eta",
        "theta iota kappa lambda",
    ]
    assert all(not p.startswith(" ") and not p.endswith(" ") for p in parts)


def test_split_long_section_splits_unbreakable_token_without_spaces() -> None:
    parts = _split_long_section("x" * 100, chunk_size=40, overlap=0)
    assert parts == ["x" * 40, "x" * 40, "x" * 20]


def test_split_long_section_drops_whitespace_only_windows() -> None:
    section = "a" + " " * 100 + "b"
    assert _split_long_section(section, chunk_size=40, overlap=0) == ["a", "b"]


def test_split_long_section_overlap_carries_context_into_next_part() -> None:
    section = "AAAA. BBBB. CCCC. DDDD. EEEE. FFFF. GGGG. HHHH."
    parts = _split_long_section(section, chunk_size=20, overlap=8)
    assert len(parts) >= 2
    assert parts[0].endswith("CCCC.")
    # The overlap repeats the previous part's tail at the start of the next part.
    assert "CCCC." in parts[1]
    assert all(len(p) <= 20 for p in parts)


def test_merge_tiny_in_section_handles_empty_and_tiny_around_large() -> None:
    large = "L" * 20
    assert _merge_tiny_in_section([], min_size=10) == []
    # tiny before a large chunk: buffered tiny is merged into the large chunk
    assert _merge_tiny_in_section(["tiny", large], min_size=10) == ["tiny\n\n" + large]
    # trailing tiny chunk is appended to the previous merged chunk
    assert _merge_tiny_in_section([large, "tiny"], min_size=10) == [large + "\n\ntiny"]
    # all-tiny input still yields one merged chunk
    assert _merge_tiny_in_section(["a", "b"], min_size=10) == ["a\n\nb"]


def test_chunk_documents_sets_metadata_and_indexes() -> None:
    doc = Document(
        doc_id="d42",
        text="This Agreement is governed by Delaware law.",
        metadata={"source_name": "a.pdf", "page": 3},
    )
    chunks = chunk_documents([doc])
    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.chunk_id == "d42:0"
    assert chunk.text == doc.text
    assert chunk.metadata == {
        "source_name": "a.pdf",
        "page": 3,
        "chunk_index": 0,
        "parent_doc_id": "d42",
        "char_len": len(doc.text),
    }
