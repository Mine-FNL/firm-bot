# firm-bot
[![CI](https://github.com/Mine-FNL/firm-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/Mine-FNL/firm-bot/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Mine-FNL/firm-bot)](https://github.com/Mine-FNL/firm-bot/releases/latest)

**Citation-required RAG for firms that can't send documents to the cloud.**

Point it at a folder of contracts, PDFs and email. You get a chat endpoint that
answers with `[file:page]` citations, plus a second local model that flags any
claim it can't ground. Runs on your own hardware with Ollama. MIT licensed.

<p align="center">
  <a href="https://github.com/Mine-FNL/firm-bot/stargazers">
    <img src="https://img.shields.io/github/stars/Mine-FNL/firm-bot?style=for-the-badge&logo=github&label=%E2%AD%90%20Star%20firm-bot&color=f5b301" alt="Star firm-bot on GitHub" height="48">
  </a>
  <a href="https://github.com/Mine-FNL/firm-bot/releases/download/v0.1.1/firm_bot-0.1.0-py3-none-any.whl">
    <img src="https://img.shields.io/badge/pip-install%20firm--bot-3776ab?style=for-the-badge&logo=python&logoColor=white" alt="pip install firm-bot" height="48">
  </a>
  <a href="https://github.com/Mine-FNL/firm-bot/blob/main/LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-2ea043?style=for-the-badge" alt="MIT license" height="48">
  </a>
</p>

> **If firm-bot is useful to you, [star it](https://github.com/Mine-FNL/firm-bot/stargazers).**
> Stars are how the next firm finds it — and the fastest way to tell me what to
> build next.

## What you get

| Capability | What it means |
|---|---|
| **Citations are mandatory** | Every factual claim must carry a `[file:page]` marker. A second local model audits the answer and surfaces uncited or contradicted claims as ⚠️ warnings. |
| **Nothing leaves the box** | Ollama for the LLM, local embeddings, embedded Chroma. No cloud call in the query path. |
| **Structure-aware chunking** | Splits on `Article I`, `Section 4.2`, `EXHIBIT A`, recitals — never mid-clause. That is why it beats a sliding window on retrieval precision. |
| **Measured, not asserted** | A 37-contract / 59-question retrieval benchmark and a CUAD subset, both reproducible from this repo with one command. |

## Quickstart

```bash
# 1. Clone and install. Use a checkout, not the wheel: the bundled demo
#    corpus lives in examples/sample_data and is not packaged in the wheel.
git clone https://github.com/Mine-FNL/firm-bot && cd firm-bot
pip install -e .

# 2. Start Ollama and pull the default models
ollama serve &
ollama pull qwen2.5-coder:14b     # answer model  (~9 GB, the default)
ollama pull qwen2.5-coder:7b      # citation guard (~4.7 GB)

# 3. Bootstrap the bundled demo firm (2 sample contracts, ingested)
firm-bot demo init

# 4. Ask something
firm-bot query demo "What's the cap on liability?"
# or serve the web UI on http://127.0.0.1:7860
firm-bot serve --port 7860
```

Skip the guard model with `firm-bot query <slug> "..." --no-guard`, or use a
smaller answer model per firm:

```bash
ollama pull qwen2.5-coder:1.5b-instruct          # ~1 GB
firm-bot firm config demo --set-llm-model qwen2.5-coder:1.5b-instruct
```

Auto-pull on `firm-bot serve` covers the **root** model only, so pull a
per-firm override yourself.

### From the release wheel

firm-bot is not on PyPI yet; the GitHub release wheel is the packaged install
path. The wheel contains only `firm_bot/` and `eval/`, so `firm-bot demo init`
is unavailable there — create your own firm instead:

```bash
pip install https://github.com/Mine-FNL/firm-bot/releases/download/v0.1.1/firm_bot-0.1.0-py3-none-any.whl

firm-bot firm create --slug myfirm --name "My Firm LLP"
mkdir -p ./data/firms/myfirm/source
cp my-contract.pdf ./data/firms/myfirm/source/
firm-bot ingest myfirm
firm-bot query myfirm "What's the cap on liability?"
firm-bot serve --port 7860
```

### Docker Compose

```bash
git clone https://github.com/Mine-FNL/firm-bot && cd firm-bot
docker compose up -d    # firm-bot + Ollama
# open http://localhost:7860
```

The app reads `FIRM_BOT_OLLAMA_HOST` from the compose environment, so the
firm-bot container reaches the `ollama` service and auto-pulls
`qwen2.5-coder:1.5b-instruct` (~1 GB) on first boot. For the larger answer
model: `FIRM_BOT_LLM_MODEL=qwen2.5-coder:14b docker compose up -d`. `./data` is
bind-mounted, so a firm seeded on the host is served in the container.

The `ollama` service healthcheck runs `ollama list`, not `curl`: the
`ollama/ollama` image installs only `ca-certificates`, `libvulkan1` and
`libopenblas0`, so a curl-based probe exits 127 on every attempt and
`docker compose up` aborts with `dependency failed to start: container
firm-bot-ollama is unhealthy`. `firm-bot` starts once Ollama reports healthy.

`firm-bot demo init` does not work inside the container: the image copies only
`firm_bot/` and `eval/`, while `demo init` reads `examples/sample_data` from
the repo checkout. Run `firm-bot demo init` on the host first, then
`docker compose up -d` — `./data` is bind-mounted, so the container serves the
firm you seeded.

<p align="center">
  <img src="docs/assets/marketing/hero.png" alt="firm-bot — local-first RAG for professional services" width="800">
</p>

<p align="center">
  <a href="docs/assets/marketing/real-demo-recording.mp4">▶ Watch a real UI session (14.7 s, 1280×720)</a>
  &nbsp;·&nbsp;
  <a href="https://firm-bot.vercel.app">Live marketing site</a>
</p>

[![CI](https://img.shields.io/github/actions/workflow/status/Mine-FNL/firm-bot/ci.yml?branch=main&label=CI&logo=github)](https://github.com/Mine-FNL/firm-bot/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Mine-FNL/firm-bot?include_prereleases&sort=semver)](https://github.com/Mine-FNL/firm-bot/releases)
[![Python 3.11–3.13](https://img.shields.io/badge/python-3.11%E2%80%933.13-blue)](https://www.python.org/)
[![Ollama](https://img.shields.io/badge/llm-Ollama-black)](https://ollama.com)
[![Chroma](https://img.shields.io/badge/vectors-Chroma-orange)](https://trychroma.com)
[![Ruff](https://img.shields.io/badge/lint-ruff-orange)](https://github.com/astral-sh/ruff)
[![mypy strict](https://img.shields.io/badge/types-mypy--strict-blue)](https://mypy.readthedocs.io)
[![Coverage 82%](https://img.shields.io/badge/coverage-82%25-brightgreen)](https://github.com/Mine-FNL/firm-bot/actions/workflows/ci.yml)
[![Stars](https://img.shields.io/github/stars/Mine-FNL/firm-bot?style=social)](https://github.com/Mine-FNL/firm-bot/stargazers)

---

## What "good" looks like

```text
Question: "What's the cap on liability in the MSA?"

  answer: "The cap on liability in the MSA is the fees paid by Acme Corp to
           Demo LLP in the twelve (12) months preceding the event giving
           rise to the claim. [acme_msa.pdf:p.1]"

  cited:  ["acme_msa.pdf:p.1"]
  hits:   top hit = Section 4.2 — Limitation of Liability (BM25 #1, dense #1)
  issues: 0  ← guard model saw every claim carry a citation marker
```

The `[acme_msa.pdf:p.1]` marker is the citation. Every factual claim in the
answer must carry one; the guard LLM flags anything that doesn't.

## Architecture

Ingestion normalises heterogeneous inputs (PDF with optional Tesseract OCR for
scans, RFC-822 email and mbox, DOCX preserving section structure) into a stream
of `Document`s. The chunker recognises `Article I`, `Section 4.2`, `EXHIBIT A`
and legal preamble markers (`RECITALS`, `WHEREAS`), splits long sections at
sentence boundaries, and keeps adjacent sections distinct. Retrieval fuses BM25
(lexical) and dense embeddings (Chroma cosine) via Reciprocal Rank Fusion
(`k_rrf=60`, default weights 0.45 BM25 / 0.55 dense). The answer LLM receives
the top-K chunks with explicit citation markers and is told to cite every claim.
A second 7B model (`verify_citations`) audits the answer for unsupported claims
and surfaces them in the UI as ⚠️ warnings.

```
            ┌──────────────────────┐
   PDFs /   │   Ingestion          │
   EML /    │  ─ pypdf + OCR       │     ┌──────────────────┐
   DOCX ───▶│  ─ email parser      │────▶│  Smart Chunker   │
            │  ─ python-docx       │     │  ─ Article § 1.2 │
            └──────────────────────┘     │  ─ sentence bnd  │
                                         └────────┬─────────┘
                                                  │
                          ┌───────────────────────┴────────────────────┐
                          ▼                                            ▼
                  ┌──────────────┐                              ┌──────────────┐
                  │   BM25       │───────► RRF fusion ◄─────────│   Dense      │
                  │  (lexical)   │      0.45 / 0.55, k=60      │  (embeddings)│
                  └──────────────┘                              └──────────────┘
                          │                                            │
                          └────────────────┬───────────────────────────┘
                                           ▼
                                ┌──────────────────┐
                                │   Top-K chunks   │
                                │   + citations    │
                                └────────┬─────────┘
                                         ▼
                  ┌────────────────────────────────────────┐
                  │  LLM (qwen2.5-coder:14b local)         │
                  │  — citation-required system prompt     │
                  └────────────────┬───────────────────────┘
                                   ▼
                        ┌────────────────────────┐
                        │   Answer + [file:p.4]  │
                        │   ⚠️ guard (7B judge)  │
                        └────────────────────────┘
```

## Stack

| Component         | Choice                                          |
|-------------------|-------------------------------------------------|
| LLM               | Ollama — `qwen2.5-coder:14b` answer default, `qwen2.5-coder:7b` judge |
| Embeddings        | `sentence-transformers/all-MiniLM-L6-v2` (~80 MB), or `fastembed` (opt-in) |
| Vector store      | Chroma (embedded, persistent, per-firm collection) |
| Lexical retrieval | `rank-bm25` (built per-firm; pickled to disk)   |
| Hybrid fusion     | Reciprocal Rank Fusion, `k_rrf=60`, weights 0.45 / 0.55 |
| Re-rank (opt-in)  | `cross-encoder/ms-marco-MiniLM-L-6-v2` (~100 MB) |
| API               | FastAPI + Uvicorn (SSE streaming on `/query/stream`) |
| Frontend          | Single-page HTML/JS (no build step, EventSource) |
| PDF               | `pypdf` text + `pytesseract` OCR fallback       |
| Email             | stdlib `email` + `mailbox`                      |
| Word              | `python-docx` (preserves heading structure)     |

## CLI surface

```bash
firm-bot firm create --slug <s> --name <n> [--system-prompt ...] [--llm-model ...] [--contact-email ...]
firm-bot firm list
firm-bot firm config <slug> [--set-system-prompt-file ...] [--set-llm-model ...] [--set-name ...]
firm-bot ingest <slug>                 # idempotent, file-hash based
firm-bot query <slug> "..." [--no-guard] [--k N]
firm-bot eval <slug> --fixture cases.json
firm-bot migrate <slug>                # upgrade a firm's config.yaml, backs up to .bak
firm-bot watch <slug> [--debounce 2.0] # re-ingest when source/ changes
firm-bot serve [--host 127.0.0.1] [--port 7860] [--reload]
firm-bot demo init [--slug demo] [--name "Demo LLP"] [--llm-model ...] [--reset]
```

Global flags: `--data-dir`, `--verbose/-v`, `--version`.

## API surface

```
GET    /                                → single-page chat UI
GET    /healthz                         → liveness probe
GET    /metrics                         → Prometheus text exposition
GET    /v1/firms                        → list firms
POST   /v1/firms                        → create a firm
GET    /v1/firms/{slug}/config          → read firm config
PATCH  /v1/firms/{slug}/config          → update firm config
GET    /v1/firms/{slug}/stats           → chunk counts, file counts
POST   /v1/firms/{slug}/upload          → upload a file into source/
POST   /v1/firms/{slug}/ingest          → extract + chunk + embed + index (?force=true to redo)
POST   /v1/firms/{slug}/query           → ask a question
POST   /v1/firms/{slug}/query/bulk      → ask several questions in one request
POST   /v1/firms/{slug}/query/stream    → SSE: event: meta → event: token* → event: done
GET    /v1/firms/{slug}/audit-log       → audit records (?since= &until= &fmt=json|jsonl|csv|md)
POST   /v1/firms/{slug}/eval            → faithfulness eval over a fixture
```

The full `/v1/firms/{slug}/query` response carries:

```json
{
  "answer": "...",
  "cited": ["acme_msa.pdf:p.1"],
  "hits": [{"text": "...", "score": 0.016, "bm25_rank": 1, "dense_rank": 1}],
  "issues": [],
  "summary": "ok",
  "model": "qwen2.5-coder:14b",
  "judge_model": "qwen2.5-coder:7b",
  "confidence": 0.8,
  "latency_ms": 1247.5
}
```

`confidence` is a deterministic [0, 1] heuristic combining citation presence,
guard verdict and retrieval saturation — no second LLM call. `latency_ms` is
wall-clock from request entry to response.

Streaming skips the post-hoc citation guard (it would double latency). Use the
non-streaming `/query` endpoint when you need the audit trail.

## Configuration

Root config lives in `<data_dir>/config.yaml`. The HTTP server layers
`FIRM_BOT_*` environment variables on top of it (env wins), so the same file
and the same variables drive `firm-bot serve`.

Per-firm config (`firm-bot firm config`) lives in
`<data_dir>/firms/<slug>/config.yaml` and takes precedence for that firm —
`llm_model`, `system_prompt`, `redact_categories`.

| Env var | Effect |
|---|---|
| `FIRM_BOT_DATA_DIR` | data directory (default `./data`) |
| `FIRM_BOT_OLLAMA_HOST` | Ollama base URL (default `http://127.0.0.1:11434`) |
| `FIRM_BOT_LLM_MODEL` / `FIRM_BOT_LLM_JUDGE_MODEL` | answer model / guard model |
| `FIRM_BOT_EMBEDDING_MODEL` | embedding model id |
| `FIRM_BOT_CHUNK_SIZE` / `FIRM_BOT_CHUNK_OVERLAP` | chunker geometry |
| `FIRM_BOT_HYBRID_BM25_WEIGHT` / `FIRM_BOT_HYBRID_DENSE_WEIGHT` | RRF weights |
| `FIRM_BOT_RETRIEVE_K` / `FIRM_BOT_ANSWER_K` | candidate / answer pool sizes |
| `FIRM_BOT_RATE_LIMIT_RPS` / `FIRM_BOT_RATE_LIMIT_BURST` | per-IP token bucket |
| `FIRM_BOT_MAX_UPLOAD_BYTES` | upload size cap |
| `FIRM_BOT_CORS_ALLOW_ORIGINS` / `_METHODS` / `_HEADERS` / `_MAX_AGE` | CORS allow-lists |
| `FIRM_BOT_REQUIRE_API_KEY` / `FIRM_BOT_API_KEYS` | API-key gate (opt-in) |
| `FIRM_BOT_AUDIT_RETENTION_DAYS` / `FIRM_BOT_AUDIT_LOG_FILENAME` | audit log |
| `FIRM_BOT_AUTO_PULL_MODEL` | `0` disables the first-boot model pull |
| `FIRM_BOT_INJECTION_FILTER` | `0` disables the prompt-injection pre-pass |
| `FIRM_BOT_OCR_PAGES` | OCR page cap per file (default 25) |

`reranker_model` and `embedding_backend` are `config.yaml`-only — there is no
env override for them.

Four things worth knowing:

- Settings the middleware captures at startup — rate limit, body cap, CORS —
  need a restart to change. The API-key gate is resolved on every request, so
  toggling it (or a key generated at boot) takes effect immediately.
- The CLI (`ingest`, `query`, `eval`, `migrate`, `watch`) reads
  `data/config.yaml` and `FIRM_BOT_DATA_DIR`, but does not apply the other
  `FIRM_BOT_*` overrides — set those for the server, or put them in the file.
- The CLI rewrites `data/config.yaml` on every invocation, filling in defaults
  and dropping keys it does not know.
- Defaults: rate limit 10 RPS / 20 burst per IP, CORS fail-closed (no CORS
  headers emitted), 200 MB upload cap, 90-day audit retention, answer model
  `qwen2.5-coder:14b`, guard `qwen2.5-coder:7b`.

## Security

Authentication is **opt-in and off by default** — firm-bot is built to run on a
closed network or behind an authenticating reverse proxy. Turn the shared-secret
gate on in `data/config.yaml`:

```yaml
require_api_key: true
api_keys:
  - "your-long-random-string"
```

or with environment variables:

```
FIRM_BOT_REQUIRE_API_KEY=1
FIRM_BOT_API_KEYS=key-one,key-two
```

Clients then send one of:

```
Authorization: Bearer <key>
X-API-Key: <key>
```

`/healthz`, `/metrics` and the HTML UI (`/`) stay exempt so load balancers and
Prometheus can still scrape. Missing key → 401, wrong key → 403.

If you enable the gate without configuring keys, firm-bot generates a 256-bit
key on first boot, logs it once behind a `GENERATED_API_KEY` banner, and
persists it to `data/config.yaml`. The gate reads config on every request, so
that key is enforced immediately — no restart needed. For multi-worker
deployments (`uvicorn --workers N`) set `FIRM_BOT_API_KEYS` explicitly:
auto-generation would race between workers.

This is a single shared secret, not per-user identity — no rotation, expiry or
scopes. For login, sessions or OIDC, put `oauth2-proxy` (or similar) in front.
See [SECURITY.md](SECURITY.md) for the STRIDE threat model.

Controls that always apply:

- **Rate limiting** — per-IP token bucket, 10 RPS sustained / 20 burst, TTL
  eviction, thread-safe (`firm_bot/security/rate_limit.py`).
- **Request body size cap** — 413 before the body is read into memory.
- **CORS** — fail-closed; no CORS headers are emitted.
- **Log redaction** — bearer tokens, `api_key=`, `token=`, emails and
  `_KEY` / `_SECRET` / `_TOKEN` env values are stripped by a `logging.Filter`.
- **PII redaction at ingest** — SSN, EIN, email, phone, credit card
  (Luhn-validated), IBAN, IPv4 replaced with stable category tokens. Opt-in per
  firm via `redact_categories`.

## Query audit log

Every query is appended to a per-firm audit log at
`<data_dir>/firms/<slug>/audit-log.jsonl`. The log never contains the question
or answer text — only their SHA-256 first-16 hashes and character counts. It
records:

- timestamp, `request_id` (UUIDv7 when available, else UUID4), firm slug
- `question_hash`, `question_len_chars`, `answer_len_chars`
- `citation_count`, `guard_summary` (ok / warn / fail / skipped)
- `guard_issue_count`, `confidence`, `model`
- `retrieval_latency_ms`, `answer_latency_ms`, `total_latency_ms`
- `hit_count`, `reranker` (model name or `None`), `api_key_hash` (first-12)

Read it via:

```
GET /v1/firms/{slug}/audit-log
  ?since=<ISO timestamp>   optional lower bound (default: 90 days ago)
  ?until=<ISO timestamp>   optional upper bound (default: now)
  ?fmt=json|jsonl|csv|md   output format (default: json)
```

Retention is 90 days by default and pruned on read.

## Eval harness

`firm-bot eval <slug> --fixture eval/cases.json` runs a fixture of
`(question, expected_sources, expected_keywords)` and reports:

- `pass_rate` — share of cases with ≥50% source coverage **and** ≥50% keyword
  coverage **and** zero guard issues
- `avg_source_coverage`, `avg_keyword_coverage`, `avg_issues`

## Benchmarks

Numbers below are copied from the committed result files in this repo, not
from memory. Regenerate with the commands shown.

### Retrieval: structure-aware vs sliding window

`eval/compare_fixture.json` — **37 contracts, 59 questions** covering MSAs,
NDAs, employment agreements, audit letters, settlements, licensing, real
estate, partnerships, supply, insurance, marketing, DPAs and LOIs.

```bash
python eval/make_compare_corpus.py          # regenerate the corpus
python -m eval.compare --markdown           # rerun (2 columns)
```

| Method   | mean precision@k | mean keyword coverage | p50 retrieval | p95 retrieval |
|----------|------------------|-----------------------|---------------|---------------|
| `firm_bot` | **0.627**      | 0.605                 | 3.8 ms        | 6.0 ms        |
| `naive` (sliding window) | 0.610 | **0.619**      | 3.6 ms        | 4.1 ms        |

Source: `eval/results/compare-latest.json` / `.md`.

- **firm_bot wins precision** (+1.7 pp) — the structure-aware chunker puts the
  right clause in the top-k more often.
- **naive wins keyword coverage** (+1.4 pp) — a sliding window can accidentally
  keep related clauses together when firm-bot's section split fragments them.
- The cross-encoder reranker is **not** in these numbers. It is opt-in via
  `FIRM_BOT_BENCH_RERANK=1` and adds latency; the committed artifacts contain
  no rerank column.

### CUAD subset

A subset of [CUAD](https://github.com/TheAtticusProject/cuad) — the
industry-standard legal contract QA benchmark. The committed fixture reports
**10 contracts, 13 questions**.

```bash
python -m eval.build_cuad_benchmark --n-contracts 10 --out eval/cuad_fixture.json
python -m eval.build_cuad_corpus --n 10 --out eval/cuad_corpus
python -m eval.compare --fixture eval/cuad_fixture.json --corpus eval/cuad_corpus --markdown
```

| Method   | precision@k | keyword_cov | p50     | p95     |
|----------|-------------|-------------|---------|---------|
| `firm_bot` | **0.538** | 0.000       | 11.1 ms | 15.5 ms |
| `naive` (sliding) | 0.462 | 0.000  | 8.4 ms  | 9.3 ms  |

Source: `eval/compare_results.json` / `.md`.

The 7.6 pp precision@k lift comes from structure-aware chunking. Keyword
coverage is 0.000 for both because CUAD's `expected_keywords` are exact
substrings of contract text that neither chunker surfaces in the top-K hits.

### End-to-end faithfulness

Retrieval precision tells you whether the right chunks surfaced — not whether
the LLM used them. `eval/eval_e2e.py` runs retrieve → answer → guard.

```bash
python -m eval.eval_e2e --model qwen2.5-coder:7b --limit 10 --markdown
```

Latest run — 10 questions, `qwen2.5-coder:7b` for both answer and guard
(`eval/e2e_results.json`):

| Metric | Value |
|--------|-------|
| headline pass rate (correct + cited + clean) | 0.000 |
| avg keyword coverage in answer | 0.750 |
| avg guard issues per case | 1.00 |
| citation coverage | 1.000 |
| p50 / p95 answer latency | 1.37 s / 2.19 s |
| p50 / p95 guard latency | 3.62 s / 4.04 s |

Citation coverage is 100% — every answer carries a bracketed source marker.
The headline pass rate is 0% because the 7B judge over-flags (≥1 issue on every
case); treat the guard as advisory, not a gate.

### RAGAS-style metrics and load

- `python -m eval.ragas` — faithfulness, answer_relevancy, context_precision,
  context_recall, computed without the heavy `ragas` package.
- `python -m eval.load --total 200 --concurrency 16` — in-process concurrent
  load benchmark reporting p50/p95/p99, throughput and error rate.

## Supported formats

| Format  | How                                    | Notes                                            |
|---------|----------------------------------------|--------------------------------------------------|
| `.pdf`  | `pypdf` text + Tesseract OCR fallback  | OCR capped at 25 pages per file (`FIRM_BOT_OCR_PAGES`) |
| `.eml`  | stdlib `email` (RFC 822)               | Headers preserved in metadata                     |
| `.mbox` | stdlib `mailbox` (multi-message)       | One Document per message                          |
| `.docx` | `python-docx` (heading-aware)          | Heading 1 → new section                           |

## Project layout

```
firm_bot/
├── api/             FastAPI app (single module) + per-process embed cache
├── ingest/          PDF / EML / mbox / DOCX extractors
├── retrieve/        BM25 + dense + RRF fusion + optional cross-encoder
├── answer/          citation prompt, injection pre-pass, guard (LLM-as-judge)
├── security/        rate limit, body cap, CORS, log redaction, API-key gate
├── observability/   Prometheus metrics + structured JSON logs + request ids
├── store.py         per-firm storage (Chroma + BM25 + filesystem)
├── chunk.py         structure-aware legal/contract chunker
├── config.py        configuration dataclasses + loaders
├── audit_log.py     per-firm query audit log
├── cli.py           command-line entry point
└── ui/index.html    single-page chat (no build step)

eval/                benchmarks + faithfulness harness (run as modules)
examples/            bundled sample contracts for `firm-bot demo init`
tests/               pytest suite
Dockerfile           image for self-hosting
```

## Development

```bash
pip install -e ".[dev]"
pip install pre-commit mkdocs       # optional dev tooling

ruff check firm_bot eval tests           # lint
ruff format --check firm_bot eval tests  # format check
mypy firm_bot eval                       # type-check (strict, per pyproject)
pytest tests --cov=firm_bot              # test + coverage
mkdocs serve                             # docs at http://127.0.0.1:8000
pre-commit install                       # ruff + mypy on commit
```

Makefile targets: `make help`, `install`, `demo`, `demo-reset`, `dev` (serve
only), `test`, `test-cov`, `test-load`, `lint`, `fix`, `typecheck`, `docs`,
`docs-serve`, `docker`, `docker-down`, `docker-logs`, `docker-rebuild`,
`build`, `clean`, `all` (lint + typecheck + test), plus `bench-compare`,
`bench-compare-full`, `bench-e2e`, `bench-load` and `pdf`.

## CI and releases

CI (`.github/workflows/ci.yml`) runs on a self-hosted macOS ARM64 runner
(`agent3-mbp-firmbot-ci`) across the Python 3.11–3.14 interpreters present on
it: ruff check + format check, `mypy` strict, pytest with coverage, and an
sdist + wheel build checked with `twine`.

**Python 3.14 does not install yet.** `tokenizers` (via
`sentence-transformers`) ships no 3.14 wheel and its Rust build rejects
interpreters newer than PyO3's supported 3.13, so `pip install firm-bot` fails
on 3.14. The 3.14 leg runs as a non-blocking job so the breakage stays visible
without failing the run; the supported range is **3.11–3.13**.

The last run on that runner reported **82% coverage with 375 tests passing**
on Python 3.13. It has no Homebrew, so `tesseract` / `poppler` are absent and
the 77 OCR tests in `tests/test_pdf_pipeline.py` skip — a runner with poppler
installed will report higher. Artifact uploads are best-effort there because
the runner cannot reach the Actions artifact service.

A second workflow, `.github/workflows/docker-smoke.yml`, runs the compose
smoke leg on GitHub-hosted `ubuntu-latest`: `docker compose up -d` (firm-bot +
Ollama), then `GET /healthz` and `GET /v1/firms`. It probes for a working
`docker compose` plugin and a healthy daemon first, and skips the leg with an
explicit notice when either is missing. Despite the job name, it does not run
`firm-bot demo init` — the image does not ship `examples/sample_data`, so the
stack starts with an empty data dir.

Pushing a `v*` tag builds the distributions and creates a GitHub Release. The
PyPI publish job is wired for [Trusted Publishing](https://docs.pypi.org/trusted-publishers/)
(OIDC), but no publisher is configured yet — **firm-bot is not on PyPI**; the
release wheel on GitHub is the install path. Note that the current package
version is `0.1.0`, so a new tag produces a `0.1.0` wheel until the version is
bumped in `pyproject.toml` and `firm_bot/__init__.py`.

## Documentation

A MkDocs site ships in `docs/` and is published to GitHub Pages:

- [Getting started](docs/getting-started.md) — install + first query
- [Architecture](docs/architecture.md) — pipeline + storage layout
- [CLI](docs/cli.md) — every subcommand
- [HTTP API](docs/api.md) — programmatic access
- [Configuration](docs/configuration.md) — RootConfig + FirmConfig tunables
- [Deployment](docs/deployment.md) — Docker, multi-firm, hardening
- [Operations](docs/operations.md) — backup, restore, tuning
- [Benchmarks](docs/benchmarks.md) — retrieval + end-to-end numbers
- [Security](docs/security.md) — threat model + audit checklist
- [Contributing](docs/contributing.md) — dev setup, PR checklist

```bash
pip install mkdocs && mkdocs serve   # http://127.0.0.1:8000
```

## FAQ

**Why is my answer slow on the first query?**
The answer model (14B), the judge (7B) and the embedding model load on first
use. Retrieval itself is a few milliseconds; the answer step dominates and
scales with model size.

**Why isn't it citing a chunk I can see in the source?**
Either BM25 missed the term and the dense embedding ranked it below
`answer_k`, or the model summarised without attaching the marker.

**Can I use a different LLM?**
Yes — any Ollama model, per firm:
`firm-bot firm config <slug> --set-llm-model <name>`. For non-Ollama backends,
replace the `answer_with_ollama` / `verify_citations` HTTP calls in
`firm_bot/answer/guard.py`.

**Is it safe to expose to the internet?**
Not by default — the API-key gate is off unless you turn it on, and even then
it is a single shared secret with no per-user identity. Enable it, and put an
authenticating reverse proxy in front for anything beyond a trusted network
(see [Security](#security)).

**Does the guard ever block legitimate answers?**
Yes — the guard is a 7B model and it over-flags. Treat its output as advisory;
a human should still read the cited source.

## What ships today

- Citation-required answers with an LLM-as-judge guard
- Multi-tenant isolation (per-firm Chroma collection + BM25 index)
- Local-first: Ollama + local embeddings, no cloud calls
- Structure-aware chunker (Article / Section / Exhibit / recitals)
- Hybrid retrieval: BM25 + dense + RRF
- Cross-encoder reranker (opt-in via `reranker_model` in `data/config.yaml`)
- PII redaction at ingest (7 categories)
- Incremental indexing (SHA-256 file manifest)
- SSE streaming on `/query/stream`, bulk queries on `/query/bulk`
- Per-firm query audit log with hashed question/answer
- `fastembed` backend (opt-in via `embedding_backend` in `data/config.yaml`)
- RAGAS-style metrics, end-to-end and concurrent-load benchmarks
- Prometheus `/metrics` + structured JSON logs with request-id propagation
- Rate limiting, body-size cap, fail-closed CORS, log redaction
- Opt-in shared-secret API-key gate
- MkDocs site, pre-commit hooks (ruff + mypy), Makefile

**Not yet:** PyPI publishing, per-user authentication (only a shared-secret
gate), fine-tuning (RAG only — a LoRA path is on the roadmap for voice/style
customisation, not the default).

## Marketing kit

Launch artifacts live in [`marketing/MARKETING.md`](marketing/MARKETING.md) (Show HN, X thread,
Reddit, LinkedIn, Dev.to, posting cadence); `marketing/LAUNCH.md` holds the original
drafts. Visual identity is in
[`docs/marketing/DESIGN.md`](docs/marketing/DESIGN.md) — read it before
publishing anything new.

| File | Spec | Use |
|------|------|-----|
| `docs/assets/marketing/hero.png` | 1600×900 | README hero |
| `docs/assets/marketing/architecture.png` | 1600×1000 | pipeline explainer |
| `docs/assets/marketing/benchmark.png` | 1600×900 | CUAD precision@k chart |
| `docs/assets/marketing/comparison.png` | 1600×1000 | vs hosted alternatives |
| `docs/assets/marketing/why_local.png` | 1600×1000 | "your data, your box" |
| `docs/assets/marketing/real-demo-recording.mp4` | 14.7 s, 1280×720 | real UI capture |
| `docs/assets/marketing/demo.gif` | 8.6 s, 1200×720 | rendered walkthrough loop |
| `docs/assets/marketing/demo.mp4` | 8.6 s | same, H.264 |
| `docs/assets/marketing/demo-video.mp4` | 66 s, 1920×1080 | full demo video |
| `docs/assets/marketing/why-firm-bot.mp4` | 51 s, 1920×1080 | explainer + narration |
| `docs/assets/marketing/what-is-it.mp4` | 44 s, 1920×1080 | explainer + narration |
| `docs/assets/marketing/magic-sauce.mp4` | 55 s, 1920×1080 | explainer + narration |
| `docs/assets/social-preview.png` | 1280×640 | repo social preview |

The three explainers are narrated with macOS `say` using the **Samantha** voice
and prosody pauses, 30 fps, H.264 preset slow / crf 18. Regenerate them with
`scripts/marketing/render_explainers_v3.py`.

A static marketing site is deployed at
[firm-bot.vercel.app](https://firm-bot.vercel.app) — landing page, benchmark
table, an embedded chat demo with canned responses from a real firm-bot
session, and links to the repo. Source is `web/index.html` + `web/static/`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). The PR template is at
[.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md).

## License

MIT — see [LICENSE](LICENSE).
