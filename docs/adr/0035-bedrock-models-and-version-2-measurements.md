# 0035. Models on Amazon Bedrock, and how version 2 is measured

- Status: Accepted (2026-12-18). Superseded by [0037](0037-kimi-k2-5-joins-the-candidates.md) for the candidates and the rule that orders the chain, and by [0038](0038-version-1s-chain-stays-the-default.md) for the models version 2 runs on. Supersedes [0026](0026-evaluation-model-and-follow-up-runs.md) for the evaluation model in version 2 (its rule for judging runs stays). Superseded by [0040](0040-knowledge-on-with-hybrid-search.md) for the knowledge default
- Date: 2026-12-17

## Context

F32: version 2 moves to models on Amazon Bedrock. Facts read from AWS's public pages on 2026-12-17, none tried yet:
- Its `bedrock-mantle` endpoint accepts the chat format that [ADR 0024](0024-one-openai-compatible-adapter-for-hosted-models.md)'s adapter sends, with an API key.
- AWS says prompts are not used for training or shared with model providers. So its models can be labelled `no_training` and serve private sources, which the models of [ADR 0027](0027-default-chain-deepseek-then-gemini.md) cannot.
- Gemini is not on its price list, so version 1's published scores cannot be compared directly with scores on Bedrock.

Both the model and the features change in version 2. Without care, a gain from one would be credited to the other.

## Options considered

**Candidates.** On the 40 stage 1 questions of [ADR 0025](0025-model-comparison-experiment.md), DeepSeek V4.1 Flash answered 24 and GPT-OSS 120B, on Groq, 11.
1. **DeepSeek V3.2 and Qwen3 Next 80B.** An older relative of a model that did well, and a cheaper one not measured yet.
2. **GPT-OSS 120B.** The cheapest of the three, but it scored low.
3. **Claude on Bedrock.** Sold there by Anthropic through AWS Marketplace, so it is billed differently.

**Held-out questions.** Use them again, or find a new benchmark. The candidates found keep their reference answers private, and need new databases.

## Decision

**Candidates:** option 1.

**Choosing.** Each model runs alone, with version 1's settings, on the same 40 stage 1 questions.
- The one with more correct answers goes first in the chain and the other second. If they are within 2, the cheaper one goes first.
- If the better one answers fewer than 20 of the 40, the work stops and the owner decides whether to stay with the models of ADR 0027.

**Runs on the 150 tuning questions**, all on the chosen chain:

| Run | Hints | Reviewer | Shows |
|---|---|---|---|
| A | Handed over | Off | Version 1's setup; the upper limit for retrieval |
| B | None | Off | What is lost without hints |
| C | Retrieved | Off | What knowledge search recovers (C against B) |
| D | Retrieved | On | What the reviewer adds (D against C) |

If run C shows that knowledge does not help, run D is made without it and compared with B. Run D is made only if a reviewer model passes the trial of [ADR 0033](0033-reviewer-with-one-extra-round.md).

Each comparison is judged by ADR 0026's rule: p < 0.029 at the first look, and a second run only if the result is unclear.

**Runs on the 350 held-out questions**, once each, after all code that affects answers is final:
1. Version 1's setup without hints (as B).
2. Version 2's final setup, with its measured defaults. If neither feature became a default, this run is the same as the first and is not made.
3. Version 1's setup with hints (as A).

The main result is the second against the first.

## Consequences

- Accuracy may be lower than version 1's published 68.6% simply because the models differ. The README must show version 2's numbers beside run 3, not beside version 1's.
- The held-out questions are used a second time. No setting was tuned on them, but version 2's features were chosen after seeing version 1's totals on them. The results say so.
- Hosted models change over time, so runs that are compared are made within a few days of each other.
- The final default chain is recorded in a short ADR after the 40-question runs, superseding ADR 0027.
- Every paid run has a spending limit and can be resumed.
