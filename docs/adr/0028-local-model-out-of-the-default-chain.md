# 0028. The local model leaves the default chain

- Status: Accepted (2026-12-15)
- Date: 2026-12-15

## Context

[ADR 0027](0027-default-chain-deepseek-then-gemini.md) set the default chain to DeepSeek V4.1 Flash, then Gemini 3.8 Flash, then the local Qwen2.5-Coder 7B through Ollama. It kept the local model for two reasons: it is the only model a private data source may use, and it is a last resort when both hosted models are unavailable.

The two chain runs on the 150 tuning questions ([verification.md](../verification.md#default-chain-deepseek-then-gemini)) show what the local model does in third place:

- It was reached on 11 of the 300 questions, always after DeepSeek and Gemini had both used their attempts or repeated their SQL. It answered 1 of them correctly (question 274, second run).
- Those 11 questions took 59 to 143 seconds each, against a median of 14 to 15 seconds.
- On its own, with the same settings, it answers 8 of the 150 correctly, against 109 for Gemini 3.8 Flash ([verification.md](../verification.md#local-only-control), [ADR 0026](0026-evaluation-model-and-follow-up-runs.md)).

Ollama runs on the owner's laptop. A machine that serves sqlwarden without Ollama would reach the local model only to fail with a connection error, after the hosted models had already failed. No hosted deployment is planned in v1, but anyone running the service needs Ollama installed today, only because of the default chain.

The example configuration's only data source, BIRD, is `public`, so it never needs the local model for policy reasons.

## Options considered

1. **Keep the local model third (ADR 0027).** Private sources work out of the box, and a request still gets an answer when OpenRouter is down. In return, every user must install Ollama and a 4.7 GB model, and a question both hosted models failed on waits another one to two minutes for an answer that is almost always wrong.
2. **Drop it from the default chain and keep it defined (the owner's proposal).** Ollama becomes optional. Hard questions fail sooner, with the hosted model's own error. A private source is refused until its owner adds a `local` or `no_training` model to the chain, or allows `may_train` for that source.
3. **Put a `no_training` hosted model in its place** (`gemini-paid` in the example configuration: `gemini-3.5-flash-lite` on Google's paid API, which ADR 0016 labelled `no_training` from Google's terms). Private sources would keep working without Ollama. But the paid key has no billing yet, and this model was not measured in ADR 0025. That is a separate decision.

## Decision

Option 2. The example configuration's default chain becomes `[deepseek-v4.1-flash, gemini-3.8-flash-paid]`. The `local` entry stays defined, with a comment on when to add it back: for private data sources, or to keep answering when OpenRouter is down.

Nothing in the code changes. The data policy already refuses a source when no model is left after filtering, before anything is sent (ADR 0011, design section 5.2). `max_model_calls` stays 8 and `max_paid_calls` stays 7: one link call and three attempts on DeepSeek, then three on Gemini, as before.

ADR 0027's other decisions stand: the order of the two hosted models, their pinned hosts, `data_use` `may_train`, the user retry in M6, and the held-out chain run in M7, which uses this chain.

## Consequences

- Ollama is no longer needed to ask a question with the example configuration. It is still needed to reproduce the M0 to M4b runs and the local reference of ADR 0025.
- A question both hosted models fail on ends at Gemini, with its error, about one to two minutes sooner. Over both tuning runs, one correct answer of 300 came from the local model. The chain's tuning runs are not repeated without it: they cannot measure a difference that size, and the held-out run in M7 measures the chain as it ships.
- Both models are reached through OpenRouter. If OpenRouter is down, the request fails as unavailable instead of falling back to a local answer.
- A private data source is refused with the example chain. The README and the configuration comment say how to allow it: add `local` (or a checked `no_training` model) to the chain. Whether to add `gemini-paid` for private sources remains an open question for a later ADR.
- Accepting this ADR replaces ADR 0027's third chain entry. ADR 0027's status line is then updated to point here.
