from __future__ import annotations

import os
import tempfile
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
    "theme": "paper",
    "chat_model": "llama3.2",
    "temperature": 0.7,
    "top_k": 4,
    "inject": True,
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
    theme: str = "paper"
    chat_model: str = "llama3.2"
    temperature: float = 0.7
    top_k: int = 4
    inject: bool = True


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
        float(raw["duplicate_threshold"]),
        raw["theme"],
        raw["chat_model"],
        float(raw["temperature"]),
        int(raw["top_k"]),
        bool(raw["inject"]),
    )


ALLOWED_KEYS = {
    "provider",
    "model",
    "dim",
    "base_url",
    "api_key_env",
    "duplicate_threshold",
    "theme",
    "chat_model",
    "temperature",
    "top_k",
    "inject",
}


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return '"' + str(v).replace('"', '\\"') + '"'


def write_config(home: Path, updates: dict) -> Path:
    """Validate, merge and atomically write config.toml. Single writer for CLI+daemon."""
    unknown = set(updates) - ALLOWED_KEYS
    if unknown:
        raise ValueError(f"unknown config keys: {sorted(unknown)}")
    if "provider" in updates and updates["provider"] not in (
        "none",
        "ollama",
        "openai",
    ):
        raise ValueError("provider must be none|ollama|openai")
    if "dim" in updates and not (1 <= int(updates["dim"]) <= 8192):
        raise ValueError("dim out of range")
    if "theme" in updates and updates["theme"] not in ("paper", "solarized"):
        raise ValueError("theme must be paper|solarized")
    if "model" in updates:
        m = str(updates["model"]).strip()
        if not m or m in ("none", "ollama", "openai"):
            raise ValueError("model must be a model name, not a provider")
        updates["model"] = m
    if "chat_model" in updates:
        cm = str(updates["chat_model"]).strip()
        if not cm or cm in ("none", "ollama", "openai"):
            raise ValueError("chat_model must be a model name, not a provider")
        updates["chat_model"] = cm
    if "temperature" in updates and not (0.0 <= float(updates["temperature"]) <= 2.0):
        raise ValueError("temperature out of range")
    if "top_k" in updates and not (1 <= int(updates["top_k"]) <= 20):
        raise ValueError("top_k out of range")
    if "inject" in updates and not isinstance(updates["inject"], bool):
        raise ValueError("inject must be bool")
    home.mkdir(parents=True, exist_ok=True)
    cfg = home / "config.toml"
    raw = tomllib.loads(cfg.read_text("utf-8")) if cfg.is_file() else {}
    raw.update({k: v for k, v in updates.items() if v is not None})
    payload = "\n".join(f"{k} = {_toml_value(v)}" for k, v in raw.items()) + "\n"
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", delete=False, dir=home
    ) as tmp:
        tmp.write(payload)
        tmp_path = Path(tmp.name)
    tmp_path.replace(cfg)
    return cfg
