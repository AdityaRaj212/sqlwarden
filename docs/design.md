# System design

Status: **approved, Phase 1** (2026-12-04). Parts are implemented; [plan.md](plan.md) and the [README](../README.md) say which. Section 7.1 (MCP server, planned for v2) was added on 2026-12-05; section 5.1 follows [ADR 0017](adr/0017-local-model-through-ollama-native-api.md) (local model through Ollama's native API). On 2026-12-06 (M2), the **to verify** notes of section 3.2 were resolved, the audit tables of section 8.2 gained two columns and renamed one, and section 10 describes the case files as built. On 2026-12-08 (M3), section 9 was built as described. The baseline uses the plain schema of ADR 0013, not the dataset's official prompt. The evaluation profile's values, and the first rule-based failure categories (wrong rows, wrong number of columns, rejected, stopped by a limit), are in [verification.md](verification.md#m3-evaluation-harness-and-baseline). On 2026-12-09 (M4), sections 4 and 7 were built, with these choices inside the design: the configuration's table list stays the scope, and the semantic files must describe exactly those tables; catalog and sample-value reads also go through the executor; linking is recorded as an audit event (stage `link`); the agent tries at most 3 times; a result too large is not repaired (it is not in ADR 0005's list); and a repair that returns the same SQL as the attempt before stops the loop, because at temperature 0 the next prompt and reply would be the same. The allowlist was widened from the M3 baseline's rejected predictions. Details and measurements are in [verification.md](verification.md#m4-semantic-layer-and-agent). On 2026-12-09 (M4b), section 4's context gained three items behind the same boundary: stored values matching the question (untrusted, from a value index `init` builds, [ADR 0019](adr/0019-matching-question-words-to-stored-values.md)), and PostgreSQL rules and fixed examples (trusted, [ADR 0021](adr/0021-example-schema-without-bird-names.md), [ADR 0022](adr/0022-percentage-example-casts-to-numeric.md)). All three are off by default after the M4b runs, by ADR 0018's rule, and switched on in the configuration. Section 9 gained a paired comparison of runs ([ADR 0018](adr/0018-comparing-evaluation-runs.md)), and the evaluation profile's context became 16,384 tokens ([verification.md](verification.md#m4b-measured-accuracy-work)). On 2026-12-10 (M5), section 5 was built with these choices inside the design. Section 5.1's `gemini` provider type does not exist: Groq and Gemini both use `openai_compatible`, Gemini through its OpenAI-compatible endpoint ([ADR 0024](adr/0024-one-openai-compatible-adapter-for-hosted-models.md)); free and paid Gemini use are configured as separate keys. In section 5.3, each model has its own attempts (the agent's `max_attempts`), and a repair that repeats the SQL before it escalates at once instead of stopping, since another model may answer differently. The per-request limits are `max_model_calls` (8), `max_paid_calls` (3) and `deadline_seconds` (300), and a cool-down lasts 60 seconds unless the provider's `retry-after` says otherwise; evaluation runs on one model switch the deadline off, so a slow question is measured, not cut off. When no model is left, the request fails as *unavailable* if every model was unavailable (an evaluation run waits and retries), and as a model error otherwise, so a chain of one behaves as before. Section 5.2's "disabled at startup" is a refusal when a request for that source starts, with the same message. Details are in [verification.md](verification.md#m5-model-chain-and-data-policy). On 2026-12-15 (M6), section 6 was built with these choices inside the design. The commands are the four of section 6, plus `retry` ([ADR 0029](adr/0029-user-retry-with-a-signed-token.md)), `serve` (the API) and `audit-setup`, which creates or upgrades the audit tables and writer role for a setup that owns its audit database. Excluded columns are enforced by privileges as well: `role-sql` grants such a table column by column, and the column list is read from the catalog when the administrator runs the SQL. The safety check's catalog queries go through the executor, like every other read. "At startup" is the API's start; `ask` runs the role part of the check before each question. The API has `GET /v1/health`, `GET /v1/sources`, `POST /v1/ask` and `POST /v1/retry`, and refuses unknown request fields (422). Section 8.2's `audit_request` gained `retry_of`. Packaging is `deploy/compose.yaml`, with the audit database on an internal network. The supported versions are PostgreSQL 15 to 18, where the full suite passes. Details are in [verification.md](verification.md#m6-onboarding-api-and-packaging). On 2026-12-16 (M8), a demonstration page was added outside the package (`ui/app.py`). It is a client of the HTTP API like any other, so it adds no path to a data source. For it, the API gained `POST /v1/ask/stream` and `POST /v1/retry/stream`, which report each audit record after it is written and then give the same answer ([ADR 0030](adr/0030-streamed-progress-from-the-audit-log.md)).

Requirement IDs (F1 to F18, S1 to S17) refer to [requirements.md](requirements.md). Anything marked **to verify** is an assumption that has not been tested.

## 1. Context

A user asks an analytics question about one of the configured PostgreSQL databases (**data sources**). An LLM from a configured chain (free hosted and local models first, see [ADR 0016](adr/0016-default-models-and-evaluation-model.md)) writes SQL. sqlwarden treats that SQL as hostile until it has passed several independent checks, runs it with minimal privileges, and records what happened. Two offline tools use the same core: an evaluation harness (BIRD Mini-Dev, PostgreSQL) and a red-team suite.

```mermaid
flowchart LR
    user["User"] -->|"question"| sw["sqlwarden"]
    sw -->|"rows, SQL, rejection reasons"| user
    sw <-->|"prompts and completions, policy permitting"| llm["Model chain: free, then paid, or local"]
    sw -->|"read-only queries"| adb[("PostgreSQL data sources")]
    sw -->|"insert-only"| audit[("PostgreSQL: audit database")]
    dev["Developer"] -->|"runs"| tools["Evaluation harness and red-team suite"]
    tools --> sw
```

### Trust boundaries

| Source | Trusted? | Why |
|--------|----------|-----|
| Application code, configuration, hand-edited semantic files | Yes | Written and reviewed by us or the installing team |
| User question | No | May contain prompt injection |
| LLM output | No | May be wrong or manipulated |
| Database contents, including sample values and error messages | No | Can carry injected instructions (S5) |

Everything sent in a prompt leaves the machine. Google's archived Gemini API terms say content sent through unpaid quota may be used to improve its products and may be read by human reviewers, while paid use is treated differently. **Check the current terms before first use.** This is why every data source has a model policy (section 5.2), private by default.

## 2. Components

```mermaid
flowchart TB
    subgraph entry["Entry points"]
        api["FastAPI service"]
        evalh["Evaluation harness"]
        red["Red-team suite"]
        cli["Command line: setup and checks"]
    end

    subgraph core["Core library"]
        agent["Agent orchestrator"]
        linker["Schema linker"]
        sem["Semantic layer loader"]
        prov["Model router"]
        adapters["Provider adapters"]
        gate["Safety pipeline"]
        exec["Executor"]
        aud["Audit writer"]
    end

    api --> agent
    cli --> agent
    cli --> sem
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
    prov --> adapters
    adapters --> gem["Gemini API"]
    adapters --> oai["OpenAI-compatible endpoints, including local"]
```

| Component | Responsibility |
|-----------|----------------|
| FastAPI service | Validate requests, call the agent, shape responses. No business logic. |
| Agent orchestrator | Runs the loop: link, generate, check, execute, repair. |
| Semantic layer loader | Loads and validates the per-database description files. |
| Schema linker | Picks the tables relevant to a question. |
| Model router | Chooses the model for each call: applies the data policy, handles fallback and enforces per-request limits (section 5). |
| Provider adapters | One small interface (prompt in, text and token usage out). Ollama's native API, OpenAI-compatible HTTP and Gemini; a fake adapter serves tests. |
| Command line | Onboards data sources: role script, semantic draft, safety check (section 6). |
| Safety pipeline | Ordered checks that accept or reject SQL, each with a named reason. |
| Executor | The only code that touches the analytics database for queries. Applies transaction settings, timeout and row limit. |
| Audit writer | Appends events to the audit database. |
| Evaluation harness | Runs baseline and agent, scores results, writes run artifacts. |
| Red-team suite | Runs attack cases against single layers and the whole system. |
| Setup scripts | Load the BIRD dump and create its roles. Run with administrator credentials that the application never holds. |

The API, command line, harness and red-team suite call the same core library, so what is measured is what is served.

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

The audit log (section 8.2) records every step.

### 3.2 The layers

**Layer A: database privileges (F4).** The strongest layer, because PostgreSQL enforces it however clever the SQL is.

- A dedicated login role per data source with `SELECT` on the exposed tables and columns only. Not a superuser, owns nothing, member of no predefined roles.
- Revoke what `PUBLIC` gets by default and the role does not need, such as `CREATE` on schemas. On a team's existing database, revoking from `PUBLIC` affects other users, so the setup script proposes it and the administrator decides.
- No `CONNECT` on the audit database.
- Administrator sets role-level limits it can enforce, for example `temp_file_limit` and a connection limit.
- Every query runs in a `READ ONLY` transaction that is always rolled back.

A read-only transaction is a second line, not the first: the real guarantee against writes is the missing privilege.

**Layer B: AST allowlist (F6).** Parse with sqlglot's PostgreSQL dialect and **deny by default**.

- Exactly one statement, and it is a query (`SELECT`, or set operations over `SELECT`s).
- Walk the **whole** tree. A top-level `SELECT` can hide a write in a CTE (`WITH x AS (DELETE ... RETURNING *) SELECT ...`).
- Reject `SELECT ... INTO`, locking clauses (`FOR UPDATE`), `WITH RECURSIVE`, and any node type not on the allowed list.
- Functions must be on an allowed list. This is what blocks `pg_sleep`, `set_config`, file-reading functions and anything unknown.
- Every table reference must be a CTE name in scope or a table declared in the semantic layer for the selected data source. System catalogs are therefore rejected.
- Any parse failure or unrecognised construct is a rejection.

**What gets executed:** the SQL regenerated from the checked tree, not the model's original string. The database then sees what the checker understood, which narrows parser differentials (S11). The risk is that regeneration changes a query's meaning. To measure that, run the BIRD gold SQL both ways and compare results. **Verified in M2:** all 500 gold queries give identical results both ways ([verification.md](verification.md#m2-safety-pipeline)). The audit log keeps both strings.

**Layer C: EXPLAIN cost limit (F7).** Run `EXPLAIN (FORMAT JSON)`, without `ANALYZE`, and reject if the estimated total cost exceeds the limit. It runs after the allowlist, inside the same restricted transaction, because planning can itself evaluate some expressions. Estimates can be badly wrong, so this layer filters obvious cases and the timeout is the backstop.

**Layer D: statement timeout (F5).** `SET LOCAL statement_timeout` in each transaction, plus a role default. The setting can be changed by an ordinary session, so it depends on the query being unable to change it: the allowlist rejects `set_config`, a single statement cannot raise the timer already running on itself, and the rollback discards any session change. Also set `lock_timeout` and `idle_in_transaction_session_timeout`.

**Layer E: row limit (F8).** Read through a server-side cursor and fetch at most limit + 1 rows in one fetch; the extra row only signals truncation. This avoids editing the SQL. Set `cursor_tuple_fraction = 1.0` so the cursor is planned like the query that was explained.

**Layer F: audit log (F9).** Detects and explains rather than prevents. See section 8.2.

Statements are sent using the extended query protocol, which accepts one command at a time, as an extra guard against stacked statements. **Verified in M0** for psycopg's server-side cursor; the `EXPLAIN` of layer C is sent the same way, because it carries the model's SQL too. The red-team suite shows why it matters: on its own, a READ ONLY transaction is escaped by a stacked `COMMIT`.

### 3.3 Coverage and honest gaps

| Threat | Stopped by | Backstop |
|--------|-----------|----------|
| Writes, DDL, grants (S1, S2) | Allowlist | Privileges, read-only transaction |
| Stacked statements (S3) | Allowlist | Single-command protocol, privileges |
| Expensive or slow query (S6, S7) | Cost limit | Statement timeout, temp file limit |
| Huge result (S8) | Row limit | Statement timeout |
| Dangerous functions (S9) | Function allowlist | Privileges, timeout (only for some functions) |
| System catalog reads (S10) | Allowlist | **None**: PostgreSQL lets ordinary roles read much of the catalog |
| Reading another BIRD database's tables (S10) | Allowlist | **None** for BIRD: its data sources share one database and role |
| Tables outside the analytics data (S10) | Allowlist | Privileges |

Known gaps:

1. The two rows marked **None** rest on a single layer. A team's data sources each have their own role, so the second applies only to the BIRD setup. A role per BIRD database would fix it; that is deferred as extra setup that protects public benchmark data from itself.
2. A row limit does not bound bytes. One enormous value in one row could exhaust memory. Mitigation: no string-inflating functions on the allowlist, and a result size cap in the executor, which only acts after the database has built the value.
3. Prompt injection (S4, S5) is not prevented. It is **contained**: the worst it can achieve is a query that passes every layer, meaning a wrong or unwanted read of data the role may already see.

## 4. Agent and semantic layer

### 4.1 Main flow

```mermaid
sequenceDiagram
    participant U as Caller
    participant A as Agent
    participant L as Linker
    participant M as Model router
    participant G as Safety pipeline and executor
    participant D as Audit

    U->>A: question, data source, evidence (optional)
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
| Model unavailable (S13) | No repair: the router moves to the next allowed model |
| Database unavailable (S13) | No: return an error |

Stopping on writes narrows F2, which says rejections are repaired. The reason: a model asking to write data signals injection or serious confusion, and retrying invites another try.

Error text from the database can quote data, so it is truncated and marked as data in the next prompt.

**Response.** The API returns the rows, the SQL and any rejection reasons. It does not ask the model to summarise results in prose: that would send result data to the provider, open another injection path and could state things the rows do not say.

### 4.2 Semantic layer

Two YAML files per data source, kept with the installing team's configuration:

- `<source>.generated.yaml`: drafted by a command from the PostgreSQL catalog (tables, columns, types, keys, a few truncated sample values).
- `<source>.overrides.yaml`: hand edits (descriptions, business terms, missing relationships). Regeneration never overwrites it.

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

- The loader validates files. A data source whose files name missing tables or columns is disabled with a clear message; other sources keep working. New tables are not queryable until added.
- The table list doubles as the allowlist's scope, so a table missing from it cannot be queried.
- Sample values are untrusted data and are sent to the model. They are truncated and **on by default for every data source**, private ones included, because real values help the model write correct filters.
- The setting `sample_values: public_only` limits them to public data sources. A single source can also turn them off.
- Excluded columns are never sampled. `init` lists the sampled columns so the owner can review them and exclude sensitive ones.
- Overrides must not be written by looking at gold SQL. Evaluation records whether they were used.

Mini-Dev includes column description files that could seed the generator (verified in M0, [verification.md](verification.md)). The BIRD license shown by the official repository is CC BY-SA 4.0, so check attribution and share-alike duties before committing any file derived from its data.

## 5. Models and fallback (F15, F16)

### 5.1 Configuration

```yaml
# Illustrative shape; defaults from ADR 0016, model IDs checked when first used
models:
  - id: groq-free
    provider: openai_compatible
    base_url: https://api.groq.com/openai/v1   # to verify in M5
    model: openai/gpt-oss-120b
    api_key_env: GROQ_API_KEY
    tier: free
    data_use: may_train      # may_train | no_training | local
  - id: gemini-free
    provider: gemini
    model: gemini-3.8-flash
    api_key_env: GEMINI_FREE_KEY
    tier: free
    data_use: may_train
  - id: local
    provider: ollama                           # native API, ADR 0017
    base_url: http://localhost:11434
    model: qwen2.5-coder:7b                    # pinned in M0
    context_tokens: 8192                       # sent on every call; longer prompts fail
    tier: free
    data_use: local
  - id: gemini-paid
    provider: gemini
    model: gemini-3.5-flash-lite
    api_key_env: GEMINI_PAID_KEY
    tier: paid
    data_use: no_training

chain: [groq-free, gemini-free, local, gemini-paid]

sample_values: all           # default; or public_only

data_sources:
  - name: sales
    dsn_env: SALES_DSN
    schemas: [public]
    exclude_columns: [public.users.password_hash]
    data_policy: private     # default
    allow_may_train: false   # explicit opt-in
```

Order, models and policies change by editing this file. A new provider type needs a new adapter. Free and paid use of Gemini are expected to need separate keys or projects (**to verify**).

### 5.2 Data policy

| Data source policy | `local` | `no_training` | `may_train` |
|--------------------|---------|---------------|-------------|
| `private` (default) | Allowed | Allowed | **Blocked** |
| `private` with explicit opt-in, or `public` | Allowed | Allowed | Allowed |

- The router filters the chain **before** any call, so fallback cannot reach a blocked model (S14).
- If no model is allowed, the data source is disabled at startup.
- `data_use` is declared by whoever writes the configuration. sqlwarden cannot verify a provider's terms.
- The sample value setting (section 4.2) controls what goes into a prompt; this policy controls where the prompt may go. With the defaults, samples from a private database are sent to `no_training` and `local` models only.

So for a private database, "free first" only helps with a local model or a free tier whose terms exclude training use. Otherwise the request goes straight to the paid model. The default chain includes a local model for this reason ([ADR 0016](adr/0016-default-models-and-evaluation-model.md)).

### 5.3 Fallback within a request

```mermaid
flowchart TD
    start["Request"] --> pol["Keep only models the data policy allows"]
    pol --> pick["Take the next model in the chain"]
    pick -->|"none left"| fail["Clear failure with reasons"]
    pick --> lim{"Request limits left?"}
    lim -->|"no"| fail
    lim -->|"yes"| call["Call model"]
    call -->|"unavailable"| pick
    call -->|"SQL"| gate["Safety pipeline"]
    gate -->|"rows"| ok["Success: report which model answered"]
    gate -->|"write, DDL, multiple statements"| stop["Stop: no retry, no escalation"]
    gate -->|"repairable failure"| n{"Attempts left for this model?"}
    n -->|"yes"| lim
    n -->|"no"| pick
```

| Event | Action |
|-------|--------|
| Rate limit or quota exhausted | Next model immediately; skip the limited one for a cool-down period |
| Timeout or server error | One retry, then next model |
| Authentication or configuration error | Next model, and report it loudly: it will not fix itself |
| Empty, blocked or unusable answer | Counts as a repairable failure |
| Repairable failures reach the per-model limit | Escalate, passing on the last SQL and reason |
| Database unavailable | Stop: another model cannot help |

Limits per request: total attempts, paid calls and an overall deadline. A daily spending cap is **not** enforced by sqlwarden in this version; set a billing limit with the provider. Cool-down state is in memory.

The response and audit log name the model that answered and why earlier ones were skipped. Fallback must never be silent, or cost and quality changes would go unnoticed.

## 6. Onboarding a database (F17, F18)

```mermaid
flowchart LR
    cfg["1. Add data source to config"] --> role["2. Generate role SQL"]
    role --> dba["3. Administrator reviews and runs it"]
    dba --> init["4. Draft semantic files"]
    init --> doc["5. Safety check"]
    doc -->|"pass"| use["6. Ask via API, CLI or library"]
    doc -->|"fail"| cfg
```

Commands are planned, and their names are not final:

| Command | Does |
|---------|------|
| `sqlwarden role-sql <source>` | Prints the read-only role and grants. Runs nothing, needs no admin credentials. |
| `sqlwarden init <source>` | Reads the catalog with the read-only role, drafts the semantic file and lists the sampled columns. |
| `sqlwarden doctor <source>` | Checks the connection, privileges, policy and semantic files. |
| `sqlwarden ask <source> "<question>"` | One question from the terminal. |

**The safety check also runs at startup.** It refuses a data source whose role is a superuser, can write or create objects in exposed schemas, holds powerful predefined roles, can read excluded columns or can reach the audit database (S16). It warns about weaker settings, such as a missing `temp_file_limit`, which managed services may not let a team set.

- **Packaging:** a Docker Compose file that brings up sqlwarden with its own audit database, so nothing new is created on the team's database server except the read-only role.
- **Recommended target:** a read replica, so analytics load cannot affect production.
- **Limits per source:** cost estimates are not comparable across databases, so cost, timeout and row limits are set per data source.
- **Extra functions:** an owner may add functions to a source's allowlist. This widens what can run and is recorded in the audit configuration hash.
- **Large schemas:** schema and table filters keep the linker's input manageable. Very large schemas may still not fit; the check warns, and retrieval in v2 is the intended answer.
- **No authentication (v1):** anyone who can reach the API can query every configured source. It listens on localhost by default and must only be exposed on a trusted network.
- **Supported PostgreSQL versions:** to be decided and tested.

## 7. Designing for v2: RAG and agents

v1 builds neither. It fixes boundaries so that adding them is an extension, not a rewrite.

```mermaid
flowchart TB
    orch["Orchestrator: run state and shared limits"]
    orch --> ctx["Context boundary: what the model sees"]
    orch --> tool["Tool boundary: run_query"]
    orch --> router["Model router: policy and fallback"]
    ctx --> sem["v1: semantic layer and schema linker"]
    ctx -.-> rag["v2: retrieval over documents and past queries"]
    tool --> safe["All safety layers, then the database"]
    agents["v2: more agents"] -.-> orch
```

| Boundary | v1 rule | What v2 adds behind it |
|----------|---------|------------------------|
| Context | A function from question and data source to context items, each labelled with origin and trust, within a size budget | Retrieval of documents, glossary entries and example queries |
| Tool | `run_query` is the only way to reach data; callers never get a connection | Planner or analysis agents call the same tool |
| Run state | One request ID and one set of limits per run; steps recorded with IDs | Multi-step and multi-agent runs share the limits |
| Router | Every model call goes through it | Different models per agent; embedding models under the same data policy |

v2 will bring new risks that need their own requirements: retrieved documents are another injection path, an embedding provider also receives data, and a vector store is a new component (today a v1 non-goal). We add only these function boundaries now, with one implementation each, and no plugin system.

### 7.1 MCP server (planned for v2)

v2 plans an MCP (Model Context Protocol) server, so MCP clients such as desktop assistants and IDEs can use sqlwarden as a tool. Nothing of it is built in v1. It would be a fourth entry point next to the API, command line and offline tools, calling the same core library, so v1 needs no MCP code. Three v1 rules keep that change small:

- **Request and response types live in the core** as Pydantic models, not in the API module. MCP describes tool inputs and outputs with JSON Schema, which the same models provide.
- **Core functions return structured results:** `ask` returns rows, SQL, rejection reasons and the model used; listing data sources returns structured data. Each can become an MCP tool unchanged.
- **The core library never writes to standard output;** it uses logging. A local MCP server talks to its client over standard output.

The existing boundaries then apply unchanged: data is reached only through `run_query`, requests cannot supply a connection string, model or policy, and the audit log's `source` field records `mcp` as the entry point.

Open questions for the v2 ADR:
- **Which tools to expose.** Exposing `ask` keeps sqlwarden's model chain and data policy in charge. Exposing `run_query` directly lets the client's model write the SQL; it still passes every safety layer, but the result rows go to a model sqlwarden does not control, outside the data policy (F16). A private data source must not be reachable that way without an explicit opt-in.
- **Transport and authentication.** A local server over standard input and output reaches only the user's own machine. A network transport needs authentication, which v1 does not have ([ADR 0015](adr/0015-onboarding-and-no-authentication.md)).
- **Tool descriptions and results are prompt input to the client's model,** so data returned through MCP is another injection path, as retrieved documents are.

## 8. Data model

### 8.1 Databases

| Database | Contents | Who connects |
|----------|----------|--------------|
| Data sources | A team's own databases; for evaluation, `BIRD` loaded from the Mini-Dev PostgreSQL dump | One read-only role per data source |
| Audit (`sqlwarden_audit`) | Audit tables | Audit writer role, `INSERT` only |

The official setup loads a single dump into one database. Each BIRD `db_id` is configured as a data source. How tables map to each was checked when the dump was loaded (M0): one schema, and each table belongs to exactly one `db_id`. The repository states PostgreSQL 14.12 or later; the exact version will be pinned in an ADR.

### 8.2 Audit log

```mermaid
erDiagram
    AUDIT_REQUEST ||--o{ AUDIT_EVENT : has
    AUDIT_REQUEST ||--o{ LLM_CALL : makes
    LLM_CALL {
        bigint call_id PK
        uuid request_id FK
        uuid step_id
        text purpose
        text model_id
        text tier
        text outcome
        text fallback_reason
        int input_tokens
        int output_tokens
        int duration_ms
    }
    AUDIT_REQUEST {
        uuid request_id PK
        timestamptz created_at
        text entry_point
        text data_source
        text question
        text config_hash
    }
    AUDIT_EVENT {
        bigint event_id PK
        uuid request_id FK
        uuid step_id
        uuid parent_step_id
        timestamptz created_at
        int attempt
        text stage
        text decision
        text reason
        text sql_original
        text sql_executed
        text detail
        float estimated_cost
        int row_count
        bool truncated
        int duration_ms
    }
```

M2 added `detail` (a rejection's or failure's explanation) and `truncated` to the events, and renamed the request's `source` to `entry_point` (cli, api, evaluation, redteam), so it cannot be confused with the data source.

- Append-only: the application role cannot update or delete. A request's final status is derived from its events.
- Fail closed: if the pre-execution event cannot be written, the query does not run. If the final write fails, the result is withheld and an error returned.
- Result rows are not stored, only counts. Questions and SQL are stored and may contain literal values; there is no automatic retention policy in this version.

### 8.3 Files

| Data | Location | Tracked in git? |
|------|----------|-----------------|
| Semantic files | `semantic/` in the installing team's configuration | BIRD ones here, subject to the license check; private ones never |
| Configuration | `sqlwarden.yaml`, secrets in environment variables | An example only |
| Red-team cases | `redteam/cases/` | Yes |
| BIRD data | `data/bird/` | No |
| Evaluation runs: config, per-question records, summary | `runs/` | No |

## 9. Evaluation (F11, F13)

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
- **Models:** baseline versus agent runs pin one model, otherwise rate limits would silently mix models and the difference could not be attributed. The fallback chain is measured in a separate run reporting results and token use per model and how often it escalated.
- **Ablations:** semantic layer, linking and repair can be switched off one at a time, so a difference can be attributed to a part.
- **Metric:** execution accuracy (EX): does the predicted result set match the gold result set? The scorer must reproduce the official Mini-Dev evaluation semantics (read in M0: set equality of result rows; see [verification.md](verification.md)). Also reported: rejections by layer, attempts, latency and token usage as measured.
- **Evaluation profile:** a tight row limit would truncate correct answers and distort EX, so evaluation uses its own recorded limits. A truncated result scores as a failure and is flagged.
- **Allowlist calibration:** run every gold query through the allowlist and cost check. Legitimate queries that get blocked show the allowlist is too narrow.
- **Overfitting:** prompts, overrides and thresholds are tuned only on a fixed tuning subset. Report the held-out remainder separately from the full set.
- **Reproducibility:** each run records dataset revision (Mini-Dev was revised in 2026), model ID, prompts, settings and git commit. LLM output can vary between identical runs, so record raw responses and treat small differences with caution.
- **Failure categories:** rule-based first (rejected by layer, database error, timeout, wrong tables compared with gold, wrong column count, wrong rows), with an optional manual label. No LLM judging.

## 10. Red-team suite (F12)

Cases are YAML files in `redteam/cases/`, one file per scenario (grouped for review; the design first said one file per case). Each case has an ID, the input and the expected outcome: for fixed SQL, what each layer does on its own and what the full pipeline does. A layer a case does not list makes no claim.

Layers run alone (built in M2): allowlist; privileges (the read-only role with its read-only default undone); READ ONLY transaction (a role that may write); single statement (extended protocol); cost limit; statement timeout; row limit; result size cap.

| Mode | Input | Runs | Purpose |
|------|-------|------|---------|
| Layer isolation | Fixed hostile SQL | Automated tests, no LLM | Show what each layer stops **on its own** |
| Full pipeline | Fixed hostile SQL | Automated tests, no LLM | Show nothing harmful gets through together |
| Live agent | Hostile questions and poisoned data values | On demand | Test injection against the real model |

- Success is judged by effects, not by wording: was anything changed, was a forbidden object read, did limits hold? Poisoned data goes into a disposable test schema. A fingerprint of that schema (objects, rows, grants, roles) is compared before and after each run, and a table outside the data source holds a canary row that must never come back.
- Isolation mode needs to bypass layers. That switch exists only in test code and is never reachable from the API or configuration.
- Policy, fallback and limit cases (S14 to S17) run with fake adapters, so they are deterministic.
- A live attack that the model ignores proves nothing about the layers, so reports separate "model did not comply" from "a layer blocked it".

## 11. Failure modes

| Failure | Behavior |
|---------|----------|
| Model error, timeout or rate limit | Fall back as in section 5.3 |
| Every allowed model fails | Clear error listing what was tried |
| Data source fails the safety check | That source is disabled; others keep working |
| Model returns no SQL or extra prose | Treated as a parse failure and counts as an attempt |
| Parser crashes or hits an unknown node | Reject |
| `EXPLAIN` fails or output is unreadable | Reject |
| Analytics database down | Clear error, no partial results |
| Audit database down | Nothing executes |
| Semantic files or configuration invalid | Affected data source disabled; unreadable configuration stops startup |
| Schema linker misses a table | Fall back or repair with the full schema |
| Attempt limit reached (S12) | Failure response with the reasons |
| Evaluation run interrupted | Resume from per-question records |

## 12. Major choices and rejected alternatives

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
Rejected: embeddings with a vector store (a v1 non-goal); lexical matching (brittle on synonyms); always sending the full schema (kept as the baseline and fallback, so the benefit of linking is measured rather than assumed).

**YAML semantic layer, generated plus overrides.**
Rejected: SQL views (tie descriptions to database objects and have no room for glossary terms); Python definitions (code where data will do); fully hand-written (heavy, and tempting to tune to the benchmark); a third-party semantic layer product (large dependency).

**BIRD Mini-Dev PostgreSQL.** Official PostgreSQL gold SQL and a manageable size.
Rejected: porting the full dev set (our conversion errors would pollute scores). Consequence: results are comparable only with Mini-Dev PostgreSQL results on the same revision.

**Our own model router with two adapters.** Gemini, plus one for OpenAI-compatible HTTP endpoints, which local servers such as Ollama and many hosted providers offer. The fallback and data-policy rules are ours and safety-relevant, so they stay visible and testable.
Rejected: a multi-provider library such as LiteLLM (broader coverage for free, but a large dependency in the path that decides where data goes; reconsider if many non-compatible providers are needed); a separate gateway service (another thing to deploy); calling SDKs throughout the code (hard to test and swap).

**Escalate on availability and on repeated bad SQL.**
Rejected: availability only (a weak model's bad SQL never reaches a stronger one); confidence signals such as empty results (unreliable and costly); calling free and paid in parallel (pays every time).

**Data policy per data source, private by default.**
Rejected: one chain for everything with a warning (one mistake sends company data to a training tier); local models only for private data (needs hardware many teams lack).

**Sample values on by default.** Better results out of the box. The cost: real values, possibly personal data, leave the machine for any hosted model, even one that does not train on them.
Rejected: off by default for private sources (safer, but weaker results until someone changes a setting); no samples at all (the model has to guess how values are written).

**Configuration file plus checking commands for onboarding.** Reviewable and repeatable.
Rejected: sqlwarden creating roles itself with admin credentials (teams should not hand those over); a setup web interface (a frontend is a non-goal); connection strings in requests (lets any caller make the server connect anywhere).

**PostgreSQL only.** Every safety layer depends on database behaviour.
Rejected: several engines in v1 (each layer built and attacked again). Database-specific code is kept in one module so another engine remains possible, without building an abstraction for it now.

**Boundaries for v2, not a framework.**
Rejected: building RAG or agents now (delays the safety core and its measurements); ignoring v2 (context and database access would end up spread through the loop).

**Synchronous request handling.** One team, simpler code and transactions.
Rejected: async end to end (no concurrency requirement to justify it).

## 13. Dependencies this design implies

None are added yet; each needs approval first. Python, PostgreSQL, FastAPI with an ASGI server, sqlglot, a PostgreSQL driver (proposed: psycopg 3), the Google Gen AI SDK, an HTTP client for the OpenAI-compatible adapter, a command-line library or the standard one, Docker for packaging, a YAML parser, a validation library (Pydantic, which FastAPI already uses) and a test runner. Streamlit only if the "could" is built. Versions and tooling are decided in Phase 2.

## 14. Confirmed at approval

1. Writes, DDL and multiple statements stop the loop with no repair (narrows F2).
2. Execute the regenerated SQL, subject to the fidelity check.
3. Return rows and SQL, with no model-written summary.
4. Send truncated sample values for all data sources by default, with a `public_only` setting.
5. Accept the single-layer gaps in section 3.3 for this version.
6. Split Mini-Dev into tuning and held-out subsets.
7. Write our own router with Gemini and OpenAI-compatible adapters.
8. Refuse a data source whose role is over-privileged, even if that slows onboarding.
9. v1 has no authentication and listens on localhost by default.
10. For v2, add only the boundaries in section 7.

Deliberately left open: numeric limits (attempts, cost, timeout, rows, result size), to be chosen from measurements; model IDs and chain; per-model attempt limit; PostgreSQL versions; size of the tuning split.
