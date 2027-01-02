"""Tests for ``firm_bot.watcher`` — change detection, debounce and CLI lifecycle.

Real ``watchdog`` observers are never started here: a fake observer records the
schedule/start/stop/join handshake and a fake clock drives the debounce window
and the sleep loop, so no thread outlives a test and every case stays fast.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

import pytest

from firm_bot import watcher
from firm_bot.chunk import Chunk, chunk_documents
from firm_bot.config import RootConfig
from firm_bot.ingest.common import Document


class _Event:
    """Minimal stand-in for a watchdog ``FileSystemEvent``."""

    def __init__(
        self, src_path: str, event_type: str = "modified", is_directory: bool = False
    ) -> None:
        self.src_path = src_path
        self.event_type = event_type
        self.is_directory = is_directory


class _FakeStore:
    """Records whatever the watcher asks the real ``Store`` to persist."""

    def __init__(self, source_dir: Path) -> None:
        self.source_dir = source_dir
        self.processed: list[Path] = []
        self.upserted: list[tuple[list[Chunk], list[list[float]]]] = []
        self.bm25_chunks: list[Chunk] | None = None

    def save_processed(self, src: Path, docs: list[Document]) -> None:
        self.processed.append(src)

    def upsert_chunks(self, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
        self.upserted.append((list(chunks), list(embeddings)))

    def save_bm25(self, chunks: list[Chunk]) -> None:
        self.bm25_chunks = list(chunks)


class _FakeEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[0.1, 0.2] for _ in texts]


class _FakeClock:
    """Drop-in replacement for the ``time`` module inside ``firm_bot.watcher``."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        raise KeyboardInterrupt


def _doc(source: str) -> Document:
    return Document(
        doc_id=f"doc-{source}",
        text=(
            "Article I — Definitions\n"
            "Confidential Information means any non-public information disclosed "
            "by one party to the other.\n\n"
            "Article II — Term\n"
            "This Agreement remains in effect for twelve months.\n"
        ),
        metadata={"source_name": source, "page": 1},
    )


def _install_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    store: _FakeStore,
    docs: dict[str, list[Document]],
) -> _FakeEmbedder:
    """Replace the embedder + extractor seams of the watcher with in-memory fakes."""
    embedder = _FakeEmbedder()

    def fake_walk(source_dir: Path) -> list[Path]:
        return [store.source_dir / name for name in docs]

    def fake_dispatch(path: Path) -> list[Document]:
        return docs.get(path.name, [])

    monkeypatch.setattr(watcher, "get_embedder", lambda _root: embedder)
    monkeypatch.setattr(watcher, "walk_source_dir", fake_walk)
    monkeypatch.setattr(watcher, "dispatch", fake_dispatch)
    return embedder


@pytest.fixture
def root(tmp_path: Path) -> RootConfig:
    return RootConfig(data_dir=str(tmp_path / "data"), chunk_size=400, chunk_overlap=40)


def test_directory_events_are_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig
) -> None:
    store = _FakeStore(tmp_path / "source")
    embedder = _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    handler.on_any_event(_Event(str(store.source_dir / "subdir"), is_directory=True))

    assert embedder.calls == []
    assert store.processed == []
    assert store.upserted == []


@pytest.mark.parametrize(
    "rel_path",
    [".cache.pdf", ".git/notes.pdf", "sub/.hidden/a.pdf", ".config/sub/a.pdf"],
)
def test_hidden_paths_are_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig, rel_path: str
) -> None:
    store = _FakeStore(tmp_path / "source")
    embedder = _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    handler.on_any_event(_Event(f"/data/firms/acme/source/{rel_path}"))

    assert embedder.calls == []
    assert store.processed == []
    assert store.upserted == []


def test_file_event_chunks_embeds_and_indexes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    root: RootConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _FakeStore(tmp_path / "source")
    embedder = _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)
    expected = chunk_documents(
        [_doc("a.pdf")], chunk_size=root.chunk_size, overlap=root.chunk_overlap
    )

    with caplog.at_level(logging.INFO, logger="firm_bot.watcher"):
        handler.on_any_event(_Event(str(store.source_dir / "a.pdf")))

    assert store.processed == [store.source_dir / "a.pdf"]
    assert embedder.calls == [[c.text for c in expected]]
    assert store.upserted == [(expected, [[0.1, 0.2]] * len(expected))]
    assert store.bm25_chunks == expected
    assert any("change detected: modified" in r.getMessage() for r in caplog.records)


def test_run_skips_sources_that_fail_extraction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig
) -> None:
    store = _FakeStore(tmp_path / "source")
    docs = {"bad.pdf": [], "good.pdf": [_doc("good.pdf")]}
    embedder = _install_pipeline(monkeypatch, store, docs)
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)
    expected = chunk_documents(
        [_doc("good.pdf")], chunk_size=root.chunk_size, overlap=root.chunk_overlap
    )

    handler._run()

    assert store.processed == [store.source_dir / "good.pdf"]
    assert embedder.calls == [[c.text for c in expected]]
    assert store.upserted == [(expected, [[0.1, 0.2]] * len(expected))]
    assert store.bm25_chunks == expected


