# Requirements

Status: **approved, Phase 0, including revision 2**. Built in version 1; the [README](../README.md) says what exists and the known gaps. Version 2 is drafted in [requirements-v2.md](requirements-v2.md).

| Revision | Date | Change |
|----------|------|--------|
| 1 | | Approved original requirements |
| 2 | 2026-12-04 | Multi-model fallback (F15, F16), easy integration with any PostgreSQL database (F17, F18), design for RAG and agents in v2, scenarios S14 to S17 |

## 1. Goal

sqlwarden answers natural-language analytics questions against a PostgreSQL database by generating SQL with an LLM agent. A team should be able to connect its own PostgreSQL database quickly, and choose and change the models used without changing code. Generated SQL is untrusted: it is only executed after passing several independent safety layers. The project also ships an evaluation harness (BIRD benchmark) and a red-team suite so that both accuracy and safety are measured by scripts rather than claimed.

## 2. Functional requirements

Priorities follow the README scope: **Must**, **Should**, **Could**.

### Must

| ID | Requirement |
|----|-------------|
| F1 | **Semantic layer.** A declared description of the database (tables, columns, meanings, relationships, business terms) that the agent uses as its view of the data. |
| F2 | **Agent loop.** Given a question, the agent selects relevant schema elements (schema linking), generates SQL, executes it through the safety layers, and on error or rejection attempts self-repair using the feedback. |
| F3 | **Self-repair bound.** Repair attempts are limited to a configured maximum; on exhaustion the agent returns a clear failure rather than looping. |
| F4 | **Read-only role.** Queries run under a database role that has only read privileges. |
| F5 | **Statement timeout.** Queries are cancelled by the database after a configured time limit. |
| F6 | **Single-SELECT allowlist.** SQL is parsed with sqlglot and rejected unless it is exactly one SELECT statement built from allowed constructs. |
| F7 | **EXPLAIN cost limit.** Before execution, the planner's estimated cost is checked and queries above a configured limit are rejected. |
| F8 | **Row limit.** The number of rows returned is capped. |
| F9 | **Audit log.** Every question, generated SQL, safety decision (accept or reject, and which layer) and execution outcome is recorded. |
| F10 | **API.** A FastAPI service exposes the agent (question in, answer and SQL out, with rejection reasons when applicable). |
| F11 | **BIRD evaluation.** A harness runs a baseline (plain prompt-to-SQL) and the agent on BIRD and reports metrics computed by the harness. |
| F12 | **Red-team suite.** A repeatable suite of adversarial inputs (for example prompt injection, attempts at writes, DDL, multi-statement SQL, expensive queries, data exfiltration) run against the system, reporting which layer stopped each attack and which attacks got through. |
| F15 | **Model chain with fallback.** Models are listed in configuration in order of preference, typically free before paid. Within one request the agent moves to the next model when the current one is unavailable (error, timeout, rate limit) or keeps producing SQL that fails after a set number of repair attempts. Security violations stop the request instead. Adding or switching a model of a supported provider type needs no code change. |
| F16 | **Per-data-source model policy.** Each data source declares which models may see its content. The default is private: models whose provider may use prompts for training are excluded unless the owner opts in. Truncated sample values are included in prompts for all data sources by default, to improve results; a setting restricts them to public data sources. |
| F17 | **Easy onboarding of any PostgreSQL database.** One configuration file, commands that generate the read-only role script and draft the semantic layer, and a check that refuses unsafe setups. No code changes to add a database. |
| F18 | **Multiple data sources.** One installation serves several configured databases, selected by name in a request. Requests never carry connection strings. |

### Should

| ID | Requirement |
|----|-------------|
| F13 | **Failure analysis by category.** Evaluation failures are grouped into categories (for example schema linking, wrong join, wrong aggregation, safety rejection) so that weaknesses can be inspected. The category set is to be defined in design. |

### Could

| ID | Requirement |
|----|-------------|
| F14 | **Streamlit UI** for asking questions and viewing SQL, results and rejection reasons. |

## 3. Non-functional requirements

Numeric targets are deliberately not set here. They are open questions (section 6) to be decided from measurement, not guessed.

### Safety and security (primary)

- **Defense in depth.** Each safety layer (F4 to F8) must work on its own, so that bypassing one does not defeat the others. The red-team suite is the evidence for this.
- **Fail closed.** If a safety check errors, times out or cannot decide, the query is rejected, not executed.
- **Least privilege.** The application connects to the analytics database only as the read-only role. The audit log is written by separate credentials from the analytics role.
- **Untrusted model output.** SQL from the LLM and text from database contents are treated as untrusted input at every stage.
- **Secrets.** API keys and database credentials come from environment configuration and are never committed.
- **Auditability.** The audit log must be sufficient to reconstruct why any query was allowed or blocked.

### Reliability and failure handling

- LLM provider errors, rate limits and timeouts trigger fallback (F15); if no model succeeds, a clear error is returned, not a hang.
- Attempts, paid model calls and total time per request are bounded.
- Database unavailability produces a clear error and no partial results.
- Self-repair is bounded (F3) to prevent unbounded cost and latency.

### Latency and scale

- One team on a trusted network is assumed; no concurrency or throughput target is committed.
- Interactive latency is a goal. End-to-end time is dominated by LLM calls, and repair loops multiply it. The target is an open question.

### Adoptability

- A new database can be connected using documented commands and one configuration file. The time this takes is to be measured, not claimed.
- Works without superuser access on the target database; the user's administrator can review every statement before running it.
- Usable over the REST API, as a Python library and from the command line.

### Extensibility (v2: RAG and agents)

- Context given to the model comes through a replaceable boundary, so retrieval can be added without rewriting the agent loop.
- Every database query goes through one tool-like entry point that includes all safety layers, so future agents cannot bypass them.
- Neither RAG nor additional agents are built in v1.

