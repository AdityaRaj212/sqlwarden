# 0024. One OpenAI-compatible adapter for every hosted model, Gemini included

- Status: Approved (2026-12-10, the owner's choice)
- Date: 2026-12-10

## Context

The M5 plan ([plan.md](../plan.md#m5-model-chain-and-data-policy)) gives Gemini its own adapter on Google's Gen AI SDK, a new dependency, and the other hosted models an OpenAI-compatible adapter. Design section 5.1 names the two provider types `gemini` and `openai_compatible`.

What the providers' own documentation states, read on 2026-12-10:

- **Gemini** offers an OpenAI-compatible endpoint, `https://generativelanguage.googleapis.com/v1beta/openai/`. It takes a bearer key and `reasoning_effort`, with the values `minimal`, `low`, `medium` and `high`. Thinking cannot be turned off for Gemini 3 and 4 models. Gemini 3.6 and later ignore `temperature`, and the troubleshooting page says sending it "will return `400` errors in a future release". Transient errors are 429 (a rate limit or the daily quota), 408 and 5xx.
- **Groq**'s API is OpenAI-compatible at `https://api.groq.com/openai/v1`, with a bearer key. A 429 carries `retry-after` in seconds, and 413 means the request is too large. For `gpt-oss` models, the reasoning goes in a separate `reasoning` field, not in `content`.
- **DeepSeek, OpenRouter and Cerebras** (in `.local/model-options.md`, not project docs) use the same protocol.

## Options considered

1. **One OpenAI-compatible adapter for every hosted model**, on httpx (already a dependency since M1). It needs no new dependency, and one adapter, one error mapping and one set of tests. A new OpenAI-compatible provider is a configuration change. Risk: Google's compatibility layer may lag its native API on newer features. sqlwarden uses only plain chat completions, and the Gemini-specific parameters (thinking level, safety settings) aren't needed.
2. **Google's Gen AI SDK for Gemini, as planned, plus the OpenAI-compatible adapter for the rest.** This uses Google's native API, with all its features and Google's own error types. Cost: a new dependency with its own transitive packages, and two adapters whose errors must map to the same three kinds (design 5.3).
3. **Gemini's native REST API through httpx**, without the SDK. No dependency, but it's a second request and response format to keep up to date, for no feature we use.

## Decision

Option 1, chosen by the owner.

- **Provider types:** `ollama` (ADR 0017) and `openai_compatible`. The design's `gemini` type isn't built.
- **What a model's configuration gives:** `base_url`, `model`, `api_key_env` (none for a local OpenAI-compatible server), and optionally `reasoning_effort`. `temperature` and `seed` are sent only when set, because some models reject them.
- **How errors map** to design 5.3's kinds:

| HTTP status | Kind | Router action |
|---|---|---|
| 429 | rate limited (`retry-after` kept when present) | next model, with a cool-down |
| 408, 5xx, 422, 498, timeout, connection failure | unavailable | one retry, then the next model |
| 401, 402, 403 | configuration (authentication or billing) | next model, reported loudly |
| 400, 404, 413, other 4xx | configuration (model name, request too large) | next model, reported loudly |

- **What a reply provides:** the text is `choices[0].message.content`. Reasoning in a separate field is ignored. A `finish_reason` of `length` marks the output as truncated. Token counts come from `usage.prompt_tokens` and `usage.completion_tokens` when present.

## Consequences

- No new dependency in M5. The plan's "Google Gen AI SDK" line is replaced by this ADR.
- Gemini's free and paid tiers are separate Google projects with separate keys (`api_key_env`), because billing is set per project.
- Reasoning models spend output tokens on thinking, so `max_output_tokens` must leave room for it. It's set per model in the configuration.
- If sqlwarden later needs a Gemini-only feature, a native adapter is a new ADR.
