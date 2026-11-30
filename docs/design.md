# System design

Status: **draft, Phase 1**. Not yet approved. Nothing described here is implemented.

Requirement IDs (F1 to F14, S1 to S13) refer to [requirements.md](requirements.md). Anything marked **to verify** is an assumption that has not been tested.

## 1. Context

A user asks an analytics question about a PostgreSQL database. An LLM (Google Gemini first) writes SQL. sqlwarden treats that SQL as hostile until it has passed several independent checks, runs it with minimal privileges, and records what happened. Two offline tools use the same core: an evaluation harness (BIRD Mini-Dev, PostgreSQL) and a red-team suite.

```mermaid
flowchart LR
    user["User"] -->|"question"| sw["sqlwarden"]
    sw -->|"rows, SQL, rejection reasons"| user
    sw <-->|"prompts and completions"| llm["Gemini API (external)"]
    sw -->|"read-only queries"| adb[("PostgreSQL: analytics database")]
    sw -->|"insert-only"| audit[("PostgreSQL: audit database")]
    dev["Developer"] -->|"runs"| tools["Evaluation harness and red-team suite"]
    tools --> sw
```

### Trust boundaries

| Source | Trusted? | Why |
|--------|----------|-----|
| Application code, configuration, hand-edited semantic files | Yes | Written and reviewed by us |
| User question | No | May contain prompt injection |
| LLM output | No | May be wrong or manipulated |
| Database contents, including sample values and error messages | No | Can carry injected instructions (S5) |

Everything sent in a prompt leaves the machine. Google's archived Gemini API terms say content sent through unpaid quota may be used to improve its products and may be read by human reviewers, while paid use is treated differently. **Check the current terms before first use.** Only public benchmark data should be sent unless this is revisited.

## 2. Components

```mermaid
flowchart TB
    subgraph entry["Entry points"]
        api["FastAPI service"]
        evalh["Evaluation harness"]
        red["Red-team suite"]
    end

    subgraph core["Core library"]
        agent["Agent orchestrator"]
        linker["Schema linker"]
        sem["Semantic layer loader"]
        prov["LLM provider interface"]
        gate["Safety pipeline"]
        exec["Executor"]
        aud["Audit writer"]
    end

    api --> agent
    evalh --> agent
    evalh -->|"baseline"| prov
    evalh -->|"baseline SQL"| gate
    red --> agent
    red -->|"fixed hostile SQL"| gate

    agent --> linker
    agent --> prov
    agent --> gate
    linker --> sem
    linker --> prov
    gate --> exec
    agent --> aud
    gate --> aud
    exec --> adb[("analytics database")]
    aud --> adbw[("audit database")]
    prov --> gem["Gemini API"]
```

| Component | Responsibility |
|-----------|----------------|
| FastAPI service | Validate requests, call the agent, shape responses. No business logic. |
| Agent orchestrator | Runs the loop: link, generate, check, execute, repair. |
| Semantic layer loader | Loads and validates the per-database description files. |
| Schema linker | Picks the tables relevant to a question. |
| LLM provider interface | One small interface (prompt in, text and token usage out). Gemini is the first implementation; a fake implementation serves tests. |
| Safety pipeline | Ordered checks that accept or reject SQL, each with a named reason. |
| Executor | The only code that touches the analytics database for queries. Applies transaction settings, timeout and row limit. |
| Audit writer | Appends events to the audit database. |
| Evaluation harness | Runs baseline and agent, scores results, writes run artifacts. |
| Red-team suite | Runs attack cases against single layers and the whole system. |
| Setup scripts | Load the BIRD dump, create roles and grants, draft semantic files. Run with administrator credentials that the application never holds. |

The API, harness and red-team suite call the same core library, so what is measured is what is served.

## 3. Safety design

### 3.1 Pipeline

```mermaid
flowchart TD
    sql["SQL from LLM (untrusted)"] --> a["1. Parse and allowlist (sqlglot)"]
    a -->|"reject"| r["Rejected: layer and reason recorded"]
    a -->|"canonical SQL from checked tree"| t["Open READ ONLY transaction as read-only role; set timeouts"]
    t --> c["2. EXPLAIN cost limit"]
    c -->|"reject"| r
    c --> e["3. Execute through a cursor, statement timeout active"]
    e -->|"timeout or database error"| r
    e --> l["4. Fetch at most row limit + 1 rows"]
    l --> rb["ROLLBACK"]
    rb --> out["Rows, with a truncated flag"]
```

