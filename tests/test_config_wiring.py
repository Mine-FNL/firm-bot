"""The HTTP app must honour ``<data_dir>/config.yaml`` and ``FIRM_BOT_*``.

Regression tests for the wiring bug where ``firm_bot.api.app`` built its
``RootConfig`` straight from dataclass defaults, so every root-level config
key and environment variable was silently ignored by ``firm-bot serve`` —
including ``FIRM_BOT_OLLAMA_HOST``, ``FIRM_BOT_LLM_MODEL`` and the API-key
gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient


def test_app_reads_root_config_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from firm_bot.api.app import _get_root

    (tmp_path / "config.yaml").write_text(f"data_dir: {tmp_path}\nllm_model: from-yaml\n")
    monkeypatch.setenv("FIRM_BOT_DATA_DIR", str(tmp_path))

    assert _get_root().llm_model == "from-yaml"


def test_env_overrides_root_config_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from firm_bot.api.app import _get_root

    (tmp_path / "config.yaml").write_text(f"data_dir: {tmp_path}\nllm_model: from-yaml\n")
    monkeypatch.setenv("FIRM_BOT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FIRM_BOT_LLM_MODEL", "from-env")

    assert _get_root().llm_model == "from-env"


def test_ollama_host_from_env_reaches_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Docker Compose stack depends on this: without it the firm-bot
    container talks to 127.0.0.1:11434 inside itself and never reaches the
    ollama service."""
    from firm_bot.api.app import _get_root

    monkeypatch.setenv("FIRM_BOT_OLLAMA_HOST", "http://ollama:11434")

    assert _get_root().ollama_host == "http://ollama:11434"


def test_auth_is_off_by_default(env_data_dir: Path) -> None:
    from firm_bot.api import app

    client = TestClient(app)
    assert client.get("/v1/firms").status_code == 200


def test_auth_opt_in_is_enforced(env_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from firm_bot.api import app

    monkeypatch.setenv("FIRM_BOT_REQUIRE_API_KEY", "1")
    monkeypatch.setenv("FIRM_BOT_API_KEYS", "s3cret-key")

    client = TestClient(app)
    assert client.get("/v1/firms").status_code == 401
    assert client.get("/v1/firms", headers={"X-API-Key": "wrong"}).status_code == 403
    ok = client.get("/v1/firms", headers={"Authorization": "Bearer s3cret-key"})
    assert ok.status_code == 200


def test_exempt_paths_stay_open_when_auth_is_on(
    env_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from firm_bot.api import app

    monkeypatch.setenv("FIRM_BOT_REQUIRE_API_KEY", "1")
    monkeypatch.setenv("FIRM_BOT_API_KEYS", "s3cret-key")

    client = TestClient(app)
    assert client.get("/healthz").status_code == 200


def test_generated_key_is_enforced_without_a_restart(
    env_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opting in with no keys configured bootstraps one at startup. The gate
    must be live in that same process — not only after the next restart."""
    from firm_bot.api import app

    monkeypatch.setenv("FIRM_BOT_AUTO_PULL_MODEL", "0")
    monkeypatch.setenv("FIRM_BOT_REQUIRE_API_KEY", "1")

    with TestClient(app) as client:
        assert client.get("/v1/firms").status_code == 401

        persisted = yaml.safe_load((env_data_dir / "config.yaml").read_text())
        generated = persisted["api_keys"][0]

        ok = client.get("/v1/firms", headers={"Authorization": f"Bearer {generated}"})
        assert ok.status_code == 200
