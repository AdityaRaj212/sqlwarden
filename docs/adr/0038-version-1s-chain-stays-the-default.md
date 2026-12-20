# 0038. Version 1's chain stays the default; Bedrock models are measured and optional

- Status: Accepted (2026-12-20). Supersedes [0035](0035-bedrock-models-and-version-2-measurements.md) for the models version 2 runs on (its plan of runs and its rule for judging them stay), and [0037](0037-kimi-k2-5-joins-the-candidates.md) for the default chain and the reviewer candidates (its trial results stand)
- Date: 2026-12-20

## Context

F32 asked version 2 to move to models on Amazon Bedrock, chosen by measurement ([ADR 0035](0035-bedrock-models-and-version-2-measurements.md)). [ADR 0037](0037-kimi-k2-5-joins-the-candidates.md) set the trial: each candidate alone, with version 1's agent settings, on the 40 stage 1 tuning questions of [ADR 0025](0025-model-comparison-experiment.md), then a rule to order the chain. The trial grew in rounds, each asked for by the owner after seeing the last. Every result is in [verification](../verification.md#m9-mcp-server-and-bedrock-models); the run files are in `runs/m9/models/`.

**Round 1: the three candidates of ADR 0037** (2026-12-18). Kimi K2.5 answered 17 of 40, DeepSeek V3.2 14 and Qwen3 Next 80B 8. The best was under ADR 0037's floor of 20. They wrote about 250 output tokens per question, where version 1's DeepSeek V4.1 Flash wrote 2,668, so they had probably not reasoned.

**Round 2: reasoning switched on** (2026-12-19). On Bedrock only `reasoning_effort: high` turns reasoning on for these models. Kimi K2.5 then answered 24 and DeepSeek V3.2 15.

**Round 3: two stronger models.** GLM 5 answered 21, but 7 of its 40 questions took more than the 300 s a request may run. MiniMax M2.5 answered 13. Grok 4.3 was left out: it refuses the Chat Completions route the adapter uses.

**Models that could not be tried.** Claude Haiku 5.5, Claude Sonnet 5.5, Amazon Nova 2 Lite and Amazon Ergo 1.0 are not on the endpoint the adapter uses, and the account's organization policy refuses API-key calls to the endpoint that serves them. The same policy refused Titan embeddings ([ADR 0036](0036-embeddings-through-an-openai-compatible-endpoint.md)).

**Round 4: four models picked by the owner.** GPT-OSS 120B with reasoning answered 18, Qwen3 Coder 480B 9, Qwen3 Coder Next 7 and Devstral 2 123B 4.

**Round 5: all 150 tuning questions**, run side by side on 2026-12-20, because 40 questions could not separate the leaders:

| Model | Correct of 150 | Latency, mean | Estimated cost per 150 questions | Paid from |
|---|---|---|---|---|
| DeepSeek V4.1 Flash (OpenRouter) | 90 | 14.4 s | $0.19 | OpenRouter balance |
| Kimi K2.5, reasoning (Bedrock) | 77 | 50.1 s | $3.21 | AWS credit |
| GPT-OSS 120B, reasoning (Bedrock) | 73 | 22.5 s | $0.44 | AWS credit |

DeepSeek V4.1 Flash against GPT-OSS 120B is a measured difference (29 questions only DeepSeek got right, 12 only GPT-OSS; p = 0.012). Against Kimi K2.5 it is not quite (27 to 14; p = 0.060). The 40-question round had put Kimi K2.5 first: a sample that small cannot rank models this close.

**Chains, estimated from the single-model runs.** The second model of a chain answers only when the first fails outright, every attempt refused or in error, never when it returns wrong rows. Applying that to the saved runs gives an estimate, not a measurement:

| Chain | First model alone | Handed to the second | Second right on | Estimate |
|---|---|---|---|---|
| DeepSeek V4.1 Flash, then Gemini 3.8 Flash | 90 | 23 | 11 | about 101 of 150 |
| GPT-OSS 120B, then DeepSeek V4.1 Flash | 73 | 22 | 5 | about 78 of 150 |

The first estimate agrees with what version 1's chain measured on the held-out questions, 68.6% (240 of 350).

## Options considered

1. **Kimi K2.5, then GPT-OSS 120B, both with reasoning, on Bedrock.** Keeps F32 as written, and both models can be labelled `no_training`, so private sources could use them. But Kimi K2.5 alone answered 77 of 150, and it costs about 17 times as much as DeepSeek V4.1 Flash and is about 3.5 times slower.
2. **GPT-OSS 120B on Bedrock, then DeepSeek V4.1 Flash on OpenRouter.** Proposed by the owner to spend mostly AWS credit. About 78 of 150 by the estimate. Its second model is on OpenRouter, so private sources are no better off than in version 1.
3. **Version 1's chain: DeepSeek V4.1 Flash, then Gemini 3.8 Flash, both on OpenRouter** ([ADR 0027](0027-default-chain-deepseek-then-gemini.md)). The most accurate single model and the best chain by the estimate, the cheapest and the fastest. Paid from the OpenRouter balance, not the AWS credit, and both models stay labelled `may_train`.

## Decision

Option 3, chosen by the owner on 2026-12-20. Version 2 keeps version 1's default chain and its settings unchanged.

The basis: on all 150 tuning questions it is the most accurate, by about 23 questions in 150 by the estimate. The remaining version 2 runs cost about $5 on it, against about $5 of AWS credit and $0.60 on OpenRouter for option 2, so the owner judged the accuracy worth the spending on OpenRouter.

**Reviewer candidates.** [ADR 0033](0033-reviewer-with-one-extra-round.md)'s trial tries Kimi K2.5 and GPT-OSS 120B, both with reasoning, on Bedrock. Neither writes the SQL, since different models make different mistakes; both are paid from the AWS credit; and both can be labelled `no_training`. ADR 0033's rule for choosing between them stays.

## Consequences

- F32 changes: version 2 measures Bedrock models but does not move to them. The Bedrock models stay available in configuration, with their measured accuracy.
- Version 2 and version 1 now run on the same models, so a gain cannot come from a change of model. ADR 0035's held-out runs stay as planned, and version 2 is no longer expected to score lower for model reasons.
- The example configuration and the request limits of ADR 0027 stay. The design's raise to 10 calls comes with the reviewer in M11.
- Private sources are still refused by the default chain, as in version 1. A chain of Bedrock models labelled `no_training` is the way to serve them, at the accuracy measured here.
- Hosted models change. DeepSeek V4.1 Flash answered 92 of the same 150 questions on 2026-12-14 and 90 on 2026-12-20 (p = 0.86), so it has been steady so far. Runs that are compared are still made within a few days of each other.
