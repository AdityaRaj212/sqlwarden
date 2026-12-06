"""Model providers behind one small interface (design section 2; ADR 0010, 0017)."""

from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import Provider
from sqlwarden.providers.ollama import OllamaProvider


def create_provider(config: ModelConfig) -> Provider:
    match config.provider:
        case "ollama":
            return OllamaProvider(config)
