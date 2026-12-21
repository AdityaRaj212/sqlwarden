"""Embeddings through an OpenAI-compatible endpoint, with a cache (ADR 0036). No network."""

import json
from pathlib import Path

import httpx
import pytest

from sqlwarden.embeddings import Embedder, EmbeddingError, VectorCache, cosine

KEY = "secret-key-123"


def embedder(handler: object, cache: VectorCache | None = None, batch: int = 2) -> Embedder:
    client = httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return Embedder("https://host/v1", "emb-1", KEY, cache, client=client, batch_size=batch)


def vector_of(text: str) -> list[float]:
    return [float(len(text)), 1.0]


def ok(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    data = [{"index": i, "embedding": vector_of(t)} for i, t in enumerate(body["input"])]
    return httpx.Response(200, json={"data": data})


def test_request_shape_and_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(request)

    vectors = embedder(handler).embed(["a", "bb", "ccc"])
    assert vectors == [vector_of("a"), vector_of("bb"), vector_of("ccc")]
    assert [str(r.url) for r in seen] == ["https://host/v1/embeddings"] * 2  # batches of 2
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(seen[0].content) == {"model": "emb-1", "input": ["a", "bb"]}


def test_replies_out_of_order_are_put_back_by_index() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        data = [{"index": i, "embedding": vector_of(t)} for i, t in enumerate(body["input"])]
        return httpx.Response(200, json={"data": list(reversed(data))})

    assert embedder(handler).embed(["a", "bb"]) == [vector_of("a"), vector_of("bb")]


def test_cached_texts_are_not_sent_again(tmp_path: Path) -> None:
    sent: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["input"])
        return ok(request)

    path = tmp_path / "vectors.json"
    embedder(handler, VectorCache(path)).embed(["a", "bb"])
    again = embedder(handler, VectorCache(path))  # a new process reads the saved file
    assert again.embed(["bb", "ccc", "a"]) == [vector_of("bb"), vector_of("ccc"), vector_of("a")]
    assert sent == [["a", "bb"], ["ccc"]]


def test_the_cache_is_keyed_by_model_too(tmp_path: Path) -> None:
    cache = VectorCache(tmp_path / "v.json")
    cache.put("emb-1", "a", [1.0])
    assert cache.get("emb-1", "a") == [1.0]
    assert cache.get("emb-2", "a") is None


@pytest.mark.parametrize("status", [400, 401, 429, 500])
def test_an_error_names_the_status_but_never_the_key(status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text=f"bad request with {KEY}")

    with pytest.raises(EmbeddingError, match=str(status)) as caught:
        embedder(handler).embed(["a"])
    assert KEY not in str(caught.value)


def test_a_reply_with_the_wrong_number_of_vectors_is_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": []})

    with pytest.raises(EmbeddingError, match="1 texts"):
        embedder(handler).embed(["a"])


def test_cosine() -> None:
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 2.0]) == pytest.approx(0.0)
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0


def test_a_reply_without_indexes_is_taken_in_order() -> None:
    # Gemini's OpenAI-compatible endpoint leaves out `index` (2026-12-20).
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200, json={"data": [{"embedding": vector_of(t)} for t in body["input"]]}
        )

    assert embedder(handler).embed(["a", "bb"]) == [vector_of("a"), vector_of("bb")]


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"data": [{"index": 0}]}),  # no vector
        httpx.Response(200, json=["a list"]),
    ],
)
def test_a_malformed_reply_is_an_embedding_error(reply: httpx.Response) -> None:
    with pytest.raises(EmbeddingError, match="emb-1: malformed reply") as caught:
        embedder(lambda _request: reply).embed(["a"])
    assert KEY not in str(caught.value)


def test_a_damaged_cache_file_starts_empty(tmp_path: Path) -> None:
    path = tmp_path / "v.json"
    path.write_text("{half a fi")
    cache = VectorCache(path)
    assert cache.get("emb-1", "a") is None
    cache.put("emb-1", "a", [1.0])
    cache.save()
    assert VectorCache(path).get("emb-1", "a") == [1.0]


def test_a_local_server_gets_no_authorization_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    Embedder("http://127.0.0.1:11434/v1", "local-emb", None, client=client).embed(["a"])
    assert "authorization" not in seen[0].headers
