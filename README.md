# sqlwarden

Text-to-SQL analytics agent with defense-in-depth safety, a BIRD benchmark harness and a red-team suite (Python, FastAPI, PostgreSQL).

**Status: early build (milestone M1 of 8).** One question can be asked from the command line against one configured data source, behind the first safety layers. Most of the scope below is still planned.

## Goal

Let a user ask analytics questions in natural language and get answers from a PostgreSQL database, while treating the model-generated SQL as untrusted input. Safety comes from several independent layers, so that no single failure (a prompt injection, a model mistake, a parser gap) is enough to cause harm. Quality and safety are both measured, not asserted: a BIRD benchmark harness compares a baseline against the agent, and a red-team suite attacks the safety layers.

## Scope

The intended scope of v1. Items marked *(partly built)* exist in a first form; everything else is planned. See the [roadmap](#roadmap).

### Must

- Semantic layer
- Model chain with fallback from free to paid models, with a per-database data policy
- Connect any PostgreSQL database through one configuration file and setup checks
- Agent loop with schema linking and self-repair *(partly built: one attempt, no linking or repair)*
- Safety layers:
  - read-only database role *(built: generated role SQL, read-only transaction)*
  - statement timeout *(built)*
  - sqlglot single-SELECT allowlist *(partly built: one query, known tables, short function list)*
  - EXPLAIN cost limit
  - row limit *(built)*
  - audit log
- BIRD evaluation: baseline vs agent
- Red-team suite

### Should

- Failure analysis by category

### Could

- Streamlit UI

### Later (v2)

- Retrieval-augmented generation (RAG)
- Additional agents

## Non-goals

- Authentication and authorization (in v1)
- Fine-tuning
- Vector databases (in v1)
- A production frontend

## Stack

Python, PostgreSQL, sqlglot, psycopg, Pydantic, httpx; FastAPI is planned. A configurable model chain is planned that tries free hosted models (Groq, the Gemini free tier) and a local model (Ollama) before a paid Gemini model; today only the local model through Ollama is supported. Evaluated on BIRD Mini-Dev (PostgreSQL) with a pinned local model. Streamlit is a "could". Choices are provisional until recorded as ADRs in [docs/adr/](docs/adr/).

## Development

What exists so far (milestones M0 and M1): a development database, scripts that download and load BIRD Mini-Dev, a fixed evaluation split, a local-model check, and `sqlwarden ask`, which answers one question about one data source with a local model. There is no API, audit log, cost limit, agent loop, evaluation harness or red-team suite yet.

Requirements: [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync                          # Python 3.14 environment from uv.lock
docker compose up -d --wait      # PostgreSQL 18.7 on 127.0.0.1:54318 (development only)
uv run pytest                    # tests; database tests need the container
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

Local evaluation model ([ADR 0016](docs/adr/0016-default-models-and-evaluation-model.md)): install [Ollama](https://ollama.com), start its server, then:

```bash
ollama pull qwen2.5-coder:7b                              # about 4.7 GB
uv run python scripts/model_probe.py qwen2.5-coder:7b     # context, memory and speed check
```

Ollama's default context is too small for BIRD prompts and cuts them without an error; the probe shows this. sqlwarden therefore uses Ollama's native API, which sets the context on every call and fails instead of cutting ([ADR 0017](docs/adr/0017-local-model-through-ollama-native-api.md)). What was checked, and what was found, is in [docs/verification.md](docs/verification.md).

### Asking a question

With the database loaded and Ollama running:

```bash
uv run python scripts/bird_role.py      # read-only role bird_reader (development password)
export BIRD_READER_DSN=postgresql://bird_reader:bird_reader_dev_only@127.0.0.1:54318/bird
uv run sqlwarden ask superhero "How many superheroes are published by Marvel Comics?" \
    --config sqlwarden.example.yaml
```

It prints the model, the SQL that ran and the rows. What happens to a question:

1. The data source must be marked `public`; private sources are refused until the data policy exists (M5).
2. The schema of the source's configured tables is read with its read-only role and sent to the model with the question.
3. The allowlist checks the SQL: one query; no writes anywhere in it; only the source's tables (or CTEs in scope); a short list of functions. A rejection is printed with its reason.
4. The SQL regenerated from the checked tree, with every table qualified by its schema, runs in a read-only transaction with a statement timeout, through a server-side cursor that fetches at most the row limit plus one row. The transaction is always rolled back.

Tests that call the real model run only on request: `uv run pytest -m model`.

## Documentation

- [Requirements](docs/requirements.md) (approved)
- [System design](docs/design.md) (approved)
- [Architecture decision records](docs/adr/) (approved)
- [Build plan](docs/plan.md) (approved)
- [Verification of assumptions](docs/verification.md) (M0; M1's check is in ADR 0017)
- [Learning notes](docs/learning-notes.md)
- Contributor and agent conventions: [CLAUDE.md](CLAUDE.md)

## Roadmap

- [x] Phase 0: Requirements (`docs/requirements.md`)
- [x] Phase 1: System design (`docs/design.md`)
- [x] Phase 2: ADRs and plan (`docs/adr/`, `docs/plan.md`)
- [ ] Phase 3: Build, one milestone at a time
  - [x] M0: Foundations and checks
  - [x] M1: First end-to-end question
  - [ ] M2: Full safety pipeline and audit

## License

[MIT](LICENSE) © 2026 Aditya Raj Shit
