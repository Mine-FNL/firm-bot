"""Extra API tests for ``firm_bot.api.app``.

Complements ``tests/test_api.py`` by covering the remaining error
paths, guards, admin/config routes, observability surfaces, streaming
branches and audit-log formatting in the FastAPI app.

Two substitutions keep the file fast and offline:
  - ``get_embedder`` is replaced with a deterministic hash embedder so
    sentence-transformers is never loaded.
  - ``mock_ollama`` (conftest) intercepts the httpx chat calls; stream
    tests patch ``stream_answer_with_ollama`` directly.

Run with:
    pytest tests/test_api_app_extra.py -q
"""

from __future__ import annotations

import hashlib
import json
import logging
import pathlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from firm_bot.audit_log import AuditRecord, append_record, hash_text

# ============================================================================
# fixtures / helpers
# ============================================================================


class _HashEmbedder:
    """Deterministic 8-d embedder so tests never load a real model."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vectors.append([(digest[i] % 251 + 1) / 252.0 for i in range(8)])
        return vectors


def _app_module() -> Any:
    """Return the ``firm_bot.api.app`` module (not the FastAPI instance)."""
    import importlib

    return importlib.import_module("firm_bot.api.app")


@pytest.fixture
def fast_embedder(monkeypatch: pytest.MonkeyPatch) -> _HashEmbedder:
    """Patch the app's embedder factory before any model can be loaded."""
    embedder = _HashEmbedder()
    monkeypatch.setattr(_app_module(), "get_embedder", lambda _root: embedder)
    return embedder


@pytest.fixture
def client(env_data_dir: Path, fast_embedder: _HashEmbedder) -> TestClient:
    from firm_bot.api import app

    return TestClient(app)


def _create_firm(
    client: TestClient,
    slug: str = "demo",
    name: str = "Demo LLP",
    system_prompt: str = "",
) -> None:
    payload: dict[str, Any] = {"slug": slug, "name": name}
    if system_prompt:
        payload["system_prompt"] = system_prompt
    r = client.post("/v1/firms", json=payload)
    assert r.status_code == 201, r.text


def _upload(client: TestClient, slug: str, path: Path) -> dict[str, Any]:
    r = client.post(
        f"/v1/firms/{slug}/upload",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _ingest(client: TestClient, slug: str, *, force: bool = False) -> dict[str, Any]:
    query = "?force=true" if force else ""
    r = client.post(f"/v1/firms/{slug}/ingest{query}")
    assert r.status_code == 200, r.text
    return r.json()


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        for line in block.splitlines():
            key, _, value = line.partition(": ")
            fields[key] = value
        events.append((fields["event"], json.loads(fields["data"])))
    return events


class _RecordingReranker:
    """Cross-encoder stand-in that records the pairs it scored."""

    def __init__(self) -> None:
        self.pairs: list[list[tuple[str, str]]] = []

    def score(self, pairs: list[tuple[str, str]]) -> list[float]:
        self.pairs.append(list(pairs))
        return [float(len(pairs) - idx) for idx in range(len(pairs))]


def _install_fake_reranker(
    env_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], _RecordingReranker]:
    """Enable reranking in config and replace the model loader with a stub."""
    from firm_bot.retrieve import rerank

    cfg_path = env_data_dir / "config.yaml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8") + "reranker_model: fake-reranker\n",
        encoding="utf-8",
    )
    reranker = _RecordingReranker()
    requested: list[str] = []

    def fake_get_reranker(model_name: str) -> _RecordingReranker:
        requested.append(model_name)
        return reranker

    monkeypatch.setattr(rerank, "get_reranker", fake_get_reranker)
    return requested, reranker


