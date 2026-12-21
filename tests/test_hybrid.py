"""Ranking knowledge by meaning for a live request (ADR 0040). No network."""

import json
from pathlib import Path

import httpx
import pytest

from sqlwarden.config import EmbeddingConfig
from sqlwarden.embeddings import EmbeddingError
from sqlwarden.hybrid import rank_by_meaning, vectors_path
from sqlwarden.knowledge import Entry

ENTRIES = (
    Entry("Active customer", "At least one order in 90 days."),
    Entry("Net revenue", "Total minus refunds."),
    Entry("Churn", "No order for a year."),
)
# Each text points one way; the question points the way of "Net revenue".
DIRECTIONS = {
    "Active customer\nAt least one order in 90 days.": [1.0, 0.0, 0.0],
    "Net revenue\nTotal minus refunds.": [0.0, 1.0, 0.0],
    "Churn\nNo order for a year.": [0.0, 0.0, 1.0],
    "How much did we earn after refunds?": [0.1, 1.0, 0.2],
}


def embedding(key_env: str | None = "TEST_EMB_KEY") -> EmbeddingConfig:
    return EmbeddingConfig(
        base_url="https://host/v1", model="emb-2", data_use="may_train", api_key_env=key_env
    )


class Endpoint:
    """A fake /embeddings endpoint that records every text it was sent."""

    def __init__(self) -> None:
        self.sent: list[list[str]] = []
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    def handle(self, request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        self.sent.append(texts)
        data = [{"index": i, "embedding": DIRECTIONS[t]} for i, t in enumerate(texts)]
        return httpx.Response(200, json={"data": data})


QUESTION = "How much did we earn after refunds?"


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_EMB_KEY", "secret")


def test_entries_are_ranked_by_meaning(tmp_path: Path) -> None:
    endpoint = Endpoint()
    cache = vectors_path(tmp_path, "shop")
    ranking = rank_by_meaning(embedding(), cache, ENTRIES, QUESTION, client=endpoint.client)
    assert ranking == [1, 2, 0]


def test_entries_are_embedded_once_and_questions_every_time(tmp_path: Path) -> None:
    endpoint = Endpoint()
    cache = vectors_path(tmp_path, "shop")
    for _ in range(2):
        rank_by_meaning(embedding(), cache, ENTRIES, QUESTION, client=endpoint.client)
    entry_texts = [t for t in DIRECTIONS if t != QUESTION]
    assert endpoint.sent == [entry_texts, [QUESTION], [QUESTION]]


def test_a_question_is_never_written_to_disk(tmp_path: Path) -> None:
    cache = vectors_path(tmp_path, "shop")
    rank_by_meaning(embedding(), cache, ENTRIES, QUESTION, client=Endpoint().client)
    assert cache.name == "shop.knowledge.vectors.json"
    assert len(json.loads(cache.read_text())) == len(ENTRIES)


def test_the_cache_survives_a_restart(tmp_path: Path) -> None:
    cache = vectors_path(tmp_path, "shop")
    rank_by_meaning(embedding(), cache, ENTRIES, QUESTION, client=Endpoint().client)
    later = Endpoint()
    other_dir = tmp_path / "copy"
    other_dir.mkdir()
    (other_dir / cache.name).write_text(cache.read_text())  # as a new process would find it
    rank_by_meaning(embedding(), other_dir / cache.name, ENTRIES, QUESTION, client=later.client)
    assert later.sent == [[QUESTION]]


def test_a_missing_key_fails_before_any_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TEST_EMB_KEY")
    endpoint = Endpoint()
    with pytest.raises(EmbeddingError, match="TEST_EMB_KEY is not set"):
        rank_by_meaning(
            embedding(), vectors_path(tmp_path, "shop"), ENTRIES, QUESTION, client=endpoint.client
        )
    assert endpoint.sent == []


def test_a_local_model_needs_no_key(tmp_path: Path) -> None:
    ranking = rank_by_meaning(
        embedding(key_env=None), vectors_path(tmp_path, "s"), ENTRIES, QUESTION,
        client=Endpoint().client,
    )  # fmt: skip
    assert ranking[0] == 1


def test_an_unwritable_cache_still_ranks(tmp_path: Path) -> None:
    blocked = tmp_path / "read-only"
    blocked.write_text("a file, so nothing can be created under it")
    cache = blocked / "shop.knowledge.vectors.json"
    ranking = rank_by_meaning(embedding(), cache, ENTRIES, QUESTION, client=Endpoint().client)
    assert ranking[0] == 1


def test_vectors_of_different_sizes_are_an_embedding_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        size = 2 if texts == [QUESTION] else 3
        data = [{"index": i, "embedding": [1.0] * size} for i in range(len(texts))]
        return httpx.Response(200, json={"data": data})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(EmbeddingError, match="different sizes"):
        rank_by_meaning(embedding(), vectors_path(tmp_path, "s"), ENTRIES, QUESTION, client=client)
