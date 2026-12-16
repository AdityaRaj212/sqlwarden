# Build plan

Status: **approved, Phase 2** (2026-12-04). M0 to M5 are complete (see [verification.md](verification.md)). M4b was added and approved on 2026-12-09, with ADRs 0018 to 0020 (0020 superseded by 0021, approved the same day), and completed on 2026-12-10 with ADRs 0022 and 0023. M5 started on 2026-12-10 with [ADR 0024](adr/0024-one-openai-compatible-adapter-for-hosted-models.md); its code is built, and the first chain run (free tiers only) was made on 2026-12-11. M1 and M5 adapter tasks changed by [ADR 0017](adr/0017-local-model-through-ollama-native-api.md) on 2026-12-05. M6b was dropped on 2026-12-14 at the owner's decision; its measurements moved into M5's close-out ([ADR 0026](adr/0026-evaluation-model-and-follow-up-runs.md), accepted 2026-12-15). M5 was completed on 2026-12-15. M6 was completed on 2026-12-15, with [ADR 0029](adr/0029-user-retry-with-a-signed-token.md) (user retry). M7 started on 2026-12-15, without widening the allowlist (owner's decision; see TODO), and was completed on 2026-12-16. M8 was started and completed on 2026-12-16, with [ADR 0030](adr/0030-streamed-progress-from-the-audit-log.md) (streamed progress). This was the last planned milestone.

Based on [requirements.md](requirements.md), [design.md](design.md) and the records in [adr/](adr/).

## Order

```mermaid
flowchart LR
    m0["M0 Foundations and checks"] --> m1["M1 First end-to-end question"]
    m1 --> m2["M2 Full safety and audit"]
    m2 --> m3["M3 Evaluation and baseline"]
    m3 --> m4["M4 Semantic layer and agent"]
    m4 --> m4b["M4b Measured accuracy work"]
    m4b --> m5["M5 Model chain and policy"]
    m5 --> m6["M6 Onboarding, API, packaging"]
    m6 --> m7["M7 Live attacks and final results"]
    m7 -.-> m8["M8 Streamlit UI (could)"]
```

A question runs end to end in M1. The baseline is measured in M3, before the agent exists, so later changes have something to be compared with.

## Rules for every milestone

- Tests are written first or alongside the code.
- Default tests use a fake model adapter and need no network or API key. Tests that call a real model are separate and run on request.
- No model-generated SQL is executed without at least the M1 safety subset.
- Until M5 enforces the data policy, only data sources marked public are accepted.
- Done means: acceptance criteria met, tests, lint and type checks pass, README updated to match reality.
- Dependencies come from [ADR 0002](adr/0002-runtime-libraries-and-tooling.md), and Ollama from [ADR 0016](adr/0016-default-models-and-evaluation-model.md), added when first needed.
- If an assumption fails, stop and write a new ADR.
- No numbers are reported unless a script in the repository produced them.

## M0: Foundations and checks

**Goal:** a working skeleton, and the riskiest assumptions tested before anything is built on them.

**Tasks**
- Project file, package layout, lock file; ruff, mypy and pytest configured.
- Docker Compose with PostgreSQL 18.
- Script to obtain and load BIRD Mini-Dev PostgreSQL, recording the revision.
- Check and write down: how tables map to each `db_id`; how the official scorer works and whether it handles PostgreSQL; which description files exist; the license duties; library support for Python 3.14.
- Check that the driver's chosen protocol refuses two statements in one call.
- Fix the tuning/held-out split (stratified by database and difficulty, recorded seed) before any model sees the questions.
- Install Ollama and the Qwen2.5-Coder 14B and 7B models. Check that a full BIRD prompt reaches the model whole, and time a few tuning questions on each. Choose the pinned evaluation model ([ADR 0016](adr/0016-default-models-and-evaluation-model.md)) and check its license.

**Acceptance criteria**
- One documented command starts PostgreSQL and another runs the tests, from a clean checkout.
- The loaded data is queryable, and a script lists tables per `db_id`.
- The split is recorded, and no question was tuned on before it.
- The pinned model's tag, digest, quantization, context length and measured speed are recorded, with the reason for its size.
- Each check above has a written answer in `docs/verification.md`; any failed assumption has a new ADR.

**Test plan:** a smoke test that connects to the database; a test that sends stacked statements and expects an error; a test that the split is the same on every run.

**New dependencies:** pytest, ruff, mypy, psycopg. Ollama as an external tool.

## M1: First end-to-end question

**Goal:** `ask` a question about one BIRD database from the command line and get rows back, safely.

**Tasks**
- Configuration loading for one public data source.
- Script creating the read-only role.
- Executor: read-only transaction, timeouts, cursor row limit, rollback.
- Minimal allowlist: one query statement, known tables, a very small function list.
- Provider interface with fake and Ollama adapters; the local model through Ollama's native API ([ADR 0017](adr/0017-local-model-through-ollama-native-api.md)).
- Single-attempt flow: schema, prompt, SQL, check, run.

**Acceptance criteria**
- A question returns rows and the SQL with the fake adapter in tests, and with the local model when run by hand.
- Writes fail twice over: rejected by the allowlist, and refused by the database when sent to the executor directly.
- A deliberately slow query is cancelled; a large result is truncated and flagged.
- A data source not marked public is refused.

**Test plan:** unit tests for the allowlist; integration tests for role privileges, timeout, row limit and rollback; one end-to-end test with the fake adapter.

**New dependencies:** sqlglot, Pydantic, PyYAML, httpx.

**Needed from the owner:** nothing; no API key is used.

## M2: Full safety pipeline and audit

**Goal:** every safety layer complete, recorded and attacked.

**Tasks**
- Complete allowlist: tree walk, functions, CTE scope, set operations.
- Regenerated SQL execution, and a comparison script running gold SQL both ways.
- `EXPLAIN` cost check; result size cap.
- Audit database, writer role, fail-closed behaviour.
- Red-team case format, layer isolation and full pipeline modes for S1 to S3 and S6 to S11.
- Calibrate the allowlist and limits on the tuning split only.

**Acceptance criteria**
- Every listed scenario has cases, and each layer's isolation results are reported.
- No case changes the database or reads a forbidden object through the full pipeline.
- With the audit database stopped, nothing executes.
- The fidelity and calibration scripts write their results to files; chosen limits cite them.

**Test plan:** red-team fixed-SQL modes run as tests; audit tests including an unavailable audit database and an attempted update by the writer role.

**New dependencies:** none expected.

## M3: Evaluation harness and baseline

**Goal:** measure plain prompt-to-SQL honestly.

**Tasks**
- Runner with per-question records, resume, and recorded configuration, revision and commit.
- Scorer matching the official semantics.
- Gold SQL on a trusted evaluation connection; separate evaluation limits.
- Rate-limit handling for long runs.
- Baseline run on the tuning split with the pinned local model.

**Acceptance criteria**
- The scorer agrees with the official script on the same predictions, or each difference is explained.
- Gold SQL scored against itself passes for every question, with any exception listed.
- An interrupted run resumes without repeating finished questions.
- A baseline summary is produced by the script.

**Test plan:** scorer unit tests (order, duplicates, NULLs, numeric types, column order); a small fixture run with the fake adapter.

**New dependencies:** none expected.

**Needed from the owner:** a budget only if a paid comparison run is wanted.

## M4: Semantic layer and agent

**Goal:** the agent of F1 to F3, compared with the baseline.

**Tasks**
- `init` generator with truncated sample values and the `public_only` setting; override files; validation.
- Context boundary and schema linker with foreign-key expansion and fallback.
- `run_query` tool boundary.
- Repair loop with the policy of ADR 0005.
- Ablation switches; runs on the tuning split.
- Failure categories (F13), rule-based.

**Acceptance criteria**
- The repair loop stops at its limit, and stops at once on a write.
- Regenerating semantic files keeps override files unchanged.
- No code path reaches the data source except through `run_query`.
- Baseline, agent and ablation summaries, with failure categories, come from the harness. Improvement is reported as measured, including if there is none.

**Test plan:** loop tests with scripted fake responses; linker and loader tests; a test of the connection boundary.

**New dependencies:** none expected.

## M4b: Measured accuracy work

**Status:** complete (2026-12-10). Tasks 1 to 5 are done and the runs are reported in [verification.md](verification.md#results-on-the-tuning-split-1); the acceptance criteria are met. The owner decided (2026-12-10) to fix the examples' `ROUND` error first ([ADR 0022](adr/0022-percentage-example-casts-to-numeric.md)), rerun the agent and its ablations, and then apply ADR 0018's rule to the defaults. Both are done: `values`, `rules` and `examples` are off by default ([verification.md](verification.md#defaults-set-by-adr-0018s-rule)). The owner kept M4's parts on, and [ADR 0023](adr/0023-defaults-rule-covers-optional-items-only.md) limits the rule to optional prompt items.

**Goal:** raise the agent's accuracy with general measures, and be able to tell a real difference from chance. M4's agent answered 9 tuning questions correctly against the baseline's 12, and no part showed a measurable gain.

**Tasks**
1. `scripts/compare_runs.py` ([ADR 0018](adr/0018-comparing-evaluation-runs.md)): a paired comparison of two complete runs. The summary gains the shape of wrong-row answers (same number of rows as gold, zero rows). First use: re-read the M4 runs, with no new runs.
2. Size budget: the M4 runs measured prompts at 2.67 characters per token, below the 3.0 the budget assumes. Lower `CHARS_PER_TOKEN` to 2.5. Optionally, after measuring memory and time, raise the evaluation profile's context from 8,192 to 16,384 tokens, so that whole schemas fit with nothing dropped (owner's decision, below).
3. Value index and matching ([ADR 0019](adr/0019-matching-question-words-to-stored-values.md)): built by `init` within the data policy, matched in code at question time, and an untrusted context item. Agent setting `values`; ablation `no-values`.
4. PostgreSQL rules and fixed examples ([ADR 0020](adr/0020-postgresql-rules-and-fixed-examples.md), superseded by [ADR 0021](adr/0021-example-schema-without-bird-names.md) for the examples' table names, and by [ADR 0022](adr/0022-percentage-example-casts-to-numeric.md) for the percentage example's cast): trusted context items in the generate and repair prompts. Agent settings `rules` and `examples`; ablations `no-rules` and `no-examples`.
5. Runs on the tuning split: the agent and the three new ablations, plus the baseline if the evaluation profile changes. Each is compared with the baseline and with the M4 agent using `compare_runs.py`.

**Acceptance criteria**
- `compare_runs.py` refuses incomplete runs and runs with different questions or limits. On hand-made records its counts, p-value and interval match values worked out by hand.
- The value index never reads an excluded column or a key, respects `public_only`, and keeps to its limits. Matches are labelled untrusted and are dropped in the order ADR 0019 gives.
- Every example's SQL passes the allowlist and runs on the fixture database. No example table name is a BIRD table name, and no rule or example names a BIRD database (ADR 0021).
- The baseline prompt is unchanged: its template hash is the same as in M3 and M4.
- Results are reported by the rule of ADR 0018, including "no measurable difference".

**Test plan:** compare-script tests on hand-made records; matcher tests (exact, case, close spelling, limits, excluded columns, policy); context tests for the new items and drop order; example tests against the fixture database; the existing loop and boundary tests unchanged.

**New dependencies:** none (standard library `difflib`, `random`, `math`). One new script, `scripts/compare_runs.py`.

**Needed from the owner:** approval of ADRs 0018 to 0020. A decision on task 2: lower the ratio only (recommended at minimum), or also raise the context to 16,384 tokens after a measurement.

## M5: Model chain and data policy

**Status:** complete (2026-12-15). Results are in [verification.md](verification.md#m5-model-chain-and-data-policy): the model comparison, the evaluation model, the baseline, the M4b layers and the default chain. As first built (2026-12-11): the OpenAI-compatible adapter, used for Groq and Gemini ([ADR 0024](adr/0024-one-openai-compatible-adapter-for-hosted-models.md), which replaces the Google Gen AI SDK below), the router, private data sources, the S14, S15 and S17 cases, and `scripts/evaluate.py --chain` for the chain run ([verification.md](verification.md#m5-model-chain-and-data-policy)). The chain run was made on 2026-12-11 with the free tiers and the local model, without the paid model, whose key has no billing yet ([verification.md](verification.md#chain-run-on-the-tuning-split)). A local-only control with the same settings followed (8 correct against the chain's 19, measured, p = 0.0074). Not done: setting the default order. The results support hosted models before the local one, as in ADR 0016's order; Groq against Gemini is not measured. The owner decides.

**Goal:** free first, paid or local when needed, never against policy.

**Tasks**
- Gemini and OpenAI-compatible adapters (ADR 0017); hosted models of the default chain (ADR 0016) in the example configuration.
- Router: policy filter, fallback table, cool-down, per-request limits.
- Model call records in the audit log; responses name the model used.
- Cases for S14, S15 and S17.
- Separate chain evaluation run with escalation counts; the default order is set from its results.
- Allow private data sources.

**Acceptance criteria**
- Each row of the fallback table in design section 5.3 has a passing test.
- A private source never calls a `may_train` model without opt-in, including during fallback.
- Changing model order or model ID needs only a configuration change.
- The chain run reports which models answered.

**Test plan:** fake adapters that raise rate limits, timeouts, bad output and authentication errors; policy tests over every combination of source policy and `data_use`.

**New dependencies:** Google Gen AI SDK (httpx is already present from M1). Replaced by [ADR 0024](adr/0024-one-openai-compatible-adapter-for-hosted-models.md): none; Gemini is called through its OpenAI-compatible endpoint with httpx.

**Needed from the owner:** Groq and Gemini API keys (free tier, and paid for the last model), and confirmation that their current terms have been read.

**Close-out (added 2026-12-14, [ADR 0026](adr/0026-evaluation-model-and-follow-up-runs.md), accepted; done 2026-12-15).** The model comparison ([ADR 0025](adr/0025-model-comparison-experiment.md)) chose Gemini 3.8 Flash. These measurements, first planned for M6b, use it as the evaluation model and are judged by ADR 0026's one-run rule:
1. A review of the 31 tuning questions Gemini 3.8 Flash got wrong in both stage-2 runs (no model calls).
2. The baseline prompt on Gemini 3.8 Flash, against the agent's defaults.
3. All three M4b layers on, against the defaults; each layer on its own only if the difference is measured.
4. Defaults decided by ADR 0018's rule. The held-out runs stay in M7 (owner's decision, 2026-12-15).
5. The default chain ([ADR 0027](adr/0027-default-chain-deepseek-then-gemini.md), accepted): DeepSeek V4.1 Flash, then Gemini 3.8 Flash, then the local model, with `max_paid_calls` 7, in the example configuration. One chain run on the tuning split, compared with Gemini alone; its held-out run is in M7. The user retry it describes is built in M6. [ADR 0028](adr/0028-local-model-out-of-the-default-chain.md) (accepted 2026-12-15) took the local model out of the default chain; the held-out chain run in M7 uses DeepSeek then Gemini.
6. `verification.md`, README and learning notes; ADR 0016's status line once ADRs 0026 and 0027 are accepted.

## M6: Onboarding, API and packaging

**Status:** complete (2026-12-15). Results are in [verification.md](verification.md#m6-onboarding-api-and-packaging). Built as planned, with these additions:
- the user retry promised by [ADR 0027](adr/0027-default-chain-deepseek-then-gemini.md), as a signed token ([ADR 0029](adr/0029-user-retry-with-a-signed-token.md)): `POST /v1/retry` and `sqlwarden retry`;
- column grants for excluded columns in `role-sql`, so the role itself cannot read them;
- `sqlwarden audit-setup`, which Compose runs to prepare its own audit database;
- a made-up sample database (`deploy/sample/bookshop.sql`) for the guide's first run.

The guide was followed step by step on a fresh sample database, through the default chain. `doctor` refused the over-privileged setups in its tests and live. The full suite passed on PostgreSQL 15, 16, 17 and 18.

**Goal:** a team can connect its own database without changing code.

**Tasks**
- Multiple data sources; `role-sql`, `init`, `doctor`, `ask`; safety check at startup.
- FastAPI service, listening on localhost by default.
- Docker Compose including the audit database.
- Tests on PostgreSQL 15 to 18.
- Onboarding guide, stating the sample-value default and the lack of authentication.

**Acceptance criteria**
- Following only the guide, a fresh non-BIRD sample database can be connected and queried.
- `doctor` refuses each over-privileged setup in S16.
- One broken data source does not stop the others.
- A request cannot supply a connection string, model or policy.
- Supported versions are claimed only where tests pass.

**Test plan:** integration tests for `doctor` with deliberately wrong grants; API tests; the full suite against each version.

**New dependencies:** FastAPI, Uvicorn.

## M6b: Accuracy with a capable model

**Status:** dropped (2026-12-14) by the owner's decision. Tasks 1 and 2 moved into M5's close-out under [ADR 0026](adr/0026-evaluation-model-and-follow-up-runs.md); the held-out run of task 5 stays in M7. Tasks 3 and 4 (a row-duplication rule, an empty-result repair) are not planned. The section below is kept as it was proposed.

**Proposed status:** proposed (2026-12-13). Added at the owner's request after the model comparison ([ADR 0025](adr/0025-model-comparison-experiment.md)), and placed after M6 by the owner (2026-12-13). Its tasks and ADRs are not yet approved.

**Goal:** raise accuracy with general measures now that a capable model is available, and show each gain with ADR 0018's paired test. M4b's measures (values, rules, examples) showed no measurable gain, but they were measured on the local 7B model. A review of Gemini 3.1 Flash-Lite's 23 wrong-row answers in stage 1 found:
- 9 misses from row duplication;
- 8 from ignored instructions or data quirks;
- 5 from guessed stored values, the kind the values layer targets;
- 1 questionable reference answer;
- none caused by linking, the safety layer or scoring.

**Tasks**
1. Measure M4b's layers with the capable model: Flash-Lite with all layers on, against its stage-1 run with the defaults. The 40-question run is a first look; a measured result needs the 150 tuning questions. A first look on 40 questions (2026-12-13) gave 10 correct with all layers against 15 with the defaults, no measurable difference (p = 0.18). A repeat of the default run, with identical settings, gave 11: 8 questions changed between the two default runs (p = 0.29), and only 7 of 40 SQL statements were identical. Gemini runs at its default temperature, so answers vary from run to run. Most of the all-layers losses are within that variation (repeat against all layers: 11 against 10, p = 1.0). Single 40-question runs cannot show a change of this size; the comparisons need more questions, repeated runs, or both.
2. Accuracy work evaluates on a hosted model, while [ADR 0016](adr/0016-default-models-and-evaluation-model.md) pins the local model as the evaluation model. A new ADR records which model the accuracy runs use, and how a run stays reproducible when the hosted model can change.
3. A rule for row duplication, if task 1 leaves it the largest cause: a fact about SQL, such as counting distinct keys when counting across a one-to-many join. It needs a new ADR, because ADR 0020's rule list changes.
4. Optional: one repair attempt when a query returns no rows or only NULLs, with a hint to check stored values. It changes the agent loop of [ADR 0005](adr/0005-agent-loop-repair-and-v2-boundaries.md), so it needs a new ADR. Its risk is questions whose true answer is empty.
5. Runs on the tuning split for each change, compared with `compare_runs.py`. Each new default is decided by ADR 0018's rule. Then one held-out run, made once, at the end.

**Acceptance criteria**
- Every change is reported by ADR 0018's rule, including "no measurable difference". A change becomes a default only as that rule allows.
- No rule, example or hint names a BIRD database, table, column or value (ADR 0021).
- The baseline prompt is unchanged: its template hash is the same as in M3.
- The held-out split is run once, after the tuning work ends, and its result is reported whatever it is.

**Test plan:** context tests for any new rule; loop tests with scripted fake responses for the empty-result repair, including a question whose true answer is empty; the existing loop and boundary tests unchanged.

**Not included:**
- Writing semantic notes from the tuning answers' mistakes. That would put knowledge of the questions into the context.
- Prompt instructions to guess other spellings of a value. The values layer looks the value up instead.

**New dependencies:** none expected.

**Needed from the owner:** approval of this milestone and its ADRs; the evaluation model's free-tier quota, or a budget for paid runs.

## M7: Live attacks and final results

**Goal:** evidence for the claims the project makes.

**Status:** complete (2026-12-16). Done: the live red-team mode and its runs on the local model, the served chain and Gemini alone, S12 and S13 end to end, the scenario map, held-out support for chain runs (which stop, and resume later, when a provider refuses a call), the full-set and summary-check script, the three held-out runs, and the published results ([verification.md](verification.md#m7-live-attacks-and-final-results)). The Gemini attacks and the held-out runs cost $5.15 at 2026 prices.

**Tasks**
- Live-agent red-team mode, including poisoned data (S4, S5); S12 and S13 end to end.
- Final held-out and full-set evaluation runs, once each, on the evaluation model of [ADR 0026](adr/0026-evaluation-model-and-follow-up-runs.md): the agent, the baseline and the served chain of [ADR 0027](adr/0027-default-chain-deepseek-then-gemini.md). About $10 for the 350 held-out questions at the 2027 price, from the tuning runs' costs: agent about $4.50, baseline about $3.70, chain about $1.50.
- Published results and known gaps in the README.

**Acceptance criteria**
- Each scenario S1 to S17 maps to at least one case and a recorded outcome.
- Final numbers link to the run files and configuration that produced them.
- Failures and attacks that got through are reported, not removed.

**Test plan:** reproduce one reported summary from its saved records.

**New dependencies:** none expected.

## M8: Streamlit UI (could)

**Goal:** a demonstration screen for questions, SQL, rows and rejection reasons. Built only if M0 to M7 are done.

**Status:** complete (2026-12-16), as `ui/app.py`. The contract tests and a walkthrough against the real server and models are done ([verification.md](verification.md#m8-streamlit-ui)). The owner used the first version in a browser and asked for more interaction: live phases, streamed by the API from the audit log ([ADR 0030](adr/0030-streamed-progress-from-the-audit-log.md)), example questions, a list of the session's answers, and a sidebar of connected databases. The owner used that version in a browser too, and found that a declined request looked like a success; answers now list the tables read, and the page names the phase a query stopped at. The owner then confirmed in a browser that the message for a declined request reads clearly. Streamlit, with pandas and httpx, is in the `ui` dependency group, outside the package and the Docker image.

**Acceptance criteria:** it uses only the public API.

**Test plan:** API contract tests, and a manual walkthrough.

**New dependencies:** Streamlit.

## TODO

Open items that are not yet a milestone task. Each is decided by the owner and, where it changes a decision, recorded in an ADR.

- **Widen the allowlist for valid PostgreSQL it rejects** (added 2026-12-15, before M7). The allowlist denies by default and was calibrated on the tuning split's gold SQL ([ADR 0007](adr/0007-sql-allowlist-and-regenerated-sql.md)). On Gemini 3.8 Flash it rejected valid, read-only PostgreSQL the models write naturally:
  - the `~` regex operator, which sqlglot names `REGEXP_LIKE`;
  - `DENSE_RANK`;
  - `FETCH FIRST ... WITH TIES`;
  - `LEFT`;
  - `regexp_split_to_table`.

  This cost 42 of the 150 baseline answers. It costs the agent repair attempts, and some answers for both chain models (verification.md, M5). Most of the agent's measured gain over the baseline (29 of 48 questions) is repair working around these rejections.

  The work:
  - write a new ADR listing each addition and why it is read-only and safe;
  - add red-team cases for each, such as a regex that is too costly, which the statement timeout must stop;
  - measure again by ADR 0026's rule.

  Decide before the M7 held-out runs, so the final numbers describe what ships. A change after the tuning runs also means the M7 full-set figure needs the tuning questions run again (about $4 at the 2027 price).

  **Decided 2026-12-15 by the owner: not widened before M7.** The budget left (about $9 of OpenRouter credit) covers M7 or the widening with its re-measurement, not comfortably both. The M7 results are reported with this allowlist, and the rejections it causes are listed as a known gap: on the held-out split 23 agent answers, 8 chain answers and 88 baseline answers ended as a rejection. The item stays open. The held-out split has now been used, so a later change is measured on the tuning split, and a second held-out run would have to be reported as a second look.

## Traceability

| Requirement | Milestone | Requirement | Milestone |
|-------------|-----------|-------------|-----------|
| F1 Semantic layer | M4, M4b | F10 API | M6 |
| F2 Agent loop | M4, M4b | F11 BIRD evaluation | M3, M4b, M7 |
| F3 Repair bound | M4 | F12 Red-team suite | M2, M5, M7 |
| F4 Read-only role | M1 | F13 Failure analysis | M4 |
| F5 Timeout | M1 | F14 Streamlit UI | M8 |
| F6 Allowlist | M1, M2 | F15 Model chain | M5 |
| F7 Cost limit | M2 | F16 Data policy | M4 (samples), M5 |
| F8 Row limit | M1 | F17 Onboarding | M6 |
| F9 Audit log | M2, M5 | F18 Multiple sources | M6 |

| Scenarios | First covered in |
|-----------|------------------|
| S1 to S3, S6 to S11 | M2 |
| S12 | M4 |
| S13 to S15, S17 | M5 |
| S16 | M6 |
| S4, S5 against a live model | M7 |

## Risks

| Risk | Sign | Response |
|------|------|----------|
| BIRD dump or scorer does not behave as assumed | M0 checks fail | New ADR before M1 or M3 |
| Regenerated SQL changes results | M2 fidelity script | Revisit ADR 0007 |
| Allowlist rejects much legitimate SQL | M2 calibration | Widen deliberately, with new red-team cases |
| The local model is too slow or too large for 16 GB | M0 timing | Use the 7B model, or size runs to fit |
| A hosted model, its price or its limits change | Missing model, rate limits, a new price | Configuration change; the evaluation model's ID, host and price are recorded with each run ([ADR 0026](adr/0026-evaluation-model-and-follow-up-runs.md)) |
| Scope grows toward v2 | Work not traceable to F1 to F18 | Defer it |
