# 0025. A paced, two-stage comparison of hosted models on the tuning split

- Status: Accepted (2026-12-15); its rule for choosing the paid model and its position in the chain is superseded by [0027](0027-default-chain-deepseek-then-gemini.md)
- Date: 2026-12-11

## Context

The first chain run and its local-only control ([verification.md](../verification.md#local-only-control)) showed that the hosted models answer better than the local one. They did not show which hosted model is better. Rate limits decided which model answered each question, and Gemini answered only 4. The owner wants a decision based on measurements: which model should be the paid model, and in which position of the chain.

The owner chose six candidates, all on free tiers, and four design points (2026-12-11):

| Candidate | Served through | Model ID | Paid list price, $ per 1M tokens (input / output) |
|---|---|---|---|
| Gemini 3.1 Flash-Lite | Gemini API | `gemini-3.1-flash-lite` | 0.25 / 1.50 |
| Gemini 3.8 Flash | Gemini API | `gemini-3.8-flash` | 0.75 / 3.75 until 2026-12-31, then 1.50 / 7.50 |
| Gemma 4 31B | Gemini API | `gemma-4-31b-it` | no paid tier on the Gemini API; 0.20 / 0.40 on OpenRouter |
| GPT-OSS 120B | Groq | `openai/gpt-oss-120b` | 0.33 / 0.71 |
| Nemotron 3 Ultra | OpenRouter | `nvidia/nemotron-3-ultra-550b-a55b:free` | 0.30 / 1.20 (paid variant) |
| Nemotron 3.5 Lightning | OpenRouter | `nvidia/nemotron-3.5-lightning:free` | 0.025 / 0.10 (paid variant) |

The local `qwen2.5-coder:7b` is the reference. Its records already exist for every tuning question with the same settings (`local-defaults-tuning`), and it is deterministic, so it is not run again.

- **Model names.** The owner's "Gemini 3.1 Flash" does not exist: the key's model list has `gemini-3.1-flash-lite` but no text-only 3.1 Flash. The owner chose `gemini-3.8-flash` in its place.
- **Gemma** runs through the Gemini API, which serves `gemma-4-31b-it` free on its own quota. That saves OpenRouter's small daily allowance.
- **Prices** come from the providers' pages and model lists, read on 2026-12-10 and 2026-12-11. They are used to estimate cost only.

Limits found (2026-12-11):

- **Groq.** The response headers say 1,000 requests a day and 8,000 tokens a minute. Its 429 messages show that a call reserves its prompt *plus* its `max_tokens` against the minute's tokens. The headers do not show a third limit, found when the run hit it (2026-12-11): 200,000 tokens a day per model, over a rolling window. At about 6,000 tokens a question that is roughly 33 questions a day, shared with anything else using the key.
- **OpenRouter.** Free variants allow 20 requests a minute and 50 a day while less than $10 of credit has been bought. Capacity is governed per account, not per key, so the two Nemotron models very probably share the 50. The key's own report (`GET /api/v1/key`, 2026-12-12) confirms `free_model_daily_requests` limit 50; the day is UTC.
- **Gemini API.** Limits apply per project, not per key, and are shown only in AI Studio. The daily quota resets at midnight Pacific time. A refusal names the limit: for `gemini-3.8-flash` it is 20 requests a day per project and model on the free tier (`GenerateRequestsPerDayPerProjectPerModel-FreeTier`, 2026-12-11).

A daily cap counts *requests*, not questions. An agent question takes 2.5 model calls on average (375 calls for 150 questions in both M5 runs), and up to 8.

## Options considered

1. **All six models on all 150 questions now.** The strongest evidence, but OpenRouter's free cap would take more than two weeks for the two Nemotron models.
2. **All six models on 40 questions only** (the owner's first plan). Fast, but too small to decide on accuracy. With accuracy near 5 to 25%, each model gets about 2 to 10 right, and ADR 0018's paired test rarely calls a gap of that size measured.
3. **Two stages** (the owner's choice). First, all six models on the same 40 questions: a screen in which latency, tokens, syntax success, cost and retries are informative. Then the two best on all 150, where the accuracy difference can be measured.
4. **Let the chain's own fallback pace the run.** No pacing code is needed, but a 429 in a chain of one fails the question, and the runner then answers it again from the start. That spends daily quota twice and mixes rate limits into the measurement.

## Decision

Option 3, with client-side pacing.

**Questions.** Stage 1 uses 40 tuning questions drawn by `random.Random(25).sample` from the sorted tuning IDs. The list is written into the run identity. Stage 2 uses all 150.

**How each model is run.** Each model runs alone, as a chain of one, through `sqlwarden.agent` with the default agent settings: semantic layer, linking and repair on; values, rules and examples off. These are the settings of both M5 runs. The evaluation limits apply, with no request deadline. Model settings are the providers' defaults:
- `temperature` and `seed` are sent where the model accepts them.
- Gemini models get `reasoning_effort: low`, as in the chain.
- `max_output_tokens` is 2,048 for Groq, as in the chain, and 4,096 elsewhere.

Every setting is recorded in the run identity.

**Pacing.** Pacing is evaluation-only code that wraps a provider and is never used by `sqlwarden ask`. Before each call it waits until:
- the last minute's requests stay under the model's requests per minute;
- the last minute's estimated tokens stay under its tokens per minute. The estimate is the prompt's characters over a per-model characters-per-token figure (3.5 for Groq, whose own counts came to about 4.3; 2.5 elsewhere), plus `max_output_tokens`, because Groq reserves both;
- the day's requests in its quota group (OpenRouter's account, or one Gemini model) are under the daily cap.

A question starts only if at least 4 requests are left for the day. Otherwise the run stops and resumes the next day. A 429 that gets through is waited out (`retry-after`, or 60 s, then 120 s) and the call is retried, up to 3 times. After that the run stops, and the unfinished question is not recorded. Each call's wait and call time go to `calls.jsonl` in the run directory, so latency excludes pacing. A run may span several days: the date of each session is recorded with the session, not in the run identity, so resuming the next day is allowed.

**Metrics** (per model, over the same questions):

| Metric | Definition |
|---|---|
| Execution accuracy | Correct answers over questions (BIRD's rule, as in every run) |
| Syntax success | Final SQL ran without a rejection or database error, over questions; also the same for the first attempt |
| Exact match | The model's final SQL equals gold after both are parsed by sqlglot (PostgreSQL), stripped of schema qualifiers and printed in one normal form. A strict secondary measure: different correct SQL never matches |
| Latency | Model time per question (the sum of its calls, pacing excluded): mean and 95th percentile; the same per call |
| Tokens | Mean input and output tokens per question, as each provider counts them (tokenizers differ) |
| Cost | Mean tokens per question × paid list price × 150, for the paid version of the model; $0 on the free tier |
| Retry rate | Questions that needed more than one attempt, mean attempts, and transport retries (429 or unavailable) per 100 calls |

**Report.** Accuracy differences use ADR 0018's paired test on the shared questions, with its rule: "measured" only below p = 0.05. With 40 questions the expected verdict is "no measurable difference", and the report says so. Stage 2 picks the two models with the most correct answers in stage 1, ties going to the lower cost. The output is a JSON file, a Markdown report and an HTML chart, all generated from the records by one script.

**Choosing the paid model and its position.** The model chain's ordering rule stays free, then local, then paid. The experiment ranks the candidates for the paid position, which is the only hosted position that may answer private sources, so it must have a `no_training` paid tier. Gemma 4 has no paid tier on the Gemini API, and the Nemotron models' paid terms depend on OpenRouter's provider. Those must be checked before either could take the paid position. The results may also suggest reordering the free models. That would be a new ADR superseding ADR 0016's order.

## Amendments while Proposed

**2026-12-13, run-to-run noise.** Flash-Lite was run twice with identical settings and scored 15 and 11 of 40. Eight questions changed between the runs (p = 0.29), and only 7 of the 40 final SQL statements were identical. The hosted models are called with their default sampling, so one 40-question run cannot rank models whose scores differ by a few questions. Stage 2 runs each of the two models **twice** on all 150 questions; the second run's directory is `<model>-s2-repeat`. Each model's repeat, tested against its first run, shows its own noise. The two models are compared per question: each model's correct runs out of two are counted, and the questions where one model is ahead go into the same exact binomial test as ADR 0018 (`compare.over_runs`; with one run each it is McNemar's test). Questions stay the unit, so a repeat is not counted as 150 new questions. Each pass is also tested on its own. Sampling stays at the providers' defaults, so the experiment measures the models as they would be served.

**2026-12-14, a seventh candidate and paid access.**  Added a seventh candidate:

| Candidate | Served through | Model ID | Price used, $ per 1M tokens (input / output) |
|---|---|---|---|
| DeepSeek V4.1 Flash 1017 | OpenRouter, paid, pinned to `deepinfra/fp8` | `deepseek/deepseek-v4.1-flash-1017` | 0.098 / 0.294 |
| Gemini 3.8 Flash, again | OpenRouter, paid, pinned to `google-ai-studio` | `google/gemini-3.8-flash` | 0.75 / 3.75 |

- **Why the dated DeepSeek version.** `deepseek-v4.1-flash-1017` is a fixed snapshot. A newer `-1214` appeared on 2026-12-14, and `deepseek-flash-latest` can change under a run.
- **Why Gemini 3.8 Flash again.** Its free tier allows 20 requests a day and returned many HTTP 503s, so its stage 1 would end around 2026-12-17 to 20. The paid run finishes in about an hour, and it is the way stage 2 would serve the model. The paid run counts for the ranking. The free run continues at no cost and is kept as a second run of the same model.
- **Hosts are pinned.** OpenRouter serves one model from many hosts. DeepSeek 1017 has about 60, many with 4-bit (fp4) weights, at prices about ten times apart. By default OpenRouter prefers cheap hosts and may switch between calls. Each paid entry therefore names one host and allows no fallback (`openrouter_hosts`), and every call logs the host that answered (`served_by` in `calls.jsonl`). DeepSeek uses DeepInfra's 8-bit (fp8) endpoint: a reputable host with known, not 4-bit, weights. Gemini uses Google AI Studio, the service its free entry uses. A pinned host can be down; the run then fails over to nothing, and the error is recorded like any other outage.
- **Equal limits.** The served router allows 3 paid calls per request, a cost guard. That would cut a paid model's repairs short, so in the comparison a paid model gets the free models' limit of 8 calls.
- **Credit.** A 402 (out of credit) stops the run instead of failing the question, which the runner would record as wrong. The key's $5 limit is the hard ceiling on spending.
- **Data use.** Every candidate stays `may_train`: the experiment sends public BIRD questions and schemas only. The paid position's `no_training` requirement (above) is checked when a model is chosen, not here.
- **Selection rule unchanged.** Stage 2 takes the two of the seven models with the most correct answers in stage 1, ties going to the lower cost. Stage 2 may start before the free Nemotron runs finish only if neither can reach the top two even by answering all its remaining questions correctly.
- **Stage 2 goes through OpenRouter's paid service** for both models, pinned as above, so the two are served the same way.

## Consequences

- One script reproduces the experiment, and one generates the report. The runs are resumable across days.
- **Free tiers are not the paid service.** The weights are the same, but free-tier latency includes queueing, and limits can change at any time. The report labels latency as measured on the free tier.
- **Hosted models are not pinned.** A rerun may answer differently. Each run records the date and the provider's model ID.
- **It takes days, not hours.** OpenRouter's 50 requests a day gate stage 1 for the Nemotron models: about 200 requests, so about 4 to 5 days. Gemini's time depends on limits the owner reads in AI Studio.
- **Many comparisons on one split.** One "measured" result can be chance (ADR 0018). The held-out split confirms the final choice once (M7).
- **Exact match understates correctness.** It is reported because the owner asked for it, not used to rank.
- **Output tokens may leave out thinking.** Gemma 4 on the Gemini API returned long `<thought>` text but reported 12 and 97 output tokens. Where a provider's count leaves out thinking tokens, which are billed, the cost estimate is too low. The report says so for each model where it applies. For Gemini 3.8 Flash the question is open: on the same two questions, OpenRouter reported 601 and 1,667 output tokens, against 519 and 83 from the free API (2026-12-14). Thinking length varies from run to run, so two questions cannot settle it. OpenRouter also returns each call's billed cost, so the spend of paid runs is measured from the account's credit, not estimated.
- **Prompt budgets.** Every model except Groq gets the local reference's prompt budget (35,840 characters), so the prompts are the same. Groq's free plan refuses calls over 8,000 tokens, so its budget is 14,880 characters, a handicap of its free tier.
