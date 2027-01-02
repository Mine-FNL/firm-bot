"""Extra CLI coverage — dispatch, validation errors and mocked pipelines.

Complements ``tests/test_cli.py`` by exercising the branches that need a
populated firm (guarded query, eval loop, ``demo init``), plus the
``serve``/``watch`` dispatchers and the argument-validation paths. Ollama,
the embedding model, Chroma and uvicorn are always replaced with in-memory
fakes so nothing touches the network, loads a real model, or binds a socket.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

import pytest

from firm_bot import cli
from firm_bot.answer.guard import AnnotatedAnswer, Issue
from firm_bot.cli import main as cli_main
from firm_bot.config import FirmConfig, RootConfig
from firm_bot.retrieve.hybrid import RetrievalHit
from firm_bot.store import Store


class _FakeEmbedder:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return [[0.1, 0.2] for _ in texts]


class _FakeCollection:
    def __init__(self, count: int) -> None:
        self._count = count

    def count(self) -> int:
        return self._count


def _create_firm(
    data_dir: Path,
    slug: str = "acme",
    name: str = "Acme LLP",
    extra: list[str] | None = None,
) -> Path:
    rc = cli_main(["firm", "create", "--slug", slug, "--name", name, *(extra or [])])
    assert rc == 0
    return data_dir / "firms" / slug


def _hit(
    chunk_id: str = "c1",
    source: str = "acme_msa.pdf",
    page: int = 1,
    text: str = "The liability cap is $1M.",
    score: float = 0.5,
) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=chunk_id,
        text=text,
        metadata={"source_name": source, "page": page},
        score=score,
        bm25_rank=0,
        dense_rank=1,
    )


def _json_objects(text: str) -> list[dict[str, Any]]:
    """Every top-level JSON object printed in ``text``, in order."""
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    index = 0
    while index < len(text):
        if text[index] != "{":
            index += 1
            continue
        try:
            obj, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            index += 1
            continue
        objects.append(obj)
        index = end
    return objects


# ---- main() dispatch + subcommands ----------------------------------------


def test_main_reports_unknown_command_via_parser_error(
    monkeypatch: pytest.MonkeyPatch, tmp_data_dir: Path
) -> None:
    errors: list[str] = []

    class _FakeParser:
        def parse_args(self, argv: list[str] | None) -> argparse.Namespace:
            return argparse.Namespace(cmd="explode", verbose=0, data_dir=str(tmp_data_dir))

        def error(self, message: str) -> None:
            # argparse.error normally raises SystemExit; returning here also
            # exercises main()'s defensive ``return 2`` after the call.
            errors.append(message)

    monkeypatch.setattr(cli, "_build_parser", _FakeParser)
    rc = cli_main([])

    assert rc == 2
    assert errors == ["unknown command: explode"]


def test_main_dispatches_watch_to_watcher(
    monkeypatch: pytest.MonkeyPatch, env_data_dir: Path
) -> None:
    seen: dict[str, Any] = {}

    def fake_cmd_watch(args: argparse.Namespace, root: RootConfig) -> int:
        seen["args"] = args
        seen["root"] = root
        return 7

    monkeypatch.setattr("firm_bot.watcher.cmd_watch", fake_cmd_watch)

    rc = cli_main(["watch", "acme", "--debounce", "0.25"])
    assert rc == 7
    assert seen["args"].slug == "acme"
    assert seen["args"].debounce == 0.25
    assert seen["root"].data_dir == str(env_data_dir)

    rc = cli_main(["watch", "acme"])
    assert rc == 7
    assert seen["args"].debounce == 2.0


def test_serve_configures_uvicorn_and_sets_data_dir(
    monkeypatch: pytest.MonkeyPatch, env_data_dir: Path
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_run(app: str, **kwargs: Any) -> None:
        calls.append((app, kwargs))

    monkeypatch.setattr("uvicorn.run", fake_run)
    monkeypatch.delenv("FIRM_BOT_DATA_DIR", raising=False)

    rc = cli_main(
        [
            "--data-dir",
            str(env_data_dir),
            "serve",
            "--host",
            "0.0.0.0",
            "--port",
            "9100",
            "--reload",
        ]
    )

    assert rc == 0
    assert os.environ["FIRM_BOT_DATA_DIR"] == str(env_data_dir)
    assert calls == [
        (
            "firm_bot.api:app",
            {"host": "0.0.0.0", "port": 9100, "reload": True, "log_level": "info"},
        )
    ]

    rc = cli_main(["serve"])
    assert rc == 0
    assert calls[1] == (
        "firm_bot.api:app",
        {"host": "127.0.0.1", "port": 7860, "reload": False, "log_level": "info"},
    )


def test_firm_list_lists_directories_only(
    env_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _create_firm(env_data_dir, "beta", "Beta LLC")
    _create_firm(env_data_dir, "acme", "Acme LLP")
    (env_data_dir / "firms" / "README.txt").write_text("not a firm directory")
    capsys.readouterr()

    rc = cli_main(["firm", "list"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "firms": [
            {"slug": "acme", "name": "Acme LLP"},
            {"slug": "beta", "name": "Beta LLC"},
        ]
    }


def test_firm_create_rejects_existing_firm(
    env_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _create_firm(env_data_dir)
    capsys.readouterr()

    rc = cli_main(["firm", "create", "--slug", "acme", "--name", "Shadow LLP"])

    assert rc == 1
    captured = capsys.readouterr()
    assert "firm already exists: acme" in captured.err
    assert captured.out == ""
    assert FirmConfig.load(env_data_dir / "firms" / "acme").name == "Acme LLP"


def test_firm_create_populates_empty_existing_dir(
    env_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    firm_dir = env_data_dir / "firms" / "blank"
    firm_dir.mkdir(parents=True)

    rc = cli_main(["firm", "create", "--slug", "blank", "--name", "Blank LLP"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"slug": "blank", "name": "Blank LLP", "dir": str(firm_dir)}
    assert (firm_dir / "source").is_dir()
    cfg = FirmConfig.load(firm_dir)
    assert cfg.slug == "blank"
    assert cfg.name == "Blank LLP"


def test_firm_config_sets_prompt_from_file(
    env_data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _create_firm(env_data_dir)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Always cite clause 4.2.")
    capsys.readouterr()

    rc = cli_main(["firm", "config", "acme", "--set-system-prompt-file", str(prompt)])

    assert rc == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["system_prompt"] == "Always cite clause 4.2."
    assert printed["llm_model"] == ""
    assert printed["name"] == "Acme LLP"
    assert FirmConfig.load(env_data_dir / "firms" / "acme").system_prompt == (
        "Always cite clause 4.2."
    )


def test_firm_config_sets_name_without_touching_other_fields(
    env_data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _create_firm(
        env_data_dir,
        extra=["--system-prompt", "Keep this prompt", "--llm-model", "keep-model"],
    )
    capsys.readouterr()

    rc = cli_main(["firm", "config", "acme", "--set-name", "Acme Renamed"])

    assert rc == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["name"] == "Acme Renamed"
    assert printed["system_prompt"] == "Keep this prompt"
    assert printed["llm_model"] == "keep-model"
    cfg = FirmConfig.load(env_data_dir / "firms" / "acme")
    assert cfg.name == "Acme Renamed"
    assert cfg.system_prompt == "Keep this prompt"
    assert cfg.llm_model == "keep-model"


def test_cmd_firm_rejects_unknown_subcommand(tmp_data_dir: Path) -> None:
    root = RootConfig(data_dir=str(tmp_data_dir))
    assert cli._cmd_firm(argparse.Namespace(firm_cmd="delete"), root) == 2


def test_cmd_demo_rejects_unknown_subcommand(tmp_data_dir: Path) -> None:
    root = RootConfig(data_dir=str(tmp_data_dir))
    assert cli._cmd_demo(argparse.Namespace(demo_cmd="reset"), root) == 2
    assert not (tmp_data_dir / "firms").exists()


# ---- ingest edge cases -----------------------------------------------------


def test_ingest_reports_no_chunks_for_unextractable_files(
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    firm_dir = _create_firm(env_data_dir)
    (firm_dir / "source" / "broken.pdf").write_bytes(b"this is not a pdf")
    embedder = _FakeEmbedder()
    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    capsys.readouterr()

    rc = cli_main(["ingest", "acme"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "stats": {
            "files_total": 1,
            "files_failed": 1,
            "documents_total": 0,
            "pages_with_ocr": 0,
            "pages_skipped_empty": 0,
            "files_skipped": 0,
        },
        "chunks_indexed": 0,
        "warning": "no chunks produced",
    }
    assert embedder.calls == []


def test_ingest_skips_failed_file_and_indexes_the_rest(
    env_data_dir: Path,
    sample_eml: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    firm_dir = _create_firm(env_data_dir)
    source_dir = firm_dir / "source"
    (source_dir / sample_eml.name).write_bytes(sample_eml.read_bytes())
    (source_dir / "broken.pdf").write_bytes(b"this is not a pdf")
    embedder = _FakeEmbedder()
    recorded: dict[str, Any] = {}

    def fake_upsert(self: Store, chunks: list[Any], embeddings: list[list[float]]) -> None:
        recorded["chunks"] = list(chunks)
        recorded["embeddings"] = embeddings

    def fake_save_bm25(self: Store, chunks: list[Any]) -> None:
        recorded["bm25"] = list(chunks)

    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    monkeypatch.setattr(Store, "upsert_chunks", fake_upsert)
    monkeypatch.setattr(Store, "save_bm25", fake_save_bm25)
    capsys.readouterr()

    rc = cli_main(["ingest", "acme"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    chunks = recorded["chunks"]
    assert len(chunks) >= 1
    assert payload["chunks_indexed"] == len(chunks)
    assert payload["stats"]["files_total"] == 2
    assert payload["stats"]["files_failed"] == 1
    assert payload["stats"]["documents_total"] == 1
    assert "warning" not in payload
    assert recorded["bm25"] == chunks
    assert len(recorded["embeddings"]) == len(chunks)
    assert embedder.calls == [[c.text for c in chunks]]
    assert (firm_dir / "processed" / (sample_eml.name + ".json")).exists()
    assert not (firm_dir / "processed" / "broken.pdf.json").exists()


# ---- query -----------------------------------------------------------------


def test_query_prints_answer_hits_and_guard_issues(
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create_firm(env_data_dir)
    embedder = _FakeEmbedder()
    hits = [
        _hit(),
        _hit(chunk_id="c2", source="nda.pdf", page=2, text="The term is two years.", score=0.25),
    ]
    answer = "The cap is $1M [acme_msa.pdf:p.1]."
    issue = Issue(
        claim="cap is $1M",
        marker="[acme_msa.pdf:p.1]",
        verdict="supported",
        note="matches clause 4.2",
    )
    seen: dict[str, Any] = {}

    def fake_hybrid_search(**kwargs: Any) -> list[RetrievalHit]:
        seen["hybrid"] = kwargs
        return list(hits)

    def fake_answer(host: str, model: str, messages: list[dict[str, str]], timeout_s: float) -> str:
        seen["answer"] = {
            "host": host,
            "model": model,
            "messages": messages,
            "timeout_s": timeout_s,
        }
        return answer

    def fake_verify(
        answer_text: str,
        sources: list[tuple[str, str]],
        host: str,
        judge_model: str,
        timeout_s: float = 90.0,
    ) -> AnnotatedAnswer:
        seen["verify"] = {
            "answer": answer_text,
            "sources": sources,
            "host": host,
            "judge_model": judge_model,
            "timeout_s": timeout_s,
        }
        return AnnotatedAnswer(answer=answer_text, issues=[issue], summary="1 claim checked")

    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    monkeypatch.setattr("firm_bot.retrieve.hybrid.hybrid_search", fake_hybrid_search)
    monkeypatch.setattr("firm_bot.answer.guard.answer_with_ollama", fake_answer)
    monkeypatch.setattr("firm_bot.answer.guard.verify_citations", fake_verify)
    monkeypatch.setattr(Store, "collection", lambda self: _FakeCollection(2))
    capsys.readouterr()

    rc = cli_main(["query", "acme", "What is the cap?", "--k", "3"])

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "answer": answer,
        "cited": ["acme_msa.pdf:p.1"],
        "hits": [
            {
                "chunk_id": "c1",
                "marker": "acme_msa.pdf",
                "score": 0.5,
                "bm25_rank": 0,
                "dense_rank": 1,
            },
            {
                "chunk_id": "c2",
                "marker": "nda.pdf",
                "score": 0.25,
                "bm25_rank": 0,
                "dense_rank": 1,
            },
        ],
        "model": "mock-llm",
        "issues": [
            {
                "claim": "cap is $1M",
                "marker": "[acme_msa.pdf:p.1]",
                "verdict": "supported",
                "note": "matches clause 4.2",
            }
        ],
        "summary": "1 claim checked",
    }
    hybrid_kwargs = seen["hybrid"]
    assert hybrid_kwargs["query"] == "What is the cap?"
    assert hybrid_kwargs["k"] == 3
    assert hybrid_kwargs["bm25_weight"] == 0.45
    assert hybrid_kwargs["dense_weight"] == 0.55
    assert hybrid_kwargs["store"].slug == "acme"
    assert hybrid_kwargs["embed"] == embedder.embed
    answer_call = seen["answer"]
    assert answer_call["host"] == "http://mock-ollama:11434"
    assert answer_call["model"] == "mock-llm"
    assert answer_call["timeout_s"] == 120.0
    assert answer_call["messages"][0]["role"] == "system"
    assert "Answer ONLY using the provided source chunks" in answer_call["messages"][0]["content"]
    assert "What is the cap?" in answer_call["messages"][-1]["content"]
    assert "[acme_msa.pdf:p.1]" in answer_call["messages"][-1]["content"]
    assert seen["verify"] == {
        "answer": answer,
        "sources": [("[acme_msa.pdf:1]", hits[0].text), ("[nda.pdf:2]", hits[1].text)],
        "host": "http://mock-ollama:11434",
        "judge_model": "mock-judge",
        "timeout_s": 120.0,
    }


def test_query_no_guard_skips_judge_and_uses_firm_model(
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create_firm(env_data_dir, extra=["--llm-model", "firm-llm"])
    embedder = _FakeEmbedder()
    seen: dict[str, Any] = {}

    def fake_hybrid_search(**kwargs: Any) -> list[RetrievalHit]:
        seen["hybrid"] = kwargs
        return [_hit()]

    def fake_answer(host: str, model: str, messages: list[dict[str, str]], timeout_s: float) -> str:
        seen["model"] = model
        return "Uncited statement."

    def fail_verify(
        answer_text: str,
        sources: list[tuple[str, str]],
        host: str,
        judge_model: str,
        timeout_s: float = 90.0,
    ) -> AnnotatedAnswer:
        raise AssertionError("guard must not run with --no-guard")

    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    monkeypatch.setattr("firm_bot.retrieve.hybrid.hybrid_search", fake_hybrid_search)
    monkeypatch.setattr("firm_bot.answer.guard.answer_with_ollama", fake_answer)
    monkeypatch.setattr("firm_bot.answer.guard.verify_citations", fail_verify)
    monkeypatch.setattr(Store, "collection", lambda self: _FakeCollection(1))
    capsys.readouterr()

    rc = cli_main(["query", "acme", "What is the cap?", "--no-guard"])

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["answer"] == "Uncited statement."
    assert out["cited"] == []
    assert out["model"] == "firm-llm"
    assert seen["model"] == "firm-llm"
    assert seen["hybrid"]["k"] == 6  # root.answer_k default
    assert "summary" not in out
    assert "issues" not in out


def test_query_reports_no_hits_when_retrieval_returns_nothing(
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create_firm(env_data_dir)
    embedder = _FakeEmbedder()
    seen: dict[str, Any] = {}

    def fake_hybrid_search(**kwargs: Any) -> list[RetrievalHit]:
        seen["hybrid"] = kwargs
        return []

    def fail_model_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("answer/judge models must not run without hits")

    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    monkeypatch.setattr("firm_bot.retrieve.hybrid.hybrid_search", fake_hybrid_search)
    monkeypatch.setattr("firm_bot.answer.guard.answer_with_ollama", fail_model_call)
    monkeypatch.setattr("firm_bot.answer.guard.verify_citations", fail_model_call)
    monkeypatch.setattr(Store, "collection", lambda self: _FakeCollection(1))
    capsys.readouterr()

    rc = cli_main(["query", "acme", "What is the cap?"])

    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {
        "answer": "I don't know — no relevant chunks were retrieved.",
        "hits": [],
    }
    assert seen["hybrid"]["query"] == "What is the cap?"
    assert seen["hybrid"]["k"] == 6


# ---- eval ------------------------------------------------------------------


@pytest.mark.parametrize("fixture_body", [{}, {"cases": []}])
def test_eval_rejects_fixture_without_cases(
    env_data_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fixture_body: dict[str, Any],
) -> None:
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(fixture_body))
    capsys.readouterr()

    rc = cli_main(["eval", "acme", "--fixture", str(fixture)])

    assert rc == 2
    assert "error: fixture has no cases" in capsys.readouterr().err
    assert not (env_data_dir / "firms" / "acme").exists()


def test_eval_scores_cases_against_retrieval_and_judge(
    env_data_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _create_firm(env_data_dir)
    fixture = tmp_path / "eval.json"
    fixture.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "question": "What is the cap?",
                        "expected_sources": ["acme_msa.pdf"],
                        "expected_keywords": ["$1M"],
                    },
                    {"question": "Unindexed question"},
                    {
                        "question": "What is the term?",
                        "expected_sources": ["acme_msa.pdf"],
                        "expected_keywords": ["twelve", "months"],
                    },
                ]
            }
        )
    )
    embedder = _FakeEmbedder()
    hit = _hit()
    hits_by_question = {"What is the cap?": [hit], "What is the term?": [hit]}
    remaining_answers = [
        "The cap is $1M [acme_msa.pdf:p.1].",
        "It runs for twelve months.",
    ]
    hybrid_calls: list[dict[str, Any]] = []
    answer_calls: list[dict[str, Any]] = []
    verify_calls: list[dict[str, Any]] = []

    def fake_hybrid_search(**kwargs: Any) -> list[RetrievalHit]:
        hybrid_calls.append(kwargs)
        return list(hits_by_question.get(kwargs["query"], []))

    def fake_answer(host: str, model: str, messages: list[dict[str, str]], timeout_s: float) -> str:
        answer = remaining_answers.pop(0)
        answer_calls.append(
            {
                "host": host,
                "model": model,
                "messages": messages,
                "timeout_s": timeout_s,
                "answer": answer,
            }
        )
        return answer

    def fake_verify(
        answer_text: str,
        sources: list[tuple[str, str]],
        host: str,
        judge_model: str,
        timeout_s: float = 90.0,
    ) -> AnnotatedAnswer:
        verify_calls.append(
            {
                "answer": answer_text,
                "sources": sources,
                "host": host,
                "judge_model": judge_model,
                "timeout_s": timeout_s,
            }
        )
        if "twelve" in answer_text:
            issues = [
                Issue(
                    claim="term is twelve months",
                    marker="",
                    verdict="unsupported",
                    note="no citation",
                )
            ]
            return AnnotatedAnswer(answer=answer_text, issues=issues, summary="needs_review")
        return AnnotatedAnswer(answer=answer_text, issues=[], summary="ok")

    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    monkeypatch.setattr("firm_bot.retrieve.hybrid.hybrid_search", fake_hybrid_search)
    monkeypatch.setattr("firm_bot.answer.guard.answer_with_ollama", fake_answer)
    monkeypatch.setattr("firm_bot.answer.guard.verify_citations", fake_verify)
    capsys.readouterr()

    rc = cli_main(["eval", "acme", "--fixture", str(fixture)])

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {
        "aggregate": {
            "cases": 3,
            "pass_rate": 0.333,
            "avg_source_coverage": 0.333,
            "avg_keyword_coverage": 0.667,
            "avg_issues": 0.33,
        },
        "rows": [
            {
                "question": "What is the cap?",
                "cited": ["acme_msa.pdf:p.1"],
                "source_coverage": 1.0,
                "keyword_coverage": 1.0,
                "issues": 0,
                "pass": True,
            },
            {"question": "Unindexed question", "pass": False},
            {
                "question": "What is the term?",
                "cited": [],
                "source_coverage": 0.0,
                "keyword_coverage": 1.0,
                "issues": 1,
                "pass": False,
            },
        ],
    }
    assert [c["query"] for c in hybrid_calls] == [
        "What is the cap?",
        "Unindexed question",
        "What is the term?",
    ]
    assert all(c["k"] == 6 for c in hybrid_calls)
    assert all(c["bm25_weight"] == 0.45 and c["dense_weight"] == 0.55 for c in hybrid_calls)
    assert all(c["embed"] == embedder.embed for c in hybrid_calls)
    assert len(answer_calls) == 2
    assert answer_calls[0]["host"] == "http://mock-ollama:11434"
    assert answer_calls[0]["model"] == "mock-llm"
    assert answer_calls[0]["timeout_s"] == 120.0
    assert "What is the cap?" in answer_calls[0]["messages"][-1]["content"]
    assert "What is the term?" in answer_calls[1]["messages"][-1]["content"]
    assert [c["answer"] for c in verify_calls] == [
        "The cap is $1M [acme_msa.pdf:p.1].",
        "It runs for twelve months.",
    ]
    assert verify_calls[0]["sources"] == [("[acme_msa.pdf:1]", hit.text)]
    assert verify_calls[0]["judge_model"] == "mock-judge"
    assert verify_calls[0]["timeout_s"] == 120.0


# ---- demo init -------------------------------------------------------------


def test_demo_init_llm_model_override_indexes_samples(
    env_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    embedder = _FakeEmbedder()
    batches: list[list[Any]] = []

    def fake_upsert(self: Store, chunks: list[Any], embeddings: list[list[float]]) -> None:
        assert len(embeddings) == len(chunks)
        batches.append(list(chunks))

    monkeypatch.setattr("firm_bot.api.embed_cache.get_embedder", lambda _root: embedder)
    monkeypatch.setattr(Store, "upsert_chunks", fake_upsert)

    rc = cli_main(
        ["demo", "init", "--slug", "acme", "--name", "Acme Demo", "--llm-model", "qwen-demo"]
    )

    assert rc == 0
    captured = capsys.readouterr()
    assert "created firm 'acme' (Acme Demo)" in captured.out
    assert "copied 2 sample(s): acme_msa.pdf, nda.pdf" in captured.out
    firm_dir = env_data_dir / "firms" / "acme"
    cfg = FirmConfig.load(firm_dir)
    assert cfg.slug == "acme"
    assert cfg.name == "Acme Demo"
    assert cfg.llm_model == "qwen-demo"
    assert sorted(p.name for p in (firm_dir / "source").glob("*.pdf")) == [
        "acme_msa.pdf",
        "nda.pdf",
    ]
    assert len(batches) == 1
    chunks = batches[0]
    assert len(chunks) >= 1
    assert embedder.calls == [[c.text for c in chunks]]
    objects = _json_objects(captured.out)
    assert len(objects) == 2
    ingest_summary, final_summary = objects
    assert ingest_summary["chunks_indexed"] == len(chunks)
    assert ingest_summary["stats"]["files_total"] == 2
    assert ingest_summary["stats"]["files_failed"] == 0
    assert ingest_summary["stats"]["documents_total"] == 2
    assert final_summary == {
        "chunks_indexed": len(chunks),
        "ready_for": 'firm-bot query acme "What\'s the cap on liability?"',
    }
    assert (firm_dir / "store" / "bm25.pkl").exists()

    # Second run: firm creation and the sample copy are skipped; the --llm-model
    # flag must not clobber the config written when the firm was first created.
    batches.clear()
    rc = cli_main(
        ["demo", "init", "--slug", "acme", "--name", "Acme Demo", "--llm-model", "other-model"]
    )

    assert rc == 0
    second = capsys.readouterr().out
    assert "firm 'acme' already exists" in second
    assert "source/ already has the bundled samples" in second
    assert len(batches) == 1
    assert len(batches[0]) == len(chunks)
    assert FirmConfig.load(firm_dir).llm_model == "qwen-demo"
