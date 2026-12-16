"""Chat model access over the OpenAI-compatible chat completions API.

One small client works with any provider that serves `POST {base}/chat/completions`
(hosted APIs and gateways alike), so models can be swapped for evaluation by
changing environment variables. Inference is always remote (AGENTS.md).
"""

from __future__ import annotations

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

__all__ = [
    "ChatModel",
    "LlmConfig",
    "LlmError",
    "Message",
    "OpenAICompatibleClient",
    "parse_json_reply",
]

Role = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str


class ChatModel(Protocol):
    def complete(self, messages: list[Message]) -> str:
        """The model's reply to `messages`, expected to be a JSON object."""
        ...


class LlmError(RuntimeError):
    """The model could not be reached, or its reply could not be used."""


@dataclass(frozen=True, slots=True)
class LlmConfig:
    base_url: str
    api_key: str
    model: str
    temperature: float = 0.0
    max_tokens: int = 2048
    timeout: float = 120.0
    json_mode: bool = True
    # Tries per request; raise it for servers that swap models on demand and
    # answer 502 while loading.
    attempts: int = 3
    # Provider-specific request fields, e.g. {"chat_template_kwargs":
    # {"enable_thinking": false}} to turn off Qwen3 thinking on vLLM/llama.cpp.
    extra_body: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> LlmConfig:
        """Read PGD_LLM_BASE_URL, PGD_LLM_API_KEY, PGD_LLM_MODEL (required) and
        PGD_LLM_TEMPERATURE, PGD_LLM_MAX_TOKENS, PGD_LLM_TIMEOUT, PGD_LLM_ATTEMPTS,
        PGD_LLM_JSON_MODE and PGD_LLM_EXTRA_BODY (a JSON object merged into each
        request)."""
        e = dict(os.environ) if env is None else env
        missing = [
            k for k in ("PGD_LLM_BASE_URL", "PGD_LLM_API_KEY", "PGD_LLM_MODEL") if not e.get(k)
        ]
        if missing:
            raise LlmError(f"set {', '.join(missing)}")
        try:
            extra = json.loads(e.get("PGD_LLM_EXTRA_BODY") or "{}")
        except json.JSONDecodeError as err:
            raise LlmError(f"PGD_LLM_EXTRA_BODY is not valid JSON: {err}") from None
        if not isinstance(extra, dict):
            raise LlmError("PGD_LLM_EXTRA_BODY must be a JSON object")
        return cls(
            base_url=e["PGD_LLM_BASE_URL"].rstrip("/"),
            api_key=e["PGD_LLM_API_KEY"],
            model=e["PGD_LLM_MODEL"],
            temperature=float(e.get("PGD_LLM_TEMPERATURE", "0")),
            max_tokens=int(e.get("PGD_LLM_MAX_TOKENS", "2048")),
            timeout=float(e.get("PGD_LLM_TIMEOUT", "120")),
            json_mode=e.get("PGD_LLM_JSON_MODE", "1") not in ("0", "false", "no"),
            attempts=int(e.get("PGD_LLM_ATTEMPTS", "3")),
            extra_body=extra,
        )


class OpenAICompatibleClient:
    def __init__(
        self, config: LlmConfig, attempts: int | None = None, backoff: float = 2.0
    ) -> None:
        self._config = config
        self._attempts = config.attempts if attempts is None else attempts
        self._backoff = backoff

    def complete(self, messages: list[Message]) -> str:
        c = self._config
        body: dict[str, Any] = {
            "model": c.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": c.temperature,
            "max_tokens": c.max_tokens,
        }
        if c.json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update(c.extra_body)
        request = urllib.request.Request(
            f"{c.base_url}/chat/completions",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {c.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "pg-doctor",
            },
        )
        last: Exception | None = None
        for attempt in range(self._attempts):
            try:
                with urllib.request.urlopen(request, timeout=c.timeout) as response:
                    payload = json.loads(response.read())
                return str(payload["choices"][0]["message"]["content"] or "")
            except urllib.error.HTTPError as e:
                if e.code != 429 and e.code < 500:
                    detail = e.read().decode(errors="replace")[:500]
                    raise LlmError(f"HTTP {e.code}: {detail}") from e
                last = e
            except (OSError, http.client.HTTPException) as e:
                # URLError and timeouts, but also failures while reading the
                # body (TLS record errors, dropped connections, short reads).
                last = e
            except (KeyError, IndexError, json.JSONDecodeError) as e:
                raise LlmError(f"unexpected response shape: {e}") from e
            if attempt + 1 < self._attempts:
                time.sleep(self._backoff * 2**attempt)
        raise LlmError(f"gave up after {self._attempts} attempts") from last


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_json_reply(text: str) -> dict[str, Any]:
    """The JSON object in a reply, tolerating reasoning tags and code fences."""
    cleaned = _FENCE_RE.sub("", _THINK_RE.sub("", text)).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start < 0 or end < start:
        raise LlmError(f"no JSON object in reply: {text[:200]!r}")
    try:
        value = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as e:
        raise LlmError(f"invalid JSON in reply: {e}") from e
    if not isinstance(value, dict):
        raise LlmError("reply is not a JSON object")
    return value
