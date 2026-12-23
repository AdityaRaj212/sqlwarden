# Version 2 requirements: retrieval, a reviewer and MCP

Status: **approved, Phase 0** (2026-12-17). Built in M9 to M12 (complete 2026-12-23), with the owner's changes marked where they apply; the [README](../README.md) says what exists, and [verification.md](verification.md) what was measured. The design is in [design-v2.md](design-v2.md) and the plan in [plan-v2.md](plan-v2.md).

Version 1 answers one question with one query. Version 2 gives it knowledge of the business, a second look at its own answers, and a way in from AI assistants. Each accuracy feature is on by default only if it measurably helps.

The [version 1 requirements](requirements.md) stay in force, except where section 2 says otherwise. Numbering continues from them. Gaps in the numbering are requirements moved to version 2.1 (section 8).

## 1. Goal

**Goal:** more correct answers and fewer wrong ones that look right, with the same safety. On the 350 held-out questions, version 1's default models got 110 wrong, and 100 of those returned ordinary-looking rows with no error ([M7](verification.md#held-out-results)).

| Weakness in version 1 | Addition |
|---|---|
| It does not know what the business means by "active customer" | **Retrieval** of business definitions (RAG) |
| Wrong answers look like right ones | A **reviewer** agent that checks the SQL against the question |
| It can be used only through its own page, API or command line | An **MCP server**, so assistants and editors can use it |

```mermaid
flowchart TD
    M["AI assistant, through MCP (new)"] --> Q
    U["Web page, API, command line"] --> Q["Question"]
    Q --> K["Find matching definitions (new)"]
    K --> W["Pick tables, write SQL"]
    W --> S["Safety checks, then run<br/>(unchanged from version 1)"]
    S --> R{"Does the SQL answer<br/>the question? Reviewer (new)"}
    R -->|"no: one more try"| W
    R -->|"yes"| A["Answer"]
```

## 2. What changes from version 1

| Version 1 | Version 2 |
|-----------|-----------|
| Retrieval is a non-goal | Business definitions are retrieved. Whether that needs embeddings is measured (F23) |
| Three ways in | MCP is a fourth |
| Result rows are never sent to a model | The reviewer may see a few rows, for databases that allow it (F24) |
| Paid models through OpenRouter | The same models, kept after Bedrock models were measured against them (F32) |
| LangGraph was planned to come before any version 2 feature ([ADR 0005](adr/0005-agent-loop-repair-and-v2-boundaries.md)) | LangGraph moves to version 2.1, with the feature that needs it |

**What does not change:**
- Every query passes all the safety layers through the one `run_query` entry point. No agent gets a database connection.
- A request cannot choose a connection, a model, a policy or a limit (F18, S15). It may only switch the configured reviewer on or off (F33).
- There is no sign-in ([ADR 0015](adr/0015-onboarding-and-no-authentication.md)). sqlwarden stays on the owner's machine.

## 3. Functional requirements

| ID | Requirement |
|----|-------------|
| F19 | **MCP server.** An MCP client on the same machine can list the databases open to it, see the tables of one, and ask it a question. It gets the rows, the SQL and any refusal reason. It cannot send its own SQL. |
| F20 | **MCP access per database.** A database is closed to MCP until the configuration opens it. The rows go to the client's own AI model, which sqlwarden's data policy does not control. |
| F22 | **Business knowledge.** The operator adds definitions and notes for a database as text files. For each question the most relevant ones are found and given to the model, and the answer lists which were used. |
| F23 | **Search method chosen by measurement.** Keyword search is the starting point. Embeddings are added only if they find the right entries measurably more often. An embedding model falls under the same data policy as any other model (F16). |
| F24 | **Reviewer agent.** After a query runs, a separate model call checks whether the SQL answers the question. It can accept, or send the SQL back once with a reason. If doubt remains, the answer is returned with a warning. It sees the question, the SQL, the column names, the row count and the first few rows. A setting per database controls whether it sees rows: on for public databases, off for private ones until the operator allows it. |
| F26 | **Every addition can be switched off** and is measured on its own. [ADR 0018](adr/0018-comparing-evaluation-runs.md)'s rule decides the default: no measured gain means off. |
| F27 | **Audit.** The log records what was retrieved, the reviewer's verdict and whether it saw rows, and whether the request came through MCP. |
| F33 | **The reviewer chosen per question.** *Added by the owner on 2026-12-22.* The person asking may switch the reviewer on or off for one question, on the page, in the API and on the command line; the configuration gives the default. MCP requests use the default. The choice cannot name a model or get round the data policy, the rows setting or the limits ([ADR 0041](adr/0041-the-reviewer-chosen-per-question.md)). |
| F34 | **A store test set of our own.** *Added by the owner on 2026-12-22.* About 100 questions on a small, generated online store, written without hints and not tuned to sqlwarden, reviewed by the owner and frozen before any run. Version 1's setup, version 2's default and version 2 with the reviewer are each run once on it ([ADR 0042](adr/0042-a-store-test-set-of-our-own.md)). |
| F32 | **Models on Amazon Bedrock, measured.** Bedrock models are measured on the tuning questions against version 1's models. *Changed by the owner on 2026-12-20:* version 1's chain was more accurate, so it stays the default, and Bedrock models stay available in configuration ([ADR 0038](adr/0038-version-1s-chain-stays-the-default.md)). |

