"""Markdown importer for remv import. Round-trip with export."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PROJECT_RE = re.compile(r"^##\s+(.+)$", re.MULTILINE)
ENTRY_HEADER_RE = re.compile(
    r"^###\s+#\d+\s+\|\s+(\S+)(?:\s+\|\s*(.+))?$", re.MULTILINE
)
CODE_BLOCK_RE = re.compile(r"```text\r?\n(.*?)\r?\n```", re.DOTALL)


@dataclass
class ImportedEntry:
    project: str
    content: str
    tags: str
    source: str = "import"


def parse_markdown(
    text: str,
    default_project: str | None = None,
    override_project: str | None = None,
) -> Iterator[ImportedEntry]:
    """Parse RemVest markdown export. Robust to manual edits and CRLF."""
    # Normalize line endings
    text = text.replace("\r\n", "\n")

    # Split by project headers (## project-name)
    parts = PROJECT_RE.split(text)
    # parts[0] = preamble (before first ##)
    # parts[1], parts[2], ... = alternating (project_name, block_content)

    for i in range(1, len(parts), 2):
        # If override_project is set, use it; otherwise use project from file
        project = override_project or parts[i].strip()
        block = parts[i + 1] if i + 1 < len(parts) else ""

        # Find all entry headers in this block
        for header_match in ENTRY_HEADER_RE.finditer(block):
            # Extract tags from header (group 2)
            tags = (header_match.group(2) or "").strip()

            # Find the next code block after this header
            start_pos = header_match.end()
            remaining = block[start_pos:]
            code_match = CODE_BLOCK_RE.search(remaining)

            if not code_match:
                continue

            content = code_match.group(1).strip()
            if not content:
                continue

            yield ImportedEntry(
                project=project,
                content=content,
                tags=tags,
            )


def import_file(
    path: Path,
    default_project: str | None = None,
    override_project: str | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    """Import entries from markdown file. Returns stats."""
    text = path.read_text(encoding="utf-8")
    return _import_entries(
        parse_markdown(text, default_project, override_project),
        dry_run,
        force,
    )


def import_stdin(
    default_project: str | None = None,
    override_project: str | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> dict:
    """Import entries from stdin."""
    text = sys.stdin.read()
    return _import_entries(
        parse_markdown(text, default_project, override_project),
        dry_run,
        force,
    )


def _import_entries(
    entries: Iterator[ImportedEntry],
    dry_run: bool,
    force: bool,
) -> dict:
    """Core import logic. Returns {imported, skipped, errors}."""
    from . import config, db

    s = config.load()
    imported = 0
    skipped = 0
    errors = 0

    if dry_run:
        for entry in entries:
            print(f"[dry-run] would import: [{entry.project}] {entry.content[:60]}...")
            imported += 1
        return {"imported": imported, "skipped": skipped, "errors": errors}

    with db.open_store(s.db_path, s.model, s.dim) as store:
        for entry in entries:
            try:
                _, created = db.save(
                    store,
                    entry.content,
                    entry.project,
                    entry.tags,
                    entry.source,
                    vec=None,
                )
                if created:
                    imported += 1
                else:
                    skipped += 1
            except db.StoreError as e:
                errors += 1
                print(f"[error] failed to import: {e}", file=sys.stderr)

    return {"imported": imported, "skipped": skipped, "errors": errors}
