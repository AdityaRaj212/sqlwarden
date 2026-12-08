"""The Ollama adapter against a fake HTTP transport (no network)."""

import json
from collections.abc import Callable

import httpx
import pytest

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import ProviderConfigError, ProviderError, ProviderUnavailable
from sqlwarden.providers.ollama import OllamaProvider

CONFIG = ModelConfig(
    id="local",
    provider="ollama",
    base_url="http://ollama.test:11434/",
    model="qwen2.5-coder:7b",
    data_use="local",
    context_tokens=8192,
    max_output_tokens=512,
)

OK_BODY = {
    "message": {"role": "assistant", "content": "SELECT 1"},
    "done_reason": "stop",
    "prompt_eval_count": 42,
    "eval_count": 3,
}


def provider_with(handler: Callable[[httpx.Request], httpx.Response]) -> OllamaProvider:
    return OllamaProvider(CONFIG, httpx.Client(transport=httpx.MockTransport(handler)))


def test_sends_context_length_and_no_truncation_on_every_call() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK_BODY)

    provider_with(handler).complete("question")
    request = seen[0]
    assert str(request.url) == "http://ollama.test:11434/api/chat"
    body = json.loads(request.content)
    assert body["model"] == "qwen2.5-coder:7b"
    assert body["messages"] == [{"role": "user", "content": "question"}]
    assert body["stream"] is False
    assert body["truncate"] is False
    assert body["options"] == {"num_ctx": 8192, "num_predict": 512, "temperature": 0.0, "seed": 0}


def test_returns_text_and_token_counts() -> None:
    completion = provider_with(lambda r: httpx.Response(200, json=OK_BODY)).complete("q")
    assert completion.text == "SELECT 1"
    assert completion.model_id == "local"
    assert (completion.input_tokens, completion.output_tokens) == (42, 3)
    assert not completion.output_truncated


def test_flags_output_cut_at_the_limit() -> None:
    body = {**OK_BODY, "done_reason": "length"}
    assert provider_with(lambda r: httpx.Response(200, json=body)).complete("q").output_truncated


def test_prompt_too_long_is_a_configuration_error() -> None:
    message = "request (5245 tokens) exceeds the available context size (4096 tokens)"
    provider = provider_with(lambda r: httpx.Response(400, json={"error": message}))
    with pytest.raises(ProviderConfigError, match="exceeds the available context size"):
        provider.complete("q")


def test_unknown_model_is_a_configuration_error() -> None:
    provider = provider_with(lambda r: httpx.Response(404, json={"error": "model not found"}))
    with pytest.raises(ProviderConfigError, match="model not found"):
        provider.complete("q")


@pytest.mark.parametrize("status", [429, 500, 503])
def test_server_errors_mean_unavailable(status: int) -> None:
    provider = provider_with(lambda r: httpx.Response(status, text="busy"))
    with pytest.raises(ProviderUnavailable):
        provider.complete("q")


def test_connection_failure_means_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderUnavailable, match="cannot reach"):
        provider_with(handler).complete("q")


def test_timeout_means_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderUnavailable, match="timed out"):
        provider_with(handler).complete("q")


def test_malformed_response() -> None:
    provider = provider_with(lambda r: httpx.Response(200, json={"unexpected": True}))
    with pytest.raises(ProviderError, match="unexpected response"):
        provider.complete("q")


def test_model_identity_for_run_records() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.40.21"})
        if request.url.path == "/api/tags":
            models = [
                {"name": "other:1b", "digest": "111"},
                {"name": "qwen2.5-coder:7b", "digest": "dae161"},
            ]
            return httpx.Response(200, json={"models": models})
        if request.url.path == "/api/show":
            assert json.loads(request.content) == {"model": "qwen2.5-coder:7b"}
            details = {"quantization_level": "Q4_K_M", "parameter_size": "7.6B"}
            return httpx.Response(200, json={"details": details, "template": "..."})
        return httpx.Response(404)

    identity = provider_with(handler).identity()
    assert identity == {
        "ollama_version": "0.40.21",
        "model": "qwen2.5-coder:7b",
        "digest": "dae161",
        "quantization": "Q4_K_M",
        "parameter_size": "7.6B",
    }


def test_model_identity_when_the_model_is_not_installed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        return httpx.Response(200, json={"version": "0.40.21", "details": {}})

    with pytest.raises(ProviderConfigError, match="not installed"):
        provider_with(handler).identity()
