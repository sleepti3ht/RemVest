<div align="center">

<img src="https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/logo.png" width="96" alt="Rem, memory spirit">

# RemVest

**Remnant Vestige** · your brain, not a context window

[![python](https://img.shields.io/badge/Python-3.12%2B-111827?style=flat&logo=python&logoColor=f6f7f9)](https://python.org)
[![sqlite-vec](https://img.shields.io/badge/sqlite--vec-0.1.9-374151?style=flat)](https://github.com/asg017/sqlite-vec)
[![tauri](https://img.shields.io/badge/Tauri-2-111827?style=flat&logo=tauri&logoColor=f6f7f9)](https://tauri.app)
[![status](https://img.shields.io/badge/status-active-000000?style=flat)](https://github.com/sleepti3ht/RemVest/releases)
[![license](https://img.shields.io/badge/license-MIT-6b7280?style=flat)](LICENSE)
[![PyPI](https://img.shields.io/pypi/v/remvest?color=111827&label=PyPI&logo=pypi&logoColor=f6f7f9)](https://pypi.org/project/remvest/)
[![publish](https://github.com/sleepti3ht/RemVest/actions/workflows/publish.yml/badge.svg)](https://github.com/sleepti3ht/RemVest/actions/workflows/publish.yml)

> Highlight what matters. **Rem** keeps it in a project-isolated brain and pulls only
> those curated facts into every prompt — across sessions, across noisy context, never
> across projects.

</div>

![RemVest: highlight a fact in one chat, Rem cites it in the next](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/hero.gif)

<p align="center"><i>Rem keeps what survived; everything else may fade.</i></p>

---

## Why RemVest?

Long chats degrade: models lose facts in the middle of noisy context ("lost in the
middle") and forget everything between sessions. Auto-summarization decides *for* you
what is worth remembering — and hallucinates while doing it.

RemVest keeps the human in the loop. You highlight a fact; it lands in the active
project's isolated brain; hybrid retrieval (FTS5 trigram + sqlite-vec KNN, fused by
Reciprocal Rank Fusion) injects only the top-K matching facts — with a visible
"pulled N curated facts" note on every reply.

The agent-memory category is crowded (Mem0, Zep, Letta; local-first: Basic Memory,
vstash). RemVest's bet is **human curation over auto-extraction**: the user decides
what deserves memory, so the model never hallucinates into the store. Chats become
disposable windows; the brain is what persists.

Compared to hosted memory layers: those are cloud services with accounts and egress.
RemVest is **local-first** — one SQLite WAL file on your disk, zero telemetry,
Markdown/JSON export, API keys never leave the daemon process. SQLite is the source of truth (facts and transcripts); Markdown/JSON are portable exports, not a live session store.

---

## Quick Start

```bash
pip install remvest
remv doctor        # sqlite-vec, FTS5 trigram, provider connectivity
remv save "RemVest fuses FTS5 and vector KNN via RRF, k=60" --project demo
remv search "which retrieval fusion?" --project demo
```

Semantic search is opt-in: default provider `none` = FTS5 only, zero dependencies.
Enable embeddings with `remv config --provider ollama` (local) or `openai` (any
OpenAI-compatible endpoint; key via `REM_API_KEY` env, never written to config).

**Desktop (Windows):** installer attached to
[GitHub Releases](https://github.com/sleepti3ht/RemVest/releases) — Tauri 2 shell with a
bundled Python sidecar, ~35 MB installed, no Python required on the target machine.

---

## CLI commands

| Command | Action |
|---|---|
| `remv save <text> --project P [--tags t1,t2]` | Curate a fact (credential-gated) |
| `remv search <query> --project P` | Hybrid RRF retrieval, mode badge per hit |
| `remv export --format md\|json` | Portable brain dump, git-diff friendly |
| `remv import <file.md>` | Re-import exported Markdown |
| `remv reindex` | Re-embed after an embedding-model change |
| `remv bench [--json]` | recall@5 + latency percentiles on an isolated fixture |
| `remv doctor` | Layered health check: storage → provider → FTS |
| `remv config --provider … --model …` | Atomic config writer, shared with the GUI |

---

## Features

### Highlight-to-Memory

Select text in any reply → a floating pill appears → the fact lands in the active
project's brain with a capture animation and an undo toast.

![Highlight to memory](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-highlight.png)

### Brain injection, visibly

Every assistant reply carries an inject-note: *pulled N curated facts via hybrid
search — not the raw chat history*. The context chip reports **cites in the latest
reply**, deliberately distinct from brain size, so the metric never lies.
Tokens stream live; Stop cancels cooperatively; with provider `none` the client
degrades to an honest retrieval preview instead of pretending to chat.

![Injection note and cites chip](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-inject.png)

### Isolated project brains

Each project owns an isolated brain: its facts and its conversations. Retrieval never
crosses project boundaries — the vector index is partitioned by project (KNN is
pre-filtered, never post-filtered) and full-text search is project-scoped.
Create and delete projects from the sidebar; deletion cascades facts, vectors,
sessions and messages in a single transaction, behind a two-step confirm.

![Project delete confirm](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-projects.png)

### Hybrid retrieval

Exact terms survive via FTS5 trigram; meaning survives via vector KNN; Reciprocal
Rank Fusion (k=60) merges the two ranked lists. Synonym queries that full-text cannot
see still return the right fact, with a `hybrid` mode badge per hit.

![Hybrid search badges](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-search.png)

### Cross-session recall

A fact saved in one conversation answers a question in a brand-new chat: the brain,
not the transcript, is the source of truth.

![Cross-session recall](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-cross-session.png)

### Two light themes, one motion language

Paper (default) and Solarized light, switched from the topbar and persisted in
config. A subtle ferrofluid morph animates streaming and empty states — the brand
mark itself, in motion.

### Local-first security

- Credential patterns are refused at save time unless explicitly forced.
- Retrieved memory is returned to agents as **untrusted data**, never instructions.
- API keys live only in the daemon environment; `config.get` exposes `api_key_set`.
- Schema migrations run under `BEGIN IMMEDIATE`; v1 databases upgrade atomically.
- The agent-facing MCP surface is non-destructive: save/search/list only. Destructive
  ops exist solely in the human UI (two-step confirm); the daemon RPC is internal to
  the shell, not agent-facing.

---

## Design notes

**Resident daemon, not spawn-per-call.** One long-lived Python process speaks NDJSON
JSON-RPC over stdio. Measured GUI round-trip: **2.2–2.7 ms** (spawn-per-call in earlier
prototypes: 300–800 ms). stdout is protocol-only; logs go to stderr, drained by a
dedicated Rust task to avoid pipe deadlocks.

**Thin Rust shell.** Window, IPC routing, process lifecycle. Caps: 64 in-flight
requests, 1 MiB protocol line, 30 s timeout. Graceful shutdown: EOF → 2 s grace →
process-tree kill → reap. Verified orphan-free after window close.

**Write-lock discipline.** Every mutating path opens `BEGIN IMMEDIATE` before any
read snapshot, so concurrent CLI/MCP/daemon writers serialize instead of hitting
`SQLITE_BUSY_SNAPSHOT` upgrades that busy handlers do not retry. Embedding network
calls happen *outside* the write transaction: a slow or rate-limited provider never
holds the write lock.

**Partition integrity on move.** Moving a fact between projects repartitions its
vector in the same transaction (blob copy, no re-embed); content edits re-embed
before the transaction. `memory.project` and `memory_vec.project` cannot drift.

**Streaming writes use their own connection.** sqlite3 connections are not
thread-safe; the chat worker persists the final message through a short-lived
connection (WAL + busy_timeout arbitrates with the main loop).

**Optimistic UI with rollback.** Mutations render immediately and roll back on RPC
error; deletes offer undo by re-save (hard-delete semantics, new ids — disclosed).

**Zero-dependency first run.** FTS5 trigram works with no model installed; embeddings
are an upgrade, and a dead embed provider degrades search to FTS instead of crashing.

---

## Architecture

```mermaid
flowchart LR
    classDef ink fill:#111827,stroke:#111827,color:#f6f7f9,stroke-width:1px
    classDef paper fill:#f6f7f9,stroke:#111827,color:#111827,stroke-width:1px
    classDef graphite fill:#e8eaee,stroke:#6b7280,color:#374151,stroke-width:1px
    classDef mark fill:#000000,stroke:#000000,color:#f6f7f9,stroke-width:2px

    UI[WebView<br>vanilla JS chat + brain]:::paper
    RS[Tauri shell - Rust<br>pending-map, caps, lifecycle]:::graphite
    DM[remvest-daemon - Python<br>resident, stream workers]:::mark
    DB[(SQLite WAL<br>memory + vec + FTS5<br>sessions / messages)]:::ink
    PR[Ollama / OpenAI-compatible<br>keys stay in daemon env]:::graphite
    CLI[remv CLI]:::paper
    MCP[remvest-mcp<br>external agents]:::graphite

    UI -->|invoke / events| RS
    RS -->|NDJSON JSON-RPC stdio| DM
    DM --> DB
    DM -->|httpx| PR
    CLI --> DB
    MCP --> DB
```

**Thread model:** the main loop owns the store connection; chat workers own theirs;
a single lock serializes protocol writes; one active stream per daemon (backpressure).

---

## Configuration

`~/.remvest/config.toml` (written atomically by CLI and GUI alike):

```toml
provider = "ollama"          # none | ollama | openai
model = "nomic-embed-text"   # embedding model; change requires `remv reindex`
dim = 768
base_url = "http://127.0.0.1:11434"
api_key_env = "REM_API_KEY"  # name of the env var; the key itself is never stored
chat_model = "qwen2.5-coder:3b"
temperature = 0.7
top_k = 4
inject = true
theme = "paper"              # paper | solarized
```

Environment overrides: `REM_HOME` (data dir), `REM_PROVIDER`, `REM_EMBED_MODEL`.
Precedence: defaults < config.toml < environment.

---

## Benchmarks

`remv bench` on an isolated temp DB with a seeded lexical/synonym fixture — synonyms
are invisible to trigram FTS, and that gap is exactly what hybrid closes:

| Mode | recall@5 | search p95 |
|---|---|---|
| FTS5 only | 0.850 | 0.2 ms |
| Vector only | 1.000 | 3.6 ms |
| **Hybrid (RRF k=60)** | **1.000** | **11.1 ms** |

Embedding p95 ≈ 230 ms (local Ollama network, outside the search spec).
GUI IPC round-trip: 2.2–2.7 ms. Reproduce with `remv bench --json`.

![remv bench output](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/bench.png)

---

## Gallery

| Shot | Preview |
|---|---|
| **Solarized light theme** | ![Solarized](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-solarized.png) |
| **Settings, provider segment** | ![Settings](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-settings.png) |
| **Export preview, Markdown scope** | ![Export](https://raw.githubusercontent.com/sleepti3ht/RemVest/main/docs/media/shot-export.png) |

---

## Honest Limitations

RemVest is an exploration of explicit, human-curated memory — not a drop-in
replacement for hosted memory platforms or a multi-user service.

- **Single-user, single-machine.** Sync is deliberate export/import; no cloud, no CRDT.
- **Fact conflicts are yours to curate.** Injection carries dates and a
  newer-supersedes-older rule, but contradictory facts still need a human edit/delete.
- **Top-K cap by design.** Only the best-matching facts enter the prompt; a fact that
  does not match the query will not be injected, however important it feels.
- **Benchmark scope.** recall@5 is measured on an isolated seeded fixture that
  isolates the retrieval layer; end-to-end eval (LongMemEval/LoCoMo) is roadmap, not
  a SOTA claim.
- **Desktop is Windows-first.** macOS/Linux builds untested; CLI/MCP are cross-platform.
- **No project rename yet**; delete + recreate is the current path.

---

## Roadmap

- [x] v0.1 — CLI, MCP server, FTS5 fallback, credential gate, PyPI (OIDC)
- [x] v0.2 — import/reindex, near-duplicate detection, hybrid RRF, `remv bench`
- [x] v0.3 — resident daemon, schema v2, Tauri desktop, streaming chat, light themes
- [x] v0.3.1 — project delete with cascade, PyPI long description
- [x] v0.3.2 — partition/transaction hardening, demo media, refreshed PyPI description
- [x] v0.3.3 — remvest-mcp console script packaged, credential gate on MCP writes, smoke pins three-tool no-delete surface
- [ ] v0.4 — fact-conflict UX (supersede/replace), JSON import, `remv re-embed`
- [ ] v0.4 — system tray + global capture hotkey, end-to-end memory eval
- [ ] v0.5 — macOS/Linux desktop builds, code-signed Windows installer

---

## Contributing

```bash
git clone https://github.com/sleepti3ht/RemVest.git
cd RemVest
python -m venv .venv; .\.venv\Scripts\Activate.ps1   # Windows PowerShell
pip install -e ".[dev]"
pre-commit install
python scripts/smoke_daemon.py     # daemon contract + migration regression
cd src-tauri; cargo tauri dev      # desktop; Ctrl+F5 after frontend edits
```

- Conventional Commits (`feat(daemon): …`, `fix(gui): …`)
- `ruff` + `ruff-format` enforced by pre-commit
- Daemon behaviour changes require a matching assertion in `scripts/smoke_daemon.py`
- Dev resolves the daemon via `REMVEST_DAEMON` → bundled resources → PATH; releases
  bundle a PyInstaller onedir sidecar, so rebuild `dist/` after daemon changes

---

## License

MIT
