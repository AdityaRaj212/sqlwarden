# Learning notes

Concepts I picked up while building sqlwarden, one milestone at a time, in my own words.

## M0: Foundations and checks

### Simple vs extended query protocol (the big one)

PostgreSQL clients can talk to the server in two ways.

- **Simple protocol**: the client sends one string and the server runs *every* statement in it. `SELECT 1; DROP TABLE users` runs both.
- **Extended protocol**: parse, bind, execute as separate steps. A parsed statement can only be *one* statement, so the server itself refuses `SELECT 1; DROP ...` with "cannot insert multiple commands into a prepared statement".

psycopg 3 picks the simple protocol when I call `execute(sql)` with no parameters, and even with an empty tuple. I proved this with a test that created a table through the "second statement". A server-side cursor, `stream()`, `binary=True` or `prepare=True` all use the extended protocol.

So the executor must never hand model SQL to a plain `execute()`. The allowlist will also reject two statements, but this means the *database* enforces it too: two independent layers, which is the whole point of defense in depth. I pinned both behaviours in tests, so if a driver upgrade changes them I find out.

### Why the tests pin the unsafe behaviour too

`test_simple_protocol_runs_every_statement` asserts that the dangerous thing *does* happen. That sounds odd, but it documents *why* the rule exists. If a future psycopg changed the default, the test would fail and I would re-check my assumptions instead of carrying a stale rule around.

### Pin everything that can move under me

- The PostgreSQL image is pinned by version *and* digest (`postgres:18.7@sha256:...`). A tag like `18` can point to a different build tomorrow; a digest cannot.
- Each dataset file has a pinned SHA-256 and the Hugging Face commit is fixed. If upstream changes a file, the fetch fails loudly instead of quietly changing my scores.
- `uv.lock` pins every Python package, including indirect ones.

The rule: anything that affects a reported number must be reproducible from the repository.

### Benchmark data can disagree with itself

The 2026 questions (Hugging Face) and the only PostgreSQL dump (2024 zip) come from different dates. I didn't assume they fit: I ran all 500 gold queries against the dump. All 500 returned rows, and the two answers the manifest publishes matched.

But "it returns rows" is not "it returns the *right* rows", and two checked answers out of 500 is a sample. So I checked every answer against an independent reference: BIRD's original SQLite databases, running the SQLite version of each gold query. 499 of 500 match; the last one is a difference the maintainers had already approved. That check found a real problem the sample missed (next note).

### Time zones: `timestamptz` stores an instant, not a wall-clock time

A `timestamp with time zone` column stores a moment in time. When I read it or cast it to text, PostgreSQL shows it in the *session's* time zone. The dump wrote its values as `2013-02-02 19:40:40+08` (the author was at UTC+8), and my container runs in UTC, so every value showed up 8 hours earlier. A gold query like `CAST(lasactivitydate AS TEXT) LIKE '2014-08-27%'` then picked a different set of posts: question 134 gave 5,597 instead of 3,773.

Nothing errored. Every query still returned rows. Only comparing against a second source showed it. The fix was one line in the load script, `ALTER DATABASE bird SET timezone TO 'Asia/Shanghai'`, which applies to every role that connects. So my executor must never override `TimeZone`, and a test checks the setting.

Lesson: a setting outside the data (time zone, collation, context length) can change answers silently. So far: collation (why I picked the Debian image), Ollama's context, and now this.

### Comparing across dialects needs care about types

SQLite has no date type, so it returns `'2013-06-07'` where PostgreSQL returns a `date`. SQLite's `strftime('%Y', ...)` returns the text `'1996'`; PostgreSQL returns a number. These are the same answer in different clothes. My comparison has explicit categories (exactly equal, within 0.001, equal after type conversion, different) so I can see how many matched in each way, instead of one lenient rule that hides how they matched.

### float4 vs float8

The one remaining difference (question 216) is 3.26 vs 3.27. The values are the same, but the dump stores that column as `real`, a 4-byte float, while SQLite uses 8-byte floats. The average of 2.31, 1.81, 5.45 and 3.49 is 3.26499993 in 4-byte precision and 3.265 in 8-byte precision, so `ROUND(..., 2)` goes different ways. Rounding near a half amplifies tiny precision differences.

### How BIRD scores (execution accuracy)

