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


class ProviderError(Exception):
    """A model call failed."""


class ProviderUnavailable(ProviderError):
    """Timeout, connection failure, rate limit or server error: try again later or elsewhere."""


class ProviderConfigError(ProviderError):
    """Wrong model name, prompt too long for the configured context, or similar."""


class Provider(Protocol):
    @property
    def model_id(self) -> str: ...

    def complete(self, prompt: str) -> Completion: ...
