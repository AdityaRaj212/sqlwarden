"""The OpenAI-compatible adapter against a fake HTTP transport (no network, ADR 0024)."""

import json
from collections.abc import Callable

import httpx
import pytest

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderOutOfCredit,
    ProviderRateLimited,
    ProviderUnavailable,
)
from sqlwarden.providers.openai_compatible import OpenAICompatibleProvider

CONFIG = ModelConfig(
    id="groq-free",
    provider="openai_compatible",
    base_url="https://api.groq.test/openai/v1/",
    model="openai/gpt-oss-120b",
    api_key_env="TEST_HOSTED_KEY",
    data_use="may_train",
    max_output_tokens=2048,
    timeout_seconds=30,
)

OK_BODY = {
    "choices": [
        {
            "message": {"role": "assistant", "content": "SELECT 1", "reasoning": "think..."},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 42, "completion_tokens": 7},
}


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_HOSTED_KEY", "secret-key")


def provider_with(
    handler: Callable[[httpx.Request], httpx.Response], config: ModelConfig = CONFIG
) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(config, httpx.Client(transport=httpx.MockTransport(handler)))


def test_request_shape() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK_BODY)

    provider_with(handler).complete("question")
    request = seen[0]
    assert str(request.url) == "https://api.groq.test/openai/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer secret-key"
    body = json.loads(request.content)
    assert body == {
        "model": "openai/gpt-oss-120b",
        "messages": [{"role": "user", "content": "question"}],
        "max_tokens": 2048,
        "temperature": 0.0,
        "seed": 0,
        "stream": False,
    }


def test_optional_fields_are_sent_only_when_set() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=OK_BODY)

    config = CONFIG.model_copy(
        update={"temperature": None, "seed": None, "reasoning_effort": "low"}
    )
    provider_with(handler, config).complete("q")
    assert "temperature" not in seen[0] and "seed" not in seen[0]
    assert seen[0]["reasoning_effort"] == "low"


def test_a_pinned_host_is_sent_without_fallbacks() -> None:
    # OpenRouter serves one model from many hosts, some with a compressed copy: pinning
    # one host keeps every call of a run on the same weights.
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=OK_BODY | {"provider": "DeepInfra"})

    config = CONFIG.model_copy(update={"openrouter_hosts": ("deepinfra/fp8",)})
    completion = provider_with(handler, config).complete("q")
    assert seen[0]["provider"] == {"order": ["deepinfra/fp8"], "allow_fallbacks": False}
    assert completion.served_by == "DeepInfra"


def test_the_host_is_unknown_when_the_reply_does_not_say() -> None:
    completion = provider_with(lambda r: httpx.Response(200, json=OK_BODY)).complete("q")
    assert completion.served_by is None


def test_no_key_for_a_local_server() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=OK_BODY)

    provider_with(handler, CONFIG.model_copy(update={"api_key_env": None})).complete("q")
    assert "authorization" not in seen[0].headers


def test_returns_content_not_reasoning_and_token_counts() -> None:
    completion = provider_with(lambda r: httpx.Response(200, json=OK_BODY)).complete("q")
    assert completion.text == "SELECT 1"
    assert completion.model_id == "groq-free"
    assert (completion.input_tokens, completion.output_tokens) == (42, 7)
    assert not completion.output_truncated


def test_length_means_truncated_and_usage_may_be_missing() -> None:
    body = {"choices": [{"message": {"content": "SELECT"}, "finish_reason": "length"}]}
    completion = provider_with(lambda r: httpx.Response(200, json=body)).complete("q")
    assert completion.output_truncated
    assert (completion.input_tokens, completion.output_tokens) == (None, None)


def test_missing_key_is_a_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_HOSTED_KEY")
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=OK_BODY)

    with pytest.raises(ProviderConfigError, match="TEST_HOSTED_KEY"):
        provider_with(handler).complete("q")
    assert calls == []  # nothing is sent without the key


def test_rate_limit_keeps_retry_after() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429, headers={"retry-after": "7"}, json={"error": {"message": "slow down"}}
        )

    with pytest.raises(ProviderRateLimited, match="slow down") as raised:
        provider_with(handler).complete("q")
    assert raised.value.retry_after_seconds == 7.0
    assert isinstance(raised.value, ProviderUnavailable)


def test_rate_limit_without_retry_after() -> None:
    with pytest.raises(ProviderRateLimited) as raised:
        provider_with(lambda r: httpx.Response(429, json={})).complete("q")
    assert raised.value.retry_after_seconds is None


@pytest.mark.parametrize("status", [408, 422, 498, 500, 502, 503, 504])
def test_transient_statuses_are_unavailable(status: int) -> None:
    with pytest.raises(ProviderUnavailable) as raised:
        provider_with(lambda r: httpx.Response(status, json={})).complete("q")
    assert not isinstance(raised.value, ProviderRateLimited)


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 413])
def test_client_errors_are_configuration_errors(status: int) -> None:
    body = {"error": {"message": "bad key sk-12345"}}
    with pytest.raises(ProviderConfigError, match=f"HTTP {status}"):
        provider_with(lambda r: httpx.Response(status, json=body)).complete("q")


def test_payment_required_is_out_of_credit() -> None:
    # OpenRouter answers 402 when the credit, or the key's spending limit, is used up.
    # Still a configuration error, so the router's handling doesn't change.
    body = {"error": {"message": "Insufficient credits"}}
    with pytest.raises(ProviderOutOfCredit, match="HTTP 402") as raised:
        provider_with(lambda r: httpx.Response(402, json=body)).complete("q")
    assert isinstance(raised.value, ProviderConfigError)


def test_error_text_never_contains_the_key() -> None:
    body = {"error": {"message": "invalid api key secret-key"}}
    with pytest.raises(ProviderConfigError) as raised:
        provider_with(lambda r: httpx.Response(401, json=body)).complete("q")
    assert "secret-key" not in str(raised.value)


def test_timeout_and_connection_failure_are_unavailable() -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ProviderUnavailable, match="timed out"):
        provider_with(timeout).complete("q")
    with pytest.raises(ProviderUnavailable, match="cannot reach"):
        provider_with(refused).complete("q")


@pytest.mark.parametrize(
    "body",
    [{"choices": []}, {"choices": [{"message": {}}]}, {"nothing": 1}, ["not", "a", "dict"]],
)
def test_unexpected_body_is_an_error(body: object) -> None:
    with pytest.raises(ProviderError, match="unexpected response"):
        provider_with(lambda r: httpx.Response(200, json=body)).complete("q")


def test_empty_content_is_returned_as_empty_text() -> None:
    # An empty or filtered answer is a repairable failure for the agent (design 5.3),
    # not a provider error: the router must not skip a working model because of it.
    body = {"choices": [{"message": {"content": None}, "finish_reason": "content_filter"}]}
    assert provider_with(lambda r: httpx.Response(200, json=body)).complete("q").text == ""
