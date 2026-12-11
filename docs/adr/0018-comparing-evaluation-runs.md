# 0018. Comparing evaluation runs question by question

- Status: Approved. The scope of its rule for defaults is narrowed by [0023](0023-defaults-rule-covers-optional-items-only.md)
- Date: 2026-12-09

## Context

[ADR 0013](0013-evaluation-methodology.md) says small differences may be noise and that "runs are repeated where cost allows". M4 showed that repeating a run measures nothing here. The evaluation model runs at temperature 0 with a fixed seed, and the M4 baseline produced the same SQL as the M3 baseline for all 150 tuning questions ([verification.md](../verification.md#results-on-the-tuning-split)).

The uncertainty that remains is which questions happen to be in the set. In M4 the agent answered 9 questions correctly and the baseline 12. Only 9 questions differed (3 only the agent got right, 6 only the baseline), and nothing in the repository says whether such a split could be chance. Upcoming accuracy work (ADRs 0019 and 0020) will be judged by the same kind of comparison, so the rule has to exist before those runs.

## Options considered

1. **A paired comparison over questions.** Both runs answer the same questions, so count the questions where they disagree. An exact two-sided McNemar test on those counts says how often chance alone would give a split at least that uneven. A paired bootstrap over questions gives an interval for the difference in execution accuracy. Standard library only. It measures question-sampling noise, which is the noise left at temperature 0.
2. **Compare the two accuracies as independent proportions.** Simpler, but it ignores that the same questions were asked, so the interval is wider than it should be.
3. **Repeat each run at temperature above 0 with several seeds.** Measures how much the model's own randomness moves the result. That is a different question from the one we need answered, it multiplies run time (an agent run is about an hour of model time), and the evaluation profile is temperature 0.
4. **Judge by eye.** What M4 had to do. It cannot tell a real difference from chance.

## Decision

Option 1. A script, `scripts/compare_runs.py`, takes two run directories and:

- refuses unless both runs are complete and have the same question IDs and the same gold limits;
- prints the 2×2 table (both correct, only the first, only the second, neither), the exact McNemar p-value, and a 95% paired bootstrap interval for the difference (10,000 resamples, fixed seed, both printed);
- prints how outcomes moved between the runs (for example, database error to wrong rows), per question ID.

The rule for reporting, fixed before any of the runs it will judge:

- A difference is called **measured** only when p < 0.05. Otherwise it is reported as **no measurable difference**, with the counts.
- When two configurations show no measurable difference, the simpler and cheaper one becomes the default setting. A required feature (such as F1) stays available behind its setting.
- Tuning-split results choose the configuration. The held-out run of M7 checks the chosen configuration once, and is not used for choosing.

## Consequences

- Statements like "the agent is worse" need evidence, and the M4 results can be re-read with the script without rerunning anything.
- With 150 questions, only differences of many questions will be measured. Most small effects will read as "no measurable difference". That is honest, but it means some real improvements cannot be shown on this split.
- Several ablations on the same 150 questions make it likely that one shows p < 0.05 by chance. This is why the held-out run confirms the final choice.
- Noise from small prompt changes (one word changes a reply at temperature 0) remains unmeasured. It is a known gap.
