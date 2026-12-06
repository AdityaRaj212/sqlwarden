"""The Ollama adapter against a running Ollama (ADR 0017). Run with: uv run pytest -m model.

These pin the behaviour ADR 0017 relies on, so an Ollama upgrade that changes it fails
here instead of silently cutting prompts.
"""

import pytest

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import ProviderConfigError
from sqlwarden.providers.ollama import OllamaProvider

pytestmark = pytest.mark.model

PINNED = ModelConfig(id="local", provider="ollama", model="qwen2.5-coder:7b", data_use="local")


def test_prompt_longer_than_the_context_is_an_error_not_a_cut() -> None:
    small = PINNED.model_copy(update={"context_tokens": 256, "max_output_tokens": 8})
    prompt = "Repeat nothing. " + "padding " * 600
    with pytest.raises(ProviderConfigError, match="exceeds the available context size"):
        OllamaProvider(small).complete(prompt)


def test_prompt_longer_than_the_default_context_arrives_whole() -> None:
    # About 5,000 tokens: more than Ollama's default context (4,096 in M0) can hold.
    config = PINNED.model_copy(update={"max_output_tokens": 8})
    prompt = "Reply with OK. " + "padding " * 5000
    completion = OllamaProvider(config).complete(prompt)
    assert completion.input_tokens is not None
    assert completion.input_tokens > 4096
