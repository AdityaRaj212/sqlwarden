"""Ranking a source's knowledge by meaning, for a live request (ADR 0040).

The agent merges this ranking with the keyword ranking (sqlwarden.knowledge.rrf). Every
failure is an EmbeddingError, and the agent then uses keyword search alone, so hybrid
search can make an answer no worse than keyword search would.

- Entry vectors are cached on disk in `<source>.knowledge.vectors.json`, beside the
  knowledge file, keyed by model and text: each entry is embedded once, and a changed
  entry is embedded again. One cache per file is kept for the life of the process.
- The question is embedded on every request and never written to disk.
- A cache that cannot be written (a read-only mount) is kept in memory only.
- The data policy is checked by the caller (Config.embedding_for), before this is called.
"""

import contextlib
import threading
from collections.abc import Sequence
from pathlib import Path

import httpx

from sqlwarden.config import EmbeddingConfig
from sqlwarden.embeddings import Embedder, EmbeddingError, VectorCache
from sqlwarden.knowledge import Entry, by_meaning, entry_text


class _BestEffortCache(VectorCache):
    def save(self) -> None:
        with contextlib.suppress(OSError):  # read-only: kept in memory for this process
            super().save()


_lock = threading.Lock()  # entry embedding and the cache dict; the API answers in threads
_caches: dict[Path, VectorCache] = {}
_client: httpx.Client | None = None


def vectors_path(directory: Path, source: str) -> Path:
    return directory / f"{source}.knowledge.vectors.json"


def rank_by_meaning(
    embedding: EmbeddingConfig,
    cache_path: Path,
    entries: Sequence[Entry],
    question: str,
    client: httpx.Client | None = None,
) -> list[int]:
    """Every entry's position, closest in meaning to the question first."""
    key = embedding.api_key()
    if embedding.api_key_env and not key:
        raise EmbeddingError(f"{embedding.api_key_env} is not set")
    http = client or _shared_client()

    def embedder(cache: VectorCache | None) -> Embedder:
        return Embedder(
            embedding.base_url, embedding.model, key, cache,
            client=http, timeout_s=embedding.timeout_seconds,
        )  # fmt: skip

    with _lock:
        cache = _caches.setdefault(cache_path, _BestEffortCache(cache_path))
        entry_vectors = embedder(cache).embed([entry_text(e) for e in entries])
    question_vector = embedder(None).embed([question])[0]
    try:
        return by_meaning(question_vector, entry_vectors)
    except ValueError:
        raise EmbeddingError(f"{embedding.model}: vectors of different sizes") from None


def _shared_client() -> httpx.Client:
    global _client
    with _lock:
        if _client is None:
            _client = httpx.Client()
        return _client
