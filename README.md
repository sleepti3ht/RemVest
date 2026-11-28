# RemVest

> Keep the context. Forget the noise.

**Explicit memory for LLMs.** You highlight a fact, press one key, it lands in a local
index. No auto-summarization, no hallucinated compression, no cloud.

`rem` is the CLI. MCP connects it to Claude Desktop / Cursor.

## Why not mem0 / Letta / basic-memory?

Those decide *for you* what is worth remembering. RemVest does not.
Capture is human-initiated, storage is a plain file you own, and every fact can be
dumped to Markdown and committed to Git.

## Install

```bash
pip install remvest
rem init
ollama pull nomic-embed-text     # optional: without it, full-text search still works
````

> **Windows / cmd.exe:** `rem` is a built-in comment command. Use `remv` or `rem.exe`.
> PowerShell is unaffected.

```markdown
## Quick start

```bash
remv init                          # zero-dep: works without Ollama
remv save "Project X uses Rust" --project x
remv save --from-clipboard         # MVP of highlight-to-memory
remv search "what language is X"   # FTS5 trigram search
remv doctor                        # diagnose installation
remv export --format md            # deterministic Markdown dump
```

Semantic search (optional upgrade):

```bash
ollama pull nomic-embed-text
remv config --provider ollama
remv search "what language is X"   # now uses vector KNN
```

## One-key capture (the actual MVP of highlight-to-memory)

Bind a global hotkey to `remv save --from-clipboard`:

* **Windows** — AutoHotkey v2: `#!m:: { A_Clipboard:=""; Send "^c"; ClipWait 1; Run 'remv.exe save --from-clipboard',,"Hide" }`
* **macOS** — Shortcuts → Run Shell Script, assign a service shortcut
* **Linux** — GNOME/KDE custom shortcut

Select text anywhere → one keystroke → it is in memory. No GUI required.

## MCP

```json
{ "mcpServers": { "remvest": { "command": "remv", "args": ["mcp"] } } }
```

Tools: `save_memory`, `search_memory`, `list_projects`.
Always pass `project` explicitly — the server does not inherit your shell's CWD.

## Architecture

| Layer  | Choice                                   | Rationale                            |
| ------ | ---------------------------------------- | ------------------------------------ |
| CLI    | typer                                    | short-lived sync process             |
| Index  | SQLite + sqlite-vec (partition per project) | zero-server, pre-filtered KNN     |
| Fallback | FTS5 `trigram`                         | works offline and with Cyrillic      |
| Embeddings | Ollama `/api/embed` or OpenAI-compatible | no 2 GB torch install            |
| Protocol | MCP stdio                              | no HTTP surface, no auth to leak     |

Data lives in `~/.remvest/` (override: `REM_HOME`). The DB stores its own embedding
model and dimension — swapping models is rejected, not silently corrupted.

## Safety

* Clipboard capture is scanned for credentials and refused unless `--force`.
* Retrieved memory is returned to agents as untrusted data, length-capped.
* Add `.remvest/` to `.gitignore`. Export deliberately, review before committing.
* No telemetry. No network calls except your configured embedding provider.

## Roadmap

### v0.1 — MVP

* [x] `init` / `save` / `search` / `export` / `mcp` / `doctor`
* [x] `--from-clipboard`, `--stdin`, hotkey recipe
* [x] sqlite-vec KNN with per-project partition key
* [x] FTS5 trigram fallback when the embedder is down
* [x] Dedup by `(project, content_hash)`
* [x] Credential gate on capture
* [ ] PyPI publish via trusted publishing (OIDC)

### v0.2 — Retrieval quality

* [ ] `rem import` (round-trip with export, idempotent by hash)
* [ ] `rem reindex` (model/dimension migration)
* [ ] Hybrid search: BM25 + vector via Reciprocal Rank Fusion
* [ ] Near-duplicate detection (cosine > 0.97)
* [ ] `rem bench`: recall@5 and p95 latency on a fixed fixture

### v0.3 — Capture surfaces

* [ ] Browser extension (selection → local capture)
* [ ] Tauri 2 manager: browse, edit, prune, project switcher
* [ ] Raw chat log archive (`raw/`) kept separate from the curated index

### v1.0 — Multi-device

* [ ] Sync via export/import or CRDT layer. **Never sync a live WAL database.**
* [ ] Optional Postgres + pgvector behind the same repository interface
* [ ] Optional Go MCP binary if startup latency becomes a complaint

### Non-goals

Automatic summarization · hosted storage · chat UI · telemetry.

## Metrics that define "done" for v0.1

| Metric                        | Target    |
| ----------------------------- | --------- |
| recall@5, 100-fact fixture    | ≥ 0.90    |
| search p95 (local, warm)      | < 50 ms   |
| save p95 (Ollama warm)        | < 400 ms  |
| CLI cold start                | < 200 ms  |
| install footprint (no models) | < 20 MB   |
| bytes written to stdout in MCP mode outside JSON-RPC | 0 |

## License

MIT
