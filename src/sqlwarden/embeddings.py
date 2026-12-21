"""Embeddings through an OpenAI-compatible `/embeddings` endpoint, with a cache (ADR 0036).

Used by the M10 search test (scripts/knowledge_search.py) and, since ADR 0040, by hybrid
knowledge search when the agent answers (sqlwarden.hybrid).

- One POST per batch of texts, on the HTTP client the chat adapter already uses.
- Vectors are cached in a JSON file, keyed by a hash of the model's name and the text, so
  a text is embedded once per model, and a rerun makes no calls.
- An error names the HTTP status and never the key, which is sent only in the header. Any
  failure, including a malformed reply, is an EmbeddingError, so a caller can fall back.
"""

import hashlib
import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx


class EmbeddingError(Exception):
    """The embedding endpoint refused or failed; the message says how, without the key."""


class VectorCache:
    """Vectors in one JSON file: {sha256(model, text): vector}."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._vectors: dict[str, list[float]] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text())
            except OSError, ValueError:
                loaded = None  # damaged: start again; the vectors are only a cache
            if isinstance(loaded, dict):
                self._vectors = loaded

    @staticmethod
    def key(model: str, text: str) -> str:
        return hashlib.sha256(f"{model}\0{text}".encode()).hexdigest()

    def get(self, model: str, text: str) -> list[float] | None:
        return self._vectors.get(self.key(model, text))

    def put(self, model: str, text: str, vector: list[float]) -> None:
        self._vectors[self.key(model, text)] = vector

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._vectors))
        temporary.replace(self.path)  # never a half-written cache


class Embedder:
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None,
        cache: VectorCache | None = None,
        *,
        client: httpx.Client | None = None,
        batch_size: int = 50,
        timeout_s: float = 60.0,
    ) -> None:
        self.model = model
        self._url = base_url.rstrip("/") + "/embeddings"
        self._key = api_key
        self._cache = cache
        self._client = client or httpx.Client()
        self._batch = batch_size
        self._timeout = timeout_s

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in order. Cached texts are not sent."""
        found: dict[str, list[float]] = {}
        missing: list[str] = []
        for text in texts:
            cached = self._cache.get(self.model, text) if self._cache else None
            if cached is not None:
                found[text] = cached
            elif text not in missing:
                missing.append(text)
        for start in range(0, len(missing), self._batch):
            batch = missing[start : start + self._batch]
            for text, vector in zip(batch, self._call(batch), strict=True):
                found[text] = vector
                if self._cache:
                    self._cache.put(self.model, text, vector)
            if self._cache:
                self._cache.save()  # each batch kept, so an interrupted run loses little
        return [found[t] for t in texts]

    def _call(self, batch: list[str]) -> list[list[float]]:
        headers = {"Authorization": f"Bearer {self._key}"} if self._key else {}
        try:
            response = self._client.post(
                self._url,
                headers=headers,
                json={"model": self.model, "input": batch},
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise EmbeddingError(f"{self.model}: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise EmbeddingError(f"{self.model}: HTTP {response.status_code}")
        try:
            data: list[dict[str, Any]] = response.json()["data"]
            if len(data) != len(batch):
                raise EmbeddingError(f"{self.model}: {len(data)} vectors for {len(batch)} texts")
            if all("index" in d for d in data):  # OpenAI sends it; Gemini leaves it out
                data = sorted(data, key=lambda d: d["index"])
            return [[float(x) for x in d["embedding"]] for d in data]
        except EmbeddingError:
            raise
        except ValueError, KeyError, TypeError, AttributeError:
            raise EmbeddingError(f"{self.model}: malformed reply") from None


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity; 0 for a zero vector."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0
