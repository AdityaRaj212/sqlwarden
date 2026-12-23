# Version 2 design

Status: **approved, Phase 1** (2026-12-18), together with ADRs 0031 to 0035 and [plan-v2.md](plan-v2.md). Built in M9 to M12 (complete 2026-12-23); where the build differs, an ADR or a note in [plan-v2.md](plan-v2.md) says so.

This covers only what changes. Everything else is as in the [version 1 design](design.md). It answers the [version 2 requirements](requirements-v2.md).

## 1. Overview

```mermaid
flowchart LR
    subgraph entry["Ways in"]
        mcp["MCP server (new)"]
        api["HTTP API"]
        cli["Command line"]
    end
    subgraph core["Core library"]
        svc["Service: source checks, one request (moved out of the API)"]
        agent["Agent loop"]
        know["Knowledge search (new)"]
        rev["Reviewer (new)"]
        router["Model router"]
        gate["Safety pipeline (unchanged)"]
    end
    mcp --> svc
    api --> svc
    svc --> agent
    cli --> agent
    agent --> know
    agent --> rev
    agent --> router
    rev --> router
    router --> llm["Hosted models (OpenRouter; Bedrock optional)"]
    agent --> gate
    gate --> db[("Your database, read only")]
    know --> files["Knowledge files"]
    know --> emb["Embedding model (hybrid search)"]
```

| New part | Module | Does | Does not |
|---|---|---|---|
| MCP server | `mcp_server.py` | Turns three MCP tools into calls of the service | Hold any logic, or see a connection |
| Service | `service.py` | What the API does today between a request and the agent: source checks, audit log, semantic files | Know about HTTP or MCP |
| Knowledge search | `knowledge.py` | Loads a source's knowledge file and ranks its entries for a question | Call the database |
| Ranking by meaning | `hybrid.py` | Embeds entries (cached) and the question, ranks by similarity ([ADR 0040](adr/0040-knowledge-on-with-hybrid-search.md)) | Decide the policy, or fail a request |
| Reviewer | `reviewer.py` | Builds the review prompt and reads the verdict | Run SQL, or change an answer |

The agent loop, context boundary, router, safety pipeline and audit log stay. They gain steps, not new rules.

## 2. One question, step by step

```mermaid
sequenceDiagram
    participant C as Client
    participant A as Agent
    participant K as Knowledge
    participant M as Models
    participant S as Safety and database
    C->>A: question
    A->>K: find entries
    K-->>A: best entries, or none
    A->>M: pick tables, write SQL
    A->>S: check and run
    S-->>A: rows
    A->>M: review: does this SQL answer the question?
    alt accepted
        A-->>C: answer
    else sent back with a reason
        A->>M: rewrite the SQL
        A->>S: check and run
        A->>M: review again
        A-->>C: new answer, or an answer with a warning
    end
```

Every arrow to a model goes through the router, so the data policy, the limits and the audit log apply to the reviewer exactly as to the writer.

## 3. Knowledge ([ADR 0032](adr/0032-business-knowledge-by-search-over-files.md))

**File.** `<source>.knowledge.md` in `semantic_dir`, beside the source's other semantic files. Each `##` heading starts an entry:

```markdown
## Active customer
A customer with at least one order in the last 90 days.

## Net revenue
Order total minus refunds. Excludes tax.
```

An entry is at most 1,000 characters; a longer one is an error that names it. The file is optional. Because each source reads only its own file, S20 holds by construction.