The official scorer runs my SQL and the gold SQL and compares `set(rows)`. So row order and duplicates don't matter, but column order does, because each row is a tuple. A timeout or any error counts as wrong. Python treats `Decimal('4.0000')` and `4` as equal in a set, so my scorer must behave the same way.

### A tuning/held-out split, made before looking

If I tune prompts on the same questions I report on, my numbers overstate quality (overfitting to the test set). So I fixed the split first: 30% tuning (150) and 70% held-out (350). A larger held-out set makes the final numbers less noisy.

- **Stratified** by database and difficulty, so both halves have the same mix.
- **Largest remainder method**: each group gets the floor of its 30% share, and the leftover places go to the groups with the biggest fractional parts. The total is exactly 150 and no group is off by more than one. I used integer arithmetic so floating-point rounding can't move a question.
- **Seeded**: the same file and seed always give the same split. A check command proves the committed file still matches.

### Ownership is a privilege

The dump made every table owned by the author's role. An owner can drop or change a table whatever the GRANTs say. So I gave the data to `bird_owner`, a role that can't log in. Later, sqlwarden's read-only role will only get `SELECT`, and won't own anything.

### Silent truncation: the context window

A model can only "see" `num_ctx` tokens at once. Ollama's default on my Mac was 4,096, but my longest BIRD prompt is 5,245 tokens. With the default, only 2,050 tokens reached the model, and there was no error, just a quietly worse answer. That would have made the evaluation measure "can the model answer without most of the schema".

The fix is to set the context on every call and check `prompt_eval_count` against what I sent. In general: if a layer can drop data silently, verify the count at the boundary.

### Why a bigger context costs memory (the KV cache)

For every token in the window, the model keeps a key and a value vector per layer: the KV cache. Its size grows linearly with the context. For the 14B model at 32K that was 6 GB on top of 9 GB of weights, more than my 16 GB Mac could hold, so macOS killed the process. At 8K it fit, using 10.3 GB of the 11.8 GB the GPU may use.

So "does the model fit?" is the wrong question. The right one is "does the model fit *with the context I need*?"

### Choosing 7B over 14B, by measurement

| | 7B | 14B |
|---|---|---|
| Memory at 8K | 5.0 GB | 10.3 GB (no headroom) |
| Time per question | 68.5 s | 132.6 s |

14B is smarter on paper, but it only fit at the bare minimum context and ran at half the speed. Agent prompts will be longer than the baseline's, so 14B would break exactly when I need more context. My claim is "the agent beats the baseline *on the same model*", so a smaller model still gives a fair comparison; only the absolute numbers are lower. I can defend that trade.

### Measure, don't guess

My guess before measuring was that 14B wouldn't fit on the GPU at all. Wrong: at 8K it did. The guess pointed the right way (7B), but the measurement gave the real reason (no headroom, half the speed) and a number I can quote.

### Small things worth remembering

- The container listens on `127.0.0.1:54318`: loopback only, and not 5432, where my local PostgreSQL already runs.
- I used the Debian image, not Alpine. Text sorting follows the C library's collation, so a different libc could change `ORDER BY` on text, and then which rows `LIMIT` picks, and then scores.
- Loading with `--single-transaction` and `ON_ERROR_STOP` means a failed load leaves nothing half done.
- Database tests *fail* when the container is down instead of skipping. A silently skipped safety test is worse than a red one.

## M1: First end-to-end question

### The path of one question

Question → schema of the source's tables (read with its own role) → prompt → model → SQL pulled out of the reply → allowlist → regenerated SQL → executor → rows. Every arrow after "model" treats the SQL as hostile. The prompt doesn't try to stop prompt injection; the layers after it do.

### Test the assumption before building on it (again)

The plan said: reach the local model through the OpenAI-compatible adapter. Before writing it, I sent the longest BIRD prompt through that endpoint: 2,050 of 5,245 tokens arrived, no error, and the endpoint ignored every way of setting the context. Ollama's own API sets the context per call, and with `truncate: false` an oversized prompt becomes an HTTP 400 instead of a cut. The design assumption was wrong, so I stopped and wrote ADR 0017 instead of quietly switching. A test that runs on request checks the behaviour against the real Ollama, so an upgrade can't change it under me.

### "Fail loudly" beats "work quietly worse"

A prompt that is too long now raises a configuration error. That's annoying, but it's honest: an evaluation can't silently score a model that saw half the schema. Same idea as the time zone and the context window in M0.

