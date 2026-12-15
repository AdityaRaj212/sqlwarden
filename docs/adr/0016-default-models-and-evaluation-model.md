# 0016. Default models: a local model for evaluation, free hosted models first for questions

- Status: Approved; how the local model is reached is superseded by [0017](0017-local-model-through-ollama-native-api.md) (native Ollama API, not the OpenAI-compatible adapter); the default chain is superseded by [0027](0027-default-chain-deepseek-then-gemini.md); the evaluation model is superseded by [0026](0026-evaluation-model-and-follow-up-runs.md)
- Date: 2026-12-04

## Context

The owner wants to build, test and evaluate sqlwarden at minimal cost, free where possible, with good accuracy. [ADR 0010](0010-model-router-and-fallback.md) decides how the model chain works. This ADR decides which models are in it by default, and which model is pinned for evaluation ([ADR 0013](0013-evaluation-methodology.md)).

Evaluation is the heaviest use. Every Mini-Dev question is asked once per configuration (baseline, agent, each ablation), and repairs add calls.

What the providers state, read on 2026-12-04. Terms and limits change, so they are checked again before first use.

| Option | Cost | Stated limits | Data use |
|--------|------|---------------|----------|
| Gemini API, free tier (for example `gemini-3.8-flash`, `gemini-3.5-flash-lite`) | Free | Not published. Shown per project in AI Studio; "not guaranteed" | "Used to improve our products": Yes |
| Gemini API, paid, `gemini-3.5-flash-lite` | $0.30 input, $2.50 output per million tokens | By usage tier | "Used to improve our products": No |
| Groq (`openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`) | Free plan offered | Page lists 30 requests a minute, 1,000 a day, 8,000 tokens a minute and 200,000 a day as base limits. Free-plan figures to be confirmed in the console | Not retained by default, except up to 30 days for abuse monitoring. Zero retention can be enabled. Training is not addressed |
| OpenRouter `:free` models | Free | 20 requests a minute; 50 a day, or 1,000 after buying 10 credits | Depends on the serving provider. An account setting excludes providers that train |
| Cerebras | A one-time $5 credit that expires after 30 days | Not checked | Not checked |
| Local open-weight model through Ollama | Free; runs on the developer's machine | Hardware only | Never leaves the machine |

There is no published BIRD result for any of the hosted free models in our setup. For small open-weight models, one study ([arXiv 2606.29733](https://arxiv.org/abs/2606.29733): BIRD dev, SQLite, 16-bit weights, zero-shot) reports execution accuracy of 42.63% for Qwen2.5-Coder-7B and 52.02% for Qwen2.5-Coder-14B, the best of the families it tested at those sizes. Its setup differs from ours (split, engine, quantization), so these are background only and are never reported as sqlwarden results.

The development machine has 16 GB of memory (Apple M4).

## Options considered

1. **A pinned local model for evaluation. The default chain is free hosted models, then the local model, then one cheap paid model.**
2. **Gemini free tier as the main and evaluation model (the Phase 0 choice).** Free, but the daily allowance is unpublished and may not complete a run. Prompts may be used for training, and Google can change or retire the model.
3. **Groq's free plan as the evaluation model.** Larger models than the laptop can run, but 200,000 tokens a day covers only part of a run per day. Hosted models can also leave a free plan, which breaks reproducibility.
4. **OpenRouter free models.** 50 requests a day without a purchase, and the serving provider can differ between requests.
5. **Paid only (Gemini Flash-Lite).** Cheap per call, but every run costs money and the model can still change.
6. **A larger local model (32B, or `gpt-oss-20b`).** Does not fit, or barely fits, in 16 GB.

## Decision

Option 1.

**Evaluation model.** Qwen2.5-Coder-Instruct through Ollama: the 14B model if milestone M0 shows that it fits in memory with the context length BIRD prompts need, at a usable speed; otherwise the 7B model. The tag, digest, quantization, context length and Ollama version are recorded with every run. The baseline, the agent and every ablation use this model.

**Default chain** in the example configuration:

| Order | Model | `data_use` | Why it is here |
|-------|-------|------------|----------------|
| 1 | Groq `openai/gpt-oss-120b`, free | `may_train` | A larger model than the laptop runs, with a published daily allowance |
| 2 | Gemini `gemini-3.8-flash`, free | `may_train` | A second free provider when the first is rate limited |
| 3 | Local Qwen2.5-Coder through Ollama | `local` | Free and unlimited, and allowed for private data |
| 4 | Gemini `gemini-3.5-flash-lite`, paid | `no_training` | The cheapest paid model checked; per-request limits cap its use |

With the data policy of [ADR 0011](0011-data-policy-and-sample-values.md), a public data source tries 1, 2, 3, then 4. A private data source gets 3, then 4, so it has a free option before paying.

- Model IDs are configuration, checked when first used (M0 for the local model, M5 for hosted ones).
- The order of 1 to 3 is a starting point. The M5 chain run on the tuning split sets the published default order, from measured results.
- Labelling rule: a provider whose terms do not say that prompts are excluded from training is labelled `may_train`. This is why Groq is `may_train` although it does not retain data by default.
- M0 checks that a full BIRD prompt reaches the local model whole, not cut short by a context-length setting.
- Ollama is a new external tool, approved by accepting this ADR. It is not a Python package, so ADR 0002's table is unchanged. sqlwarden reaches it through the OpenAI-compatible adapter, so it needs no extra code path. The model's license is checked in M0.

## Consequences

- Development, tests and evaluation need no API key and no budget. A paid evaluation run becomes an optional comparison.
- Absolute accuracy will be lower than with large hosted models. The project's claims are the agent's improvement over the baseline on the same model, and the safety results.
- Evaluation is slower on a laptop than through an API. M0 measures this, and runs are sized to fit.
- Results depend on quantization and the Ollama version, so both are recorded.
- Free hosted limits and terms change without notice. The router treats an exhausted quota as a rate limit, and a change needs only configuration.
- The OpenAI-compatible adapter (httpx) moves to M1 and the Gemini adapter to M5.
- The Phase 0 answer "Google Gemini API first" is replaced. Gemini stays in the chain as a free and a paid option.
