# 0026. Gemini 3.8 Flash as the evaluation model, and how follow-up runs are judged

- Status: Accepted (2026-12-15). Superseded by [0035](0035-bedrock-models-and-version-2-measurements.md) for the evaluation model in version 2; its rule for judging runs stays
- Date: 2026-12-14

## Context

[ADR 0016](0016-default-models-and-evaluation-model.md) pinned a local model, Qwen2.5-Coder 7B through Ollama, as the evaluation model: free, deterministic and private. It answered 8 of the 150 tuning questions correctly with the agent's default settings, and 12 with the baseline prompt in M4. At that level, no part of the agent showed a measurable effect (M4, M4b), so the project cannot say whether its accuracy layers help.

The model comparison of [ADR 0025](0025-model-comparison-experiment.md) found a capable model. On the 150 tuning questions, Gemini 3.8 Flash through OpenRouter's paid tier answered 109 correctly in each of two identical runs (72.7%), measurably ahead of DeepSeek V4.1 Flash 1017 (92 and 94; over both runs 38 questions against 20, p = 0.025). It cost about $0.96 per run of 150 questions at the price read on 2026-12-11; the price doubles on 2027-01-01.

Three facts shape how this model can be used for evaluation:

- **It is not deterministic.** Between its two identical runs, 20 of 150 questions changed result (10 each way, p = 1.0). Totals look stable; single questions do not.
- **It can change.** A hosted model has no digest to pin. The host can also change; OpenRouter routes to whichever host it chooses unless told otherwise.
- **Each run costs money.** The owner's budget (2026-12-14) is the OpenRouter credit, $12.51 on that date.

Two questions remain open after ADR 0025 and need this model to answer them: does the agent beat the baseline prompt on a capable model, and do M4b's layers (values, rules, examples) help it?

## Options considered

1. **Keep the local model for evaluation.** Free and reproducible, but at 5% accuracy no effect of interest is measurable. The project's accuracy claims would stay unshown.
2. **Gemini 3.8 Flash through OpenRouter, pinned to Google AI Studio.** The best model measured, and the route ADR 0025 measured. Costs money, and its answers vary from run to run.
3. **DeepSeek V4.1 Flash 1017.** About a fifth of the cost, but measurably less accurate. Results on it would not describe the model the project recommends.
4. **Gemini 3.8 Flash through Google's paid API directly.** The same model, but a different route and bill from the runs it would be compared with, and a second paid account to manage.
5. **Gemini 3.8 Flash on OpenRouter's flex tier (`google-ai-studio/flex`).** Half the price, but a different service tier from the stage-2 runs. A paired comparison should change one thing only.

For judging a follow-up run (one setting changed, same 150 questions):

- **a. Two runs of every setting**, judged with `over_runs` at p < 0.05. Detects smaller effects, at twice the cost.
- **b. One run, judged at p < 0.05.** Cheapest, but a borderline result has no next step.
- **c. One run, a second only if the result is borderline, with a stricter threshold for each look.** Costs one run in most cases and keeps the overall chance of a false "measured" result near 5%.

## Decision

Option 2, judged by rule c.

**Evaluation model.** `gemini-3.8-flash-or` as defined in `scripts/model_comparison.yaml`: `google/gemini-3.8-flash` on OpenRouter's paid tier, pinned to `google-ai-studio` with fallbacks off, low reasoning effort, the same call limit as a free model. The local model stays the reference and the private-data option of ADR 0016's chain. This ADR changes the evaluation model only, not the served chain.

**Reproducibility.** A hosted model cannot be pinned, so each run records what can be recorded: the date of each session (`run_on`), the host that answered each call (`served_by`), the price read, the prompt template hash, and the code hash. Runs that are compared with each other are made within a few days of each other on the same route. Every reported result states the run-to-run noise measured above, so a reader can judge a difference against it.

**Judging a follow-up run (rule c).** A follow-up changes one thing against the agent's default settings and is compared with the default runs `gemini-3.8-flash-or-s2` and `gemini-3.8-flash-or-s2-repeat`:

1. **First look.** One run of the new setting on the 150 tuning questions, compared with the first default run by the exact McNemar test (ADR 0018). Below p = 0.029 the difference is measured, and the comparison stops.
2. **Stop with no measurable difference** if the questions only one side got right differ by 3 or fewer.
3. **Otherwise, second look.** A second run of the new setting. Both of its runs are compared with both default runs by `over_runs` (ADR 0025's amendment of 2026-12-13). Below p = 0.029 the difference is measured; otherwise there is no measurable difference.

The threshold 0.029 is Pocock's boundary for two planned looks (0.0294, rounded down). It keeps the overall false-alarm rate near 5% even though the data are looked at twice. The rule is fixed here, before the runs it judges.

**What is judged this way**, in this order:

- The baseline prompt (ADR 0013, unchanged template) against the agent's defaults. Reported whatever the result.
- All three M4b layers together (`all-layers`) against the defaults. If the difference is measured, each layer can then be tested on its own with the same rule (optional, about $1 a run). Defaults change only as ADR 0018's rule and [ADR 0023](0023-defaults-rule-covers-optional-items-only.md) allow.

**Held-out split.** The held-out runs stay in M7, as [docs/plan.md](../plan.md) places them: the agent, the baseline and the served chain each run once on the 350 held-out questions, on this evaluation model, after everything that changes how answers are produced is final. The result is reported whatever it is. Running them in December at the 2026 price was considered and rejected by the owner (2026-12-15): it would have been cheaper, but any later change to answers (the allowlist is an open question) would have meant running them again, and the final number should describe what ships.

## Consequences

- The project can show, or fail to show, what its agent adds on a capable model. Either result is reported.
- Results are not exactly reproducible. Rerunning a run gives a different set of correct questions; the records and the stated noise are the evidence, not a promise of the same number.
- Evaluation costs money: about $1 per 150 questions in 2026 and about $2 in 2027. A 402 (out of credit) stops a run, which can be resumed.
- With one run per setting, only effects of roughly 10 or more questions out of 150 are measurable at the first look. Smaller effects reach the second look or end as no measurable difference.
- Prompts and the BIRD data go to Google AI Studio through OpenRouter, labelled `may_train`. Only the public BIRD databases are evaluated this way; no private data source is involved.
- The held-out runs in M7 cost about twice as much as they would have in 2026: about $10 for the agent, the baseline and the chain at the 2027 price, against about $5.
- ADR 0016's status line is updated to point here once this ADR is accepted.