### The read-only role: SQL generated, not run

`roles.py` *produces* the role SQL; an administrator runs it. sqlwarden never needs admin credentials. Every statement is idempotent (`IF NOT EXISTS`, `ALTER ROLE`, `GRANT`), so running it again repairs a role that drifted. The role: login only, not superuser, `SELECT` on listed tables only, read-only by default, timeouts and `temp_file_limit` on the role itself. `temp_file_limit` can only be set by a superuser, so it can't be undone by a session, which is exactly why it lives on the role.

### Defense in depth, proven layer by layer

The tests send writes to the executor *directly*, without the allowlist, and they fail. Then they open a session as the role, switch off read-only mode, and try again: `permission denied`. So each database layer holds on its own, not only together. For the BIRD sources, all sharing one role, the allowlist is the only thing stopping a question from reading another database's tables. I saw it happen: the model wrote `SELECT * FROM client` for a superhero question, the role could have read it, and the allowlist refused.

### Always roll back

The executor ends every transaction with a rollback, even after a successful read. A query can change session settings with `set_config(..., false)`. After the rollback the change is gone; a test proves the timeout is back to the role default.

### Server-side cursor: two jobs

1. It uses the extended protocol, so PostgreSQL refuses a second statement (M0).
2. `fetchmany(limit + 1)` reads at most one row more than the limit. If that extra row exists, the result is truncated and flagged. The SQL is never edited to add `LIMIT`.

### The parser and the database must agree on names

My first allowlist checked "is `items` one of this source's tables?" and passed `SELECT * FROM items` along unchanged. The database said `relation "items" does not exist`: PostgreSQL resolves unqualified names through `search_path`, not through my config. If the checker and the database can disagree about what a name means, an attacker can use the gap (scenario S11). Fix: the regenerated SQL names every checked table with its schema, `public.superhero`. Now what runs is exactly what was checked.

### CTE scope is a security rule

`WITH a AS (SELECT * FROM colour), colour AS (SELECT 1) SELECT * FROM a`: inside `a`, `colour` is the *real* table, because a CTE is only visible after it's defined. My first version treated any CTE name as safe everywhere, which would have let that query read a table outside the data source. Now I walk up from each table reference and collect only the CTEs visible at that point. I wrote the failing tests first, and they did fail, proving the hole was real.

### sqlglot surprises

- `AND`, `OR` and `XOR` are function classes in sqlglot. A naive "every function must be allowed" rule rejects every `WHERE a AND b`.
- `CASE WHEN ...` contains `If` nodes; `NOW()` becomes `CurrentTimestamp`; unknown functions are `Anonymous`.
- A write can hide inside a query: `WITH x AS (DELETE ... RETURNING *) SELECT ...` parses as a `Select` at the top. Only walking the whole tree finds the `Delete`.
- Unquoted names fold to lower case (as in PostgreSQL), so `SUPERHERO` and `superhero` match but `"Superhero"` doesn't.

### Small things

- Configuration has `extra="forbid"`: a typo like `row_limt` is an error, not a silently ignored key that leaves the default in place.
- YAML is loaded with `safe_load`; a test shows a `!!python/object` tag is refused.
- The executor caps error text at 300 characters: database errors can quote data, which is untrusted.
- Unit tests use a fake model and a fake HTTP transport, so they're fast and need no network.

## M2: Full safety pipeline and audit

### Deny by default, for real this time

In M1 the allowlist named the dangerous things (writes, locks) and let every other node type through. Now every node type, function and data type must be on a list, and anything else is rejected. The best argument for this is a case I didn't think of: `'pg_authid'::regclass` (a cast that looks up a name in the system catalog) doesn't parse to a `DataType` at all. It parses to an `ObjectIdentifier` node. A blocklist of "dangerous types" would have missed it. An allowlist rejects it without anyone having to know it exists.

### Calibrate on the tuning split, and only there

The lists were widened by running the 150 tuning gold queries through the allowlist and adding what legitimate queries needed: window functions, `REPLACE`, `TO_CHAR`, `COLLATE`, set operations, plain scalar types. 146 of 150 now pass. The other 4 use `WITH RECURSIVE`, which stays rejected by design: recursion can loop until the timeout, and its cost estimate is unreliable. That costs 4 tuning questions their gold approach. I accept that and report it.

