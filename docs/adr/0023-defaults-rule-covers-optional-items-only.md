# 0023. ADR 0018's rule for defaults covers optional prompt items, not the agent's core parts

- Status: Approved (2026-12-10, the owner's decision). Supersedes [0018](0018-comparing-evaluation-runs.md) for the scope of its rule for defaults only
- Date: 2026-12-10

## Context

[ADR 0018](0018-comparing-evaluation-runs.md) fixed a rule before the M4b runs: when two configurations show no measurable difference, the simpler and cheaper one becomes the default, and a required feature stays available behind its setting.

The M4b runs ([verification.md](../verification.md#m4b-measured-accuracy-work)) found no measurable difference for any comparison. The rule was applied to the three items M4b added (`values`, `rules`, `examples`), which are now off by default.

Read literally, the rule also covers M4's parts. Without the semantic layer, without linking and without repair, the M4 agent showed no measurable difference. The full agent, with every part on, also ties the baseline (12 against 12, p = 1) at about 2.3 times its model time (3,822 s against 1,629 s). Applied in full, the rule would make the default the baseline: the plain schema, one model call, no repair.

## Options considered

1. **Apply the rule to everything.** It's consistent with the text of ADR 0018. But `sqlwarden ask` would no longer be the agent of the requirements: F1 (semantic layer) and F2 (agent loop) would exist only behind settings.
2. **Apply it to the optional prompt items only, and keep M4's parts on.** The rule chooses among optional additions to the prompt. The agent's core parts are part of what the product is, and they also do work the tuning score doesn't count. For example, repair turns database errors into answers that run, and the semantic layer carries descriptions a team writes for its own database. The cost is a default that isn't the cheapest one measured.
3. **Postpone the M4 defaults until M5's hosted models are evaluated.** Possibly better informed, but it leaves the defaults undecided, and M5's chain evaluation isn't designed to answer this question.

## Decision

Option 2, decided by the owner. ADR 0018's rule for defaults applies to optional items added to the prompt for accuracy (`values`, `rules`, `examples`, and later items of the same kind). It does not apply to the semantic layer, linking or repair, which stay on by default (`semantic: true`, `linking: true`, `max_attempts: 3`). Everything else in ADR 0018 stands: the comparison script, the threshold, the reporting rule, and held-out data checking the choice once.

## Consequences

- `sqlwarden ask` stays the agent of F1 and F2. Its cost against the baseline is reported, not hidden: the full agent takes about 2.3 times the model time, with no measured gain on the tuning split with the local 7B model.
- The default configuration (M4's parts on, the three M4b items off) has not been run as a whole at the 16,384-token context. The closest measured run is the M4 agent (9 correct, at 8,192 tokens, with sample values dropped for 12 questions).
- The rule's scope is now written down before the next runs, as ADR 0018's rule was.
- If a later evaluation (M5's hosted models, M7's held-out run) shows the agent's parts doing harm, that is a new decision with its own ADR.
