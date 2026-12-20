# 0037. Kimi K2.5 joins the candidates, and the chain is chosen by accuracy and cost

- Status: Accepted (2026-12-18). Superseded by [0038](0038-version-1s-chain-stays-the-default.md) for the default chain and the reviewer candidates. Supersedes [0035](0035-bedrock-models-and-version-2-measurements.md) for the candidates and the rule that orders the chain, and [0033](0033-reviewer-with-one-extra-round.md) for which models are tried as reviewer. The rest of both stays
- Date: 2026-12-18

## Context

[ADR 0035](0035-bedrock-models-and-version-2-measurements.md) chose two low-priced candidates, DeepSeek V3.2 and Qwen3 Next 80B, and put the more accurate first. The owner asked on 2026-12-18 to add one stronger model: Bedrock offers larger models, and a strong model may be worth its price as a fallback or a reviewer.

The models on `bedrock-mantle` were listed on 2026-12-18 ([verification](../verification.md#bedrock-check)). Prices are Bedrock's list prices for US East, standard tier, read the same day:

| Candidate | Price per million tokens, in / out | Billed |
|---|---|---|
| OpenAI GPT-6 family | from $2 / $10, and up | Sold by OpenAI through AWS Marketplace |
| Kimi K2.5 (`moonshotai.kimi-k2.5`) | $0.60 / $3.00 | By AWS |
| GLM 5 (`zai.glm-5`) | No US East price found | By AWS |
| Mistral Large 3 | No US East price found | By AWS |

For comparison, DeepSeek V3.2 costs $0.62 / $1.85.

## Options considered

1. **Kimi K2.5.** Its price is known, it is billed by AWS like the other two candidates, and it answered the check call through the existing adapter unchanged.
2. **A GPT-6 model.** Probably the strongest, but billed differently through Marketplace, like Claude ([ADR 0035](0035-bedrock-models-and-version-2-measurements.md)), and several times the price.
3. **GLM 5 or Mistral Large 3.** Billed by AWS, but their price could not be confirmed.

**Ordering the chain.** ADR 0035's rule looks only at accuracy, and settles near-ties by price. With a pricier model in the trial, accuracy alone would put it first even when a cheap model is nearly as good. Version 1's design is the reverse: a cheap model answers most questions and a stronger one takes over when it fails ([ADR 0027](0027-default-chain-deepseek-then-gemini.md)).

## Decision

Option 1. Three candidates: DeepSeek V3.2, Qwen3 Next 80B and Kimi K2.5. Whether Kimi K2.5 is stronger here is what the trial measures, not an assumption.

**The trial.** As in ADR 0035: each model alone, with version 1's settings, on the same 40 stage 1 questions. A model's cost is the tokens it used in the trial times its list price on the day, because models differ in how much they write.

**The chain holds two models:**
- The **best** model has the most correct answers. On a tie, the lower cost wins.
- **First** is the lowest-cost model within 2 correct answers of the best. That may be the best model itself.
- **Second** is the best model, if it is not first. Otherwise it is the most accurate of the other two, with a tie going to the lower cost.
- If the best model answers fewer than 20 of the 40, the work stops and the owner decides, as in ADR 0035.

**The reviewer trial** of ADR 0033 tries all three candidates, with ADR 0033's rule for choosing among them.

## Consequences

- The trial and the reviewer trial each cost one model more.
- A difference of 2 in 40 questions is within noise. The rule only uses it to prefer the cheaper model, as ADR 0035 did.
- The third candidate stays in the example configuration, outside the chain.
- The short ADR that records the new default chain, planned in ADR 0035, applies this rule.
