"""Tests for embedding backend selection and the cached Embedder wrapper."""

from __future__ import annotations

import sys
import types

import numpy as np
import pytest

from firm_bot.api.embed_cache import Embedder


def _install_fake_sentence_transformers(
    monkeypatch: pytest.MonkeyPatch,
    record: list[tuple[object, ...]],
    vecs: list[list[float]],
) -> None:
    class _FakeSentenceTransformer:
        def __init__(self, model_name: str) -> None:
            record.append(("init", model_name))
            self.model_name = model_name

        def encode(self, texts: list[str], **kwargs: object) -> np.ndarray:
            record.append(("encode", list(texts), kwargs))
            return np.asarray(vecs, dtype=np.float32)

    mod = types.ModuleType("sentence_transformers")
    mod.SentenceTransformer = _FakeSentenceTransformer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)


def _install_fake_fastembed(
    monkeypatch: pytest.MonkeyPatch,
    record: list[tuple[object, ...]],
    vecs: list[list[float]],
) -> None:
    class _FakeTextEmbedding:
        def __init__(self, model_name: str = "") -> None:
            record.append(("init", model_name))

        def embed(self, texts: list[str]) -> object:
            record.append(("embed", list(texts)))
            return (np.asarray(vec, dtype=np.float32) for vec in vecs[: len(texts)])

    mod = types.ModuleType("fastembed")
    mod.TextEmbedding = _FakeTextEmbedding  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fastembed", mod)


# ---- embed_backends: backend selection ----------------------------------


def test_get_embedder_sentence_transformers_embeds_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from firm_bot import embed_backends

    monkeypatch.setattr(embed_backends, "_cached", {})
    record: list[tuple[object, ...]] = []
    _install_fake_sentence_transformers(monkeypatch, record, [[1.0, 0.0], [0.0, 1.0]])

    embedder = embed_backends.get_embedder("sentence-transformers", "model-st")
    assert isinstance(embedder, embed_backends._SentenceTransformerEmbedder)
    assert record == [("init", "model-st")]

    # Empty input short-circuits without calling encode().
    assert embedder.embed([]) == []
    assert len(record) == 1

    assert embedder.embed(["alpha", "beta"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert record[1] == (
        "encode",
        ["alpha", "beta"],
        {"convert_to_numpy": True, "normalize_embeddings": True},
    )

    # Second lookup returns the cached instance without re-loading.
    assert embed_backends.get_embedder("sentence-transformers", "model-st") is embedder
    assert len(record) == 2


def test_get_embedder_fastembed_uses_text_embedding_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from firm_bot import embed_backends

    monkeypatch.setattr(embed_backends, "_cached", {})
    record: list[tuple[object, ...]] = []
    _install_fake_fastembed(monkeypatch, record, [[0.25, 0.75], [1.0, 0.0]])

    embedder = embed_backends.get_embedder("fastembed", "bge-small")
    assert isinstance(embedder, embed_backends._FastembedEmbedder)
    assert record == [("init", "bge-small")]

    assert embedder.embed([]) == []
    assert embedder.embed(["x", "y"]) == [[0.25, 0.75], [1.0, 0.0]]
    assert record[-1] == ("embed", ["x", "y"])

    assert embed_backends.get_embedder("fastembed", "bge-small") is embedder
    assert len(record) == 2


def test_get_embedder_fastembed_missing_dependency_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from firm_bot import embed_backends

    monkeypatch.setattr(embed_backends, "_cached", {})
    # None in sys.modules forces "from fastembed import ..." to raise ImportError.
    monkeypatch.setitem(sys.modules, "fastembed", None)

    with pytest.raises(RuntimeError, match="fastembed is not installed"):
        embed_backends.get_embedder("fastembed", "bge-small")
    assert ("fastembed", "bge-small") not in embed_backends._cached


def test_get_embedder_rejects_unknown_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from firm_bot import embed_backends

    monkeypatch.setattr(embed_backends, "_cached", {})
    with pytest.raises(ValueError, match="unknown embedding backend") as exc_info:
        embed_backends.get_embedder("openai", "text-embedding-3-small")

    assert "sentence-transformers" in str(exc_info.value)
    assert "fastembed" in str(exc_info.value)
    assert ("openai", "text-embedding-3-small") not in embed_backends._cached


# ---- api.embed_cache: lazy Embedder wrapper ----------------------------


def test_embed_cache_embedder_init_and_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    record: list[tuple[object, ...]] = []
    _install_fake_sentence_transformers(monkeypatch, record, [[0.5, 0.5], [-1.0, 2.0]])

    embedder = Embedder("cache-model")
    assert embedder.model.model_name == "cache-model"
    assert embedder._np is np
    assert record == [("init", "cache-model")]

    assert embedder.embed([]) == []
    assert len(record) == 1

    assert embedder.embed(["q1", "q2"]) == [[0.5, 0.5], [-1.0, 2.0]]
    assert record[1] == (
        "encode",
        ["q1", "q2"],
        {"convert_to_numpy": True, "normalize_embeddings": True},
    )