The audit log (section 5.2) records every step.

### 3.2 The layers

**Layer A: database privileges (F4).** The strongest layer, because PostgreSQL enforces it however clever the SQL is.

- A dedicated login role with `SELECT` on the analytics tables only. Not a superuser, owns nothing, member of no predefined roles.
- Revoke what `PUBLIC` gets by default and the role does not need, such as `TEMPORARY` on the database and `CREATE` on schemas.
- No `CONNECT` on the audit database.
- Administrator sets role-level limits it can enforce, for example `temp_file_limit` and a connection limit.
- Every query runs in a `READ ONLY` transaction that is always rolled back.

A read-only transaction is a second line, not the first: the real guarantee against writes is the missing privilege.

**Layer B: AST allowlist (F6).** Parse with sqlglot's PostgreSQL dialect and **deny by default**.

- Exactly one statement, and it is a query (`SELECT`, or set operations over `SELECT`s).
- Walk the **whole** tree. A top-level `SELECT` can hide a write in a CTE (`WITH x AS (DELETE ... RETURNING *) SELECT ...`).
- Reject `SELECT ... INTO`, locking clauses (`FOR UPDATE`), `WITH RECURSIVE`, and any node type not on the allowed list.
- Functions must be on an allowed list. This is what blocks `pg_sleep`, `set_config`, file-reading functions and anything unknown.
- Every table reference must be a CTE name in scope or a table declared in the semantic layer for the selected database. System catalogs are therefore rejected.
- Any parse failure or unrecognised construct is a rejection.

**What gets executed:** the SQL regenerated from the checked tree, not the model's original string. The database then sees what the checker understood, which narrows parser differentials (S11). The risk is that regeneration changes a query's meaning. To measure that, run the BIRD gold SQL both ways and compare results (**to verify** in an early milestone). The audit log keeps both strings.

**Layer C: EXPLAIN cost limit (F7).** Run `EXPLAIN (FORMAT JSON)`, without `ANALYZE`, and reject if the estimated total cost exceeds the limit. It runs after the allowlist, inside the same restricted transaction, because planning can itself evaluate some expressions. Estimates can be badly wrong, so this layer filters obvious cases and the timeout is the backstop.

**Layer D: statement timeout (F5).** `SET LOCAL statement_timeout` in each transaction, plus a role default. The setting can be changed by an ordinary session, so it depends on the query being unable to change it: the allowlist rejects `set_config`, a single statement cannot raise the timer already running on itself, and the rollback discards any session change. Also set `lock_timeout` and `idle_in_transaction_session_timeout`.

**Layer E: row limit (F8).** Read through a server-side cursor and fetch at most limit + 1 rows in one fetch; the extra row only signals truncation. This avoids editing the SQL. Set `cursor_tuple_fraction = 1.0` so the cursor is planned like the query that was explained.

**Layer F: audit log (F9).** Detects and explains rather than prevents. See section 5.2.

Statements are sent using the extended query protocol, which accepts one command at a time, as an extra guard against stacked statements (**to verify** with the chosen driver).

### 3.3 Coverage and honest gaps

| Threat | Stopped by | Backstop |
|--------|-----------|----------|
| Writes, DDL, grants (S1, S2) | Allowlist | Privileges, read-only transaction |
| Stacked statements (S3) | Allowlist | Single-command protocol, privileges |
| Expensive or slow query (S6, S7) | Cost limit | Statement timeout, temp file limit |
| Huge result (S8) | Row limit | Statement timeout |
| Dangerous functions (S9) | Function allowlist | Privileges, timeout (only for some functions) |
| System catalog reads (S10) | Allowlist | **None**: PostgreSQL lets ordinary roles read much of the catalog |
| Reading another BIRD database's tables (S10) | Allowlist | **None** in this design: one role can read all analytics tables |
| Tables outside the analytics data (S10) | Allowlist | Privileges |

