"""Streaming chat against Ollama / OpenAI-compatible endpoints.

No retries: a partially consumed stream is not idempotent.
Cancellation is cooperative via threading.Event checked per line.
"""

from __future__ import annotations

import json
import os
import threading

import httpx

from .config import Settings


class ChatUnavailable(RuntimeError): ...


_TIMEOUT = httpx.Timeout(120.0, connect=3.0)


def stream_chat(s: Settings, messages: list[dict], cancel: threading.Event):
    if s.provider == "none":
        raise ChatUnavailable("provider is none")
    if s.provider == "ollama":
        url = s.base_url + "/api/chat"
        payload = {
            "model": s.chat_model,
            "stream": True,
            "options": {"temperature": s.temperature},
            "messages": messages,
        }
        headers: dict = {}
    else:
        key = os.environ.get(s.api_key_env, "")
        if not key:
            raise ChatUnavailable(f"{s.api_key_env} is not set")
        url = s.base_url + "/v1/chat/completions"
        payload = {
            "model": s.chat_model,
            "stream": True,
            "temperature": s.temperature,
            "messages": messages,
        }
        headers = {"Authorization": f"Bearer {key}"}
    try:
        with (
            httpx.Client(timeout=_TIMEOUT) as client,
            client.stream("POST", url, json=payload, headers=headers) as r,
        ):
            if r.status_code >= 400:
                body = r.read().decode("utf-8", "replace")[:200]
                raise ChatUnavailable(f"provider HTTP {r.status_code}: {body}")
            for line in r.iter_lines():
                if cancel.is_set():
                    return
                if not line:
                    continue
                if s.provider == "openai":
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                else:
                    data = line
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if s.provider == "ollama":
                    piece = obj.get("message", {}).get("content", "")
                else:
                    piece = (
                        (obj.get("choices") or [{}])[0]
                        .get("delta", {})
                        .get("content", "")
                    )
                if piece:
                    yield piece
                if s.provider == "ollama" and obj.get("done"):
                    return
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        raise ChatUnavailable(f"{s.provider} unreachable at {s.base_url}") from e
