import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import typer

from . import config, db, embeddings

app = typer.Typer(no_args_is_help=True, add_completion=False)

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
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=5)
    if p.returncode != 0:
        raise typer.BadParameter(f"clipboard unavailable: {p.stderr.strip()}")
    return p.stdout


@app.command()
def save(
    text: str = typer.Argument(None),
    stdin: bool = typer.Option(False, "--stdin"),
    from_clipboard: bool = typer.Option(False, "--from-clipboard"),
    project: str = "default",
    tags: str = "",
    force: bool = False,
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
    with db.open_store(s.db_path, s.model, s.dim) as store:
        mid, created = db.save(store, body, project, tags, "cli", vec)
    typer.echo(f"{'saved' if created else 'duplicate'} #{mid} [{project}]")


@app.command()
def export(
    fmt: str = typer.Option("md", "--format"),
    out: Path = typer.Option(None, "--out"),
    project: str = None,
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
                f"\n### #{r['id']} · {r['created_at']}"
                f"{' · ' + r['tags'] if r['tags'] else ''}\n\n"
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


@app.command()
def mcp():
    """Run the MCP server over stdio."""
    from .mcp_server import main

    main()
