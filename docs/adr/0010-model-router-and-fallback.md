# 0010. Own model router with fallback

- Status: Approved; adapter list partly superseded by [0017](0017-local-model-through-ollama-native-api.md) (adds an Ollama adapter)
- Date: 2026-12-04

## Context

F15, S13, S14, S17: use free models first, fall back within a request, and switch models by configuration.

## Options considered

1. **Own router with two adapters: Gemini and OpenAI-compatible HTTP.**
2. **A multi-provider library such as LiteLLM.** Broad coverage, but a large dependency in the path that decides where data goes.
3. **A separate gateway service.** Another component to run.
4. **One OpenAI-compatible adapter only, using it for Gemini too.** Less code, but depends on a compatibility layer for the primary provider.

## Decision

Option 1.

- An ordered chain from configuration, filtered by data policy before any call.
- Rate limit or quota: next model, with a cool-down. Timeout or server error: one retry, then next. Authentication or configuration error: next, reported loudly.
- Repairable SQL failures up to a per-model limit: escalate with the last SQL and reason. Security violations and database outages stop the request.
- Per-request limits on attempts, paid calls and time.

## Consequences

- Fallback behaviour is small, explicit and testable with fake adapters.
- A provider that fits neither adapter needs new code.
- No daily spending cap in v1; teams set billing limits with the provider. Cool-down state is lost on restart.
- Results can differ between requests depending on which model answered, so responses and audit name it.
- The default models and the evaluation model are chosen in [ADR 0016](0016-default-models-and-evaluation-model.md).
