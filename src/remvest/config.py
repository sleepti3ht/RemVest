from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULTS = {
    "provider": "none",
    "model": "nomic-embed-text",
    "dim": 768,
    "base_url": "http://127.0.0.1:11434",
    "api_key_env": "REM_API_KEY",
    "duplicate_threshold": 0.5,
}


@dataclass(frozen=True)
class Settings:
    home: Path
    db_path: Path
    provider: str
    model: str
    dim: int
    base_url: str
    api_key_env: str
    duplicate_threshold: float


def load(db_override: str | None = None) -> Settings:
    # Single source of truth for CLI and MCP. Never depends on CWD.
    home = Path(os.environ.get("REM_HOME", Path.home() / ".remvest")).expanduser()
    raw = dict(DEFAULTS)
    cfg = home / "config.toml"
    if cfg.is_file():
        raw.update(tomllib.loads(cfg.read_text("utf-8")))
    raw["provider"] = os.environ.get("REM_PROVIDER", raw["provider"])
    raw["model"] = os.environ.get("REM_EMBED_MODEL", raw["model"])
    db_path = Path(db_override).expanduser() if db_override else home / "memory.db"
    return Settings(
        home,
        db_path.resolve(),
        raw["provider"],
        raw["model"],
        int(raw["dim"]),
        raw["base_url"].rstrip("/"),
        raw["api_key_env"],
        float(raw.get("duplicate_threshold", 0.25)),
    )
