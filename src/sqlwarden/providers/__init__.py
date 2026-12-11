"""Model providers behind one small interface (design section 2; ADR 0010, 0017, 0024)."""

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import Provider
from sqlwarden.providers.ollama import OllamaProvider
from sqlwarden.providers.openai_compatible import OpenAICompatibleProvider


def create_provider(config: ModelConfig) -> Provider:
    match config.provider:
        case "ollama":
            return OllamaProvider(config)
        case "openai_compatible":
            return OpenAICompatibleProvider(config)
