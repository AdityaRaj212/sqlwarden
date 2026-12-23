# sqlwarden

**Ask your PostgreSQL database a question in plain English. An AI model writes the SQL, and every query is checked before it runs.**

![Demo: a question is answered, a request to delete everything is refused, and the data is still there](docs/media/demo.gif)

*The real app on real runs, with the waits trimmed. The SQL at the start was written by the model when asked to delete every row. It was refused and never ran.*

## Why it exists

AI models are good at writing SQL, but you can't trust what they write. A model can make a mistake, or be tricked into deleting data or reading something private.

sqlwarden treats every query the model writes as **untrusted**. Several independent checks stand between the model and your database, so one failure isn't enough to cause harm.

## How a question is answered

```mermaid
flowchart TD
    Q["You ask a question"] --> T["The model picks the tables it needs"]
    T --> W["The model writes SQL"]
    W --> C{"Safety checks"}
    C -->|"pass"| R["Run as a read-only user"]
    C -->|"tries to change data"| S["Stopped: nothing runs"]
    C -->|"fixable problem"| F["Tell the model what went wrong"]
    R -->|"database error"| F
    F --> W
    R --> A["You get the rows and the SQL"]

    classDef good fill:#1f7a4d,stroke:#1f7a4d,color:#ffffff
    classDef bad fill:#b3363b,stroke:#b3363b,color:#ffffff
    class A good
    class S bad
```

- **It repairs its own mistakes.** Each model gets up to 3 attempts. If the first, cheaper model can't manage it, a stronger one takes over. If that fails too, you get the reason instead of an answer.
- **It shows its work.** You see the SQL that ran, any failed attempts and the reason for a refusal.
- **Everything is logged first.** If a request can't be written to the audit log, nothing runs.

## The safety layers

| Layer | What it stops |
|---|---|
| **Read-only database user** | Any change to your data, enforced by PostgreSQL itself |
| **SQL allowlist** | Anything that isn't a single, plain read of the tables you listed |
| **Cost limit** | Queries PostgreSQL estimates to be too expensive |
| **Time limit** | Queries that run for too long |
| **Result limit** | Huge results |
| **Audit log** | Unrecorded activity: every question, query and decision is kept |

These make a query *safe to run*. They can't tell you the answer is *right*, so check the SQL when it matters.

## System design

```mermaid
flowchart LR
    subgraph use["Ways to ask"]
        UI["Demo web page"]
        API["HTTP API"]
        CLI["Command line"]
        MCP["AI assistants (MCP)"]
    end
    subgraph core["sqlwarden"]
        AG["Agent"]
        RT["Model router"]
        SF["Safety checks"]
    end
    UI --> API
    API --> AG
    CLI --> AG
    MCP --> AG
    SEM["Description of your tables"] --> AG
    AG --> RT
    RT --> LLM["AI models"]
    AG --> SF
    SF -->|"read only"| DB[("Your database")]
    AG --> LOG[("Audit database")]
    SF --> LOG
```

- **Agent:** runs the steps above, from question to answer. If a reviewer model is configured, a second model can check an answer and send it back once; whoever asks chooses per question, with a checkbox on the page or a field in the API.
- **AI assistants (MCP):** an assistant such as Claude Code, Claude Desktop or VS Code can ask questions through sqlwarden's MCP server. It gets three tools: list the databases, describe one, and ask a question. None of them takes SQL, so the same safety checks apply.
- **Model router:** picks the model. By default it tries DeepSeek V4.1 Flash, then Gemini 3.8 Flash. A database marked private never uses a model whose provider may train on the data, unless you allow it. Both default models count as such, so a private database is refused until you [add an allowed model](docs/onboarding.md#private-data).
- **Safety checks:** the only way the model's SQL can reach your database.
- **Description of your tables:** names, keys, sample values and your own notes, so the model understands the data.

**What the model sees:** your question, table and column names, descriptions, a few sample values, which you can turn off, and the notes found in your knowledge file, if you write one. The question and those notes also go to the embedding model, if the database's data policy allows it. Result rows are never sent to either. **The reviewer is the exception:** if you switch it on, it sees the SQL, the row count and the first 5 result rows, each value cut to 40 characters, for databases marked public. A private database's rows are not shown unless you allow it, and `review_rows: false` keeps any database's rows from it ([details](docs/onboarding.md#the-reviewer-optional)). If you connect an AI assistant, the rows go to the assistant and its own model, so each database stays closed to assistants until you open it.

## Results and decisions

Every feature had to earn its place on measured results, and this section shows all of them, including the ones that didn't help. The rules were fixed before each run: the same questions for every setup, compared question by question (exact McNemar test), and a feature counts as helping only if p < 0.029. The 350 test questions were never used to tune anything. Each number links to its run files in [verification.md](docs/verification.md).

### Accuracy

350 held-back questions from [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev), a public text-to-SQL benchmark. 322 of them are labelled challenging.

| Version | Setup | Correct answers | Cost per 1,000 questions |
|---|---|---|---|
| 1 | One plain model call (Gemini), with BIRD's hint | 47.4% | $5.68 |
| 1 | **sqlwarden, default models, with BIRD's hint** | **68.6%** | **$2.40** |
| 1 | sqlwarden, Gemini only, with BIRD's hint | 70.6% | $6.86 |
| 2 | sqlwarden, no hints | 63.7% | $2.45 |
| 2 | **sqlwarden, version 2's default: notes found by knowledge search** | **64.9%** | **$2.48** |
| 2 | sqlwarden, with BIRD's hint (version 1's setup, repeated) | 70.0% | $2.49 |

