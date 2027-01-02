"""Extra edge-case tests for BM25 search and the cross-encoder reranker."""

from __future__ import annotations

import sys
import types

import pytest

from firm_bot.retrieve.bm25 import bm25_search
from firm_bot.retrieve.hybrid import RetrievalHit
from firm_bot.retrieve.rerank import CrossEncoder, rerank


class _FakeBM25:
    """Minimal stand-in for BM25Okapi that returns fixed per-doc scores."""

    def __init__(self, scores: list[float]) -> None:
        self._scores = scores
        self.queries: list[list[str]] = []

    def get_scores(self, tokens: list[str]) -> list[float]:
        self.queries.append(list(tokens))
        return list(self._scores)


# ---- BM25 ---------------------------------------------------------------


def test_bm25_search_returns_empty_without_index_or_meta() -> None:
    meta = [{"chunk_id": "c0"}]
    assert bm25_search(None, meta, "liability", 3) == []
    assert bm25_search(_FakeBM25([1.0]), [], "liability", 3) == []


def test_bm25_search_returns_empty_when_query_has_no_tokens() -> None:
    bm25 = _FakeBM25([1.0])
    meta = [{"chunk_id": "c0"}]
    # Stopwords and single-char tokens are all stripped by tokenise().
    assert bm25_search(bm25, meta, "the of a in", 3) == []
    assert bm25_search(bm25, meta, "x", 3) == []
    assert bm25.queries == []


def test_bm25_search_orders_scores_and_synthesises_missing_ids() -> None:
    bm25 = _FakeBM25([0.5, 2.0, 0.0, 1.25])
    meta = [
        {"chunk_id": "explicit"},
        {"parent_doc_id": "doc9", "chunk_index": 4},
        {"chunk_id": "never"},
        {"parent_doc_id": "doc7", "chunk_index": 1},
    ]
    hits = bm25_search(bm25, meta, "liability cap", k=5)
    assert hits == [
        ("doc9:4", 2.0, 0),
        ("doc7:1", 1.25, 1),
        ("explicit", 0.5, 2),
    ]
    # Ranking stops at the first non-positive score (the zero-score chunk).
    assert bm25.queries == [["liability", "cap"]]


def test_bm25_search_stops_after_k_positive_hits() -> None:
    bm25 = _FakeBM25([3.0, 2.0, 1.0])
    meta = [{"chunk_id": "a"}, {"chunk_id": "b"}, {"chunk_id": "c"}]
    assert bm25_search(bm25, meta, "liability", k=3) == [
        ("a", 3.0, 0),
        ("b", 2.0, 1),
        ("c", 1.0, 2),
    ]
    assert bm25_search(bm25, meta, "liability", k=1) == [("a", 3.0, 0)]


def test_bm25_search_fallback_ids_default_parent_and_index() -> None:
    bm25 = _FakeBM25([1.0, 2.0])
    meta = [{"parent_doc_id": None}, {"parent_doc_id": "p"}]
    hits = bm25_search(bm25, meta, "liability", k=2)
    assert hits == [("p:1", 2.0, 0), ("meta:0", 1.0, 1)]


# ---- rerank -------------------------------------------------------------


def test_cross_encoder_wrapper_delegates_to_sentence_transformers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record: list[tuple[object, ...]] = []

    class _FakeCrossEncoder:
        def __init__(self, model_name: str) -> None:
            record.append(("init", model_name))
            self.model_name = model_name

        def predict(
            self, pairs: list[tuple[str, str]], convert_to_numpy: bool = False
        ) -> list[float]:
            record.append(("predict", list(pairs), convert_to_numpy))
            return [0.25, -1.5]

    mod = types.ModuleType("sentence_transformers")
    mod.CrossEncoder = _FakeCrossEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)

    encoder = CrossEncoder("cross-encoder/test-model")
    assert encoder.model.model_name == "cross-encoder/test-model"
    assert record == [("init", "cross-encoder/test-model")]

    # Empty pair list short-circuits without touching the underlying model.
    assert encoder.score([]) == []
    assert len(record) == 1

    pairs = [("q", "alpha"), ("q", "beta")]
    assert encoder.score(pairs) == [0.25, -1.5]
    assert record[-1] == ("predict", pairs, True)


def test_rerank_returns_new_hits_preserving_metadata_and_ties() -> None:
    class _RecordingReranker:
        def __init__(self) -> None:
            self.seen: list[tuple[str, str]] = []

        def score(self, pairs: list[tuple[str, str]]) -> list[float]:
            self.seen = list(pairs)
            return [0.5, 2.0, 0.5]

    hits = [
        RetrievalHit("a", "alpha", {"page": 1}, 0.9, bm25_rank=1, dense_rank=0),
        RetrievalHit("b", "beta", {"page": 2}, 0.8, bm25_rank=0, dense_rank=2),
        RetrievalHit("c", "gamma", {"page": 3}, 0.7, bm25_rank=2, dense_rank=1),
    ]
    reranker = _RecordingReranker()
    out = rerank(hits, "cap", reranker)  # type: ignore[arg-type]

    assert reranker.seen == [("cap", "alpha"), ("cap", "beta"), ("cap", "gamma")]
    # b is first on score 2.0; a and c tie on 0.5 and keep their input order.
    assert [h.chunk_id for h in out] == ["b", "a", "c"]
    assert [h.score for h in out] == [2.0, 0.5, 0.5]
    assert out[0].metadata == {"page": 2}
    assert out[0].bm25_rank == 0
    assert out[0].dense_rank == 2
    # The input list is not mutated.
    assert [h.score for h in hits] == [0.9, 0.8, 0.7]
    assert out is not hits
