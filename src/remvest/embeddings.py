from __future__ import annotations

import math
import os
import random
import threading
import time

import httpx

from .config import Settings


class EmbedUnavailable(RuntimeError): ...


class DimMismatch(RuntimeError): ...


_GATE = threading.Semaphore(2)
_TIMEOUT = httpx.Timeout(30.0, connect=3.0)
_RETRY = {429, 500, 502, 503, 504}


def _post(client: httpx.Client, url: str, payload: dict, headers: dict) -> dict:
    for attempt in range(4):
        r = client.post(url, json=payload, headers=headers)
        if r.status_code in _RETRY:
            backoff = float(r.headers.get("Retry-After") or 0) or 0.5 * 2**attempt
            time.sleep(min(backoff, 8.0) + random.uniform(0, 0.25))
            continue
        r.raise_for_status()
        return r.json()
    raise EmbedUnavailable("provider: retries exhausted (rate limit)")


def normalize(vec: list[float]) -> list[float]:
    """L2-normalize vector for cosine similarity via L2 distance."""
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return vec
    return [x / norm for x in vec]


def embed(text: str, s: Settings) -> list[float] | None:
    if s.provider == "none":
        return None
    text = " ".join(text.split())[:8000]
    with _GATE, httpx.Client(timeout=_TIMEOUT) as client:
        try:
            if s.provider == "ollama":
                data = _post(
                    client,
                    f"{s.base_url}/api/embed",
                    {"model": s.model, "input": text},
                    {},
                )
                vec = data["embeddings"][0]
            else:
                key = os.environ.get(s.api_key_env, "")
                if not key:
                    raise EmbedUnavailable(f"{s.api_key_env} is not set")
                data = _post(
                    client,
                    f"{s.base_url}/embeddings",
                    {"model": s.model, "input": text},
                    {"Authorization": f"Bearer {key}"},
                )
                vec = data["data"][0]["embedding"]
        except (httpx.ConnectError, httpx.TimeoutException) as e:
            raise EmbedUnavailable(f"{s.provider} unreachable at {s.base_url}") from e
    if len(vec) != s.dim:
        raise DimMismatch(f"provider returned {len(vec)}d, DB expects {s.dim}d")
    return normalize(vec)
