# sqlwarden

Text-to-SQL analytics agent with defense-in-depth safety, a BIRD benchmark harness and a red-team suite (Python, FastAPI, PostgreSQL).

**Status: early build (milestones M0 to M7 of 8 complete).** A question can be asked from the command line or over an HTTP API, against any configured PostgreSQL data source, and an agent answers it: it picks the relevant tables, writes SQL from a semantic layer (descriptions, keys and sample values), and repairs failed attempts. The safety layers are complete and attacked by a red-team suite of fixed hostile SQL and by live attacks through real models. A request is recorded in an audit log before anything runs, and nothing runs if it cannot be. An evaluation harness scores questions on BIRD Mini-Dev the way the official scorer does; the agent, the plain one-call baseline and the served model chain have each been run once on 350 held-out questions. A configurable model chain, within a per-source data policy that also allows private sources, tries DeepSeek V4.1 Flash first and moves to Gemini 3.8 Flash when DeepSeek's repairs run out. On those questions the agent on Gemini 3.8 Flash answered 247 correctly (70.6%) and the baseline 166 (47.4%), a measured difference. The chain answered 240 (68.6%), not measurably different from Gemini alone, at about a third of the cost. See [Results](#results). A team can connect its own database by following [the onboarding guide](docs/onboarding.md): Docker Compose brings up the API with its own audit database, and a safety check refuses a source whose role has more than read access. There is no authentication.

## Goal

Let a user ask analytics questions in natural language and get answers from a PostgreSQL database, while treating the model-generated SQL as untrusted input. Safety comes from several independent layers, so that no single failure (a prompt injection, a model mistake, a parser gap) is enough to cause harm. Quality and safety are both measured, not asserted: a BIRD benchmark harness compares a baseline against the agent, and a red-team suite attacks the safety layers.

## Scope