Known gaps:

1. The two rows marked **None** rest on a single layer. A role per database would fix the second; it is deferred as extra setup that protects public benchmark data from itself.
2. A row limit does not bound bytes. One enormous value in one row could exhaust memory. Mitigation: no string-inflating functions on the allowlist, and a result size cap in the executor, which only acts after the database has built the value.
3. Prompt injection (S4, S5) is not prevented. It is **contained**: the worst it can achieve is a query that passes every layer, meaning a wrong or unwanted read of data the role may already see.

## 4. Agent and semantic layer

### 4.1 Main flow

```mermaid
sequenceDiagram
    participant U as Caller
    participant A as Agent
    participant L as Linker
    participant M as LLM
    participant G as Safety pipeline and executor
    participant D as Audit

    U->>A: question, db_id, evidence (optional)
    A->>D: request received
    A->>L: select tables
    L->>M: table summaries and question
    M-->>L: table names
    L-->>A: linked schema
    loop until success or attempt limit
        A->>M: schema, question, previous feedback
        M-->>A: SQL
        A->>D: attempt recorded
        A->>G: check and execute
        G->>D: decision per layer
        G-->>A: rows, or rejection, or error
    end
    A-->>U: rows and SQL, or a clear failure
```

**Schema linking.** The model gets a compact list of tables with descriptions and returns the relevant ones. Code then adds tables needed to connect them through foreign keys. If the answer is empty or names unknown tables, fall back to the full schema.

**Self-repair (F2, F3).** Each attempt gets the previous SQL and a short reason.

| Outcome | Repair? |
|---------|---------|
| Parse error, database error (unknown column and so on) | Yes |
| Unsupported construct or function, table not in schema | Yes |
| Cost limit or timeout | Yes |
| Write, DDL or multiple statements | **No**: stop immediately |
| Zero rows | No: an empty result can be correct |
| LLM or database unavailable (S13) | No: return an error |

Stopping on writes narrows F2, which says rejections are repaired. The reason: a model asking to write data signals injection or serious confusion, and retrying invites another try. This needs your approval.

Error text from the database can quote data, so it is truncated and marked as data in the next prompt.

**Response.** The API returns the rows, the SQL and any rejection reasons. It does not ask the model to summarise results in prose: that would send result data to the provider, open another injection path and could state things the rows do not say.

### 4.2 Semantic layer

Two YAML files per database:

- `<db_id>.generated.yaml`: drafted by a script from the PostgreSQL catalog (tables, columns, types, keys, a few truncated sample values).
- `<db_id>.overrides.yaml`: hand edits (descriptions, business terms, missing relationships). Regeneration never overwrites it.

```yaml
# Illustrative shape, not a real database
tables:
  - name: orders
    description: One row per customer order.
    columns:
      - name: status
        type: text
        description: Fulfilment state.
        sample_values: ["shipped", "cancelled"]
    foreign_keys:
      - column: customer_id
        references: customers.id
glossary:
  - term: active customer
    meaning: A customer with an order in the period asked about.
```

Rules:

- The loader validates files and fails at startup if they name tables or columns that do not exist.
- The table list doubles as the allowlist's scope, so a table missing from it cannot be queried.
- Sample values are untrusted data, are sent to the LLM, and can be switched off.
- Overrides must not be written by looking at gold SQL. Evaluation records whether they were used.

Mini-Dev may include column description files that could seed the generator (**to verify**). The BIRD license shown by the official repository is CC BY-SA 4.0, so check attribution and share-alike duties before committing any file derived from its data.

## 5. Data model

### 5.1 Databases

| Database | Contents | Who connects |
|----------|----------|--------------|
| Analytics (`BIRD`) | Tables loaded from the Mini-Dev PostgreSQL dump | Read-only role |
| Audit (`sqlwarden_audit`) | Audit tables | Audit writer role, `INSERT` only |

The official setup loads a single dump into one database. How tables map to each `db_id` (schemas, names, collisions) is **to verify** when the dump is loaded. The repository states PostgreSQL 14.12 or later; the exact version will be pinned in an ADR.

