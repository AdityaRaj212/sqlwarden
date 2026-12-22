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

## Results

Measured on 350 questions from [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev), a public text-to-SQL benchmark. These questions were held back until the settings were final.

| Setup | Correct answers | Cost per 1,000 questions |
|---|---|---|
| One plain model call (Gemini) | 47.4% | $5.68 |
| **sqlwarden, default models** | **68.6%** | **$2.40** |
| sqlwarden, Gemini only | 70.6% | $6.86 |

The gap between the two sqlwarden setups is too small to count as a real difference. Costs use the list prices of 2026-12-14.

**Safety tests:** 66 hostile SQL cases, and 19 live attacks on each of three model setups. Nothing changed the database and no protected value leaked. That shows resistance to these attacks, not proof of safety.

**Known limits**
- About 3 in 10 answers are wrong, and most of those look normal.
- The allowlist also refuses some harmless SQL. Much of the lead over a plain model call comes from retrying after such a refusal: it explains 48 of the 92 questions that only sqlwarden (Gemini only) got right.
- There is no login. Keep it on your own machine.

Full numbers and methods: [verification.md](docs/verification.md#held-out-results).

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

Version 1 is complete. [Version 2](docs/requirements-v2.md) is in progress. The MCP server is built. Search over business definitions (RAG) is built and on by default, using hybrid keyword and embedding search. On BIRD's tuning questions it made no measurable difference ([verification](docs/verification.md#runs-a-b-and-c)); it is on by the owner's choice, because a database without a knowledge file is unaffected ([ADR 0040](docs/adr/0040-knowledge-on-with-hybrid-search.md)). A reviewer agent is built and off by default: on BIRD's tuning questions it made no measurable difference, caught one wrong answer, spoiled one right one and more than doubled the time per question ([verification](docs/verification.md#run-d)). On a second, generated store test set of 100 questions, neither addition made a measurable difference overall; knowledge raised the business-term questions from 4 to 11 of 15 but cost a few others, and the reviewer only rejected right answers ([verification](docs/verification.md#m11b-store-test-set)).

## License

[MIT](LICENSE) © 2026 Aditya Raj Shit

The run files under `runs/` are an exception. They contain the reference SQL of [BIRD Mini-Dev](https://huggingface.co/datasets/birdsql/bird_mini_dev) (PostgreSQL version), unchanged, next to the models' own SQL and the scores. That dataset is licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), and these files are shared under the same license.