def _audit_record(timestamp: datetime, request_id: str, slug: str = "demo") -> AuditRecord:
    return AuditRecord(
        timestamp=timestamp.isoformat().replace("+00:00", "Z"),
        request_id=request_id,
        firm_slug=slug,
        question_hash=hash_text("what is the cap?"),
        question_len_chars=16,
        answer_len_chars=42,
        citation_count=1,
        guard_summary="ok",
        guard_issue_count=0,
        confidence=0.8,
        model="mock-llm",
        retrieval_latency_ms=3.5,
        answer_latency_ms=1200.0,
        total_latency_ms=1204.0,
        hit_count=2,
        reranker=None,
        api_key_hash=None,
    )


def _write_audit(env_data_dir: Path, records: list[AuditRecord]) -> Path:
    path = env_data_dir / "firms" / records[0].firm_slug / "audit-log.jsonl"
    for record in records:
        append_record(path, record)
    return path


# ============================================================================
# startup / middleware wiring
# ============================================================================


def test_lifespan_auto_pulls_configured_answer_model(
    env_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_mod = _app_module()

    pulled: list[tuple[str, str]] = []

    def fake_pull(host: str, model: str) -> None:
        pulled.append((host, model))

    monkeypatch.setattr(app_mod, "ensure_model_pulled", fake_pull)
    monkeypatch.delenv("FIRM_BOT_AUTO_PULL_MODEL", raising=False)

    with TestClient(app_mod.app) as c:
        assert c.get("/healthz").status_code == 200

    assert pulled == [("http://mock-ollama:11434", "mock-llm")]


def test_register_middleware_logs_when_api_key_auth_is_configured(
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With require_api_key + keys set, registration logs the enabled gate."""
    app_mod = _app_module()

    monkeypatch.setenv("FIRM_BOT_REQUIRE_API_KEY", "1")
    monkeypatch.setenv("FIRM_BOT_API_KEYS", "key-one,key-two")
    captured: list[tuple[str, dict[str, Any]]] = []

    def fake_add_middleware(middleware_class: Any, **kwargs: Any) -> None:
        captured.append((middleware_class.__name__, kwargs))

    monkeypatch.setattr(app_mod.app, "add_middleware", fake_add_middleware)
    with caplog.at_level(logging.INFO, logger="firm_bot.api"):
        app_mod._register_middleware()

    names = [name for name, _ in captured]
    assert "APIKeyAuthMiddleware" in names
    assert "api key auth enabled (configured=2 keys)" in caplog.text
    auth_kwargs = next(kw for name, kw in captured if name == "APIKeyAuthMiddleware")
    enabled, keys = auth_kwargs["key_provider"]()
    assert enabled is True
    assert keys == ["key-one", "key-two"]


# ============================================================================
# UI / metrics / slug validation
# ============================================================================


def test_index_returns_500_when_ui_bundle_is_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_mod = _app_module()

    monkeypatch.setattr(app_mod, "_INDEX_HTML", tmp_path / "missing" / "index.html")
    r = client.get("/")
    assert r.status_code == 500
    assert "UI not built." in r.text


def test_metrics_endpoint_renders_prometheus_text(client: TestClient) -> None:
    r = client.get("/metrics")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    assert "firmbot_" in r.text


def test_invalid_slug_in_path_returns_400(client: TestClient) -> None:
    r = client.get("/v1/firms/Not-A-Slug/stats")
    assert r.status_code == 400
    assert r.json()["detail"] == "invalid slug: 'Not-A-Slug'"


# ============================================================================
# firm admin: listing / creation
# ============================================================================


def test_list_firms_skips_files_and_unreadable_configs(
    client: TestClient, env_data_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _create_firm(client, "good", "Good LLP")
    firms_dir = env_data_dir / "firms"
    (firms_dir / "stray.txt").write_text("not a firm", encoding="utf-8")
    broken = firms_dir / "broken"
    broken.mkdir()
    (broken / "config.yaml").write_text("name: [unterminated\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="firm_bot.api"):
        r = client.get("/v1/firms")
    assert r.status_code == 200
    assert r.json() == {"firms": [{"slug": "good", "name": "Good LLP"}]}
    assert "firm broken unreadable" in caplog.text


def test_create_firm_rejects_existing_empty_directory(
    client: TestClient, env_data_dir: Path
) -> None:
    """An empty leftover directory still blocks create via the atomic mkdir."""
    empty_dir = env_data_dir / "firms" / "empty"
    empty_dir.mkdir(parents=True)
    r = client.post("/v1/firms", json={"slug": "empty", "name": "Empty LLP"})
    assert r.status_code == 409
    assert r.json()["detail"] == "firm already exists: empty"
    assert list(empty_dir.iterdir()) == []


def test_create_firm_rejects_pre_existing_sentinel_race(
    client: TestClient, env_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the .lock sentinel already exists after mkdir, create is a 409."""
    real_touch = pathlib.Path.touch

    def racing_touch(self: pathlib.Path, *args: Any, **kwargs: Any) -> None:
        if self.name == ".lock":
            raise FileExistsError(str(self))
        real_touch(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "touch", racing_touch)
    r = client.post("/v1/firms", json={"slug": "raced", "name": "Raced LLP"})
    assert r.status_code == 409
    assert r.json()["detail"] == "firm already exists: raced"
    firm_dir = env_data_dir / "firms" / "raced"
    assert firm_dir.is_dir()
    assert not (firm_dir / "config.yaml").exists()


# ============================================================================
# firm config: read / update
# ============================================================================


def test_get_firm_config_composes_effective_system_prompt(client: TestClient) -> None:
    _create_firm(client, "demo", "Demo LLP", system_prompt="Always cite clause 4.2.")
    r = client.get("/v1/firms/demo/config")
    assert r.status_code == 200
    body = r.json()
    assert body["slug"] == "demo"
    assert body["name"] == "Demo LLP"
    assert body["system_prompt"] == "Always cite clause 4.2."
    assert body["llm_model"] == ""
    assert "Answer ONLY using the provided source chunks." in body["effective_system_prompt"]
    assert "Always cite clause 4.2." in body["effective_system_prompt"]


def test_patch_firm_config_updates_all_fields(client: TestClient) -> None:
    _create_firm(client, "demo", "Demo LLP")
    payload = {
        "name": "Demo & Partners LLP",
        "system_prompt": "Be brief.",
        "llm_model": "custom-model",
        "contact_email": "ops@demo.example",
        "notes": "renewed 2027",
    }
    r = client.patch("/v1/firms/demo/config", json=payload)
    assert r.status_code == 200, r.text
    body = r.json()
    for key, value in payload.items():
        assert body[key] == value

    fetched = client.get("/v1/firms/demo/config").json()
    for key, value in payload.items():
        assert fetched[key] == value
    assert "Be brief." in fetched["effective_system_prompt"]


def test_patch_firm_config_empty_body_is_noop(client: TestClient) -> None:
    _create_firm(client, "demo", "Demo LLP")
    before = client.get("/v1/firms/demo/config").json()
    r = client.patch("/v1/firms/demo/config", json={})
    assert r.status_code == 200
    after = r.json()
    for key in ("name", "system_prompt", "llm_model", "contact_email", "notes"):
        assert after[key] == before[key]
    assert "effective_system_prompt" not in after


# ============================================================================
# upload containment
# ============================================================================


def test_upload_rejects_symlink_that_escapes_source_dir(
    client: TestClient, env_data_dir: Path, tmp_path: Path
) -> None:
    _create_firm(client)
    outside = tmp_path / "secret.txt"
    outside.write_text("top secret", encoding="utf-8")
    escape = env_data_dir / "firms" / "demo" / "source" / "escape.pdf"
    escape.symlink_to(outside)

    r = client.post(
        "/v1/firms/demo/upload",
        files={"file": ("escape.pdf", b"%PDF-1.4 payload", "application/pdf")},
    )
    assert r.status_code == 400
    assert r.json()["detail"] == "invalid filename"
    assert escape.is_symlink()
    assert outside.read_text(encoding="utf-8") == "top secret"


# ============================================================================
# ingest: incremental skip, failed extraction, redaction
# ============================================================================


def test_ingest_skips_unchanged_files_and_force_reindexes(
    client: TestClient, sample_pdf: Path
) -> None:
    _create_firm(client)
    _upload(client, "demo", sample_pdf)

    first = _ingest(client, "demo")
    assert first["chunks_indexed"] >= 1
    assert first["skipped"] == 0
    assert first["stats"]["files_total"] == 1
    assert first["stats"]["files_skipped"] == 0

    second = _ingest(client, "demo")
    assert second["chunks_indexed"] == 0
    assert second["skipped"] == 1
    assert second["stats"]["files_skipped"] == 1
    assert second["stats"]["files_total"] == 1
    assert "no new chunks produced" in second["warning"]

    forced = _ingest(client, "demo", force=True)
    assert forced["chunks_indexed"] >= 1
    assert forced["skipped"] == 0


def test_ingest_counts_extraction_failure_and_continues(
    client: TestClient, env_data_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _create_firm(client)
    source_dir = env_data_dir / "firms" / "demo" / "source"
    (source_dir / "broken.docx").write_bytes(b"this is not a zip archive")

    with caplog.at_level(logging.WARNING, logger="firm_bot.api"):
        body = _ingest(client, "demo")
    assert body["chunks_indexed"] == 0
    assert body["skipped"] == 0
    assert body["stats"]["files_total"] == 1
    assert body["stats"]["files_failed"] == 1
    assert body["stats"]["documents_total"] == 0
    assert "no documents extracted" in caplog.text


def test_ingest_applies_firm_redaction_categories(
    client: TestClient, env_data_dir: Path, sample_eml: Path
) -> None:
    from firm_bot.config import FirmConfig

    _create_firm(client)
    firm_dir = env_data_dir / "firms" / "demo"
    firm_cfg = FirmConfig.load(firm_dir)
    firm_cfg.redact_categories = ["email"]
    firm_cfg.save(firm_dir)

    _upload(client, "demo", sample_eml)
    body = _ingest(client, "demo")
    assert body["chunks_indexed"] >= 1

    processed = firm_dir / "processed" / f"{sample_eml.name}.json"
    payload = json.loads(processed.read_text(encoding="utf-8"))
    text = "\n".join(doc["text"] for doc in payload["documents"])
    assert "alice@example.com" not in text
    assert "bob@example.com" not in text
    assert "[EMAIL-REDACTED]" in text


# ============================================================================
# streaming query: guards and SSE framing
# ============================================================================


def test_query_stream_rejects_blank_question(client: TestClient) -> None:
    _create_firm(client)
    r = client.post("/v1/firms/demo/query/stream", json={"question": "   "})
    assert r.status_code == 400
    assert r.json()["detail"] == "empty question"


def test_query_stream_returns_409_without_indexed_chunks(client: TestClient) -> None:
    _create_firm(client)
    r = client.post("/v1/firms/demo/query/stream", json={"question": "what is the cap?"})
    assert r.status_code == 409
    assert r.json()["detail"] == "firm has no indexed chunks"


def test_query_stream_emits_meta_token_and_done_events(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, sample_pdf: Path
) -> None:
    from firm_bot.answer import guard

    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")

    deltas = ["The cap ", "is USD 1M [contract.pdf:p.4]."]

    def fake_stream(*_args: Any, **_kwargs: Any) -> Any:
        yield from deltas

    monkeypatch.setattr(guard, "stream_answer_with_ollama", fake_stream)
    r = client.post("/v1/firms/demo/query/stream", json={"question": "what is the liability cap?"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")

    events = _parse_sse(r.text)
    assert [name for name, _ in events] == ["meta", "token", "token", "done"]
    meta = events[0][1]
    assert meta["model"] == "mock-llm"
    assert isinstance(meta["hits"], list)
    assert [data["delta"] for name, data in events if name == "token"] == deltas
    done = events[-1][1]
    assert done["answer"] == "".join(deltas)
    assert done["cited"] == ["contract.pdf:p.4"]
    assert done["issues"] == []
    assert done["summary"] == "ok"


def test_query_stream_emits_error_event_when_stream_fails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, sample_pdf: Path
) -> None:
    from firm_bot.answer import guard

    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")

    def broken_stream(*_args: Any, **_kwargs: Any) -> Any:
        yield "partial "
        raise RuntimeError("ollama stream broke")

    monkeypatch.setattr(guard, "stream_answer_with_ollama", broken_stream)
    r = client.post("/v1/firms/demo/query/stream", json={"question": "what is the liability cap?"})
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert [name for name, _ in events] == ["meta", "token", "error"]
    assert events[1][1]["delta"] == "partial "
    assert events[2][1]["message"] == "ollama stream broke"


def test_query_stream_embeds_multi_text_batches_without_query_cache(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, sample_pdf: Path
) -> None:
    """Only single-text embed calls use the query cache; batches pass through."""
    from firm_bot.answer import guard
    from firm_bot.retrieve import hybrid

    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")

    embedded: list[list[list[float]]] = []

    def fake_hybrid_search(**kwargs: Any) -> list[Any]:
        embedded.append(kwargs["embed"](["first passage", "second passage"]))
        return []

    def fake_stream(*_args: Any, **_kwargs: Any) -> Any:
        yield "ok"

    monkeypatch.setattr(hybrid, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(guard, "stream_answer_with_ollama", fake_stream)
    r = client.post("/v1/firms/demo/query/stream", json={"question": "anything"})
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events[0][1]["hits"] == []
    assert events[-1][1]["answer"] == "ok"
    assert len(embedded) == 1
    assert len(embedded[0]) == 2
    assert all(len(vec) == 8 for vec in embedded[0])


def test_query_stream_uses_reranker_when_configured(
    client: TestClient,
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    sample_pdf: Path,
) -> None:
    from firm_bot.answer import guard

    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")
    requested, reranker = _install_fake_reranker(env_data_dir, monkeypatch)

    def fake_stream(*_args: Any, **_kwargs: Any) -> Any:
        yield "answer"

    monkeypatch.setattr(guard, "stream_answer_with_ollama", fake_stream)
    r = client.post("/v1/firms/demo/query/stream", json={"question": "liability cap"})
    assert r.status_code == 200
    events = _parse_sse(r.text)
    assert events[0][1]["hits"]
    assert requested == ["fake-reranker"]
    assert reranker.pairs
    assert events[-1][1]["answer"] == "answer"


# ============================================================================
# non-streaming query: guards, reranker, injection filter, no-hit refusal
# ============================================================================


def test_query_rejects_blank_question(client: TestClient) -> None:
    _create_firm(client)
    r = client.post("/v1/firms/demo/query", json={"question": "   "})
    assert r.status_code == 400
    assert r.json()["detail"] == "empty question"


def test_query_uses_reranker_when_configured(
    client: TestClient,
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_ollama: object,
    sample_pdf: Path,
) -> None:
    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")
    requested, reranker = _install_fake_reranker(env_data_dir, monkeypatch)

    r = client.post(
        "/v1/firms/demo/query",
        json={"question": "what is the liability cap?", "run_guard": False},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert requested == ["fake-reranker"]
    assert reranker.pairs, "hybrid_search should have re-scored retrieved hits"
    assert all(query == "what is the liability cap?" for query, _chunk in reranker.pairs[0])
    assert body["model"] == "mock-llm"
    assert body["judge_model"] is None
    assert len(body["hits"]) >= 1


def test_query_skips_injection_scan_when_filter_disabled(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    mock_ollama: object,
    sample_pdf: Path,
) -> None:
    monkeypatch.setenv("FIRM_BOT_INJECTION_FILTER", "0")
    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")

    r = client.post(
        "/v1/firms/demo/query",
        json={"question": "what is the liability cap?", "run_guard": False},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["hits"]) >= 1
    assert body["prompt_injection_suspected"] == 0
    assert body["prompt_injection_patterns"] == []
    assert body["stage_latency_ms"]["injection_scan"] == 0.0
    assert body["stage_latency_ms"]["retrieve"] >= 0.0
    assert body["stage_latency_ms"]["guard"] == 0.0


def test_query_returns_refusal_payload_when_no_hits(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, sample_pdf: Path
) -> None:
    from firm_bot.retrieve import hybrid

    _create_firm(client)
    _upload(client, "demo", sample_pdf)
    _ingest(client, "demo")

    def fake_hybrid_search(**_kwargs: Any) -> list[Any]:
        return []

    monkeypatch.setattr(hybrid, "hybrid_search", fake_hybrid_search)
    r = client.post("/v1/firms/demo/query", json={"question": "what is the cap?"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer"] == "I don't know — no relevant chunks were retrieved."
    assert body["hits"] == []
    assert body["issues"] == []
    assert body["summary"] == "ok"
    assert body["confidence"] == 0.0
    assert body["model"] == "mock-llm"
    assert body["prompt_injection_suspected"] == 0
    assert body["prompt_injection_patterns"] == []
    assert set(body["stage_latency_ms"]) == {"retrieve", "injection_scan"}


# ============================================================================
# marker formatting
# ============================================================================


def test_marker_short_formats_email_and_docx_markers() -> None:
    _marker_short = _app_module()._marker_short

    assert (
        _marker_short(
            {
                "source_name": "mail.eml",
                "extractor": "eml",
                "message_id": "1234567890abcdefghijklmnop",
            }
        )
        == "mail.eml#1234567890abcdefgh"
    )
    assert _marker_short({"source_name": "mail.eml", "extractor": "eml"}) == "mail.eml#"
    assert (
        _marker_short({"source_name": "nda.docx", "extractor": "docx", "section": "4.2"})
        == "nda.docx§4.2"
    )
    assert _marker_short({"source_name": "nda.docx", "extractor": "docx"}) == "nda.docx§?"
    assert _marker_short({"source_name": "contract.pdf", "page": 4}) == "contract.pdf:p.4"
    assert _marker_short({}) == "?:p.?"


# ============================================================================
# audit-log endpoint: formats, filtering, pruning
# ============================================================================


def test_audit_log_returns_json_records_in_file_order(
    client: TestClient, env_data_dir: Path
) -> None:
    now = datetime.now(tz=UTC)
    older = _audit_record(now - timedelta(days=2), "req-older")
    newer = _audit_record(now - timedelta(hours=1), "req-newer")
    _write_audit(env_data_dir, [older, newer])

    r = client.get("/v1/firms/demo/audit-log")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    records = r.json()
    assert [rec["request_id"] for rec in records] == ["req-older", "req-newer"]
    assert records[0]["firm_slug"] == "demo"
    assert records[1]["model"] == "mock-llm"
    assert "what is the cap?" not in r.text


@pytest.mark.parametrize(
    ("fmt", "media_type", "expected_marker"),
    [
        ("csv", "text/csv", "timestamp,request_id,firm_slug"),
        ("md", "text/markdown", "| timestamp | request_id |"),
        ("jsonl", "application/x-ndjson", '"request_id":"req-1"'),
    ],
)
def test_audit_log_export_formats(
    client: TestClient,
    env_data_dir: Path,
    fmt: str,
    media_type: str,
    expected_marker: str,
) -> None:
    now = datetime.now(tz=UTC)
    _write_audit(
        env_data_dir,
        [
            _audit_record(now - timedelta(hours=2), "req-1"),
            _audit_record(now - timedelta(hours=1), "req-2"),
        ],
    )
    r = client.get(f"/v1/firms/demo/audit-log?fmt={fmt}")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith(media_type)
    assert expected_marker in r.text
    assert "req-2" in r.text


def test_audit_log_jsonl_has_one_record_per_line(client: TestClient, env_data_dir: Path) -> None:
    now = datetime.now(tz=UTC)
    _write_audit(
        env_data_dir,
        [
            _audit_record(now - timedelta(hours=3), "req-1"),
            _audit_record(now - timedelta(hours=2), "req-2"),
        ],
    )
    r = client.get("/v1/firms/demo/audit-log?fmt=jsonl")
    assert r.status_code == 200
    lines = [json.loads(line) for line in r.text.splitlines() if line.strip()]
    assert [line["request_id"] for line in lines] == ["req-1", "req-2"]


def test_audit_log_filters_by_naive_since_and_until(client: TestClient, env_data_dir: Path) -> None:
    now = datetime.now(tz=UTC)
    _write_audit(
        env_data_dir,
        [
            _audit_record(now - timedelta(days=2), "req-a"),
            _audit_record(now - timedelta(days=1), "req-b"),
            _audit_record(now - timedelta(hours=1), "req-c"),
        ],
    )
    since = (now - timedelta(days=1, hours=12)).replace(tzinfo=None).isoformat()
    until = (now - timedelta(hours=12)).replace(tzinfo=None).isoformat()
    r = client.get("/v1/firms/demo/audit-log", params={"since": since, "until": until})
    assert r.status_code == 200
    assert [rec["request_id"] for rec in r.json()] == ["req-b"]


def test_audit_log_prunes_records_older_than_retention(
    client: TestClient, env_data_dir: Path
) -> None:
    now = datetime.now(tz=UTC)
    stale = _audit_record(now - timedelta(days=200), "req-stale")
    fresh = _audit_record(now - timedelta(days=1), "req-fresh")
    path = _write_audit(env_data_dir, [stale, fresh])

    r = client.get("/v1/firms/demo/audit-log")
    assert r.status_code == 200
    assert [rec["request_id"] for rec in r.json()] == ["req-fresh"]
    assert "req-stale" not in path.read_text(encoding="utf-8")


# ============================================================================
# eval: no-hit rows
# ============================================================================


def test_eval_reports_no_hit_case_as_failed_row(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from firm_bot.retrieve import hybrid

    def fake_hybrid_search(**_kwargs: Any) -> list[Any]:
        return []

    monkeypatch.setattr(hybrid, "hybrid_search", fake_hybrid_search)
    _create_firm(client)

    r = client.post(
        "/v1/firms/demo/eval",
        json={
            "cases": [
                {
                    "question": "What is the cap?",
                    "expected_sources": ["contract.pdf:p.4"],
                    "expected_keywords": ["USD"],
                }
            ]
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows"] == [
        {
            "question": "What is the cap?",
            "answer": "",
            "source_coverage": 0.0,
            "keyword_coverage": 0.0,
            "issues": 0,
            "pass": False,
        }
    ]
    assert body["aggregate"] == {
        "cases": 1,
        "pass_rate": 0.0,
        "avg_source_coverage": 0.0,
        "avg_keyword_coverage": 0.0,
        "avg_issues": 0.0,
    }


# ============================================================================
# audit backpressure state
# ============================================================================


def test_audit_backpressure_reset_rearms_warning(caplog: pytest.LogCaptureFixture) -> None:
    backpressure = _app_module()._AuditBackpressure()
    with caplog.at_level(logging.WARNING, logger="firm_bot.api"):
        backpressure.maybe_warn(64)
        backpressure.maybe_warn(64)
        assert backpressure.warned_once is True
        assert caplog.text.count("audit semaphore saturated") == 1

        backpressure.reset()
        assert backpressure.warned_once is False
        backpressure.maybe_warn(12)
    assert caplog.text.count("audit semaphore saturated") == 2
    assert "(12 in-flight)" in caplog.text
