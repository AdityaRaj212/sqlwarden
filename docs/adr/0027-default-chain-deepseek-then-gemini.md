# 0027. Default chain: DeepSeek V4.1 Flash first, Gemini 3.8 Flash when it fails

- Status: Accepted (2026-12-14); the local model's place in the chain is superseded by [0028](0028-local-model-out-of-the-default-chain.md)
- Date: 2026-12-14

## Context

[ADR 0016](0016-default-models-and-evaluation-model.md) set a starting chain: Groq free, Gemini free, the local model, then Gemini Flash-Lite paid. It left the published order to M5's measurements. Those are now in ([ADR 0025](0025-model-comparison-experiment.md), stage 2, 150 tuning questions, two runs each, agent defaults):

| Model (OpenRouter paid, pinned host) | Correct | Time per question, median / p95 | Cost per 1,000 questions, 2026 / from 2027-01-01 |
|---|---|---|---|
| Gemini 3.8 Flash (`google-ai-studio`) | 109, 109 | 7 s / 20 s | $6.40 / $12.80 |
| DeepSeek V4.1 Flash 1017 (`deepinfra/fp8`) | 92, 94 | 17 s / 63 s | $1.20 / $1.20 |

Gemini is measurably more accurate (38 questions against 20 over both runs, p = 0.025). DeepSeek is about five times cheaper now and ten times cheaper from 2027, but slower. The free tiers' daily caps stopped every free candidate short of the 150 questions.

The router already escalates (ADR 0010, design 5.3): when a model uses its `max_attempts` or repeats its SQL, the next model of the chain gets the next prompt, with the last SQL and what was wrong with it. A security stop never escalates. An answer that runs and returns rows, even wrong ones, is final.

In DeepSeek's two runs, 22 and 23 of the 150 answers ended with a visible failure, almost all rejected by the allowlist after every repair. In the first run: PostgreSQL's own `~` regex operator 9 times (sqlglot names it `REGEXP_LIKE`; the allowlist, calibrated on the tuning split's reference SQL, does not list it), other functions not on the list (`LEFT`, `REGEXP_REPLACE`), functions from other dialects (`GROUP_CONCAT`, `EXPLODE`), and 3 replies with no SQL. A further 33 and 35 answers ran and were wrong without any sign of it.

An estimate from the existing records, taking Gemini's own answer wherever DeepSeek failed visibly, gives 104 and 110 correct, against Gemini's 109 and 109, with about 15% of questions escalated. It is an estimate, not a measurement: in a real chain Gemini continues from DeepSeek's last SQL and tables instead of starting afresh.

## Options considered

1. **Gemini 3.8 Flash first.** The most accurate model and the fastest answer. Costs about five times more now and ten times more from 2027.
2. **DeepSeek first, Gemini when DeepSeek fails visibly (the owner's choice).** Close to Gemini's accuracy in the estimate, at about a third of Gemini's cost now and a quarter from 2027. Most answers are slower (median 17 s against 7 s), and an escalated question takes DeepSeek's attempts plus Gemini's.
3. **Keep free tiers first (ADR 0016).** No cost per call, but daily caps that a busy day exhausts: by 2026-12-14, Gemini 3.8 Flash's own free tier had let it finish only 18 of its 40 stage-1 questions.
4. **DeepSeek only.** Cheapest, but measurably less accurate, with no second chance on a dialect error.

## Decision

Option 2. The example configuration's default chain becomes:

| Order | Model | `data_use` | Why it is here |
|---|---|---|---|
| 1 | DeepSeek V4.1 Flash 1017, OpenRouter paid, pinned to `deepinfra/fp8` | `may_train` | Cheap; answers most questions |
| 2 | Gemini 3.8 Flash, OpenRouter paid, pinned to `google-ai-studio` | `may_train` | More accurate; takes over when DeepSeek's attempts run out or it repeats itself |
| 3 | Local Qwen2.5-Coder through Ollama | `local` | The only model a private data source may use; a last resort when both hosted models are unavailable |

The free hosted models stay defined in the example configuration, out of the default chain, for anyone who prefers no cost.

**Limits per request (S17).**
- `max_paid_calls` rises from 3 to 7: one link call and three attempts on DeepSeek, then three attempts on Gemini.
- `max_model_calls` stays 8, and the deadline stays 300 s. The chain run below checks whether the deadline cuts escalated questions short.
- At the prices above, the most a request can spend is about $0.03. That is 7 calls at the output limit, almost all of it Gemini's.

**`data_use` stays `may_train`** for both models: the hosts' terms are not yet checked, so the conservative label applies (ADR 0016's labelling rule). Private data sources therefore keep the local model only, as before.

**A retry from the user**, when an answer looks wrong, starts the same question at the model after the one that answered. The request can still not name a model, policy or limit (S15): the next model comes from the configured chain. It is designed and built with the API in M6, linked in the audit log to the request it retries, and counted against the same limits.

**Measurement.** The chain is measured, not taken from the estimate above:
- one chain run on the 150 tuning questions, compared with Gemini alone by [ADR 0026](0026-evaluation-model-and-follow-up-runs.md)'s rule, reporting how often it escalated, its time and its cost;
- one chain run on the held-out questions, made with ADR 0026's held-out runs.

If the chain is measurably less accurate than Gemini alone, the order is revisited in a new ADR.

## Consequences

- A typical question costs about $0.002 instead of about $0.006 in 2026, or $0.013 from 2027. The chain run measures the real figure.
- Most answers take longer. Users who need speed more than cost can put Gemini first; only the configuration changes.
- About a fifth of DeepSeek's answers are wrong without any sign. Escalation cannot catch them; only a user retry (M6) can. The README states this.
- No code change for escalation: it is the router's existing behaviour. Configuration and limits change, and M6 adds the retry.
- A hosted model or its price can change. The DeepSeek version is pinned by its dated ID, and both hosts are pinned with fallbacks off; Gemini has no dated ID.
- Accepting this ADR replaces ADR 0016's default chain. ADR 0016's status line is then updated to point here, with ADR 0026 for its evaluation model.
