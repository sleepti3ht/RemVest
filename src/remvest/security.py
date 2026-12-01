"""Shared credential gate for CLI and daemon (no typer dependency)."""

import re

SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{30,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|eyJ[\w-]{10,}\.[\w-]{10,}\.)"
)


def looks_like_secret(text: str) -> bool:
    return bool(SECRET_RE.search(text))