### Measure the risk of your own safety measure

Running regenerated SQL instead of the model's string narrows parser tricks, but it could change what a query means. So I measured it: all 500 gold queries, as written vs regenerated. The first run found 9 failures, all recursive CTEs: my CTE-visibility code assumed no recursion, because the allowlist rejects it. Regeneration still has to be correct, though. Fixed with a test; now 500 of 500 are identical. The held-out questions were used here only for regeneration, never for allowlist verdicts. That was my decision, and the reason is that regeneration is a mechanical rewrite that should preserve every query.

### EXPLAIN: a cheap filter, not a guarantee

`EXPLAIN` (without `ANALYZE`) asks the planner for an estimated cost without running the query. Above `max_cost`, the query is rejected. Two lessons from the red-team:
- `pg_sleep(30)` has an estimated cost of almost nothing. The planner can't see how slow a function is. The timeout is the backstop, and the allowlist stops `pg_sleep` anyway.
- The `EXPLAIN` text contains the model's SQL, so it's just as dangerous as running it: it goes over the extended protocol (one statement only), and the SQL comes after the option list, so it can't sneak in `ANALYZE`.

### Rows aren't bytes

A row limit of 1,000 doesn't stop 1,000 rows of 1 MB each. The executor now fetches in batches of 100 and counts the size as it goes, stopping once it's over `max_result_bytes`. Honest limitation: the database has already built each value, so this protects my process's memory, not the server's work.

### Limits from numbers, with the rule written down

Every limit cites a measurement: `max_cost` is about 10× the most expensive tuning gold query, the timeout about 19× the slowest. Writing the rule next to the number means anyone can disagree with the rule, not just the number. Limits I couldn't measure (lock timeout, temp file limit) are labelled "chosen by reasoning", not dressed up as measured.

### The audit log fails closed

- **Separate database, insert-only role.** The application can add rows, never read, change or delete them. A data source's role can't even connect to that database.
- **Write before acting.** The event "the allowlist accepted this SQL" is written *before* the SQL goes to the database. If that write fails, nothing runs. If the final write fails, the result is withheld. No answer leaves without a record.
- **The test double lives in tests/.** The library has no "audit off" switch, so the fake in-memory audit log exists only in test code.
- **Identity columns.** The writer role inserts into tables with `GENERATED ALWAYS AS IDENTITY` keys and needs no sequence privilege; tests confirm it. It also has no `SELECT`, which is why the code never uses `INSERT ... RETURNING`.
- **Simulating "stopped".** The audit database shares a server with the data, so to test "audit down" by hand I made PostgreSQL refuse connections to that one database. To the client that's the same as it being down.

### Red-team: each layer alone

Every hostile query (61 cases) runs against each layer on its own, then the whole pipeline. It's judged by effects: a fingerprint of the test schema before and after, and a canary row that must never come back. The most interesting finding is that a READ ONLY transaction alone is beaten by `SELECT 1; COMMIT; DELETE FROM items`. The `COMMIT` ends the read-only transaction and the `DELETE` runs in a fresh one, and the suite showed the rows really disappearing. The single-statement protocol and the role's privileges each stop it. That's defense in depth in one example: each layer has a hole, but the holes don't line up.

Other things the per-layer table makes visible:
- Catalog reads (`pg_user`, `pg_class`, `information_schema`) pass the privileges layer. Only the allowlist stops them.
- A `GRANT` by a role holding no privilege on the table is an error. By a role holding the privilege without the grant option, it's only a warning, and nothing changes. My first expectation was wrong; the test caught it.

### Parser differentials: probe, don't assume

I tried the classic tricks where two SQL parsers might disagree: backslashes in strings, nested comments, `E''` strings, dollar quoting, `U&"\0069tems"` (Unicode escapes in names). sqlglot agreed with PostgreSQL on every one, and the exotic literal forms are rejected anyway as unlisted node types. That shows agreement on these inputs, not in general, which is why the database layers still matter.

### Small things

- pytest options declared in a `conftest.py` need the `--opt=value` form. With a space, pytest pre-parses the value as a test path before it has loaded the conftest.
- `sqlglot`'s base class is `Expr`; `Expression` is a subclass. Type hints on walked nodes need `Expr`.
- `ALTER DATABASE ... ALLOW_CONNECTIONS false` makes a database refuse new connections without stopping the server.
