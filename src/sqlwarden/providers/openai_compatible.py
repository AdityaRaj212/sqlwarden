"""Hosted models through the OpenAI-compatible chat API (ADR 0024).

One adapter for Groq, Gemini (its OpenAI-compatible endpoint), and any other provider
or local server that speaks the protocol. The errors map to design 5.3's kinds:

| HTTP status                                  | Raised as            | Router action          |
|----------------------------------------------|----------------------|------------------------|
| 429                                          | ProviderRateLimited  | next model, cool-down  |
| 408, 422, 498, 5xx, timeout, no connection   | ProviderUnavailable  | one retry, then next   |
| 401, 403, 400, 404, 413, other 4xx           | ProviderConfigError  | next, reported loudly  |
| 402 (out of credit)                          | ProviderOutOfCredit  | next, reported loudly  |

OpenRouter extensions: `openrouter_hosts` pins the hosts that may serve the model, and the
reply's `provider` field, the host that answered, is returned as `served_by`.

The reply's text is `choices[0].message.content`. Some reasoning models put their
reasoning in a separate field, which is ignored. An empty or filtered answer is returned
as empty text, a repairable failure for the agent, not a provider error.

The API key is read from its environment variable at call time and is removed from any
error text before it is raised, so it cannot reach a log or the terminal.
"""

from typing import Any

import httpx

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import (
    Completion,
    ProviderConfigError,
    ProviderError,
    ProviderOutOfCredit,
    ProviderRateLimited,
    ProviderUnavailable,
)

TRANSIENT = frozenset({408, 422, 498})  # Groq: 422 "retry", 498 capacity (ADR 0024)


class OpenAICompatibleProvider:
    def __init__(self, config: ModelConfig, client: httpx.Client | None = None) -> None:
        self._config = config
        self._client = client or httpx.Client()

    @property
    def model_id(self) -> str:
        return self._config.id

    def complete(self, prompt: str) -> Completion:
        c = self._config
        key = c.api_key()
        if c.api_key_env and not key:
            raise ProviderConfigError(f"{c.id}: environment variable {c.api_key_env} is not set")
        body: dict[str, Any] = {
            "model": c.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": c.max_output_tokens,
            "stream": False,
        }
        if c.temperature is not None:
            body["temperature"] = c.temperature
        if c.seed is not None:
            body["seed"] = c.seed
        if c.reasoning_effort is not None:
            body["reasoning_effort"] = c.reasoning_effort
        if c.openrouter_hosts:
            body["provider"] = {"order": list(c.openrouter_hosts), "allow_fallbacks": False}
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        url = c.base_url.rstrip("/") + "/chat/completions"
        try:
            response = self._client.post(url, json=body, headers=headers, timeout=c.timeout_seconds)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"{c.id}: timed out after {c.timeout_seconds} s") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{c.id}: cannot reach {c.base_url} ({exc})") from exc

        status = response.status_code
        if status >= 400:
            message = f"{c.id}: HTTP {status}: {_error(response, key)}"
            if status == 429:
                raise ProviderRateLimited(message, _retry_after(response))
            if status >= 500 or status in TRANSIENT:
                raise ProviderUnavailable(message)
            if status == 402:
                raise ProviderOutOfCredit(message)
            raise ProviderConfigError(message)
        try:
            data = response.json()
            choice = data["choices"][0]
            text = choice["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"{c.id}: unexpected response from {c.base_url}") from exc
        usage = data.get("usage") or {}
        return Completion(
            text="" if text is None else str(text),
            model_id=c.id,
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            output_truncated=choice.get("finish_reason") == "length",
            served_by=data.get("provider") if isinstance(data.get("provider"), str) else None,
        )


def _error(response: httpx.Response, key: str | None) -> str:
    try:
        data = response.json()
        error = data.get("error", data) if isinstance(data, dict) else data
        text = str(error.get("message", error) if isinstance(error, dict) else error)
    except ValueError:
        text = response.text
    if key:
        text = text.replace(key, "[key]")
    return text[:300]


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["retry-after"])
    except KeyError, ValueError:
        return None
