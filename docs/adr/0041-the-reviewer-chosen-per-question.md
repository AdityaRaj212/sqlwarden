# 0041. The reviewer is chosen per question

- Status: Accepted (2026-12-22)
- Date: 2026-12-22

## Context

[ADR 0033](0033-reviewer-with-one-extra-round.md) made the reviewer a configuration setting, `agent.review`. Run D found no measurable difference on BIRD ([verification](../verification.md#run-d)), so it ships off. But the reviewer's value depends on the question: an answer someone will act on is worth 30 more seconds and another model's opinion, and a quick look is not. The owner asked on 2026-12-22 that the person asking choose for each question.

Version 1 lets a request carry only a source name, a question and a hint (F18, S15): a request must never choose a connection, a model, a policy or a limit, because the question can be hostile.

## Options considered

1. **Configuration only** (ADR 0033 as it stands). Safe and simple, but the person who knows whether an answer matters can't use that knowledge.
2. **A per-request switch for the configured reviewer** in the API, the command line and the page.
3. **The same, and also in MCP.** An assistant would then decide by itself to switch on a slower, costlier step, for a person who never saw the choice.
4. **A per-request reviewer model.** It would let a request pick a model, which F18 and S15 forbid.

## Decision

Option 2. `POST /v1/ask` and `POST /v1/retry` take an optional `review`, `true` or `false`; left out, `agent.review` decides. The command line takes `--review` or `--no-review`. The page shows a checkbox for a source with an available reviewer, set to the default. MCP requests use the default, and ADR 0031's tool arguments are unchanged.

The switch cannot widen anything:
- the reviewer model is the configured one;
- the data policy still decides whether the source may reach it (S21);
- `review_rows` still decides whether rows are shown (S33);
- the request limits still count its calls (S30).

`review: true` without a `review` section is refused (400 in the API, exit 2 on the command line), not quietly ignored: the person asked for something that cannot happen. A source whose policy rules the reviewer out gets "not reviewed", as before; `/v1/sources` says beforehand whether a reviewer is available for each source.

The choice is not inside the retry token: a retry may choose again, and nothing about it needs a signature.

## Consequences

- The only request field that changes behavior is a switch for a step that can only add a model call; it cannot read more data, reach another model or lift a limit.
- Turning the reviewer off for one question is allowed even when the operator set it on. It fails open by design (ADR 0033), so it was never a safety control; an operator who needs every answer reviewed would need a new setting.
- Measurements are unchanged: evaluation runs use the configuration, as before.
