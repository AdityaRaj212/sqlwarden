# Connecting a database to sqlwarden

This guide sets up sqlwarden with Docker Compose and connects a PostgreSQL database. Try it first on the small sample database (steps 1 to 8), then connect your own (step 9). Run every command from the repository root.

## Before you start

**You need:**
- Docker with Compose v2.
- An [OpenRouter](https://openrouter.ai) API key with credit. The default models are paid, at about $0.001 to $0.03 a question ([ADR 0027](adr/0027-default-chain-deepseek-then-gemini.md)).
- For your own database: PostgreSQL 15, 16, 17 or 18, and someone who can create a role on it.

**What sqlwarden will and will not do:**
- **It reads through a read-only role that you create.** sqlwarden prints the SQL; an administrator reviews and runs it. Nothing else is created on your server. Before serving a source, sqlwarden checks that role's privileges and refuses the source if the role can write, create, own anything, read a column you excluded, or reach the audit database (`doctor`).
- **There is no authentication** ([ADR 0015](adr/0015-onboarding-and-no-authentication.md)). Anyone who can reach the API can ask questions of every usable source. The Compose file publishes it on this machine's loopback address (127.0.0.1) only. Do not publish it more widely.
- **Your schema and question go to a hosted model.** Table and column names, descriptions and the question are sent to the models in the chain, through OpenRouter. Result rows are not sent to them; only the optional [reviewer](#the-reviewer-optional), if you switch it on, sees the first 5 rows of a public database.
- **Sample values are sent too, by default.** `init` reads up to a few distinct values of suitable text columns, and they go into every prompt for that source ([ADR 0011](adr/0011-data-policy-and-sample-values.md)). To stop this for one source, set `sample_values: false` on it. To stop it for every source not marked public, set `sample_values: public_only`. Columns in `exclude_columns` are never sampled and never shown.
- **Private data is refused with the default models.** They are labelled `may_train`, so a source marked `private` has no allowed model and is refused (see "Private data" below).
- **An AI assistant can ask questions, if you allow it** (MCP, below). Its rows then go to the assistant's own model, which sqlwarden does not choose. Every source is closed to assistants until you open it.
- **Every request is logged** in its own audit database: the question, the SQL, each decision and the row count, never the rows themselves ([ADR 0009](adr/0009-audit-log.md)).

## 1. Create the settings files

```sh
cp deploy/.env.example deploy/.env
cp deploy/sources.env.example deploy/sources.env
cp deploy/sqlwarden.example.yaml deploy/sqlwarden.yaml
mkdir -p deploy/semantic
```

None of these four is committed (`.gitignore`). Fill them in:

- **`deploy/.env`**: the three values. Use letters and digits only; `openssl rand -hex 24` makes a suitable one. On Linux, also set `SQLWARDEN_UID` and `SQLWARDEN_GID` to your `id -u` and `id -g`.
- **`deploy/sources.env`**: your OpenRouter key in `OPENROUTER_API_KEY`. Choose a password for the sample database's read-only role, also letters and digits, and put it in place of `CHANGE_ME` in `BOOKSHOP_READER_DSN`.

`deploy/sqlwarden.yaml` already describes the sample database. Leave it as it is for now.

## 2. Build the image

```sh
docker compose -f deploy/compose.yaml build
```

## 3. Start the sample database

```sh
docker compose -f deploy/compose.yaml --profile sample up -d --wait sample-db
```

It holds a made-up bookshop in the schema `shop`: authors, books, customers, orders and order items. The column `customers.email` stands in for personal data, and the configuration excludes it.

## 4. Create the read-only role

Print the SQL for the role and read it:

```sh
docker compose -f deploy/compose.yaml run --rm --no-deps sqlwarden role-sql bookshop
```

The role and database names come from `BOOKSHOP_READER_DSN`. The SQL creates the role without any special attribute and lets it read only the listed tables, with a statement timeout and other limits. It grants `customers` column by column, leaving out `email`. Running it again repairs a role that has drifted.

Run it as the sample database's administrator, then set the role's password. Use the password you put in `deploy/sources.env`:

```sh
docker compose -f deploy/compose.yaml run --rm --no-deps sqlwarden role-sql bookshop \
  | docker compose -f deploy/compose.yaml exec -T sample-db psql -U postgres -d bookshop -v ON_ERROR_STOP=1

docker compose -f deploy/compose.yaml exec sample-db \
  psql -U postgres -d bookshop -c "ALTER ROLE bookshop_reader PASSWORD 'the-password-from-sources.env'"
```

The commented-out lines at the end of the SQL revoke defaults that PostgreSQL gives every role. They affect all roles on the database, so they are left for you to decide.

## 5. Draft the semantic files

```sh
docker compose -f deploy/compose.yaml run --rm sqlwarden init bookshop
```

This reads the catalog with the read-only role. It writes `deploy/semantic/bookshop.generated.yaml` (tables, columns, keys and sampled values) and a `bookshop.overrides.yaml` starter. It also lists the sampled columns: check that none of them holds data that must not reach a model. Add such columns to `exclude_columns` and run `init` again. Descriptions and glossary entries go in the overrides file. `init` never overwrites the overrides file.

### Business knowledge (optional)

Some questions need definitions the schema can't show, such as what counts as an "active customer". You can write them in `deploy/semantic/bookshop.knowledge.md`:

```markdown
# Bookshop definitions

## Active customer
A customer with at least one order in the last 90 days.

## Net revenue
Order total minus refunds, in euros. Shipping is not included.
```

- Each `## ` heading starts an entry. The text under it is the entry. A `# ` title line is allowed at the top.
- An entry's heading and text together may be at most 1,000 characters. Headings must be unique.
- A file that breaks these rules stops the source from loading, with the line number.

For each question, sqlwarden searches the file and shows the model the best matches, at most `agent.knowledge_entries` (5 by default). The model is told the entries are untrusted, like everything else from the files. The answer lists the headings it was shown. The file goes to the model as written, so it must hold nothing that may not reach one.

**How the file is searched.** By default (`agent.knowledge_search: hybrid`), two rankings are merged: one by shared keywords, and one by meaning, from an embedding model set in the `embedding` section of `sqlwarden.yaml`. Meaning catches notes that use other words than the question ("pupils" for "students"). Keyword search is used alone, and the request goes on normally, when:

- there is no `embedding` section, or its key is not set;
- the source's data policy does not allow the embedding model. The embedding model sees the question and the notes, so the same rule as for chat models applies: a `may_train` model only for a public source, or one with `allow_may_train`;
- the embedding call fails or takes longer than `timeout_seconds` (10 by default). The answer's `notes` then say so.

`sqlwarden doctor` says which method each source will use. For private data, point the `embedding` section at a local model, for example one served by Ollama, with `data_use: local`. Each note is embedded once and cached in `<source>.knowledge.vectors.json` beside the file; questions are embedded on each request and never written to disk.

**Is it on?** Yes, `agent.knowledge` is on by default, by the project owner's decision ([ADR 0040](adr/0040-knowledge-on-with-hybrid-search.md)). On BIRD's tuning questions it made no measurable difference, with either search method (see [verification](verification.md#runs-a-b-and-c)). It is on because writing the file is itself the choice to use it: a source without a file is unaffected. Your own definitions may help more than BIRD's hints did; check the answers. Set `agent.knowledge: false` to turn it off.

### The reviewer (optional)

A query can run without errors and still answer the wrong question: the wrong join, filter or column. The reviewer is a second model call after a query returns rows. It reads the question, the SQL and the start of the result, and either accepts or sends the SQL back once with a reason ([ADR 0033](adr/0033-reviewer-with-one-extra-round.md)). It is **off by default**. To switch it on, name one of your `models` in a `review` section and set `agent.review`:

```yaml
review:
  model: my-reviewer   # the id of one of your models; it need not be in the chain
agent:
  review: true
```

The example configuration already has the model chosen in M11, `bedrock-kimi-k2.5-high` (Kimi K2.5 on Amazon Bedrock, which needs `BEDROCK_API_KEY`). Uncomment its `review` section to use it. To offer the checkbox while keeping the reviewer off by default, add the `review` section and leave `agent.review: false`.

**Choosing per question.** With a `review` section, the person asking can choose for each question, whatever `agent.review` says: the demonstration page shows a checkbox, "Have a second model check this answer"; the API takes `"review": true` or `false` ([API reference](api.md#request)); the command line takes `--review` or `--no-review`. `agent.review` is only the default. Without a `review` section there is nothing to choose: the page shows no checkbox, and the API and command line refuse `review: true`. MCP clients always get the default, so an assistant cannot switch on a slower, costlier step by itself ([ADR 0041](adr/0041-the-reviewer-chosen-per-question.md)).

**What it sees:** the question and any hint or knowledge entries, the descriptions of the tables the SQL read, the SQL that ran, the column names and the row count, and **the first 5 rows, each value cut to 40 characters**. Rows are shown for a source marked `public` and not for one marked `private`. Set `review_rows` on a source to choose yourself:

```yaml
data_sources:
  - name: bookshop
    review_rows: false   # never show this source's rows to the reviewer
```

Columns in `exclude_columns` never appear, because the read-only role cannot read them. Rows shown to the reviewer are not written to the audit log. The reviewer's reason is, and if it quotes a value it was shown, that value is replaced by "…" first. A value it reworded or quoted only in part is not caught. The reviewer model is under the source's data policy, like the chat chain: a private source never sends anything to a `may_train` reviewer unless it has `allow_may_train`; without an allowed reviewer its answers come back "not reviewed".

**What happens:** if it rejects an answer, the writer gets the reason and writes the query once more. The new query passes every safety check. If the reviewer rejects that one too, it is returned with a warning; if the new query fails or is the same, the first answer is returned with a warning; if it tries to write, the request stops. If the reviewer is unavailable, its reply is unreadable or the request's limits are reached, the answer is returned marked "not reviewed". The answer's `review` field and `notes` say which. A review costs one more model call per answer, or three when it rejects.

**Measured:** on BIRD's tuning questions, with Kimi K2.5 as reviewer, it made no measurable difference: it caught one wrong answer, spoiled one right one, and the mean time per question rose from about 20 s to about 50 s ([verification](verification.md#run-d)). That is why it is off by default. It may do better where wrong answers are easier to spot from the rows.

## 6. Run the safety check

```sh
docker compose -f deploy/compose.yaml run --rm sqlwarden doctor
```

Expect `bookshop: usable`. Each `refuse` line names a privilege the role must not have, and the source stays out of service until it is fixed. A `warn` line is worth reading but does not block. For example, the role may be able to read tables that the configuration does not list.

## 7. Start sqlwarden

```sh
docker compose -f deploy/compose.yaml up -d --wait sqlwarden
curl -s http://127.0.0.1:8000/v1/health
curl -s http://127.0.0.1:8000/v1/sources
```

Health reports how many sources are usable and how many were refused. `/v1/sources` gives each one's problems and warnings. Each source is checked when the service starts, and a refused source does not stop the others.

## 8. Ask a question

```sh
curl -s http://127.0.0.1:8000/v1/ask -H 'content-type: application/json' \
  -d '{"source": "bookshop", "question": "Which author has sold the most books, counting quantity?"}'
```

The answer has the SQL that ran, the rows, the model that answered and every attempt and move along the chain. [api.md](api.md) describes every field and error. A request may carry only `source`, `question` and an optional `evidence` hint. Any other field is refused with 422, so a request can never choose a model, a connection or a limit.

If an answer looks wrong, send its `retry_token` back. The same question goes to the next model in the chain, or to the same model again if it was the last ([ADR 0029](adr/0029-user-retry-with-a-signed-token.md)):

```sh
curl -s http://127.0.0.1:8000/v1/retry -H 'content-type: application/json' \
  -d '{"token": "<retry_token from the answer>"}'
```

The same works from the command line, without the server:

```sh
docker compose -f deploy/compose.yaml run --rm sqlwarden ask bookshop "How many orders were cancelled?"
docker compose -f deploy/compose.yaml run --rm sqlwarden retry <token>
```

## 9. Connect your own database

1. **Add the source to `deploy/sqlwarden.yaml`** under `data_sources`. Give it a name, the variable that holds its connection string, the schema and the tables. Mark it `public` or `private`, list the columns to exclude, and decide on `sample_values`. List only the tables people should ask about.
2. **Add the connection string to `deploy/sources.env`.** Use the role you are about to create, and a host that the container can reach:
   - `host.docker.internal` for a database on this machine;
   - the server's name or address for a database elsewhere.
3. **Create the role.** Print the SQL with `role-sql <name>` and have an administrator review it and run it as a superuser or the database owner. Then set the role's password. If the role is not the connection string's user, pass `--role` and `--database`.
4. **Run `init <name>`** and review the sampled columns.
5. **Run `doctor <name>`** until the source is usable.
6. **Restart sqlwarden** with `docker compose -f deploy/compose.yaml up -d --wait sqlwarden`, so the new source is checked and served.

The sample database can be removed with `docker compose -f deploy/compose.yaml --profile sample rm -sf sample-db`. Also remove its entry from `deploy/sqlwarden.yaml`.

## Private data

A source marked `private` is served only by models allowed to see it: `local` (on your own machine) or `no_training` (the provider does not train on it under its terms). With the default chain no model is left, and the source is refused before anything connects. Your options:

- **Add a local model** (Ollama) to `models` and to the chain. The container must be able to reach Ollama, for example at `http://host.docker.internal:11434`, which means Ollama must listen on more than 127.0.0.1. On the development machine a 7B model answered few questions correctly ([ADR 0028](adr/0028-local-model-out-of-the-default-chain.md)). This path has not been tested through Compose.
- **Add a `no_training` model**, after checking its provider's terms. Choosing such a model for the default configuration is planned work, not done.
- **Opt in with `allow_may_train: true`** on the source, if sending its schema and questions to `may_train` models is acceptable to you.

## Connecting an AI assistant (MCP)

An assistant or editor that supports the Model Context Protocol (MCP), such as Claude Desktop or VS Code, can ask sqlwarden questions ([ADR 0031](adr/0031-mcp-server-over-standard-input-and-output.md)). The assistant starts `sqlwarden mcp` itself and talks to it over standard input and output. Nothing listens on the network.

**What it means for your data.** The assistant gets the rows, up to 100 per question, and passes them to its own model. sqlwarden's data policy covers only the models sqlwarden calls, not the assistant's. So a source is closed to assistants until you set `mcp: true` on it:

```yaml
data_sources:
  - name: bookshop
    mcp: true          # rows may now reach the assistant's model
```

Open a `private` source only if its rows may go to the model your assistant uses. The rows are marked as stored data, not instructions, but sqlwarden cannot make the assistant's model respect that: a stored value written to manipulate it reaches it as text.

**The tools.** The assistant sees three:

| Tool | Does |
|---|---|
| `list_databases` | The sources open to assistants |
| `describe_database` | Their tables, columns and descriptions, without sample values |
| `ask_database` | Answers a question: the outcome, the SQL, up to 100 rows with the full count, and any reason for a refusal |

No tool takes SQL, a model or a limit: sqlwarden's own agent writes every query, and every safety layer applies. A source that is closed, refused by the safety check or unknown gives the assistant the same error, and the real reason goes to the server's log. Requests are recorded in the audit log with entry point `mcp`.

**Setting it up.** The Compose setup above cannot serve MCP yet: its image leaves the MCP package out, and its audit database cannot be reached from outside the containers. Run it from a local checkout instead, with an audit database it can reach ([development guide](development.md)):

1. Install the extra: `uv sync --extra mcp`, in the repository.
2. Add sqlwarden to the assistant's MCP settings. Most clients use a JSON file like this one; use your own absolute paths:

   ```json
   {
     "mcpServers": {
       "sqlwarden": {
         "command": "uv",
         "args": ["run", "--directory", "/path/to/sqlwarden", "--extra", "mcp",
                  "sqlwarden", "mcp", "--config", "/path/to/sqlwarden.yaml"],
         "env": {
           "BOOKSHOP_READER_DSN": "postgresql://...",
           "SQLWARDEN_AUDIT_DSN": "postgresql://...",
           "MODEL_KEY_VARIABLE": "..."
         }
       }
     }
   }
   ```

   The assistant starts the server with only the environment it is given, so the connection strings must be in `env`, and so must the key of each model in your chain, under the variable its `api_key_env` names. That puts secrets in the client's settings file: keep that file private.
   If the assistant cannot find `uv`, put its full path in `command` (`which uv` prints it).
3. Restart the assistant and ask it which databases it can use.

**Not provided through MCP:** a retry on the next model, streamed progress, and use from another machine.

## Running it

- **Logs:** `docker compose -f deploy/compose.yaml logs sqlwarden`.
- **The audit log** is in the `audit-db` service's volume. To read it, use the administrator account:
  ```sh
  docker compose -f deploy/compose.yaml exec audit-db psql -U postgres -d sqlwarden_audit
  ```
  sqlwarden's own role can only insert.
- **Upgrades:** rebuild the image and run `up` again. `audit-setup` runs before sqlwarden starts and adds any new audit columns.
- **Stop:** `docker compose -f deploy/compose.yaml down`. Add `-v` to delete the audit log and the sample database too.

**Not provided:** authentication, TLS, backups of the audit log, and running on more than one host.

## Supported PostgreSQL versions

The full test suite runs against PostgreSQL 15, 16, 17 and 18 with `scripts/test_versions.sh` ([ADR 0003](adr/0003-postgresql-only-and-versions.md)). [verification.md](verification.md) has the latest results. `doctor` refuses a server older than 15 and warns about one newer than 18.
