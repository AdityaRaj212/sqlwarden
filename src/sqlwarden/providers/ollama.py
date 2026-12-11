"""Local models through Ollama's native chat API (ADR 0017).

Not the OpenAI-compatible endpoint: that one cannot set the context length per request
and silently cuts long prompts (2,050 of 5,245 tokens in M1's check). Here every call
sends `num_ctx` and `truncate: false`, so a prompt that does not fit is an HTTP 400,
reported as a configuration error, never a quietly worse answer.
"""

from typing import Any

import httpx

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import (
    Completion,
    ProviderConfigError,
    ProviderError,
    ProviderUnavailable,
)


class OllamaProvider:
    def __init__(self, config: ModelConfig, client: httpx.Client | None = None) -> None:
        self._config = config
        self._client = client or httpx.Client()

    @property
    def model_id(self) -> str:
        return self._config.id

    def complete(self, prompt: str) -> Completion:
        c = self._config
        body: dict[str, Any] = {
            "model": c.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "truncate": False,
            "options": {"num_ctx": c.context_tokens, "num_predict": c.max_output_tokens},
        }
        if c.temperature is not None:
            body["options"]["temperature"] = c.temperature
        if c.seed is not None:
            body["options"]["seed"] = c.seed
        url = c.base_url.rstrip("/") + "/api/chat"
        try:
            response = self._client.post(url, json=body, timeout=c.timeout_seconds)
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(f"{c.id}: timed out after {c.timeout_seconds} s") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{c.id}: cannot reach {c.base_url} ({exc})") from exc

        if response.status_code >= 500 or response.status_code == 429:
            raise ProviderUnavailable(f"{c.id}: HTTP {response.status_code}: {_error(response)}")
        if response.status_code >= 400:
            raise ProviderConfigError(f"{c.id}: HTTP {response.status_code}: {_error(response)}")
        try:
            data: dict[str, Any] = response.json()
            text = data["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError(f"{c.id}: unexpected response from Ollama") from exc
        return Completion(
            text=str(text),
            model_id=c.id,
            input_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
            output_truncated=data.get("done_reason") == "length",
        )

    def identity(self) -> dict[str, str]:
        """What exactly answers: Ollama's version and the model's digest and quantization.

        Recorded with evaluation runs (ADR 0016): the same tag can point at different
        weights after a pull, and results depend on quantization and the Ollama version.
        """
        c = self._config
        base = c.base_url.rstrip("/")
        try:
            version = self._client.get(base + "/api/version", timeout=10).json()["version"]
            tags = self._client.get(base + "/api/tags", timeout=10).json()["models"]
            digest = next((m["digest"] for m in tags if m["name"] == c.model), None)
            if digest is None:
                raise ProviderConfigError(f"{c.id}: model {c.model} is not installed in Ollama")
            show = self._client.post(base + "/api/show", json={"model": c.model}, timeout=10)
            details = show.json().get("details", {})
        except httpx.TransportError as exc:
            raise ProviderUnavailable(f"{c.id}: cannot reach {c.base_url} ({exc})") from exc
        except (ValueError, KeyError, TypeError) as exc:
            raise ProviderError(f"{c.id}: unexpected response from Ollama") from exc
        return {
            "ollama_version": str(version),
            "model": c.model,
            "digest": str(digest),
            "quantization": str(details.get("quantization_level", "")),
            "parameter_size": str(details.get("parameter_size", "")),
        }


def _error(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", response.text))[:300]
    except ValueError:
        return response.text[:300]
