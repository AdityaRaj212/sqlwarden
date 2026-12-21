# 0039. Embedding models for the search test

- Status: Accepted (2026-12-21). Superseded by [0040](0040-knowledge-on-with-hybrid-search.md) for the model used when answering
- Date: 2026-12-20

## Context

[ADR 0036](0036-embeddings-through-an-openai-compatible-endpoint.md) chose Gemini embeddings through the OpenAI-compatible `/embeddings` route, with the model `gemini-embedding-2`. When M10's search test first ran on 2026-12-20, that model refused every call with HTTP 403, "Access requires an eligible paid billing account in a supported region". It refused on both of the project's Gemini keys, the free one and the paid one. The older stable model, `gemini-embedding-001`, answered on both keys through the same route, with 3,072-dimension vectors.

The adapter also met a smaller difference: Gemini's reply leaves out each vector's `index` field, which the OpenAI format includes. The adapter now keeps the reply's order when no item has an index. That is a code fix, not a decision, and a test covers it.

The search test ran with `gemini-embedding-001` and keyword search won ([verification](../verification.md#search-test)). So no embedding model is used when the agent answers questions. The model's name matters for the record of what was measured, and for anyone who turns embeddings on later.

After the runs, the owner asked whether a stronger embedding model would change the result (2026-12-21). OpenRouter serves embedding models through the same OpenAI-compatible route and key as its chat models, including `qwen/qwen3-embedding-8b`, near the top of recent retrieval leaderboards, and `google/gemini-embedding-2`. Bedrock's OpenAI-compatible endpoint offers no embeddings route, and its other endpoint is closed to API keys on this account ([ADR 0036](0036-embeddings-through-an-openai-compatible-endpoint.md)).

## Options considered

1. **`gemini-embedding-001`.** Works now on both keys, through the same adapter. It is an older model, so it may rank a little worse than `gemini-embedding-2` would have.
2. **Get access to `gemini-embedding-2`.** The error suggests a billing or region condition on the account. Finding and meeting it has no known cost or time, and the test would wait.
3. **Another provider,** such as a local model on Ollama. Another setup step, for a challenger that may lose anyway.

## Decision

Option 1 for the first round: `gemini-embedding-001`, on the free key, for BIRD's public hints and questions.

**A second round, fixed before it runs (2026-12-21).** The same test, with `qwen/qwen3-embedding-8b` and `google/gemini-embedding-2` through OpenRouter, and `gemini-embedding-001` again from the cache. Each model brings two challengers, embeddings and hybrid, so six challengers in all, counting the first round's. To keep the chance of a false win at 5% across all of them, each must beat keyword search with p < 0.05 / 6 (about 0.0083) and more hits; the first round's results fail this threshold too, so its outcome stands. k stays as the first round chose it, since it depends on keyword search alone. If several pass, the one with more hits wins, and a tie goes to embeddings alone. Building the winner into the agent would be a separate decision. Everything else in ADR 0036 stands: the adapter, the configuration, the data policy and the cache. The cache key includes the model's name, so a later change of model embeds everything again.

## Consequences

- The second round ran on 2026-12-21. No challenger passed: the best, hybrid search with `gemini-embedding-2`, found 96 hints against keyword search's 89 (9 against 2, p = 0.065). Keyword search stays ([verification](../verification.md#search-test)).
- Keyword search won, so the served path makes no embedding calls and needs no embedding key (S21 holds without an embedding model).
- If embeddings are tried again, for example in the pgvector stretch goal, the model can be revisited then, under a new ADR.
- When this ADR is accepted, ADR 0036's status line is updated to point here, for the embedding model only.
