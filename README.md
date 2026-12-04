# RemVest

**Your brain, not a context window.** Local-first memory for LLMs: you highlight what
matters, RemVest stores it as curated facts, and only those facts get injected into
model prompts — via hybrid retrieval, not raw chat history.

[![PyPI](https://img.shields.io/pypi/v/remvest.svg)](https://pypi.org/project/remvest/)
[![CI](https://github.com/sleepti3ht/remvest/actions/workflows/publish.yml/badge.svg)](https://github.com/sleepti3ht/remvest/actions)

## Why

Long chats degrade: models lose facts in the middle of noisy context ("lost in the
middle") and forget everything across sessions. Auto-summarization decides *for* you
what is worth remembering — and hallucinates. RemVest keeps the human in the loop:

- **Highlight-to-Memory** — select text in any reply, save it as a curated fact.
- **Brain injection** — each prompt receives only the top-K matching facts, with a
  visible "pulled N curated facts" note.
- **Hybrid retrieval** — sqlite-vec KNN + FTS5 trigram fused by Reciprocal Rank Fusion.
- **Local-first** — one SQLite file on your disk. No telemetry, no cloud lock-in,
  Markdown/JSON export.

## Components

| Component | Entry point | Purpose |
|---|---|---|
| CLI | `remv` | save / search / export / import / reindex / bench / doctor / config |
| MCP server | `remvest-mcp` | memory tools for Claude Desktop, Cursor, any MCP client |
| Resident daemon | `remvest-daemon` | NDJSON JSON-RPC over stdio; powers the desktop GUI |
| Desktop app | RemVest (Tauri 2) | chat client with the Memory Brain panel |

## Architecture

```
WebView (vanilla JS)
   | invoke / events            <- only boundary; no network in webview
Tauri shell (Rust)
   | NDJSON over stdin/stdout   <- pending-map correlation, caps, graceful shutdown
remvest-daemon (Python)
   | SQLite WAL (~/.remvest/memory.db)
   |   memory + memory_vec (sqlite-vec, partition key = project)
   |   memory_fts (FTS5 trigram) + sessions/messages (schema v2)
   | httpx -> Ollama / OpenAI-compatible (keys stay in daemon env)
```

## Install

```bash
pip install remvest
remv doctor          # checks sqlite-vec, FTS5, provider connectivity
```

Semantic search is opt-in: default provider is `none` (FTS5 only, zero dependencies).
Enable embeddings with `remv config --provider ollama` (local) or `openai`
(any OpenAI-compatible endpoint; key via `REM_API_KEY` env).

Desktop (Windows): installer attached to GitHub Releases (v0.3.0+), or build from
source — see `src-tauri/`.

## Quickstart

```bash
remv save "RemVest uses sqlite-vec 0.1.9 for partitioned KNN" --project demo
remv search "which vector engine?" --project demo
remv bench           # recall@5 + latency percentiles on an isolated fixture
remv export --format md
```

MCP client config (Claude Desktop example):

```json
{ "mcpServers": { "remvest": { "command": "remvest-mcp" } } }
```

## Benchmarks (v0.2 fixture, local Ollama)

| Mode | recall@5 | search p95 |
|---|---|---|
| FTS5 only | 0.850 | 0.2 ms |
| Vector only | 1.000 | 3.6 ms |
| Hybrid (RRF k=60) | 1.000 | 11.1 ms |

Embedding p95 ~230 ms (network to local Ollama, outside search spec).
GUI IPC round-trip: 2.2-2.7 ms (resident daemon, not spawn-per-call).
Reproduce: `remv bench --json`.

## Security

- Credential gate: clipboard/saved content matching secret patterns is refused
  unless explicitly forced.
- Retrieved memory is returned to agents as **untrusted data**, never instructions.
- API keys never enter the webview; `config.get` exposes only `api_key_set`.
- Schema migrations run under `BEGIN IMMEDIATE`; v1 databases upgrade atomically.

## Roadmap (v0.4)

Fact-conflict UX (supersede/replace prompts), JSON import, `remv re-embed`,
system tray + global capture hotkey, near-duplicate detection in MCP.

## License

MIT
