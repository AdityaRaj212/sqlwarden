# sqlwarden

Text-to-SQL analytics agent with defense-in-depth safety, a BIRD benchmark harness and a red-team suite (Python, FastAPI, PostgreSQL).

**Status: planning phase. Implementation has not started.**

## Goal

Let a user ask analytics questions in natural language and get answers from a PostgreSQL database, while treating the model-generated SQL as untrusted input. Safety comes from several independent layers, so that no single failure (a prompt injection, a model mistake, a parser gap) is enough to cause harm. Quality and safety are both measured, not asserted: a BIRD benchmark harness compares a baseline against the agent, and a red-team suite attacks the safety layers.

## Planned scope

Nothing below exists yet. This is the intended scope, to be refined in the design and planning phases.

### Must

- Semantic layer
- Model chain with fallback from free to paid models, with a per-database data policy
- Connect any PostgreSQL database through one configuration file and setup checks
- Agent loop with schema linking and self-repair
- Safety layers:
  - read-only database role
  - statement timeout
  - sqlglot single-SELECT allowlist
  - EXPLAIN cost limit
  - row limit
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

## Planned stack

Python, FastAPI, PostgreSQL, sqlglot. A configurable model chain that tries free hosted models (Groq, the Gemini free tier) and a local model (Ollama) before a paid Gemini model. Evaluated on BIRD Mini-Dev (PostgreSQL) with a pinned local model. Streamlit is a "could". Choices are provisional until recorded as ADRs in [docs/adr/](docs/adr/).

## Development

What exists so far (milestone M0): a development database, scripts that download and load BIRD Mini-Dev, a fixed evaluation split, a local-model check, and tests. sqlwarden cannot answer questions yet.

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

Ollama's default context is too small for BIRD prompts and cuts them without an error; the probe shows this. What was checked, and what was found, is in [docs/verification.md](docs/verification.md).

## Documentation

- [Requirements](docs/requirements.md) (approved)
- [System design](docs/design.md) (approved)
- [Architecture decision records](docs/adr/) (approved)
- [Build plan](docs/plan.md) (approved)
- [Verification of assumptions](docs/verification.md) (M0)
- [Learning notes](docs/learning-notes.md)
- Contributor and agent conventions: [CLAUDE.md](CLAUDE.md)

## Roadmap

- [x] Phase 0: Requirements (`docs/requirements.md`)
- [x] Phase 1: System design (`docs/design.md`)
- [x] Phase 2: ADRs and plan (`docs/adr/`, `docs/plan.md`)
- [ ] Phase 3: Build, one milestone at a time
  - [x] M0: Foundations and checks
  - [ ] M1: First end-to-end question

## License

[MIT](LICENSE) © 2026 Aditya Raj Shit