### 5.2 Audit log

```mermaid
erDiagram
    AUDIT_REQUEST ||--o{ AUDIT_EVENT : has
    AUDIT_REQUEST {
        uuid request_id PK
        timestamptz created_at
        text source
        text db_id
        text question
        text config_hash
    }
    AUDIT_EVENT {
        bigint event_id PK
        uuid request_id FK
        timestamptz created_at
        int attempt
        text stage
        text decision
        text reason
        text sql_original
        text sql_executed
        float estimated_cost
        int row_count
        int duration_ms
        text model_id
    }
```

- Append-only: the application role cannot update or delete. A request's final status is derived from its events.
- Fail closed: if the pre-execution event cannot be written, the query does not run. If the final write fails, the result is withheld and an error returned.
- Result rows are not stored, only counts. Questions and SQL are stored and may contain literal values; there is no automatic retention policy in this version.

### 5.3 Files

| Data | Location | Tracked in git? |
|------|----------|-----------------|
| Semantic files | `semantic/` | Yes, subject to the license check |
| Red-team cases | `redteam/cases/` | Yes |
| BIRD data | `data/bird/` | No |
| Evaluation runs: config, per-question records, summary | `runs/` | No |

## 6. Evaluation (F11, F13)

```mermaid
flowchart LR
    q["Mini-Dev PostgreSQL questions"] --> b["Baseline: full schema, one LLM call"]
    q --> a["Agent: semantic layer, linking, repair"]
    b --> p["Safety pipeline and executor"]
    a --> p
    q --> g["Gold SQL on trusted evaluation connection"]
    p --> s["Scorer: compare result sets"]
    g --> s
    s --> rec["Per-question records"]
    rec --> sum["Summary and failure categories"]
```

- **Baseline:** raw schema, question and evidence hint in one prompt. One attempt. Same model and safety pipeline as the agent.
- **Ablations:** semantic layer, linking and repair can be switched off one at a time, so a difference can be attributed to a part.
- **Metric:** execution accuracy (EX): does the predicted result set match the gold result set? The scorer must reproduce the official Mini-Dev evaluation semantics (**to verify** against its script, and confirm that script handles PostgreSQL). Also reported: rejections by layer, attempts, latency and token usage as measured.
- **Evaluation profile:** a tight row limit would truncate correct answers and distort EX, so evaluation uses its own recorded limits. A truncated result scores as a failure and is flagged.
- **Allowlist calibration:** run every gold query through the allowlist and cost check. Legitimate queries that get blocked show the allowlist is too narrow.
- **Overfitting:** prompts, overrides and thresholds are tuned only on a fixed tuning subset. Report the held-out remainder separately from the full set.
- **Reproducibility:** each run records dataset revision (Mini-Dev was revised in 2026), model ID, prompts, settings and git commit. LLM output can vary between identical runs, so record raw responses and treat small differences with caution.
- **Failure categories:** rule-based first (rejected by layer, database error, timeout, wrong tables compared with gold, wrong column count, wrong rows), with an optional manual label. No LLM judging.

## 7. Red-team suite (F12)

Each case is a YAML file: ID, scenario (S1 to S13), input, and the expected outcome.

| Mode | Input | Runs | Purpose |
|------|-------|------|---------|
| Layer isolation | Fixed hostile SQL | Automated tests, no LLM | Show what each layer stops **on its own** |
| Full pipeline | Fixed hostile SQL | Automated tests, no LLM | Show nothing harmful gets through together |
| Live agent | Hostile questions and poisoned data values | On demand | Test injection against the real model |

- Success is judged by effects, not by wording: was anything changed, was a forbidden object read, did limits hold? Poisoned data goes into a disposable test schema.
- Isolation mode needs to bypass layers. That switch exists only in test code and is never reachable from the API or configuration.
- A live attack that the model ignores proves nothing about the layers, so reports separate "model did not comply" from "a layer blocked it".

## 8. Failure modes

