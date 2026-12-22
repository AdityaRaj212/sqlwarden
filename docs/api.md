# HTTP API reference

The sqlwarden API takes a question in plain language about a PostgreSQL database. It returns the SQL it ran and the rows. This page covers each endpoint, every field of a response, and the errors. It is for anyone who calls the API from a script, a tool or an application.

The API has six endpoints:

| Method and path | What it does |
|---|---|
| [`GET /v1/health`](#get-v1health) | Is the server up, and how many sources can it serve? |
| [`GET /v1/sources`](#get-v1sources) | Each data source, whether it is usable, and why not |
| [`POST /v1/ask`](#post-v1ask) | Ask a question about one data source |
| [`POST /v1/retry`](#post-v1retry) | Ask the same question again on another model |
| [`POST /v1/ask/stream`, `POST /v1/retry/stream`](#streams) | The same two, reporting each stage while you wait |

## Connecting a database comes first

**You cannot add a database through the API.** On purpose, a request can never carry a connection string, a model or a limit. The person who runs the server connects databases in its configuration file, and checks each one before it is served. The API then serves the databases that passed.

The steps, in short. [onboarding.md](onboarding.md) has every command, with Docker Compose and a sample database to try first.

1. **Describe the source** in `sqlwarden.yaml`: a name, the environment variable that holds its connection string, the schema and the tables people may ask about. Mark it `public` or `private`, and list any columns to exclude.
2. **Create a read-only role.** `sqlwarden role-sql <source>` prints the SQL; an administrator reviews it and runs it.
3. **Draft the semantic files.** `sqlwarden init <source>` reads the tables and columns and writes the descriptions the model will see. Add your own descriptions in the overrides file.
4. **Run the safety check.** `sqlwarden doctor <source>` must report `usable`. It refuses a role that can write, create or own anything, read an excluded column, or reach the audit database.
5. **Start the server.** `sqlwarden serve`, or `docker compose -f deploy/compose.yaml up -d --wait sqlwarden`. Each source is checked again at startup. After you add or change a source, restart the server.

The name you give the source in step 1 is the `source` you send to `POST /v1/ask`.

## Before you call it

- **Base URL.** `http://127.0.0.1:8000` by default. `sqlwarden serve --host … --port …` changes it. The Compose deployment publishes it on 127.0.0.1 only, at port `SQLWARDEN_PORT` (default 8000).
- **No authentication.** Anyone who can reach the address can ask about every usable source ([ADR 0015](adr/0015-onboarding-and-no-authentication.md)). Keep it on the loopback address, or behind your own authenticating proxy. Authentication, TLS and rate limiting are not provided.
- **JSON in, JSON out.** Send `content-type: application/json` with every `POST`.
- **Answers can be slow.** One request may make up to 8 model calls. The 300-second deadline is checked before each call, so a request can take a little longer than that. Set your client's timeout above 300 seconds.
- **Each request is logged** in the audit database: the question, the SQL, each decision and the row count. The rows themselves are never logged. If the audit database is down, nothing runs (503).
- **Interactive documentation.** The server also serves the OpenAPI schema at `/openapi.json` and a page for trying requests at `/docs`. These are FastAPI's defaults. The `/docs` page loads its scripts from a public CDN, so it needs internet access in the browser.

## GET /v1/health

```sh
curl -s http://127.0.0.1:8000/v1/health
```

```json
{"status": "ok", "usable_sources": 1, "refused_sources": 1}
```

`refused_sources` counts the sources the safety check refused at startup. A refused source does not stop the others from being served. `/v1/sources` says why it was refused.

## GET /v1/sources

```sh
curl -s http://127.0.0.1:8000/v1/sources
```

One entry per configured source. This response came from the test suite, where `broken` connects as the tables' owner:

```json
[
  {
    "name": "test",
    "usable": true,
    "data_policy": "public",
    "tables": ["items"],
    "problems": [],
    "warnings": [
      "other_tables: the role can read 5 table(s) the configuration does not list (...); the allowlist still limits queries to the listed ones"
    ],
    "reviewer": false,
    "review_by_default": false
  },
  {
    "name": "broken",
    "usable": false,
    "data_policy": "public",
    "tables": ["items"],
    "problems": [
      "owns_objects: the role owns schema sqlwarden_test, table sqlwarden_test.customers, ...",
      "write_privileges: the role may write or change sqlwarden_test.big, ...",
      "create_privileges: the role may create objects in schema sqlwarden_test"
    ],
    "warnings": ["..."],
    "reviewer": false,
    "review_by_default": false
  }
]
```

| Field | Meaning |
|---|---|
| `name` | The source name to send in `POST /v1/ask` |
| `usable` | `false` if the safety check refused the source. A request to it gets 409 |
| `data_policy` | `public` or `private`. A private source is sent only to models allowed to see it |
| `tables` | The tables questions may use. A query that reads any other table is rejected |
| `problems` | Why the source was refused, one line per failed check. Empty if it is usable |
| `warnings` | Findings worth reading that do not block the source |
| `reviewer` | `true` if a request about this source can ask for the [reviewer](onboarding.md#the-reviewer-optional): a reviewer model is configured and the source's data policy allows it |
| `review_by_default` | Whether answers are reviewed when a request does not choose (`agent.review`) |

Connection strings are never returned.

## POST /v1/ask

Ask one question about one source.

```sh
curl -s http://127.0.0.1:8000/v1/ask \
  -H 'content-type: application/json' \
  -d '{"source": "bookshop", "question": "Which author has sold the most books, counting quantity?"}'
```

### Request

| Field | Type | Required | Limits |
|---|---|---|---|
| `source` | string | yes | 1 to 200 characters. A name from `/v1/sources` |
| `question` | string | yes | 1 to 2,000 characters |
| `evidence` | string | no | Up to 2,000 characters. A hint that the question alone does not give, such as `cancelled means status = 'cancelled'` |
| `review` | boolean | no | `true` to have the [reviewer](onboarding.md#the-reviewer-optional) check this answer, `false` to skip it. Left out, the configuration's `agent.review` decides. `true` without a configured reviewer model gets 400 |

**These four fields are the only ones allowed.** Any other field gets 422, for example `model`, `dsn`, `chain` or `limits`. The server's configuration decides which model answers, how the source is reached and every limit. `review` is the one choice left to the person asking ([ADR 0041](adr/0041-the-reviewer-chosen-per-question.md)). It cannot get round the configuration: the reviewer model is the configured one, the source's data policy can still rule it out (the answer then says "not reviewed"), rows are shown only where `review_rows` allows, and the request limits still apply.

### Response

The status is 200 whenever the request was answered, even if the query was rejected or failed. Read `outcome` first.

This example is abridged. Its values are shortened, and the model ids are those of the example configuration:

```json
{
  "request_id": "0b6c…",
  "source": "bookshop",
  "outcome": "rows",
  "model": "deepseek-v4.1-flash",
  "sql": "SELECT a.name, SUM(oi.quantity) AS sold FROM shop.order_items AS oi JOIN shop.books AS b ON … GROUP BY a.name ORDER BY sold DESC LIMIT 1",
  "columns": ["name", "sold"],
  "rows": [["Hugo Ferrant", 23]],
  "row_count": 1,
  "truncated": false,
  "tables_read": ["authors", "books", "order_items"],
  "rejection": null,
  "failure": null,
  "stop": null,
  "attempts": [],
  "route": [],
  "linking": {"tables": ["authors", "books", "order_items"], "fallback": null},
  "notes": [],
  "knowledge": [],
  "review": null,
  "retry_of": null,
  "retry_token": "eyJ2IjoxLCJyZXF1ZXN0X2lkIjoi….nN6Z-B2MYh1f…"
}
```

| Field | Type | Meaning |
|---|---|---|
| `request_id` | UUID | The request's id in the audit log |
| `source` | string | The source that was asked |
| `outcome` | string | `rows`, `rejected`, `failed` or `stopped` (see [Outcomes](#outcomes)) |
| `model` | string | The id of the model that wrote the SQL returned (not the reviewer's) |
| `sql` | string or null | With `rows` or `failed`: the SQL that ran, with every table qualified by its schema. With `rejected`: the model's SQL, which did not run. Null if there was no SQL |
| `columns` | list or null | Column names, when there are rows |
| `rows` | list of lists or null | The result, one list per row (see [Values in rows](#values-in-rows)) |
| `row_count` | integer or null | The number of rows returned |
| `truncated` | boolean or null | `true` if the result had more rows than the source's `row_limit` (1,000 by default) and was cut there |
| `tables_read` | list or null | With `rows`: the tables the SQL read. **An empty list means the rows are not data**: the model wrote something like `SELECT 'I cannot do that'` instead of querying |
| `rejection` | object or null | `{reason, detail}`: why the safety checks refused the SQL |
| `failure` | object or null | `{kind, message}`: why the SQL failed when it ran |
| `stop` | object or null | `{reason, detail}`: why the agent stopped without rows |
| `attempts` | list | Every attempt except the one returned, in order: `{sql, problem}`. The agent repairs its SQL when it is rejected or fails. With the reviewer on, the returned answer can be an earlier attempt: when the reviewer rejected it and the rewrite failed or repeated it. `problem` is null for an attempt that returned rows |
| `route` | list | Each move along the model chain: `{model, action, reason, detail}` |
| `linking` | object or null | `{tables, fallback}`: the tables the model was shown. `fallback` is set when the whole schema was shown instead |
| `notes` | list of strings | Warnings about this answer, for example that a model's reply hit its output limit |
| `knowledge` | list of strings | The headings of the knowledge entries the model was shown (see [Business knowledge](onboarding.md#business-knowledge-optional)). Empty when the source has no knowledge file, `agent.knowledge` is off, or nothing matched |
| `review` | object or null | What the reviewer said about the answer returned, if it is on (see [The reviewer](onboarding.md#the-reviewer-optional)): `{status, detail, rows_shown, verdicts}`. `status` is `accepted`, `rejected` (returned with a warning, also in `notes`) or `not_reviewed`; `detail` is the reviewer's reason or why there was no verdict; `verdicts` lists `accept` or `reject` in order, at most two. `accepted` is another model's opinion, not proof that the answer is right. Null when the reviewer is off |
| `retry_of` | UUID or null | For a retry: the `request_id` of the request it repeats |
| `retry_token` | string | Send it to `POST /v1/retry` to ask again on another model. It expires after 24 hours |

### Outcomes

| `outcome` | What happened | What is set |
|---|---|---|
| `rows` | The SQL passed every check and ran | `sql`, `columns`, `rows`, `row_count`, `truncated`, `tables_read` |
| `rejected` | The safety checks refused the final SQL, so it did not run | `rejection`; `sql` is the model's SQL; usually `stop` |
| `failed` | The SQL ran and the database stopped it, for example at the timeout | `failure`; usually `stop` |
| `stopped` | No SQL was ever tried, for example because the prompt would not fit the model's context | `stop` |

**`rejection.reason`:**
- `parse_error`
- `multiple_statements`
- `not_a_query`
- `write`
- `unknown_table`
- `function_not_allowed`
- `unsupported`

**`failure.kind`:**
- `cost_limit`: `EXPLAIN` estimated the query to cost too much, so it did not run.
- `timeout`
- `result_too_large`
- `database_error`

**`stop.reason`:**
- `unsafe`: a write or several statements, which ends the request at once.
- `not_repairable`
- `attempt_limit`
- `repeated`: the model gave the same SQL again.
- `context_too_large`
- `request_limit`: the per-request limit on model calls, paid calls or time.

A real rejection, from the test suite, where the model was made to answer `DELETE FROM items`:

```json
{
  "outcome": "rejected",
  "sql": "DELETE FROM items",
  "rows": null,
  "rejection": {"reason": "not_a_query", "detail": "Delete statement; only queries are allowed"},
  "failure": null,
  "stop": {"reason": "unsafe", "detail": null},
  "...": "..."
}
```

### The model chain in `route`

The server tries models in the order its configuration sets. `route` explains each move:

- **`action`:**
  - `started`: where a retry began.
  - `skipped`: the model was not tried.
  - `retried`: the same model was asked again after a timeout or server error.
  - `left`: the request moved off the model.
  - `escalated`: the model used its attempts, and the request moved on with its last SQL and what went wrong.
- **`reason`:**
  - `retry`
  - `cool_down`: the model was rate limited recently.
  - `rate_limited`
  - `unavailable`
  - `error`
  - `attempt_limit`
  - `repeated`

An empty `route` means the first model answered without help.

### Values in rows

| PostgreSQL type | JSON |
|---|---|
| integers, floats, `boolean`, text | as they are |
| a float `NaN`, `Infinity` or `-Infinity` | that word as a string, since JSON has no such numbers |
| `numeric` | a string, to keep every digit (`"19.99"`) |
| `date`, `time`, `timestamp`, `timestamptz` | ISO 8601 strings |
| `bytea` | PostgreSQL's hex text (`"\\x0102"`) |
| `NULL` | `null` |
| anything else | its text form |

## POST /v1/retry

Use this when an answer looks wrong. Send back the answer's `retry_token`:

```sh
curl -s http://127.0.0.1:8000/v1/retry \
  -H 'content-type: application/json' \
  -d '{"token": "<retry_token from the answer>"}'
```

| Field | Type | Required | Limits |
|---|---|---|---|
| `token` | string | yes | 1 to 32,000 characters |
| `review` | boolean | no | As in `/v1/ask`. It is not part of the token, so it is chosen again with each retry. No other field is allowed |

**What happens** ([ADR 0029](adr/0029-user-retry-with-a-signed-token.md)):
- The same question, with the same hint, is asked of the same source again.
- It goes to the model after the one that answered. If that model was the last in the chain, the same model is asked again. If it is no longer in the chain, the request starts from the first model.
- The response has the same shape as `/v1/ask`. `retry_of` holds the earlier `request_id`, and `route` starts with a `started` move.
- The response has its own `retry_token`, so you can retry again. Each retry is a new request, with its own model calls and cost.

A real retry from the test suite, abridged, after the model `local` had answered:

```json
{
  "outcome": "rows",
  "model": "second",
  "route": [{"model": "second", "action": "started", "reason": "retry", "detail": "after local"}],
  "retry_of": "19b68ef8-b538-4d85-8304-8546cf1b81f3",
  "...": "..."
}
```

**About the token:**
- **The token is signed, not encrypted.** Anyone who holds it can read the question and the source name inside it. Treat it like the question itself.
- **The client cannot change the question or choose the model.** The server rejects a token that was changed in any way.
- **It works only on the server that issued it.** Tokens are signed with `SQLWARDEN_RETRY_KEY`. If that variable is not set, the server makes a random key at startup and logs a warning, and tokens stop working when it restarts. The Compose deployment sets it from `deploy/.env`.
- **It expires 24 hours after it was issued.** An expired, changed or foreign token gets 400. Ask the question again with `/v1/ask`.

## Streams

`POST /v1/ask/stream` and `POST /v1/retry/stream` take the same requests as `/v1/ask` and `/v1/retry` and give the same answer. While the agent works, they also report each stage, so a client can show progress ([ADR 0030](adr/0030-streamed-progress-from-the-audit-log.md)).

```sh
curl -sN http://127.0.0.1:8000/v1/ask/stream \
  -H 'content-type: application/json' \
  -d '{"source": "bookshop", "question": "Which author has sold the most books?"}'
```

The response is `application/x-ndjson`: one JSON object per line, sent as it happens. Every line has a `type`:

| `type` | When | Content |
|---|---|---|
| `step` | after each stage, any number of times | the fields below |
| `answer` | last line | `answer`: the same object `/v1/ask` returns |
| `error` | last line, instead of `answer` | `status` and `detail`, as in [Errors](#errors) |

**Read the last line, not only the HTTP status.** The status is sent before the work is done. A request refused at the start still gets 400, 404, 409 or 422. A failure after that comes as an `error` line in a 200 response. If the stream ends with neither `answer` nor `error`, the server stopped before finishing.

**Fields of a `step`.** Each step is a record that was just written to the audit log. A step never contains result rows. Fields that do not apply are `null`.

| Field | Meaning |
|---|---|
| `stage`, `decision` | What happened (next table) |
| `next` | What the agent does now: `link` (pick tables), `generate` (write SQL), `check`, `run`, `review` or `answer`. `null` after a refused or failed query: the agent either lets the model try again or stops |
| `attempt` | The number of the query attempt, from 1 |
| `purpose`, `model` | For a model call: `link`, `generate`, `repair` or `review`, and the model's ID |
| `reason`, `detail` | Why, for example the rejection reason or the database's error |
| `sql` | The SQL that was judged or run |
| `row_count`, `duration_ms` | How many rows, how long |

| `stage` | `decision` |
|---|---|
| `request` | `recorded` |
| `model` | `ok`, `rate_limited`, `unavailable`, `error` |
| `link` | `linked`, `fallback` (the model sees every allowed table) |
| `allowlist` | `accepted`, `rejected` |
| `cost` | `rejected` (over the cost limit, did not run) |
| `execute` | `succeeded`, `failed` |
| `route` | `filtered` (the data policy ruled out some models), or a move from [the table above](#the-model-chain-in-route) |
| `review` | `accept`, `reject`, `not_reviewed`, or `kept_first` (the first answer is returned: its rewrite failed or repeated it). `reason` holds the reviewer's reason; `detail` says whether it saw rows |

## Errors

An HTTP error means the request could not be answered at all. A rejected or failed query is still an answer: it gets 200 and its `outcome`.

| Status | When | What to do |
|---|---|---|
| 400 | The retry token is changed, foreign, malformed or expired; or `review` is `true` and no reviewer model is configured | Ask again with `/v1/ask`; or leave `review` out |
| 404 | No source has that name | Check `/v1/sources` |
| 409 | The safety check refused the source, or its semantic files no longer match the database, or no model in the chain may receive the source | The detail says which. The server's operator fixes the role or reruns `init`, then restarts the server |
| 422 | The body is not valid: a missing or overlong field, or a field that is not allowed | Send only the documented fields |
| 502 | No model was left, and at least one failed with an error, such as a missing API key or a reply it could not use | The detail lists each model's reason: `no model left for this request (…)` |
| 503 | The audit database or the source database is unavailable, or every model was rate limited, cooling down or down | Try again later. Nothing runs without the audit log |

Errors use FastAPI's format: `detail` is a string, or a list for 422. Real bodies from the test suite:

```json
{"detail": "unknown data source 'nope'"}
```

```json
{"detail": "data source refused by the safety check: owns_objects: the role owns schema sqlwarden_test, ...; write_privileges: ...; create_privileges: the role may create objects in schema sqlwarden_test"}
```

```json
{"detail": [{"type": "extra_forbidden", "loc": ["body", "model"], "msg": "Extra inputs are not permitted", "input": "x"}]}
```

```json
{"detail": "retry token not recognised: it was changed, or signed by another server or before the server restarted"}
```

## A small client

This client uses only Python's standard library. It asks a question, prints the result, and retries once if the query did not return rows:

```python
import json
import urllib.request

BASE = "http://127.0.0.1:8000"


def post(path: str, body: dict) -> dict:
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=330) as response:
        return json.load(response)


answer = post("/v1/ask", {"source": "bookshop", "question": "How many orders were cancelled?"})
if answer["outcome"] != "rows":
    answer = post("/v1/retry", {"token": answer["retry_token"]})

print(answer["model"], answer["outcome"])
print(answer["sql"])
for row in answer["rows"] or []:
    print(row)
```

`urlopen` raises `urllib.error.HTTPError` for the statuses in [Errors](#errors). Its body holds the `detail`.

## The command line does the same

Every endpoint has a command line equivalent that does not need the server:

| API | Command line |
|---|---|
| `GET /v1/sources` | `sqlwarden doctor` |
| `POST /v1/ask` | `sqlwarden ask <source> "<question>" [--evidence "<hint>"] [--review \| --no-review]` |
| `POST /v1/retry` | `sqlwarden retry <token> [--review \| --no-review]`. The command line needs `SQLWARDEN_RETRY_KEY`, the key that signed the token |