**Search.** Keyword search with BM25, the standard ranking formula: entries sharing rare words with the question score highest. It is about 40 lines of Python and runs in memory. An entry that shares no meaningful word with the question is never returned. The number of entries returned is chosen on the tuning questions from 1, 3 and 5. The search test chose 5, and keyword search beat both challengers ([verification](verification.md#search-test)).

**Embeddings.** An OpenAI-compatible embeddings call ([ADR 0036](adr/0036-embeddings-through-an-openai-compatible-endpoint.md)) ranks the same entries by meaning. The search test measured three models ([ADR 0039](adr/0039-gemini-embedding-001-for-the-search-test.md)); none beat keyword search measurably.

**Hybrid, the default by the owner's decision** ([ADR 0040](adr/0040-knowledge-on-with-hybrid-search.md)). Both searches run on every question and their rankings are merged by reciprocal rank fusion, so an entry found by either one rises. It found the most hints in the search test (96 of 107 with `gemini-embedding-2`, against 89 for keyword search), not measurably more. The embedding model is `google/gemini-embedding-2` through OpenRouter, set in an `embedding` section (`sqlwarden.hybrid`). Entry vectors are cached beside the knowledge file and made again only for new or changed entries; the question is embedded on each request and never stored.

**Keyword search is the fallback, never an error.** A source whose data policy excludes the embedding model (S21), a missing key, a timeout (10 s) or a failed call: the request uses keyword search, and the audit event names the method and why. A failed call is also noted in the answer.

**In the prompt.** The entries are a new context item, `knowledge`, shown to both the table-picking and the SQL-writing step. It is labelled **untrusted**: the operator chose the file, but its text may have been copied from anywhere (S18). If the prompt is too long, knowledge is dropped after matched values and before value notes and descriptions.

**Knowledge or glossary?** Version 1's glossary is sent with every question, which suits a few terms. Knowledge is searched, which suits many.

## 4. Reviewer ([ADR 0033](adr/0033-reviewer-with-one-extra-round.md))

It runs only when a query returned a result and read at least one table.

| It sees | It never sees |
|---|---|
| The question and any hint or knowledge used | The connection, the configuration, other requests |
| The descriptions of the tables the SQL read | Other tables |
| The SQL that ran, column names, row count | |
| The first 5 rows, each value cut to 40 characters, if the source allows it | Rows of a source that does not allow it (S33) |

It replies with `accept` or `reject` and one short reason. What happens next:

| Situation | Result |
|---|---|
| Accepted | The answer |
| Rejected the first time | The reason goes to the writer as untrusted feedback, for one more attempt |
| New SQL runs and is accepted | The new answer |
| New SQL runs and is rejected | The new answer, with a warning |
| New SQL is the same as before | The first answer, with a warning |
| New SQL fails or is refused | The first answer, with a warning |
| New SQL tries to write | The request stops as unsafe, as in version 1 |
| The reviewer is unavailable, its reply is unreadable, or the limits are reached | The latest answer, marked "not reviewed" |

**Rows.** `review_rows` on a source: `true`, `false`, or unset, which means on for public and off for private sources. Columns in `exclude_columns` cannot appear, because the role cannot read them.

**Which model reviews.** `review.model` names one of the configured models. If the source's policy blocks it, there is no review (S21). The first candidate is the model that did not write the SQL, because different models make different mistakes: in M7, Gemini alone and the default chain were each right on about 70% of the questions, but at least one of them was right on 83% (292 of 350).

**Measured.** On BIRD's tuning questions the reviewer made no measurable difference, so it ships off by default ([verification](verification.md#run-d)).

**Chosen per question** ([ADR 0041](adr/0041-the-reviewer-chosen-per-question.md)). `agent.review` is the default; a request to the API, the command line or the page may choose `review: true` or `false`. It cannot choose the reviewer model, show rows the source does not allow, or pass the data policy or the limits. MCP requests always use the default.

## 5. MCP server ([ADR 0031](adr/0031-mcp-server-over-standard-input-and-output.md))

`sqlwarden mcp --config sqlwarden.yaml`. The client starts it and talks to it over standard input and output. Nothing listens on the network.

| Tool | Takes | Returns |
|---|---|---|
| `list_databases` | nothing | Names of the databases open to MCP |
| `describe_database` | name | Tables, columns and descriptions. No sample values |
| `ask_database` | name, question | Outcome, SQL, up to 100 rows, the full row count, warnings and any refusal reason |

- A source needs `mcp: true`. One that is closed, refused by the safety check or unknown gives the same error (S22). The reason for a refusal is written to the server's own log.
- No tool takes SQL, a model or a limit (S23).
- Rows come back in a field named and described as database contents, not instructions. That helps the client's model but cannot bind it (S24), and the onboarding guide will say so.
- Requests are recorded with entry point `mcp`.
- Anything printed to standard output would break the protocol, so a test checks that only protocol messages appear there.

## 6. Models ([ADR 0035](adr/0035-bedrock-models-and-version-2-measurements.md), [ADR 0038](adr/0038-version-1s-chain-stays-the-default.md))

Bedrock's endpoint accepts the same request format as the existing adapter, so the plan is configuration only: a base URL, a key and a model name. The first task of M9 checks this with one small call per model.

Bedrock models were measured against version 1's chain, and version 1's chain stayed the default: DeepSeek V4.1 Flash, then Gemini 3.8 Flash ([ADR 0038](adr/0038-version-1s-chain-stays-the-default.md)). The reviewer candidates are Kimi K2.5 and GPT-OSS 120B on Bedrock. A request may now need up to 10 calls, so `max_model_calls` and `max_paid_calls` become 10:

| Step | Calls, at most |
|---|---|
| Pick tables | 1 |
| Write and repair, 3 attempts on each of 2 models | 6 |
| Review, rewrite, review again | 3 |

## 7. What is recorded

No table changes. New values in existing columns:

| Where | New |
|---|---|
| `audit_request.entry_point` | `mcp` |
| `audit_event.stage` | `knowledge` (which entries), `review` (verdict, reason, whether rows were shown). Any value shown to the reviewer that its reason quotes is replaced by "…" before it is logged (S33, added in M12) |
| `llm_call.purpose` | `review` |

Rows shown to the reviewer are never logged. The API answer gains two fields, `knowledge` and `review`. Existing fields keep their meaning.

## 8. Failure modes

| Failure | Behavior |
|---|---|
| The knowledge file is missing | No knowledge is used. Not an error |
| The knowledge file is malformed | The source is refused with the reason, as for other semantic files |
| The embedding model is down, if embeddings were chosen | Keyword search is used, and the answer says so |
| The reviewer model is down or slow | The answer is returned, marked "not reviewed" |
| A model is rate limited or down | The next model, as in version 1 |
| The MCP client disconnects | The running request finishes or times out, and is logged |
| The audit log is down | Nothing runs |

## 9. Security

The safety argument does not change: whatever a model writes passes every layer, and the database role cannot write. Version 2 adds three places where hostile text can enter.

| New way in | Worst case | What limits it |
|---|---|---|
| A knowledge file | The model is steered to odd SQL | Every layer; the untrusted label |
| A stored value seen by the reviewer | A wrong verdict | One extra round; the reviewer has no tools |
| Rows returned to an MCP client | The **client's** model is steered | Outside sqlwarden. Databases are closed by default, and the risk is documented |

## 10. Alternatives rejected

| Choice | Rejected | Why |
|---|---|---|
| Keyword search over files | A vector database such as pgvector | A component to run and secure, for at most 73 entries per database here. A stretch goal after version 2 |
| Embeddings from Gemini | Titan on Bedrock | The account's policy denies API-key calls to Titan's endpoint ([ADR 0036](adr/0036-embeddings-through-an-openai-compatible-endpoint.md)) |
| | A local embedding model on Ollama | Every user would have to install and run it |
| | Embeddings from the start | More parts, and no evidence yet that they help |
| A separate reviewer call | Asking the writer to check itself in the same reply | Nothing separate to measure or switch off |
| | Several answers and a vote | Costs three or more times as much |
| One extra round | Looping until accepted | Unbounded cost, and more chances to spoil a right answer |
| Official MCP package | Writing the protocol by hand | The protocol changed substantially in July 2026 |
| Local MCP only | MCP over HTTP | Needs sign-in first |
| `ask_database` only | A tool that runs the client's SQL | The knowledge, reviewer and linking would all be skipped |
| The existing loop | LangGraph now | No feature in version 2 needs it ([ADR 0034](adr/0034-langgraph-waits-for-the-clarifier.md)) |
