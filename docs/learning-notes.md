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