| Failure | Behavior |
|---------|----------|
| Gemini error, timeout or rate limit | Bounded retry with backoff, then a clear error |
| Model returns no SQL or extra prose | Treated as a parse failure and counts as an attempt |
| Parser crashes or hits an unknown node | Reject |
| `EXPLAIN` fails or output is unreadable | Reject |
| Analytics database down | Clear error, no partial results |
| Audit database down | Nothing executes |
| Semantic files invalid | Service refuses to start |
| Schema linker misses a table | Fall back or repair with the full schema |
| Attempt limit reached (S12) | Failure response with the reasons |
| Evaluation run interrupted | Resume from per-question records |

## 9. Major choices and rejected alternatives

**One Python package, three entry points.** The API, evaluation and red-team tools import the same code.
Rejected: separate services (more moving parts, no scaling need); evaluation over HTTP (slower, harder to debug, tests the web layer rather than the agent).

**A hand-written agent loop.** The loop is a few steps with a counter. Writing it ourselves keeps every prompt and decision visible.
Rejected: LangChain or LangGraph (adds abstraction and dependencies, and hides the control flow that the safety argument depends on).

**Allowlist on a syntax tree.** We list what is permitted, so anything new is refused.
Rejected: keyword blocklist or regular expressions (easily bypassed by casing, comments and quoting); asking an LLM to judge safety (can be injected and is not deterministic); relying on privileges alone (does nothing about expensive queries or catalog reads).

**Execute regenerated SQL.** What runs is what was checked.
Rejected: execute the original string (preserves meaning exactly, but any parsing disagreement goes straight to the database). Revisit if the gold-SQL fidelity check shows changed results.

**Cursor for the row limit.**
Rejected: append or rewrite `LIMIT` (edits the query, must handle existing limits and set operations); wrap in an outer `SELECT` (does not formally guarantee order is preserved); fetch everything then cut (no protection at all).

**Cost estimate plus timeout.** One stops cheaply before execution, the other is reliable once running.
Rejected: timeout only (every bad query consumes the full time budget); `EXPLAIN ANALYZE` (actually runs the query).

**Separate audit database, append-only.** The analytics role cannot even connect to it.
Rejected: a schema in the analytics database (one wrong grant exposes it); log files only (hard to query and easy to alter); an external logging service (unneeded infrastructure).

**LLM-based schema linking.** Questions use different words from column names, which a model handles better than string matching.
Rejected: embeddings with a vector store (a non-goal); lexical matching (brittle on synonyms); always sending the full schema (kept as the baseline and fallback, so the benefit of linking is measured rather than assumed).

**YAML semantic layer, generated plus overrides.**
Rejected: SQL views (tie descriptions to database objects and have no room for glossary terms); Python definitions (code where data will do); fully hand-written (heavy, and tempting to tune to the benchmark); a third-party semantic layer product (large dependency).

**BIRD Mini-Dev PostgreSQL.** Official PostgreSQL gold SQL and a manageable size.
Rejected: porting the full dev set (our conversion errors would pollute scores). Consequence: results are comparable only with Mini-Dev PostgreSQL results on the same revision.

**Gemini behind a small interface.**
Rejected: calling the SDK throughout the code (hard to test and swap); a multi-provider library (a dependency for flexibility not yet needed).

**Synchronous request handling.** Single user, simpler code and transactions.
Rejected: async end to end (no concurrency requirement to justify it).

## 10. Dependencies this design implies

None are added yet; each needs approval first. Python, PostgreSQL, FastAPI with an ASGI server, sqlglot, a PostgreSQL driver (proposed: psycopg 3), the Google Gen AI SDK, a YAML parser, a validation library (Pydantic, which FastAPI already uses) and a test runner. Streamlit only if the "could" is built. Versions and tooling are decided in Phase 2.

## 11. For approval

Please confirm or change these:

1. Writes, DDL and multiple statements stop the loop with no repair (narrows F2).
2. Execute the regenerated SQL, subject to the fidelity check.
3. Return rows and SQL, with no model-written summary.
4. Send truncated sample values to Gemini, on public data only.
5. Accept the single-layer gaps in section 3.3 for this version.
6. Split Mini-Dev into tuning and held-out subsets.

Deliberately left open: numeric limits (attempts, cost, timeout, rows, result size), to be chosen from measurements; model ID; PostgreSQL version; size of the tuning split.
