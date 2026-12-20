# 0033. A reviewer checks each answer, with at most one extra round

- Status: Accepted (2026-12-18). Superseded by [0037](0037-kimi-k2-5-joins-the-candidates.md) for which models are tried as reviewer
- Date: 2026-12-17

## Context

F24: most wrong answers look right. In M7, 100 of the default chain's 110 wrong answers returned rows without an error. Repair ([ADR 0005](0005-agent-loop-repair-and-v2-boundaries.md)) acts only on errors, and escalation ([ADR 0027](0027-default-chain-deepseek-then-gemini.md)) only on failed attempts, so neither can catch them.

A reviewer can also do harm: it may reject a right answer and get a wrong one in its place.

The owner decided that the reviewer may see result rows, under a setting per database (2026-12-17). Until now no result row has been sent to a model.

## Options considered

1. **A separate model call after the query runs.** It sees the SQL and the result. Can be switched off and measured on its own.
2. **The writer checks itself in the same reply.** No extra call, but it cannot see the result, and its effect cannot be separated.
3. **Several answers and a vote.** Catches random slips, at three or more times the cost, and repeats any mistake most answers share.
4. **Fixed rules,** such as "warn when a join multiplies rows". Cheap and predictable, but each rule covers one kind of mistake.

For a rejected answer: **(a)** only warn, **(b)** one more attempt, **(c)** repeat until accepted.

## Decision

Option 1 with (b).

- The reviewer replies `accept` or `reject` with a reason. The reason goes to the writer as untrusted feedback.
- After the second attempt it reviews once more. If it still rejects, the answer is returned with a warning.
- If the new SQL fails or is refused, the first answer is returned with a warning. If it tries to write, the request stops.
- If the reviewer cannot be used, the answer is returned and marked "not reviewed". Reviewing is about quality, not safety, so it may fail open.
- It sees at most 5 rows, values cut to 40 characters, and only if the source's `review_rows` allows it: unset means on for public and off for private sources.
- The model is set by `review.model` and must be allowed by the source's data policy.

**Choosing the reviewer model.** The saved answers of the tuning run with version 1's setup are reviewed by each of the two Bedrock models. For each, we count wrong answers it rejects and right answers it rejects. The one with the larger difference, wrong rejected minus right rejected, becomes the reviewer. If neither difference is above zero, the reviewer is not run further: it stays off, and that is the published result.

**On by default** only if the full run with the reviewer is measurably more accurate than the run without it, by [ADR 0026](0026-evaluation-model-and-follow-up-runs.md)'s rule.

## Consequences

- Each answered question costs one extra model call, or three when the first answer is rejected.
- A few result rows of public databases now go to hosted models by default. The README and onboarding guide, which say that rows are never sent, must change in the same commit as the code.
- A stored value can carry instructions to the reviewer. At worst it causes a wrong verdict.
- An answer is no longer always the last attempt, so code that assumes it is must change.
- `accept` is not proof that an answer is right, and must not be worded that way.
