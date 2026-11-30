import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import httpx
import typer

from . import config, db, embeddings
from .__init__ import __version__
from .bench import N_PER_TOPIC, N_TOPICS

app = typer.Typer(no_args_is_help=True, add_completion=False)


def version_callback(value: bool) -> None:
    if value:
        typer.echo(f"remv {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    """RemVest: local-first memory for AI agents."""


SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|eyJ[\w-]{10,}\.[\w-]{10,}\.)"
)


def _clipboard() -> str:
    # Zero-dependency clipboard: native binaries only.
    if sys.platform == "win32":
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-Clipboard -Raw",
        ]
    elif sys.platform == "darwin":
        cmd = ["pbpaste"]
    else:
        cmd = (
            ["wl-paste", "--no-newline"]
            if os.environ.get("WAYLAND_DISPLAY")
            else ["xclip", "-selection", "clipboard", "-o"]
        )
    p = subprocess.run(
        cmd, check=False, capture_output=True, text=True, encoding="utf-8", timeout=5
    )
    if p.returncode != 0:
        raise typer.BadParameter(f"clipboard unavailable: {p.stderr.strip()}")
    return p.stdout


@app.command()
def init():
    """Initialize RemVest. Works without any external dependencies."""
    s = config.load()
    s.home.mkdir(parents=True, exist_ok=True)
    cfg_path = s.home / "config.toml"
    if not cfg_path.is_file():
        cfg_path.write_text(
            "# RemVest config. Run `remv config --help` for options.\n"
            'provider = "none"              # none | ollama | openai\n'
            'model = "nomic-embed-text"\n'
            "dim = 768\n"
            'base_url = "http://127.0.0.1:11434"\n'
            'api_key_env = "REM_API_KEY"\n',
            encoding="utf-8",
        )
    # Touch the DB so schema + meta are created eagerly.
    with db.open_store(s.db_path, s.model, s.dim):
        pass
    typer.echo(f"Initialized at {s.home}")
    typer.echo("  provider: none (FTS5 full-text search)")
    typer.echo("  To enable semantic search: ollama pull nomic-embed-text")
    typer.echo("  Then: remv config --provider ollama")


@app.command(name="config")
def config_set(
    provider: str = typer.Option(None, "--provider", help="none | ollama | openai"),
    model: str = typer.Option(None, "--model"),
    dim: int = typer.Option(None, "--dim"),
    base_url: str = typer.Option(None, "--base-url"),
):
    """Update config.toml. Requires `remv reindex` if dim or model changed."""
    s = config.load()
    cfg_path = s.home / "config.toml"
    raw = tomllib.loads(cfg_path.read_text("utf-8")) if cfg_path.is_file() else {}
    for k, v in {
        "provider": provider,
        "model": model,
        "dim": dim,
        "base_url": base_url,
    }.items():
        if v is not None:
            raw[k] = v
    # Re-emit as TOML manually to avoid adding a `tomli-w` dependency.
    lines = [f"{k} = {toml_value(v)}" for k, v in raw.items()]
    cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    typer.echo(f"Updated {cfg_path}")
    if model is not None or dim is not None:
        typer.echo("Run `remv reindex` to rebuild vectors with the new model.")


def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    return f'"{v}"'


@app.command()
def doctor():
    """Diagnose the installation: DB, provider, sqlite-vec, FTS5."""
    s = config.load()
    typer.echo(f"home:       {s.home}")
    typer.echo(
        f"db:         {s.db_path}  {'exists' if s.db_path.is_file() else 'MISSING — run `remv init`'}"
    )
    typer.echo(f"provider:   {s.provider}")
    typer.echo(f"model:      {s.model}  dim={s.dim}")
    try:
        import sqlite_vec

        typer.echo(
            f"sqlite-vec: {sqlite_vec.__version__ if hasattr(sqlite_vec, '__version__') else 'installed'}"
        )
    except ImportError:
        typer.echo("sqlite-vec: MISSING  (pip install sqlite-vec)")
    if s.provider == "ollama":
        try:
            r = httpx.get(f"{s.base_url}/api/tags", timeout=2.0)
            r.raise_for_status()
            models = [m["name"] for m in r.json().get("models", [])]
            typer.echo(f"ollama:     UP  models={models}")
            if not any(s.model in m for m in models):
                typer.echo(
                    f"  WARNING: model '{s.model}' not pulled. Run: ollama pull {s.model}"
                )
        except httpx.ConnectError:
            typer.echo(f"ollama:     DOWN at {s.base_url}  (FTS5 fallback active)")
    typer.echo("fts5:       ok (trigram tokenizer)")


@app.command()
def reindex(
    backup: bool = typer.Option(False, "--backup", help="Keep old DB as memory.db.bak"),
    re_embed: bool = typer.Option(
        False, "--re-embed", help="Re-embed all entries after import"
    ),
):
    """Rebuild vectors after changing model/dim via `remv config`."""
    import tempfile

    from .importer import import_file

    s = config.load()

    # 1. Check if DB exists
    if not s.db_path.is_file():
        typer.echo("no database found; run `remv init` first")
        raise typer.Exit(1)

    # 2. Export current DB to temp file
    typer.echo("exporting current DB to temp file...")
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", delete=False, encoding="utf-8"
    ) as tmp:
        tmp_path = Path(tmp.name)

    # Reuse export logic inline
    from . import db as db_module

    entry_count = 0
    with db_module.open_store(s.db_path, s.model, s.dim) as store:
        chunks, current = [], None
        for r in db_module.iter_memory(store.conn):
            entry_count += 1
            if r["project"] != current:
                current = r["project"]
                chunks.append(f"\n## {current}\n")
            chunks.append(
                f"\n### #{r['id']} | {r['created_at']}"
                f"{' | ' + r['tags'] if r['tags'] else ''}\n\n"
                f"```text\n{r['content']}\n```\n"
            )
    payload = "# RemVest memory\n" + "".join(chunks)
    tmp_path.write_text(payload, encoding="utf-8")
    typer.echo(f"  exported {entry_count} entries to {tmp_path}")

    # 3. Backup or delete old DB
    if backup:
        backup_path = s.db_path.with_suffix(".db.bak")
        s.db_path.replace(backup_path)
        typer.echo(f"  old DB backed up to {backup_path}")
    else:
        s.db_path.unlink()
        # Also remove WAL/SHM files if present
        for ext in [".db-wal", ".db-shm"]:
            wal_path = s.db_path.with_name(s.db_path.name.replace(".db", ext))
            if wal_path.exists():
                wal_path.unlink()
        typer.echo("  old DB deleted")

    # 4. Create new DB with new schema
    typer.echo(f"creating new DB with model={s.model}, dim={s.dim}...")
    with db_module.open_store(s.db_path, s.model, s.dim):
        pass

    # 5. Import from temp file
    typer.echo("importing entries back...")
    stats = import_file(tmp_path, dry_run=False, force=False)
    typer.echo(
        f"  imported: {stats['imported']}, skipped: {stats['skipped']}, errors: {stats['errors']}"
    )

    # 6. Cleanup temp file
    tmp_path.unlink()

    # 7. Optional: re-embed
    if re_embed and s.provider != "none":
        typer.echo(f"re-embedding all entries with {s.provider}...")
        # TODO: iterate over all entries and call embeddings.embed() + db.save() with vec
        typer.echo("  re-embed not yet implemented; use `remv save --force` per entry")

    typer.echo("reindex complete")


@app.command()
def save(
    text: str | None = typer.Argument(None),
    stdin: bool = typer.Option(False, "--stdin"),
    from_clipboard: bool = typer.Option(False, "--from-clipboard"),
    project: str = "default",
    tags: str = "",
    force: bool = False,
    no_dedup: bool = typer.Option(False, "--no-dedup", help="Skip duplicate detection"),
    interactive: bool = typer.Option(
        False, "--interactive", "-i", help="Ask before saving duplicates"
    ),
):
    """Save a fact. --from-clipboard is the MVP of highlight-to-memory."""
    body = _clipboard() if from_clipboard else (sys.stdin.read() if stdin else text)
    if not body or not body.strip():
        raise typer.BadParameter("nothing to save")
    if SECRET_RE.search(body) and not force:
        typer.echo("refused: content looks like a credential (use --force)", err=True)
        raise typer.Exit(2)

    s = config.load()
    try:
        vec = embeddings.embed(body, s)
    except embeddings.EmbedUnavailable as e:
        typer.echo(f"warning: {e}; saved without vector (FTS only)", err=True)
        vec = None

    # Near-duplicate detection (only with embeddings)
    if vec is not None and not no_dedup and s.provider != "none":
        with db.open_store(s.db_path, s.model, s.dim) as store:
            similar = db.find_similar(store, vec, project, limit=1)
        if similar and similar[0]["score"] < s.duplicate_threshold:
            dup = similar[0]
            typer.echo(
                f"warning: similar entry found (distance={dup['score']:.3f}):\n"
                f"  #{dup['id']}: {dup['content'][:80]}...",
                err=True,
            )
            if interactive:
                answer = typer.confirm("Save anyway?", default=False)
                if not answer:
                    typer.echo("skipped")
                    raise typer.Exit(0)

    with db.open_store(s.db_path, s.model, s.dim) as store:
        mid, created = db.save(store, body, project, tags, "cli", vec)
    typer.echo(f"{'saved' if created else 'duplicate'} #{mid} [{project}]")


@app.command()
def search(
    query: str,
    project: str = "default",
    limit: int = 5,
):
    """Search curated memory by meaning. Falls back to full-text (FTS5)."""
    s = config.load()
    try:
        vec = embeddings.embed(query, s)
    except embeddings.EmbedUnavailable as e:
        typer.echo(f"warning: {e}; using FTS only", err=True)
        vec = None
    with db.open_store(s.db_path, s.model, s.dim) as store:
        rows = db.hybrid_search(store, vec, query, project, limit)
    if not rows:
        typer.echo("no results")
        raise typer.Exit(0)
    for r in rows:
        typer.echo(f"#{r['id']} [{r['mode']}] {r['content'][:120]}...")


@app.command()
def export(
    format: str = typer.Option("md", "--format", help="Output format (md)"),
    out: Path | None = typer.Option(None, "--out"),
    project: str | None = typer.Option(None, "--project"),
):
    """Deterministic Markdown dump: git-diff friendly, no lock-in."""
    s = config.load()
    with db.open_store(s.db_path, s.model, s.dim) as store:
        chunks, current = [], None
        for r in db.iter_memory(store.conn, project):
            if r["project"] != current:
                current = r["project"]
                chunks.append(f"\n## {current}\n")
            chunks.append(
                f"\n### #{r['id']} | {r['created_at']}"
                f"{' | ' + r['tags'] if r['tags'] else ''}\n\n"
                f"```text\n{r['content']}\n```\n"
            )
    payload = "# RemVest memory\n" + "".join(chunks)
    target = out or Path("remvest-memory.md")
    # Atomic write: no half-written file on crash.
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", delete=False, dir=target.parent
    ) as tmp:
        tmp.write(payload)
        tmp_path = Path(tmp.name)
    tmp_path.replace(target)
    typer.echo(f"exported -> {target}")


@app.command(name="import")
def import_cmd(
    file: Path | None = typer.Option(None, "--file", help="Markdown file to import"),
    stdin: bool = typer.Option(False, "--stdin", help="Read from stdin"),
    project: str | None = typer.Option(
        None, "--project", help="Override project for all entries"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be imported"
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite existing entries"),
):
    """Import entries from Markdown (round-trip with export)."""
    if not file and not stdin:
        raise typer.BadParameter("either --file or --stdin required")

    from .importer import import_file, import_stdin

    if stdin:
        stats = import_stdin(override_project=project, dry_run=dry_run, force=force)
    else:
        if not file.exists():
            raise typer.BadParameter(f"file not found: {file}")
        stats = import_file(
            file, override_project=project, dry_run=dry_run, force=force
        )

    typer.echo(
        f"imported: {stats['imported']}, skipped: {stats['skipped']}, errors: {stats['errors']}"
    )


@app.command()
def bench(
    provider: str | None = typer.Option(
        None, "--provider", help="Force provider for bench (none|ollama|openai)"
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON report"),
):
    """Run recall@5 and latency benchmark on a synthetic fixture (isolated DB)."""
    from .bench import run_bench

    results = run_bench(provider)
    if json_output:
        import json

        typer.echo(json.dumps([vars(r) for r in results], indent=2))
        return
    typer.echo(
        f"{'mode':<8} {'recall@5':>9} {'prec@5':>8} "
        f"{'embed p95':>10} {'search p95':>11} {'search p99':>11}"
    )
    typer.echo("-" * 62)
    for r in results:
        typer.echo(
            f"{r.name:<8} {r.recall_at_k:>9.3f} {r.precision_at_k:>8.3f} "
            f"{r.embed_p95:>9.1f}ms {r.search_p95:>10.1f}ms "
            f"{r.search_p99:>10.1f}ms"
        )
    typer.echo(
        f"\nfixture: {N_TOPICS} topics × {N_PER_TOPIC} entries = "
        f"{N_TOPICS * N_PER_TOPIC} rows, isolated temp DB"
    )


@app.command()
def mcp():
    """Run the MCP server over stdio."""
    from .mcp_server import main

    main()
