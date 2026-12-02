"""Single entry point for every LLM call in Relay.

Every call is appended to out/llm_calls.jsonl with its inputs, output and timing (R-LOG-01).
Callers never import `anthropic` directly, so swapping the model or provider is a one-file change.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import anthropic


def _load_dotenv(path: Path = Path(__file__).parent.parent / ".env") -> None:
    """Minimal .env loader (no extra dependency). Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

MODEL = os.environ.get("RELAY_MODEL", "claude-opus-5-5")
LOG_PATH = Path(os.environ.get("RELAY_LOG_DIR", "out")) / "llm_calls.jsonl"

_client: anthropic.Anthropic | None = None


class LLMRefusal(RuntimeError):
    pass


class LLMUnavailable(RuntimeError):
    """No usable API key. Callers catch this and fall back to their rule-based path (offline mode)."""


def available() -> bool:
    """False when the key is missing or still the dummy placeholder from .env.example."""
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    return bool(key) and not key.startswith("sk-ant-dummy")


def _get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY or an `ant auth login` profile
    return _client


def _log(record: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a") as f:
        f.write(json.dumps(record, default=str) + "\n")


def complete(
    prompt: str,
    *,
    system: str = "",
    schema: dict[str, Any] | None = None,
    effort: str = "medium",
    max_tokens: int = 16000,
    purpose: str = "",
) -> str | dict[str, Any]:
    """Run one request. With `schema`, returns parsed JSON that matches it; otherwise returns text.

    `purpose` is a short tag (e.g. "gap_judge", "qa_answer") so the log can be filtered per module.
    """
    params: dict[str, Any] = {
        "model": MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}],
        "output_config": {"effort": effort},
        # If a safety classifier declines, the API retries on a fallback model inside the same call.
        "betas": ["server-side-fallback-2026-07-01"],
        "fallbacks": "default",
    }
    if system:
        params["system"] = system
    if schema is not None:
        params["output_config"]["format"] = {"type": "json_schema", "schema": schema}

    if not available():
        raise LLMUnavailable("ANTHROPIC_API_KEY is missing or a dummy value; running offline")

    call_id = uuid.uuid4().hex[:12]
    start = time.monotonic()
    record: dict[str, Any] = {"call_id": call_id, "purpose": purpose, "model": MODEL,
                              "system": system, "prompt": prompt, "schema": schema is not None}
    try:
        response = _get_client().beta.messages.create(**params)
    except anthropic.APIError as e:
        record.update(error=f"{type(e).__name__}: {e}", latency_ms=int((time.monotonic() - start) * 1000))
        _log(record)
        raise

    text = "".join(b.text for b in response.content if b.type == "text")
    record.update(
        output=text,
        stop_reason=response.stop_reason,
        served_by=response.model,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        latency_ms=int((time.monotonic() - start) * 1000),
    )
    _log(record)

    if response.stop_reason == "refusal":
        raise LLMRefusal(f"model declined (call {call_id})")
    if response.stop_reason == "max_tokens":
        raise RuntimeError(f"output cut off at max_tokens={max_tokens} (call {call_id})")
    return json.loads(text) if schema is not None else text