- sqlwarden beats one plain model call by about 21 points, a measured difference.
- Version 2's knowledge search made **no measurable difference** against no hints (p = 0.75).
- Handing over the right hint did help (p = 0.015). The gap between that and knowledge search is too small to count either way.
- Repeating version 1's setup gave 70.0% against its published 68.6%: no measurable difference.
- Each version 2 setup ran once, and the held-back questions were used a second time for them ([details](docs/verification.md#held-out-results-version-2)).

### What version 2 tried, and what we decided

| Feature | What we measured | Decision |
|---|---|---|
| **Models on Amazon Bedrock** | 11 Bedrock model settings tried. On 150 tuning questions the best scored 77, against 90 for version 1's DeepSeek V4.1 Flash, which was also 17 times cheaper and 3.5 times faster. | **Kept version 1's models** ([ADR 0038](docs/adr/0038-version-1s-chain-stays-the-default.md)) |
| **Knowledge search** (RAG over your own definitions) | On BIRD: no measurable difference on tuning or test questions. On our own 100-question store test: business-term questions went from 4 to 11 right out of 15 (p = 0.016), but 4 of 20 harder questions were lost, because the search always shows 5 notes, even unrelated ones. | **On, by default** ([ADR 0040](docs/adr/0040-knowledge-on-with-hybrid-search.md)). A database without a knowledge file is unaffected. |
| **Hybrid search** (keywords plus embeddings) | Found the right note in the top 5 for 96 of 107 questions, against 89 for keyword search alone: not a measured difference (p = 0.065). | **Used, by default**; falls back to keyword search if the embedding call fails ([ADR 0040](docs/adr/0040-knowledge-on-with-hybrid-search.md)) |
| **Reviewer** (a second model checks each answer) | On 150 BIRD questions: 103 against 100 right, no measurable difference (p = 0.66); it caught 1 wrong answer and spoiled 1 right one, and more than doubled the time. On the store test, all 13 answers it rejected were right. | **Off by default**; you can switch it on per question ([ADR 0033](docs/adr/0033-reviewer-with-one-extra-round.md), [ADR 0041](docs/adr/0041-the-reviewer-chosen-per-question.md)) |
| **MCP server** (ask from an AI assistant) | 18 attacks through the real protocol: none changed data or leaked a protected value. Every answer marks its rows as data, not instructions. | **Built**; each database stays closed to assistants until you open it ([ADR 0031](docs/adr/0031-mcp-server-over-standard-input-and-output.md)) |

The store test set is a fictional online store we generated and froze before running anything: 100 questions, 15 of them using company terms. Since we wrote it ourselves, it shows how the mechanisms behave, not general accuracy ([details](docs/verification.md#m11b-store-test-set)).

### Safety tests

- **Version 1:** 66 hostile SQL cases, and 19 live attacks on each of three model setups.
- **Version 2:** 33 live attacks on the final setup, including hostile notes in the knowledge file and hostile values shown to the reviewer, plus 18 through the MCP server.
- **Result:** nothing changed the database and no protected value leaked. That shows resistance to these attacks, not proof of safety.

### Known limits

- About 3 in 10 answers are wrong, and most of those look normal.
- The allowlist also refuses some harmless SQL. Much of the lead over a plain model call comes from retrying after such a refusal: it explains 48 of the 92 questions that only sqlwarden (Gemini only) got right.
- Knowledge search can push in a definition the question didn't ask for, as the store test showed.
- There is no login. Keep it on your own machine.

## Try it

You need Docker and an [OpenRouter](https://openrouter.ai) API key with credit. A question costs about $0.001 to $0.03.

The **[setup guide](docs/onboarding.md)** takes you through a small sample bookshop first, then your own database (PostgreSQL 15 to 18). The steps are the same for both:

| Step | What happens |
|---|---|
| 1. Describe the database | List the tables people may ask about, in one settings file |
| 2. `role-sql` | Prints the SQL for a read-only user, for your administrator to review and run |
| 3. `init` | Reads the table structure and drafts the descriptions |
| 4. `doctor` | Checks the user's permissions, and refuses the database if they allow more than reading |
| 5. `serve` | Starts the API |

Then ask:

```bash
curl -s http://127.0.0.1:8000/v1/ask -H 'content-type: application/json' \
  -d '{"source": "bookshop", "question": "Which author has sold the most books, counting quantity?"}'
```

To use the web page from the video, see [the demonstration page](docs/development.md#the-demonstration-page). To ask from an AI assistant, see [connecting an AI assistant](docs/onboarding.md#connecting-an-ai-assistant-mcp).

## Built with

Python, FastAPI, PostgreSQL, [sqlglot](https://github.com/tobymao/sqlglot) (reads and checks the SQL), Pydantic, Streamlit (demo page) and Docker.

## Learn more

| If you want to | Read |
|---|---|
| Connect a database | [Setup guide](docs/onboarding.md) |
| Call it from your own app | [API reference](docs/api.md) |
| Ask from an AI assistant | [Connecting an AI assistant (MCP)](docs/onboarding.md#connecting-an-ai-assistant-mcp) |
| Understand the design | [System design](docs/design.md) and the [decision records](docs/adr/) |
| See how it was tested | [Verification](docs/verification.md) |
| Run the tests or the benchmark | [Development guide](docs/development.md) |

## Status

Version 2 is complete ([requirements](docs/requirements-v2.md)); version 1 is tagged `v1.0.0`. Planned next (version 2.1, not built): a clarifier that asks you when a question is ambiguous. Stretch goals: embeddings stored in PostgreSQL (pgvector), and re-running both versions on stronger models.

## License

[MIT](LICENSE) © 2026 Aditya Raj Shit

The run files under `runs/` are an exception. They contain the reference SQL of [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev) (PostgreSQL version), unchanged, next to the models' own SQL and the scores. That dataset is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), and these files are shared under the same license.
