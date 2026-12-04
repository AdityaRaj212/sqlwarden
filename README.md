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

## Documentation

- [Requirements](docs/requirements.md) (approved)
- [System design](docs/design.md) (approved)
- [Architecture decision records](docs/adr/) (most approved; 0001, 0005, 0010 and 0016 proposed)
- [Build plan](docs/plan.md) (draft)
- Contributor and agent conventions: [CLAUDE.md](CLAUDE.md)

## Roadmap

- [x] Phase 0: Requirements (`docs/requirements.md`)
- [x] Phase 1: System design (`docs/design.md`)
- [ ] Phase 2: ADRs and plan (drafts in `docs/adr/` and `docs/plan.md`, awaiting approval)
- [ ] Phase 3: Build, one milestone at a time

## License

[MIT](LICENSE) © 2026 Aditya Raj Shit