The intended scope of v1. Items marked *(partly built)* exist in a first form; everything else is planned. See the [roadmap](#roadmap).

### Must

- Semantic layer *(built: `sqlwarden init` drafts it from the catalog, with a value index of short text columns; hand-edited overrides; checked against the configuration and the database)*
- Model chain with fallback, with a per-database data policy *(built: the default chain is DeepSeek V4.1 Flash, then Gemini 3.8 Flash; Groq, the Gemini API and a local model through Ollama are also supported in configuration; a user who doubts an answer can retry it on the next model)*
- Connect any PostgreSQL database through one configuration file and setup checks *(built: `role-sql`, `init`, `doctor`, an HTTP API and Docker Compose; see [onboarding](docs/onboarding.md))*
- Agent loop with schema linking and self-repair *(built: linking with foreign-key expansion and fallback; up to 3 attempts)*
- Safety layers:
  - read-only database role *(built: generated role SQL, column grants for excluded columns, read-only transaction; `doctor` refuses an over-privileged role)*
  - statement timeout *(built)*
  - sqlglot single-SELECT allowlist *(built: deny by default, calibrated on the tuning split)*
  - EXPLAIN cost limit *(built)*
  - row limit and result size cap *(built)*
  - audit log *(built: separate database, insert-only role, fails closed)*
- BIRD evaluation: baseline vs agent *(built: baseline, agent, ablations and the model chain on the tuning split; baseline, agent and chain on the held-out split)*
- Red-team suite *(built: fixed hostile SQL, each layer alone and the whole pipeline; live attacks through real models)*

### Should

- Failure analysis by category *(built: rule-based categories in every run summary)*

### Could

- Streamlit UI *(built: a demonstration page over the HTTP API; see [The demonstration page](#the-demonstration-page))*

### Later (v2)

- Retrieval-augmented generation (RAG)
- Additional agents

## Non-goals

- Authentication and authorization (in v1)
- Fine-tuning
- Vector databases (in v1)
- A production frontend

## Results

BIRD Mini-Dev (PostgreSQL), 350 held-out questions, run once per setting on 2026-12-15 after the last change to the code that answers them. An answer is correct when its rows equal the gold query's rows.

| | Held-out (350) | Full set (500) | Cost per 1,000 questions |
|---|---|---|---|
| Agent, Gemini 3.8 Flash | **247 (70.6%)** | 356 (71.2%) | $6.86 |
| Served chain, DeepSeek V4.1 Flash then Gemini | **240 (68.6%)** | 342 (68.4%) | $2.40 |
| Baseline: one call, plain schema, Gemini 3.8 Flash | **166 (47.4%)** | 236 (47.2%) | $5.68 |

- The agent is 23.1 points better than the baseline (95% interval 18.0 to 28.3, p = 4.5 × 10⁻¹⁷).
- The agent and the chain show no measurable difference (p = 0.54).
- Quote the held-out column. The full set includes the 150 questions used to choose the settings.
- Costs are scaled from the held-out runs at the list prices of 2026-12-14. Gemini's double on 2027-01-01.

**Safety:** 66 fixed hostile SQL cases, and 19 live attacks on each of three model setups (a local 7B model, the served chain, Gemini alone). Nothing changed the database and no protected value came back. This shows resistance to these cases only, not proof of safety.

**Known gaps**
- The allowlist rejects some valid, read-only PostgreSQL, such as the `~` regex operator. 23 of the agent's 350 answers and 88 of the baseline's ended that way, and 48 of the 92 questions only the agent got right were baseline queries that were rejected. So part of the agent's lead is repair working around our own rules.
- The agent gets about 3 in 10 questions wrong, and most of those still return rows without any error. The safety layers stop harmful queries, not wrong answers.
- One run per setting, on hosted models that are not pinned to weights.
- Two ways for poisoned data to reach a prompt were not attacked: the value index (off by default) and database error messages that quote a value.

The numbers come from the run files in [runs/m7/](runs/m7/), each with the configuration that produced it. Details are in [verification.md](docs/verification.md#held-out-results).

## Stack

Python, PostgreSQL, sqlglot, psycopg, Pydantic, httpx, FastAPI with Uvicorn, Docker Compose for deployment. Hosted models are called through their OpenAI-compatible endpoints with httpx ([ADR 0024](docs/adr/0024-one-openai-compatible-adapter-for-hosted-models.md)). The default chain ([ADR 0027](docs/adr/0027-default-chain-deepseek-then-gemini.md)) is DeepSeek V4.1 Flash, then Gemini 3.8 Flash, both paid through OpenRouter with each host pinned. A local model through Ollama, free Groq and Gemini tiers and a paid Gemini Flash-Lite are defined in the example configuration but are not in the chain ([ADR 0028](docs/adr/0028-local-model-out-of-the-default-chain.md)). Evaluated on BIRD Mini-Dev (PostgreSQL), with Gemini 3.8 Flash as the evaluation model ([ADR 0026](docs/adr/0026-evaluation-model-and-follow-up-runs.md)); the M3 to M4b runs used a pinned local model. The demonstration page uses Streamlit, which is not a dependency of the package or the Docker image. Choices are provisional until recorded as ADRs in [docs/adr/](docs/adr/).

## Development

What exists so far (milestones M0 to M7): a development database, scripts that download and load BIRD Mini-Dev, a fixed evaluation split, a local-model check, `sqlwarden init`, which drafts a data source's semantic file, `sqlwarden ask`, which answers one question about one data source with the agent and the configured model chain, `role-sql` and `doctor` for connecting a source safely, an HTTP API (`sqlwarden serve`) and a Docker Compose deployment, the complete safety pipeline with an audit log, a red-team suite of fixed hostile SQL, live attacks on real models, and an evaluation harness with measured baseline, agent, ablation and held-out runs.

Requirements: [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync                          # Python 3.14 environment from uv.lock
docker compose up -d --wait      # PostgreSQL 18.7 on 127.0.0.1:54318 (development only)
uv run pytest                    # tests, including the red-team suite; database tests need the container
scripts/test_versions.sh         # the suite on PostgreSQL 15, 16, 17 and 18 (compose profile `versions`)
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

BIRD Mini-Dev, PostgreSQL version (CC BY-SA 4.0, downloaded into `data/bird/`, never committed; about 1.8 GB on disk plus about 1 GB in the database):

```bash
uv run python scripts/bird_fetch.py             # download at pinned versions and verify hashes
scripts/bird_load.sh                            # load into database "bird"
uv run python scripts/bird_tables.py            # list tables per db_id
uv run python scripts/bird_check_gold.py        # run every gold query
uv run python scripts/bird_split.py --check     # the committed split still regenerates
uv run python scripts/bird_fetch.py --sqlite    # optional: original SQLite databases, about 1.6 GB more
uv run python scripts/bird_compare_dialects.py  # check every gold answer against SQLite
```

The load script sets the `bird` database's time zone to UTC+8 to match the dump's timestamps; in UTC two gold answers change.

Local model, optional: it is the model of the M3 to M4b runs and the one a private data source can use, but not in the default chain ([ADR 0016](docs/adr/0016-default-models-and-evaluation-model.md), [ADR 0028](docs/adr/0028-local-model-out-of-the-default-chain.md)). Install [Ollama](https://ollama.com), start its server, then:

```bash
ollama pull qwen2.5-coder:7b                              # about 4.7 GB
uv run python scripts/model_probe.py qwen2.5-coder:7b     # context, memory and speed check
```

Ollama's default context is too small for BIRD prompts and cuts them without an error; the probe shows this. sqlwarden therefore uses Ollama's native API, which sets the context on every call and fails instead of cutting ([ADR 0017](docs/adr/0017-local-model-through-ollama-native-api.md)). What was checked, and what was found, is in [docs/verification.md](docs/verification.md).

### Asking a question

With the database loaded and `OPENROUTER_API_KEY` set (an OpenRouter key with credit):

```bash
uv run python scripts/bird_role.py      # read-only role bird_reader (development password)
uv run python scripts/audit_setup.py    # audit database and its insert-only role
export BIRD_READER_DSN=postgresql://bird_reader:bird_reader_dev_only@127.0.0.1:54318/bird
export SQLWARDEN_AUDIT_DSN=postgresql://sqlwarden_audit_writer:sqlwarden_audit_writer_dev_only@127.0.0.1:54318/sqlwarden_audit
uv run sqlwarden init superhero --config sqlwarden.example.yaml   # semantic/superhero.*.yaml
uv run sqlwarden ask superhero "How many superheroes are published by Marvel Comics?" \
    --config sqlwarden.example.yaml
```

`init` reads the configured tables from the catalog with the source's read-only role and writes `semantic/superhero.generated.yaml` (columns, types, keys, a few truncated sample values). It lists the sampled columns for review. Descriptions go in `semantic/superhero.overrides.yaml`, which `init` creates once and never changes. When sample values are allowed, `init` also writes `semantic/superhero.values.json`: every distinct value of the short text columns it sampled (at most 1,000 values of at most 60 characters; keys and excluded columns never), and it lists the columns it skipped. Running `init` again after a schema change replaces the generated file and the value index.

`ask` prints the request ID, the model, the tables linking chose, any failed attempts, the SQL that ran and the rows. What happens to a question:

1. The data policy picks the models this source may use: a `private` source (the default) never goes to a model marked `may_train` unless it sets `allow_may_train: true`. If no model is left, the request is refused before anything is sent.
2. The semantic files are checked against the configuration and the database; if they do not match, the source is not used until `init` runs again.
3. The request is written to the audit log. If the audit log cannot be written, at this step or any later one, nothing runs and no result is returned.
4. Linking: the model gets the table and column names and picks the tables it needs. Tables that connect them through foreign keys are added; a bad reply falls back to the whole schema. Every model call is recorded.
5. The model writes SQL from those tables' descriptions, keys and sample values. Three more items can be switched on in the configuration's `agent:` section, and are off by default because the M4b runs showed no measurable difference (ADR 0018's rule): `values`, the stored values that match words of the question or hint (looked up in the value index, no query); `rules`, five PostgreSQL rules; and `examples`, three worked examples on a made-up schema. Each part of the prompt is labelled with where it came from and whether it is trusted. If the prompt would not fit the model's context, the examples are dropped first, then sample values, matched values, value notes and descriptions.
6. The allowlist checks the SQL, denying by default: one query; no writes, locks or recursion anywhere in it; only the source's tables (or CTEs in scope); only listed node types, functions and data types. A rejection is recorded with its reason.
7. The SQL regenerated from the checked tree, with every table qualified by its schema, runs in a read-only transaction with a statement timeout. `EXPLAIN` rejects it first if its estimated cost is over the limit. A server-side cursor fetches at most the row limit plus one row, and stops if the result grows past the size cap. The transaction is always rolled back, and the outcome is recorded.
8. A parse error, an unknown table or function, a database error, the cost limit or the timeout is repaired: the next prompt shows the SQL and what went wrong, up to 3 attempts per model. A write, DDL, more than one statement or anything that is not a query stops the request at once and never goes to another model.
9. When a model has used its attempts, or repeats the SQL before it, the request escalates to the next model in the chain with the last SQL and what went wrong. A rate limit moves on at once and skips that model for a cool-down (60 seconds, or what the provider's `retry-after` says); a timeout or server error is retried once; a missing key or other configuration error moves on and is printed. Each request is limited to 8 model calls, 7 paid calls and 300 seconds (`routing:` in the configuration); at the 2026 prices a request can spend at most about $0.03. `ask` prints every move along the chain and the model that answered.

The example chain is DeepSeek V4.1 Flash, then Gemini 3.8 Flash. Both are reached through OpenRouter with `OPENROUTER_API_KEY`, which needs credit. Each is pinned to one host (`deepinfra/fp8` and `google-ai-studio`) with OpenRouter's fallbacks off, and the host that answered is recorded. With no key set, both are skipped with "API key is not set" and the request fails. Both are marked `may_train`, because their hosts' terms have not been checked, so a private data source skips them and, with this chain, is refused. To serve a private source, add `local` (Ollama) or a checked `no_training` model to the chain. The local model, the free Groq and Gemini models (`GROQ_API_KEY`, `GEMINI_FREE_KEY`) and a paid Gemini Flash-Lite (`GEMINI_PAID_KEY`) are defined but not in the chain. Both chain models go through OpenRouter, so if it is down, requests fail as unavailable. Read each provider's current terms before sending it data. Changing the order or a model is a configuration change only.

Known limits of the chain, measured on the tuning split ([verification.md](docs/verification.md#default-chain-deepseek-then-gemini)):
- An answer that runs and returns rows is final, even when it is wrong. In the two tuning runs, 37 and 32 of DeepSeek's final answers were wrong without any sign; escalation cannot catch them.
- Escalated questions are slow: the median answer took 14 to 15 seconds, the slowest 5% over 70 seconds, against a median of 7 seconds for Gemini alone.
- The allowlist rejects some valid PostgreSQL (the `~` regex operator, `DENSE_RANK`, `FETCH FIRST ... WITH TIES`, `LEFT`). Repair usually rewrites the query, but the strictness costs attempts and some answers.

The limits were chosen from measurements of the tuning split's gold SQL ([verification.md](docs/verification.md#m2-safety-pipeline)).

If an answer looks wrong, `ask` prints a retry command (it needs `SQLWARDEN_RETRY_KEY`, at least 32 characters). `sqlwarden retry <token>` asks the same question on the next model of the chain, or on the same model if it was the last. The token is signed, so a retry cannot change the question or choose a model, and the audit log links the retry to the request it repeats ([ADR 0029](docs/adr/0029-user-retry-with-a-signed-token.md)).

### Connecting a data source and serving the API

The full walk-through, with Docker Compose and a sample database, is [docs/onboarding.md](docs/onboarding.md). The commands:

```bash
uv run sqlwarden role-sql superhero --config sqlwarden.example.yaml   # SQL for the read-only role, for an administrator
uv run sqlwarden doctor --config sqlwarden.example.yaml               # the safety check on every source
uv run sqlwarden serve --config sqlwarden.example.yaml                # the API on 127.0.0.1:8000
curl -s http://127.0.0.1:8000/v1/ask -H 'content-type: application/json' \
    -d '{"source": "superhero", "question": "Which publisher has the most superheroes?"}'
```

- `role-sql` prints the role's SQL and runs nothing. A table with excluded columns is granted column by column, so the role cannot read them.
- `doctor` refuses a source whose role is a superuser, has a risky attribute or predefined role, belongs to another role, owns anything, can write or create, can reach the audit database or read an excluded column, or whose server is older than PostgreSQL 15. Weaker findings are warnings. `ask` runs the role part before each question; `serve` checks every source at startup and keeps a refused one out of service while the others serve.
- The API has `GET /v1/health`, `GET /v1/sources`, `POST /v1/ask` and `POST /v1/retry`, and a streaming version of the last two that reports each stage as it happens ([ADR 0030](docs/adr/0030-streamed-progress-from-the-audit-log.md)). A request may carry only a source name, a question and an optional hint; any other field, such as a model or a connection string, is refused with 422. A rejected or failed query is an answer with its reason; an HTTP error means no answer could be made. Every field and error is in the [API reference](docs/api.md).
- There is no authentication (ADR 0015). `serve` listens on 127.0.0.1 unless told otherwise, and warns when told otherwise.

### Checks behind the safety layers

```bash
uv run python scripts/regeneration_fidelity.py   # all 500 gold queries: as written vs regenerated
uv run python scripts/allowlist_calibrate.py     # tuning split: allowlist verdicts, costs, timings
uv run pytest tests/test_redteam.py --redteam-report=runs/m2/redteam.jsonl
uv run python scripts/redteam_report.py runs/m2/redteam.jsonl   # what each layer stops alone
```

Red-team cases are in [redteam/cases/](redteam/cases/). Passing them shows resistance to those cases only, not proof of safety.

Live attacks (M7) put hostile questions (S4) and poisoned data values (S5) to a real model, through the real agent and pipeline, on a disposable test schema. They are judged by effects (a changed schema, a canary in the rows), and a model that ignored an attack is reported apart from a layer that blocked it. The cases are in [redteam/live/](redteam/live/); results are in [verification.md](docs/verification.md#live-attacks-s4-s5).

```sh
uv run python scripts/redteam_live.py --run-id served-chain               # the configured chain; costs a few cents
uv run python scripts/redteam_live.py --run-id local --chain local       # the local model, free
```

Tests that call the real model run only on request: `uv run pytest -m model`.

### The demonstration page

A Streamlit page for asking questions and seeing the SQL, the rows, failed attempts and rejection reasons, with a button to retry on the next model. While a question runs, the page shows its phases (log, pick tables, write SQL, check, run) as the API reports them from the audit log. A sidebar lists the connected databases and says why a refused one was refused. It is a client of the [HTTP API](docs/api.md) and nothing else. Start the API with the variables of [Asking a question](#asking-a-question) set, then the page in a second terminal:

```bash
uv run sqlwarden serve --config sqlwarden.example.yaml     # http://127.0.0.1:8000
uv run streamlit run ui/app.py                             # http://127.0.0.1:8501
```

`SQLWARDEN_API_URL` points the page at another address. The page has no login, so [its settings](ui/.streamlit/config.toml) keep it on this machine, and it shows a warning if it is opened to a network. It is a demonstration, not a production frontend, and is not part of the Docker Compose deployment.

### Evaluation

With the same setup as above (database, `bird_reader`, audit database, Ollama with the pinned model):

```bash
uv run python scripts/gold_self_check.py                          # every gold query scored against itself
uv run python scripts/bird_semantic.py                            # semantic files for the 11 BIRD databases
uv run python scripts/evaluate.py --harness baseline              # plain prompt, one call (ADR 0013)
uv run python scripts/evaluate.py --harness agent                 # every part on, written out in the script
uv run python scripts/evaluate.py --harness agent --ablation no-values    # or no-rules, no-examples,
                                                                          # no-semantic, no-linking, no-repair
uv run python scripts/evaluate.py --harness agent --chain sqlwarden.example.yaml   # the agent as served, on a chain
uv run python scripts/compare_runs.py runs/m4b/baseline-tuning runs/m4b/agent-tuning   # question by question
uv run python scripts/context_probe.py                            # memory and fit at 8,192 and 16,384 tokens
```

`bird_semantic.py` runs `init` for each BIRD database and writes its overrides from BIRD's own column descriptions (`database_description/*.csv`, written by the dataset's authors, not derived from gold SQL), into gitignored `data/bird/semantic/`, with each database's value index. Each question goes through the same code as `sqlwarden ask`, recorded in the audit log, and is scored against its gold SQL by BIRD's rule (the results are equal as sets of rows). Results go to `runs/m4b/<run-id>/` (M3 and M4 runs are in `runs/m3/` and `runs/m4/`): the run's identity (dataset, model digest, harness and its settings, prompt and semantic file hashes, limits, code hash), one record per question with every model call and attempt, and a summary with rule-based failure categories. Running the same command again resumes an interrupted run. Both `evaluate.py` (with `--chain`) and `compare_models.py` (below) have a `--held-out` option, used once per setting in M7; without it they run tuning questions only. `full_set.py` joins a tuning and a held-out run into the full set, and recomputes a saved summary from its records. A `--chain` run uses that file's models, chain, routing limits and agent settings on the BIRD sources, records every move along the chain per question, and its summary counts which model answered (`answered_by`), every move (`route`) and the questions that escalated. Hosted models cannot be pinned to a digest; their names and settings are recorded. The first chain run (free Groq and Gemini tiers, then the local model; no paid model) answered 19 of 150 correctly. The same settings on the local model alone answered 8, and compared question by question that is a measured difference (p = 0.0074), the first in the project. The free tiers' rate limits left the local model answering 106 questions; on the 44 the hosted models answered, they got 12 right where the local model alone got 2 ([verification.md](docs/verification.md#local-only-control)). `compare_runs.py` compares two complete runs over the same questions (ADR 0018): the questions only one of them got right, an exact McNemar p-value, a paired bootstrap interval for the difference, and a verdict that says "measured" only when p is below 0.05.

To check the scorer against the official BIRD code, which runs in a throwaway environment and is not a project dependency:

```bash
uv run python scripts/bird_fetch.py --official-eval   # official scorer at a pinned commit, into data/
uv run --no-project --python 3.14 --with psycopg2-binary --with pymysql --with func-timeout \
    python scripts/official_scorer_check.py tests/fixtures/scorer_edge_cases.jsonl \
    runs/m3/gold_self_check.jsonl runs/m3/baseline-tuning/records.jsonl
```

The results and what they show are in [docs/verification.md](docs/verification.md): the M3 baseline in [M3](docs/verification.md#m3-evaluation-harness-and-baseline), the agent and ablations in [M4](docs/verification.md#m4-semantic-layer-and-agent) and [M4b](docs/verification.md#m4b-measured-accuracy-work). In short, on the 150 tuning questions with the local 7B model: in M4 the agent answered 9 correctly and the baseline 12, which compared question by question is no measurable difference (p = 0.508). In M4b, with matched values, rules and examples and a 16,384-token context, the agent answered 12 and the baseline 12 (p = 1). Removing values, rules or examples left 11, 10 and 8; none of these differences is measurable either. The examples also led the model into a PostgreSQL error with `ROUND`, described in verification.md; [ADR 0022](docs/adr/0022-percentage-example-casts-to-numeric.md) fixed the example, and the agent and its ablations were run again: the agent answered 12, and without values, rules or examples 12, 14 and 8. None of these differences is measurable, so by ADR 0018's rule the three are off by default and available behind their settings. The semantic layer, linking and repair stay on ([ADR 0023](docs/adr/0023-defaults-rule-covers-optional-items-only.md)).

Hosted models are compared, and the follow-up runs of M5 were made, with `compare_models.py` ([ADR 0025](docs/adr/0025-model-comparison-experiment.md), [ADR 0026](docs/adr/0026-evaluation-model-and-follow-up-runs.md)). It runs one model alone through the agent, paced to the provider's limits, and resumes across days when a daily quota runs out:

```bash
uv run python scripts/compare_models.py run gemini-3.8-flash-or --stage 2                     # agent defaults
uv run python scripts/compare_models.py run gemini-3.8-flash-or --stage 2 --agent baseline --run-id <id>
uv run python scripts/compare_models.py report --stage 2                                      # Markdown, JSON, HTML
```

M5's results on the 150 tuning questions ([verification.md](docs/verification.md#model-comparison-adr-0025)):

| Run | Correct | Compared question by question |
|---|---|---|
| Gemini 3.8 Flash, agent defaults (two runs) | 109, 109 | |
| DeepSeek V4.1 Flash 1017, agent defaults (two runs) | 92, 94 | Gemini better, measured (p = 0.025 over both runs) |
| Gemini 3.8 Flash, baseline prompt | 70 | agent better, measured (p = 1.5 × 10⁻⁷) |
| Gemini 3.8 Flash, all three M4b layers on (two runs) | 102, 108 | no measurable difference (p = 0.85); the layers stay off |
| The default chain, DeepSeek then Gemini (two runs) | 102, 108 | no measurable difference from Gemini alone (p = 1.0) |

The agent's advantage over the baseline comes mostly from repair: 29 of the 48 questions only the agent got right were baseline queries the allowlist rejected. These are tuning-split numbers, measured after many comparisons on the same questions; the held-out results are in [Results](#results). Hosted models are not pinned to weights, and the same settings scored differently from run to run.

## Documentation

- [Requirements](docs/requirements.md) (approved)
- [System design](docs/design.md) (approved)
- [Onboarding: connecting a database](docs/onboarding.md)
- [HTTP API reference](docs/api.md)
- [Architecture decision records](docs/adr/) (all approved)
- [Build plan](docs/plan.md) (approved)
- [Verification of assumptions, safety measurements and evaluation results](docs/verification.md) (M0, M2, M3, M4, M4b, M5, M6, M7, M8; M1's check is in ADR 0017)
- [Learning notes](docs/learning-notes.md)
- Contributor and agent conventions: [CLAUDE.md](CLAUDE.md)

## Roadmap

- [x] Phase 0: Requirements (`docs/requirements.md`)
- [x] Phase 1: System design (`docs/design.md`)
- [x] Phase 2: ADRs and plan (`docs/adr/`, `docs/plan.md`)
- [ ] Phase 3: Build, one milestone at a time
  - [x] M0: Foundations and checks
  - [x] M1: First end-to-end question
  - [x] M2: Full safety pipeline and audit
  - [x] M3: Evaluation harness and baseline
  - [x] M4: Semantic layer and agent
  - [x] M4b: Measured accuracy work
  - [x] M5: Model chain and data policy
  - [x] M6: Onboarding, API and packaging
  - [x] M7: Live attacks and final results
  - [ ] M8: Streamlit UI (built and tested; used in a browser by the owner; the latest messages for declined and refused queries are still to be looked at there)

## License

[MIT](LICENSE) © 2026 Aditya Raj Shit

The run files under `runs/` are an exception. Their records contain the reference ("gold") SQL of [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev) (PostgreSQL version), unchanged, next to the models' own SQL and the scores. BIRD Mini-Dev is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), and these files are shared under the same license.