def test_run_without_indexable_documents_skips_embedding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig
) -> None:
    store = _FakeStore(tmp_path / "source")
    embedder = _install_pipeline(monkeypatch, store, {"bad.pdf": []})
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    handler._run()

    assert store.processed == []
    assert embedder.calls == []
    assert store.upserted == []
    assert store.bm25_chunks is None


def test_rapid_events_within_debounce_window_ingest_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig
) -> None:
    store = _FakeStore(tmp_path / "source")
    embedder = _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})
    clock = _FakeClock(now=1000.0)
    monkeypatch.setattr(watcher, "time", clock)
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    handler.on_any_event(_Event(str(store.source_dir / "a.pdf")))
    assert len(embedder.calls) == 1

    clock.now = 1000.2  # second event still inside the debounce window
    handler.on_any_event(_Event(str(store.source_dir / "a.pdf"), event_type="created"))

    assert len(embedder.calls) == 1
    assert store.processed == [store.source_dir / "a.pdf"]


def test_ingest_exception_is_logged_not_propagated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    root: RootConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _FakeStore(tmp_path / "source")
    _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})

    def boom(_root: RootConfig) -> _FakeEmbedder:
        raise RuntimeError("embedder offline")

    monkeypatch.setattr(watcher, "get_embedder", boom)
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    with caplog.at_level(logging.ERROR, logger="firm_bot.watcher"):
        handler.on_any_event(_Event(str(store.source_dir / "a.pdf")))

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "auto-ingest failed: embedder offline" in errors[0].getMessage()
    assert errors[0].exc_info is not None
    assert store.upserted == []


def test_cmd_watch_schedules_handler_and_stops_on_interrupt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = RootConfig(data_dir=str(tmp_path / "data"), chunk_size=400, chunk_overlap=40)
    clock = _FakeClock()
    monkeypatch.setattr(watcher, "time", clock)
    events: list[str] = []

    class _Observer:
        def schedule(self, event_handler: Any, path: str, recursive: bool = False) -> None:
            events.append("schedule")
            self.event_handler = event_handler
            self.path = path
            self.recursive = recursive

        def start(self) -> None:
            events.append("start")

        def stop(self) -> None:
            events.append("stop")

        def join(self, timeout: float | None = None) -> None:
            events.append("join")

    created: list[_Observer] = []

    def make_observer() -> _Observer:
        obs = _Observer()
        created.append(obs)
        return obs

    monkeypatch.setattr(watcher, "Observer", make_observer)

    rc = watcher.cmd_watch(argparse.Namespace(slug="acme", debounce=0.25), root)

    assert rc == 0
    assert clock.sleeps == [1.0]
    assert events == ["schedule", "start", "stop", "join"]
    assert len(created) == 1
    obs = created[0]
    handler = obs.event_handler
    assert isinstance(handler, watcher._ReingestHandler)
    assert handler.debounce_s == 0.25
    assert handler.root is root
    assert handler.store.slug == "acme"
    assert Path(obs.path) == tmp_path / "data" / "firms" / "acme" / "source"
    assert Path(obs.path).is_dir()
    assert obs.recursive is True


def test_event_after_debounce_window_ingests_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig
) -> None:
    """Regression: the debounce timer was never cleared, so a long-lived
    watcher re-ingested only the very first change."""

    store = _FakeStore(tmp_path / "source")
    embedder = _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})
    clock = _FakeClock(now=1000.0)
    monkeypatch.setattr(watcher, "time", clock)
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    handler.on_any_event(_Event(str(store.source_dir / "a.pdf")))
    assert len(embedder.calls) == 1

    clock.now = 1010.0  # well past the debounce window
    handler.on_any_event(_Event(str(store.source_dir / "a.pdf"), event_type="created"))

    assert len(embedder.calls) == 2


def test_dot_prefixed_parent_of_source_dir_does_not_silence_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, root: RootConfig
) -> None:
    """Regression: the hidden-path check scanned the whole absolute path, so a
    data dir under a dot-prefixed parent (e.g. ~/.local/share) ignored every
    event."""

    source_dir = tmp_path / ".local" / "share" / "firm-bot" / "source"
    store = _FakeStore(source_dir)
    embedder = _install_pipeline(monkeypatch, store, {"a.pdf": [_doc("a.pdf")]})
    handler = watcher._ReingestHandler(store=store, root=root, debounce_s=0.5)

    handler.on_any_event(_Event(str(source_dir / "a.pdf")))

    assert len(embedder.calls) == 1
    assert store.processed == [source_dir / "a.pdf"]
