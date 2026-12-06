"""A scripted provider for tests: no network, no key, deterministic."""

from collections.abc import Iterable

from sqlwarden.providers.base import Completion, ProviderError


class FakeProvider:
    def __init__(self, responses: Iterable[str | ProviderError], model_id: str = "fake") -> None:
        self._responses = list(responses)
        self._model_id = model_id
        self.prompts: list[str] = []

    @property
    def model_id(self) -> str:
        return self._model_id

    def complete(self, prompt: str) -> Completion:
        self.prompts.append(prompt)
        if not self._responses:
            raise AssertionError("FakeProvider ran out of scripted responses")
        response = self._responses.pop(0)
        if isinstance(response, ProviderError):
            raise response
        return Completion(response, self._model_id, None, None, output_truncated=False)