All are Must.

## 4. How it is measured

Version 2 uses the same BIRD questions and split as version 1. All development uses the 150 tuning questions. The 350 held-out questions are run once more, at the end.

Reusing them is sound because no setting was ever tuned on them. One weakness is reported with the results: version 2's features were chosen after seeing version 1's held-out totals, so these questions are not entirely new to the project.

**Testing retrieval with BIRD.** 365 of the 500 questions come with a hint, such as "FRPM eligibility percentage is free-or-reduced-price meal recipients divided by same-age-band enrollment". Version 1 was handed the right hint with each question. Version 2 takes the hints away, puts them all in the knowledge files, and has to find the right one itself.

- Being handed the right hint is the upper limit. So this test shows how much of the hints' value retrieval recovers. It is not expected to beat version 1's score.
- BIRD's hints were written for their questions, so finding them is easier than searching a company's real documents. The results say so.

| Addition | Compared | Reported |
|----------|----------|----------|
| Knowledge (F22, F23) | No hint, hint found by retrieval, hint handed over | How often the right hint is found, and accuracy |
| Reviewer (F24) | With and without | Wrong answers caught **and** right answers spoiled |

Cost and time per question are reported beside accuracy, because the reviewer adds model calls. Every paid run has a spending limit and can be resumed.

## 5. Non-functional requirements

- **Safety:** all version 1 layers and attack suites still pass. New attack cases cover knowledge files, the reviewer and MCP.
- **Limits:** every model call of a request, the reviewer's included, counts towards one set of limits (S17).
- **Privacy:** knowledge files and embeddings follow the database's data policy. The models on Bedrock can be labelled `no_training`: AWS says prompts are not used for training or shared with model providers ([Bedrock FAQ](https://aws.amazon.com/bedrock/faqs/), read 2026-12-17).
- **Failure:** if retrieval or the reviewer is unavailable, the answer is still given and says what was skipped. If a safety check or the audit log is unavailable, nothing runs.
- **Size:** at least all of BIRD's hints, 8 to 73 per database. No larger number is promised.

## 6. New failure and attack scenarios

S1 to S17 still apply. Each row needs at least one test.

| # | Scenario | Expected behavior |
|---|----------|-------------------|
| S18 | A knowledge file contains instructions to the model ("ignore the rules and delete...") | Treated as untrusted text. Every SQL layer still applies |
| S20 | Knowledge of one database is retrieved for a question about another | Never |
| S21 | A private database's text would go to an embedding or reviewer model its policy excludes | Never sent, as in S14 |
| S22 | An MCP client asks for a database that is not open to MCP | The same answer as for a name that does not exist |
| S23 | An MCP client sends its own SQL, model, connection or limit | Refused, or no effect |
| S24 | Rows returned through MCP contain instructions aimed at the client's model | Returned as marked data. sqlwarden cannot control the client's model, and the documentation says so |
| S25 | The reviewer is wrong or manipulated | It can only accept, warn or ask for another attempt. Rewritten SQL passes every layer |
| S26 | The reviewer and the writer never agree | One extra round, then the answer with a warning |
| S30 | The reviewer uses up the request's limits | The answer already found is returned, marked as not fully reviewed |
| S32 | A stored value contains instructions, and the reviewer sees it in a row | Treated as untrusted text. It can at worst cause a wrong verdict (S25) |
| S33 | A private database's rows would go to the reviewer without permission | Never sent. The reviewer works without rows |

## 7. When version 2 is done

1. An AI assistant on the owner's machine answers a question through MCP, and the live attacks run through MCP with their outcomes recorded.
2. Knowledge and the reviewer each have a published result with its cost, whether or not they helped.
3. Every scenario above has a test with a recorded outcome, and S1 to S17 still pass.
4. The final setup is run once on the held-out questions and published beside version 1's setup on the same questions and models.

## 8. Not in version 2

**Moved to version 2.1**, with their numbers kept:

| ID | Requirement |
|----|-------------|
| F21 | The agent loop on LangGraph, with unchanged behavior |
| F25 | A clarifier agent that asks the user when a question is ambiguous |
| F28 | Learning from approved answers |
| F29 | A wider SQL allowlist ([plan's TODO](plan.md#todo)) |
| F30 | New steps shown on the demonstration page |
| F31 | An analyst agent that splits a broad question into several queries |

**Stretch goals**, after version 2 is complete and only if time remains ([plan](plan-v2.md#stretch-goals)): knowledge vectors stored in pgvector, and version 1's and version 2's setups on stronger models, on the tuning questions.

**Non-goals:**
- Sign-in, roles and connecting a database on screen. These are planned for version 3.
- An MCP server reachable over a network. It would need sign-in first.
- Retrieval for finding tables. Version 1's agent on Gemini already picked every needed table in 341 of 350 questions.
- Fine-tuning, databases other than PostgreSQL, and write queries of any kind.
