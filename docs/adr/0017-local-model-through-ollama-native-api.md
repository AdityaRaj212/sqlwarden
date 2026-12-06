# 0017. Reach the local model through Ollama's native API

- Status: Approved
- Date: 2026-12-05

## Context

[ADR 0016](0016-default-models-and-evaluation-model.md) says sqlwarden reaches the local model through the OpenAI-compatible adapter of [ADR 0010](0010-model-router-and-fallback.md), "so it needs no extra code path". M0 found that Ollama's default context silently cuts BIRD prompts, so the pinned model is used with an 8,192-token context set on every call ([verification.md](../verification.md#local-model)).

Checked at the start of M1 against Ollama 0.40.21 with the longest official baseline prompt (question 176, 5,245 tokens):

| Call | Prompt tokens processed |
|------|-------------------------|
| OpenAI-compatible `/v1/chat/completions` | 2,050, no error |
| The same with `options.num_ctx` 8,192 (not part of that API) | 2,050, no error: ignored |
| The same with `truncate: false` | 2,050, no error: ignored |
| Native `/api/chat` with `options.num_ctx` 8,192 | 5,245 |
| Native `/api/chat` with `num_ctx` 4,096 and `truncate: false` | HTTP 400: "request (5245 tokens) exceeds the available context size (4096 tokens)" |

So the OpenAI-compatible endpoint cannot set the context per request, and it truncates silently. The assumption in ADR 0016 does not hold.

## Options considered

1. **An Ollama adapter using the native API.** Sets `num_ctx` and `truncate: false` on every call, so an oversized prompt fails loudly instead of being cut. Reports the processed prompt token count. About as small as the OpenAI-compatible adapter (httpx, one endpoint). Cost: a third adapter type, and `truncate: false` on the chat endpoint is checked by experiment and by a test, because Ollama's API page documents it only for embeddings.
2. **Keep the OpenAI-compatible adapter; create a derived Ollama model with a Modelfile that sets `num_ctx`.** No new adapter. But the context lives outside the call, a prompt longer than it is still cut silently (the endpoint ignores `truncate`), and pointing the configuration at the base tag brings the silent truncation back. The derived model also has its own digest to record.
3. **Keep the OpenAI-compatible adapter; set `OLLAMA_CONTEXT_LENGTH` on the Ollama server.** No code, but the setting lives outside the repository and applies to every model on the machine. The same silent failure returns whenever it is forgotten.

## Decision

Option 1. The provider type `ollama` gets its own adapter calling `/api/chat`, with `num_ctx`, `temperature`, `seed`, `num_predict` and `truncate: false` taken from configuration and sent on every call. An HTTP 400 for an oversized prompt is a configuration error ([design 5.3](../design.md#53-fallback-within-a-request)): reported loudly, never retried with a cut prompt.

The OpenAI-compatible adapter is still needed for hosted endpoints such as Groq, so it moves to M5 with them. M1 builds the fake and Ollama adapters.

This changes ADR 0010's adapter list (Gemini, OpenAI-compatible, and now Ollama) and the sentence of ADR 0016 about how the local model is reached. Everything else in both stays.

## Consequences

- An oversized prompt is an error, not a silently worse answer, at evaluation time and in normal use.
- One more adapter to maintain; it is small and tested with a fake HTTP transport.
- `truncate: false` on `/api/chat` rests on observed behaviour of the pinned Ollama version. A test marked to run only on request checks it against a running Ollama, so an upgrade that changes it is caught.
- The model configuration gains Ollama fields (context length, seed); the design's example in section 5.1 changes `provider: openai_compatible` to `provider: ollama` for the local model.
- `docs/plan.md` changes: M1 builds the fake and Ollama adapters; M5 adds the OpenAI-compatible adapter with the Gemini adapter.