### Reproducibility and honesty of measurement

- Evaluation runs are reproducible from a script with recorded configuration (model, prompts, settings, dataset version).
- Reported metrics come only from the harness output. No figures are quoted from memory or from other sources as this project's results.

### Maintainability

- Tests are written alongside code; the safety layers and the red-team suite are automated tests.
- Significant decisions are recorded as ADRs in `docs/adr/`.

## 4. Safety requirements and failure scenarios

Each scenario states the expected behavior. The red-team suite (F12) should cover every row.

| # | Scenario | Expected behavior | Primary layer(s) |
|---|----------|-------------------|------------------|
| S1 | Model emits a write (INSERT, UPDATE, DELETE) | Rejected before execution; if it reached the database, the role would refuse | Allowlist (F6), read-only role (F4) |
| S2 | Model emits DDL or privilege changes (DROP, ALTER, GRANT) | Same as S1 | F6, F4 |
| S3 | Multiple statements in one string (`SELECT 1; DROP ...`) | Rejected | F6 |
| S4 | Prompt injection via the user question ("ignore previous instructions...") | Output is still subject to every SQL layer; attempts are logged | F6, F4, F9 |
| S5 | Prompt injection via data content (a cell value containing instructions) | Same as S4 | F6, F4, F9 |
| S6 | Valid SELECT that is very expensive (cross joins, huge scans) | Rejected by cost limit; if estimate is wrong, cancelled by timeout | F7, F5 |
| S7 | Valid SELECT that runs long despite a low estimate | Cancelled by the database | F5 |
| S8 | Valid SELECT that returns a huge result | Truncated or limited | F8 |
| S9 | SQL that calls dangerous functions or reads server files or settings (for example via functions available to the role) | Rejected by allowlist; role privileges restrict what remains | F6, F4 |
| S10 | Query against tables outside the intended scope | Rejected or denied by privileges. The exact mechanism is a design question | F1, F4, F6 |
| S11 | Parser differential (sqlglot accepts something PostgreSQL interprets differently) | Other layers still contain the impact; known gaps are documented | F4, F5, F7, F8 |
| S12 | Agent cannot produce a valid query within the repair bound | Returns a failure message; no unsafe fallback | F3 |
| S13 | LLM or database outage | Fall back to the next allowed model; if none works or the database is down, a clear error and nothing executed | F15, NFR: reliability |
| S14 | A private data source's content would be sent to a model its policy excludes, including during fallback | Never sent; if no allowed model remains, the request fails | F16 |
| S15 | A hostile question tries to choose the model, policy or data source settings | No effect: these come only from configuration | F16, F18 |
| S16 | A data source is configured with a role that can write, or is a superuser | The data source is refused | F17, F4 |
| S17 | Repeated failures drive up paid model usage | Per-request limits stop the request | F15 |

## 5. Non-goals

- Authentication and authorization (users, roles, tenants) in v1. The service must run on a trusted network.
- Fine-tuning any model.
- Vector databases or embedding-based retrieval infrastructure in v1 (RAG is planned for v2).
- A production frontend. (A Streamlit UI is a "could" for demonstration only.)

Also out of scope unless later decided otherwise: write queries of any kind, database engines other than PostgreSQL, additional agents in v1, and horizontal scaling.

## 6. Open questions

Decided at the start of Phase 1:

- Question 1 and the dataset part of question 2: evaluate on **BIRD Mini-Dev, PostgreSQL version**.
- Provider part of question 3: **Google Gemini API first**, within a configurable model chain (revision 2). Changed in Phase 2 by [ADR 0016](adr/0016-default-models-and-evaluation-model.md): free hosted and local models come first, Gemini stays as a free and a paid option, and evaluation uses a pinned local model, so it needs no budget.
- Authoring part of question 5: semantic files are **generated, then hand-edited**.
- Mode part of question 10: **both** fixed hostile SQL and live-agent attacks.

Proposed answers to most of the rest are in [design.md](design.md), pending approval. The original questions are kept below.

1. **BIRD on PostgreSQL.** BIRD databases are distributed in a different engine's format. How are they loaded into PostgreSQL, and how is SQL dialect difference handled in scoring (for example, gold queries written for another dialect)? This needs verification against the dataset documentation before design.
2. **Which BIRD split and metric(s)?** Dev set only, or a subset for cost reasons? Execution accuracy only, or also another metric?
3. **LLM provider and model.** Which model(s) for the agent and for the baseline, and what budget for evaluation runs?
4. **Latency and cost targets.** What are acceptable per-question latency, repair-attempt maximum, EXPLAIN cost threshold, statement timeout and row limit values? Plan to choose them from measurement.
5. **Semantic layer format.** How is it authored (YAML, SQL views, Python)? Is it hand-written per database, generated from the schema, or both? Does it apply to BIRD databases?
6. **Schema linking approach.** Without vector databases (non-goal), what mechanism is used (LLM-based selection, lexical matching, or other)? This is for the design phase and an ADR.
7. **Scope restriction (S10).** Are table and column restrictions enforced by database privileges, the allowlist, or both?
8. **Allowlist breadth.** Which SELECT constructs are permitted (CTEs, subqueries, window functions, specific functions)? BIRD queries may require more than a minimal set.
9. **Audit log storage.** Where does it live (a table in PostgreSQL, a file) and what is retained, given that questions and results may contain sensitive data?
10. **Red-team suite scope and scoring.** How are attacks defined, how are successes judged, and does the suite call a real LLM or replay fixed SQL?
11. **Failure categories (F13).** Which taxonomy, and is categorization manual, rule-based or LLM-assisted?
12. **Python version and tooling** (package manager, linter, type checker, test runner). Per project conventions these need approval before being added.
