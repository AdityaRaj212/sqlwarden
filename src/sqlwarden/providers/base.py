"""The provider interface: prompt in, text and token usage out (design section 2).

The errors follow design 5.3, so M5's router can act on them without knowing the
provider: an unavailable model is skipped for the next one; a configuration error is
reported loudly because it will not fix itself.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Completion:
    text: str
    model_id: str
    input_tokens: int | None
    output_tokens: int | None
    output_truncated: bool  # the model hit its output limit, so the text may be cut
    served_by: str | None = None  # the host that answered, when a gateway says (OpenRouter)


class ProviderError(Exception):
    """A model call failed."""


class ProviderUnavailable(ProviderError):
    """Timeout, connection failure, rate limit or server error: try again later or elsewhere."""


class ProviderRateLimited(ProviderUnavailable):
    """A rate limit or an exhausted quota: skip this model for a cool-down (design 5.3)."""

    def __init__(self, message: str, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds  # from the provider, when it says


class ProviderConfigError(ProviderError):
    """Wrong model name or key, billing, a prompt too long for the model, or similar."""


class ProviderOutOfCredit(ProviderConfigError):
    """Payment required (HTTP 402): the account's credit or the key's spending limit is
    used up. A configuration error to the router; an evaluation run stops on it."""


class Provider(Protocol):
    @property
    def model_id(self) -> str: ...

    def complete(self, prompt: str) -> Completion: ...
