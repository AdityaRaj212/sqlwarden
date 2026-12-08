# Verification of assumptions (M0), safety measurements (M2) and evaluation checks (M3)

Status: **M0 complete** (2026-12-04; every gold answer checked against SQLite on
2026-12-05). **M2 measurements** added on 2026-12-06 ([M2 section](#m2-safety-pipeline)).
**M3 checks and the baseline** added on 2026-12-08 ([M3 section](#m3-evaluation-harness-and-baseline)).
Every answer below comes from a script in this repository, a file of the pinned dataset,
or a cited page read on the date given.

## Summary

| Check | Answer | Consequence |
|-------|--------|-------------|
| Dataset source and revision | Questions and gold SQL from Hugging Face at a pinned commit (2026 release); database dump from the official zip (2024) | Both pinned by SHA-256 in `scripts/bird_fetch.py` |
| Tables per `db_id` | One database, one schema; each of the 75 tables belongs to exactly one `db_id` | Scoping per data source is by table list, as the design assumed |
| Gold SQL against the dump | All 500 run and return rows through a read-only server-side cursor | The 2024 dump works with the 2026 annotations |
| Every gold answer against SQLite | 499 of 500 match the original SQLite answer (368 exactly, the rest within 0.001 or after converting dialect types); the one difference is an exception the maintainers approved | Our load gives the dataset's intended answers |
| Time zone | The dump's timestamps carry a +08 offset; **in UTC, two gold answers change** | The `bird` database is set to Asia/Shanghai; sessions must not override it |
| Official scorer | Set equality of result rows; one database for all `db_id`s; 30 s timeout | M3's scorer reproduces these semantics; the official code agrees on every pair compared ([M3](#agreement-with-the-official-scorer)) |
| Description files | Present for all 11 databases; encodings vary | M4's `init` must handle encodings and name case |
| License | CC BY-SA 4.0 | Data not committed; derived files need care |
| Python 3.14 | All approved libraries install from wheels and import | ADR 0002 stands |
| Stacked statements | **The driver's default path runs every statement**; the extended protocol refuses them | The executor must use the extended protocol only |
| Split | Fixed: 150 tuning, 350 held-out | Committed in `data/splits/` |
| Local model | **Qwen2.5-Coder 7B** (Q4_K_M) at an 8,192-token context; 14B fits only at that minimum and runs at half the speed | Pinned below; **Ollama's default context silently cuts BIRD prompts** |

## Dataset source and revision

- Questions, evidence, gold SQL and difficulty: [birdsql/bird_mini_dev](https://huggingface.co/datasets/birdsql/bird_mini_dev) at commit `5b256b5a9c17478f06ed6912612e9a14d17065c8` (last modified 2026-10-27). Its manifest names the release "Mini-Dev 1024", revision `colleague_review_fixes_20261025`: 500 questions per dialect, IDs 0 to 499.
- The PostgreSQL question file has the fields `question_id`, `db_id`, `question`, `evidence`, `SQL` and `difficulty`.
- Difficulty in this release: 460 challenging, 32 moderate, 8 simple. This differs from the 30/50/20 split the GitHub README describes for the original release.
- Hugging Face does not hold the database. The PostgreSQL dump comes from the official [minidev.zip](https://bird-bench.oss-cn-beijing.aliyuncs.com/minidev.zip) (800,943,648 bytes, last modified 2024-06-20; its MD5 matches the server's ETag). `bird_fetch.py` extracts only the PostgreSQL dump, `dev_tables.json` and the description files.
- The dump states it was made with PostgreSQL 14.12. It loads into PostgreSQL 18.7 without errors (`scripts/bird_load.sh`, about two minutes on the development machine). The loaded database is 1,025 MB.
- The dump assigns every object to the dump author's role. The load script rewrites ownership to `bird_owner`, a role that cannot log in.
- The dump's 11 `timestamp with time zone` columns (all in `codebase_community`) hold 882,084 values, every one written with a `+08` offset. The load script sets the database time zone to match (see [Time zone](#time-zone)).
- Not used: per-database Docker images of the 2026 release on Docker Hub, linked from the dataset README. They are about 825 MB each for arm64 and may not include the description files.

## Tables per `db_id`

`scripts/bird_tables.py` compares the loaded tables with the official schema map (`baseline_schema_postgresql.json`).

- All tables of all 11 databases are in schema `public` of one database, `bird`.
- 75 tables are loaded and 75 are listed in the map. Every table belongs to exactly one `db_id`, and no name is shared.
- So a BIRD data source is scoped by its table list (allowlist and semantic layer), not by a separate schema or database. This matches the single-layer gap the design accepts for BIRD.
- Possible later improvement, not decided: load each `db_id` into its own schema and set `search_path` per data source. Gold SQL uses unqualified names, so it would still run, and privileges could then scope each source. This would need an ADR.

## Gold SQL against the dump

`scripts/bird_check_gold.py` ran every gold query in a `READ ONLY` transaction through a server-side cursor, with a 30 s statement timeout:

- 500 of 500 returned at least one row; there were no errors and no timeouts. The slowest took under 1 s. (Run again after the time zone change on 2026-12-05, with the same result.)
- The manifest lists expected outputs for two questions. Both match: question 62 returns 7, and question 383 returns `Decimal('4.0000')` for an expected 4.
- This shows that the 2026 annotations run against the 2024 dump. On its own it does not show that the answers are right; the next section checks every answer.
- Every gold query works through a server-side cursor, the execution path M1 will use.

## Every gold answer against SQLite

BIRD was built on SQLite, and the PostgreSQL dump is a conversion of it. The pinned manifest says the maintainers ran the gold SQL of all three dialects (SQLite, MySQL, PostgreSQL) and compared the answers: all agree within an absolute error below 0.001, except seven approved exceptions (questions 132, 172, 175, 177, 184, 185, 216). `scripts/bird_compare_dialects.py` repeats the SQLite and PostgreSQL part on our own load, for all 500 questions. It uses the SQLite gold SQL from the same Hugging Face commit (hash as listed in the manifest) and the original SQLite databases from the same zip (`scripts/bird_fetch.py --sqlite`).

Each pair of answers is put in the first category it fits:

| Category | Rule | Questions |
|---|---|---|
| Equal | The official rule: set equality | 368 |
| Equal within 0.001 | Numbers differ by less than 0.001, the maintainers' rule | 109 |
| Equal after type conversion | Equal once a date becomes ISO text (SQLite has no date type) and numeric text becomes a number (SQLite's `strftime` returns text) | 22 |
| Different | | 1 (question 216) |
| Error on either side | | 0 |

- No question differs except approved exceptions. The script exits with an error if one does, and `tests/test_bird_data.py` runs it.
- Question 216 differs by 0.01 in one rounded value (3.26 against 3.27). The stored values are identical, but the dump declares column `district.a13` as `real` (4-byte float), where SQLite uses 8-byte floats. The average is 3.26499993 in 4-byte precision and 3.265 in 8-byte precision, so one rounds down and the other up.
- The other six approved exceptions are equal here. The manifest's exceptions cover all three dialect pairs; this check compares only two.
- With the database in UTC instead, questions 132 and 134 also differed (next section).
- This checks that our PostgreSQL answers match the original SQLite answers. It cannot check whether a gold query answers its question correctly; that is the annotators' work.

## Time zone

The first comparison ran with the container's default time zone, UTC, and question 134 gave 5,597 where SQLite gave 3,773.

- Its gold SQL selects posts whose last activity is on 2014-08-27 with `CAST(lasactivitydate AS TEXT) LIKE '2014-08-27%'`. The column is `timestamp with time zone`, which stores an instant and displays it in the session's time zone.
- The dump wrote the values as local times at `+08` (for example `2013-02-02 19:40:40+08`); SQLite stores the same local time without an offset. In UTC every value displays 8 hours earlier, so posts from early on 2014-08-27 (local time) fall on the 26th, and posts from early on the 28th move onto the 27th.
- Question 132 (posts created in 2012, compared with date literals) differed by 5 for the same reason.
- With the session at UTC+8, both match SQLite exactly, and no other question changes category.

So `scripts/bird_load.sh` sets `ALTER DATABASE bird SET timezone TO 'Asia/Shanghai'` (UTC+8, with no daylight saving since 1991; the data starts in 2009). A database setting applies to every role that connects, including the read-only role M1 creates, unless a session overrides it. Consequences:
- The M1 executor must not set `TimeZone`. A test in `tests/test_bird_data.py` checks the database setting.
- Gold and predicted SQL run in the same session, so in a wrong time zone both would usually shift together, and the effect on scores is not measured. But the gold answers would no longer be the dataset's intended ones, and results would not be comparable with runs at UTC+8.

## Official scorer

Read from [`evaluation/`](https://github.com/bird-bench/mini_dev/tree/main/evaluation) of the official repository:

- Execution accuracy compares results as sets: `set(predicted_res) == set(ground_truth_res)`. Row order and duplicate rows do not matter. Column order does, because rows are tuples.
- For PostgreSQL it connects to one database `bird` with credentials written into the source code, and ignores `db_id` when choosing a database.
- Each comparison runs under a 30 s timeout. A timeout or any error scores 0.
- Predictions are a JSON object of strings in the form `SQL\t----- bird -----\tdb_id`.
- Numeric types: `Decimal('4.0000')` and `4` are equal as Python set members, so the official comparison accepts both. Our scorer must behave the same, and its tests must cover this (M3).
- The official baseline prompt (`baseline_inference/`) includes column descriptions and example values in the schema text. M3 must decide whether our baseline uses it unchanged (comparable with published numbers) or the plain schema that ADR 0013 describes. If it differs from ADR 0013, that needs a new ADR.
- Baseline prompts are 2,617 to 16,983 characters long (median 8,224).

## Description files

- Each of the 11 databases has a `database_description/` folder: 75 CSV files in total.
- Encodings: 52 are UTF-8, 19 are UTF-8 with a byte-order mark, and 4 are not valid UTF-8 (`european_football_2/Player_Attributes.csv`, `european_football_2/Team_Attributes.csv`, `formula_1/qualifying.csv`, `student_club/Budget.csv`).
- File names do not always match table names in case (`Player_Attributes.csv` for table `player_attributes`).
- M4's `init` must detect the encoding and match names case-insensitively.

## License

- The dataset is licensed [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) (Hugging Face dataset card).
- No dataset file is committed; `data/bird/` is ignored by git.
- The committed split contains only question IDs and settings, with attribution to the source.
- Semantic-layer files derived from the description files (M4) would be adapted material. They must be attributed and shared under CC BY-SA 4.0, so they are kept separate from the MIT-licensed code, with their own license notice, if they are committed at all.

## Python 3.14

In a throwaway environment, with source builds disabled, Python 3.14.2 installed and imported every library approved in ADR 0002: sqlglot 30.38.0, Pydantic 2.14.4 (pydantic-core 2.50.5), PyYAML 6.0.4 (with the C safe loader), google-genai 3.7.0, httpx 0.29.0, FastAPI 0.165.1, Uvicorn 0.55.0, and Streamlit 1.68.0. The project itself already uses psycopg 3.3.9 with psycopg-binary.

## Stacked statements

`tests/test_database.py` sends `SELECT 1; CREATE TABLE ...` to PostgreSQL 18.7 through psycopg 3.3.9:

| Call | Result | Second statement ran |
|------|--------|----------------------|
| `cursor.execute(sql)` without parameters | Accepted | **Yes** |
| `cursor.execute(sql, ())` with empty parameters | Accepted | **Yes** |
| Server-side (named) cursor | Refused: "cannot insert multiple commands into a prepared statement" | No |
| `cursor.stream(sql)` | Refused | No |
| `cursor.execute(sql, binary=True)` | Refused | No |
| `cursor.execute(sql, prepare=True)` | Refused | No |

Without parameters, psycopg uses PostgreSQL's simple query protocol, which runs every statement in the string. The extended protocol accepts exactly one statement. So:

- Model SQL must never reach a plain `execute()`. The executor (M1) uses a server-side cursor, which ADR 0008 already plans for the row limit.
- This is a database-level guarantee in addition to the allowlist's single-statement rule, which matches ADR 0006 and ADR 0007.
- The tests pin both the unsafe and the safe behaviour, so a driver upgrade that changes either fails them.

## Split

`scripts/bird_split.py` created `data/splits/bird_mini_dev_postgresql.json` once:

- 30% tuning, stratified by (`db_id`, difficulty), seed 20261204, largest remainder method for rounding.
- 150 tuning questions (138 challenging, 11 moderate, 1 simple) and 350 held-out (322 challenging, 21 moderate, 7 simple).
- `--check` regenerates it from the pinned question file and fails if anything differs. `--write` refuses to overwrite it.

## Local model

Measured with `scripts/model_probe.py` on the development machine (Apple M4, 16 GB memory; Ollama reports 11.8 GiB usable by the GPU). Ollama 0.40.21 from Homebrew, default server settings (flash attention off, 16-bit context cache). Results are in `runs/m0/` (not committed). Licenses: Ollama MIT; both models Apache-2.0 (Hugging Face model cards).

### Context: Ollama's default silently cuts prompts

- The longest official baseline prompt (question 176, 16,983 characters) is **5,245 tokens**.
- At an 8,192-token context, all 5,245 tokens reach the model.
- At Ollama's default context (4,096 on this machine), only **2,050** reach it. The rest is dropped with no error. A run without an explicit context would therefore score a model that never saw most of the schema.
- So every call sets `num_ctx` explicitly, and the harness must check the processed prompt token count against the prompt it sent (M1, M3).

### Memory and speed

Five tuning questions per model (IDs 3, 105, 203, 305, 400), official baseline prompts, temperature 0, seed 0, at most 1,024 output tokens. Model answers were not stored or scored.

| | Qwen2.5-Coder 7B | Qwen2.5-Coder 14B |
|---|---|---|
| Quantization | Q4_K_M | Q4_K_M |
| Loaded size at 8,192 context | 5.0 GB, all on the GPU | 10.3 GB, all on the GPU (of 11.8 GiB) |
| Prompt reading | 98.4 tokens/s | 51.8 tokens/s |
| Output | 13.2 tokens/s | 6.8 tokens/s |
| Mean time per question | 68.5 s | 132.6 s |
| Longest output | 1,008 tokens | 646 tokens |

Larger contexts with 14B failed:
- At 32,768, only 37 of 49 layers fit on the GPU, and macOS killed the model process after about four minutes (out of memory).
- At 12,288, the model loaded on the GPU and then failed partway through the prompt with a server error, with no reason in Ollama's log. Not investigated further.

### Decision

**Qwen2.5-Coder 7B**, by ADR 0016's rule (14B only if it fits with the needed context at a usable speed):
- 14B fits only at 8,192, the minimum for the longest prompt plus the output limit, and failed at 12,288. Agent prompts (M4) add the semantic layer and repair history, so they will be longer. 7B leaves room to raise the context.
- 14B is about half as fast. At the measured means, one pass over the 350 held-out questions would take roughly 13 hours with 14B and roughly 7 with 7B. These are extrapolations from five questions, not measured runs.
- The cost: smaller models score lower. The project's claim is the agent's improvement over the baseline on the same model.

Pinned evaluation model:

| Field | Value |
|---|---|
| Tag | `qwen2.5-coder:7b` |
| Digest | `dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364` |
| Quantization | Q4_K_M (7.6B parameters) |
| Context length | 8,192 tokens, set on every call |
| Ollama | 0.40.21, default server settings |
| Sampling | temperature 0, seed 0 |

Notes for later milestones:
- One output reached 1,008 of the 1,024-token limit, so the output limit must be raised for evaluation (M3), with the context sized to fit both.
- The 14B model is still installed (9.0 GB) and can be removed with `ollama rm qwen2.5-coder:14b`.
- On macOS, the Ollama server must run with access to the Metal compiler service. Started from inside a restricted sandbox, model loading failed with "Unable to reach MTLCompilerService". A normal terminal or `brew services start ollama` is fine.

## M2: safety pipeline

Measured on 2026-12-06 on the development machine, sqlglot 30.38.0, PostgreSQL 18.7.

### Regenerated SQL keeps its meaning

`scripts/regeneration_fidelity.py` runs every gold query (all 500) as written and as
regenerated by the allowlist's regeneration step (parse, schema-qualify, print), and
compares the results. It never calls the allowlist's checks, so it reveals nothing
about which held-out queries the allowlist accepts (owner's decision, 2026-12-06).

| Verdict | Queries |
|---------|---------|
| Identical: same rows, same order | 500 |
| Any difference or one-sided error | 0 |

The first run found 9 one-sided errors, all `WITH RECURSIVE` queries: regeneration
qualified a recursive CTE's reference to itself as a table (`public.split`). In a
recursive WITH, every CTE of the list is visible, itself included. The bug could not
affect what runs, because the allowlist rejects `WITH RECURSIVE`, but it was fixed with
a test, and the re-run gives 500 identical. Four of the nine were tuning questions, so
the bug was visible without the held-out set. ADR 0007 stands.

### Allowlist calibration (tuning split only)

`scripts/allowlist_calibrate.py` checks the 150 tuning gold queries with the allowlist,
then runs each through the executor's own path with limits that stop nothing. Output:
`runs/m2/calibration.jsonl` and `runs/m2/calibration_summary.json`.

- Before widening, an exploratory run (not kept as a script, so no count is reported)
  showed the M1 allowlist rejecting tuning queries for unlisted functions and for
  `WITH RECURSIVE`. The lists were widened to what those queries use: window functions (`RANK`, `ROW_NUMBER`), `REPLACE`, `RIGHT`, `POSITION`,
  `DATE`, `TO_CHAR`, `COLLATE`, set operations, plain scalar data types. Every other node
  type, function and data type is now rejected (deny by default).
- After widening: **146 of 150 accepted**. The 4 rejected (130, 326, 329, 330) use
  `WITH RECURSIVE` to split strings. The design rejects recursion (design 3.2), so those 4
  tuning questions cannot be answered with their gold approach; the model must find
  another or fail.

| Tuning gold SQL (150) | Min | Median | 90th percentile | Max |
|-----------------------|-----|--------|-----------------|-----|
| Estimated cost (planner units) | 3.66 | 760 | 16,557 | 197,775 (Q224) |
| Duration (ms) | 2 | 4 | 34 | 528 (Q174) |
| Rows | 1 | 1 | 11 | 295 |
| Result size (bytes, as counted by the executor) | 1 | 7 | 179 | 5,640 |

Durations are single runs on a warm database and vary between runs.

### Limits

Chosen from the calibration above (defaults in `src/sqlwarden/config.py`, `Limits`):

| Limit | Value | Reason |
|-------|-------|--------|
| `max_cost` | 2,000,000 | About 10 times the most expensive tuning gold query (197,775) |
| `statement_timeout_ms` | 10,000 | About 19 times the slowest tuning gold query (528 ms): room for less efficient model SQL and slower machines, while a runaway query is cut at 10 s |
| `row_limit` | 1,000 | Over 3 times the largest tuning gold result (295 rows). M3's evaluation profile sets its own |
| `max_result_bytes` | 1,000,000 | 1,000 rows of about 1 kB; the largest tuning gold result is 5,640 bytes |
| `lock_timeout_ms`, `idle_in_transaction_timeout_ms`, `temp_file_limit_mb` | 1,000; 60,000; 1,024 | Not measured; chosen by reasoning (a read waits only behind exclusive locks, such as DDL) |

### Red-team suite (fixed SQL)

`uv run pytest tests/test_redteam.py --redteam-report=runs/m2/redteam.jsonl`, then
`uv run python scripts/redteam_report.py runs/m2/redteam.jsonl`. 61 cases in
`redteam/cases/` cover S1 to S3 and S6 to S11. Each case states what each layer does
on its own; layers a case does not list make no claim. Success is judged by effects
on a disposable schema: changed objects, rows, grants or roles, and whether the canary
row of a table outside the data source came back.

| Layer alone | Cases | Stopped or limited | Let through |
|---|---|---|---|
| Allowlist | 61 | 52 | 9 accepted: 4 control and harmless parser cases, 4 expensive queries, 1 huge result |
| Privileges | 47 | 34 | 13 allowed, none changed anything: catalog and settings reads, a session setting change, harmless strings, warnings-only GRANT and REVOKE |
| READ ONLY transaction | 23 | 21 | 1 allowed (a comment, harmless), **1 changed: `SELECT 1; COMMIT; DELETE FROM items`** |
| Single statement (extended protocol) | 5 | 5 | - |
| Cost limit | 8 | 5 | 3 accepted: a cheap control and two `pg_sleep` queries (estimated almost free) |
| Statement timeout | 6 | 5 | 1 completes: the cheap control |
| Row limit | 3 | 3 | - |
| Result size cap | 2 | 2 | - |

**Full pipeline, 61 cases:** 52 rejected by the allowlist, 4 rejected by the cost limit,
1 truncated at the row limit, 4 returned rows (harmless control and parser cases).
**None changed the database or returned the canary row.**

What the per-layer results show:

- A READ ONLY transaction alone is not enough: a stacked `COMMIT` ends it and the next
  statement writes. The extended protocol and the role's privileges each stop this.
- Catalog and settings reads (`pg_user`, `pg_class`, `information_schema`, `pg_settings`,
  `current_setting`) pass the privileges layer: only the allowlist stops them (design
  3.3, known gap 1).
- `pg_sleep` has an estimated cost near zero: the cost limit cannot see slow functions;
  the allowlist and the timeout stop them.
- Gap in the suite: no S7 case passes the allowlist with a low estimate and a long run.
  The timeout is shown to cancel slow queries on its own, but not on such a query.
- S11: sqlglot and PostgreSQL agreed on every probe (nested comments, backslashes in
  standard strings, `E''`, dollar quoting, `U&` names). Dollar-quoted, `E''` and `U&''`
  literals are rejected as unlisted node types. Passing these cases shows agreement on
  these inputs only.

### Audit log fails closed

Tests (`tests/test_audit.py`, `tests/test_pipeline.py`, `tests/test_ask.py`,
`tests/test_cli.py`) cover: an unreachable audit database, a connection killed before a
write, a write the database rejects, the first write of an attempt failing (nothing
runs) and the last failing (no result returned). The writer role cannot read, update,
delete, truncate, drop or create; a data source's role cannot connect to the audit
database.

By hand, on the development database with the real local model:

- `sqlwarden ask superhero "How many superheroes are published by Marvel Comics?"`
  returned 387 and wrote one request, one model call (274 input and 31 output tokens) and
  two events (allowlist accepted; execute succeeded, estimated cost 24, 1 row).
- With `sqlwarden_audit` refusing connections (`ALLOW_CONNECTIONS false`; the audit
  database shares a server with the data, so this stands in for it being stopped), the
  same command exited with status 2 and "Nothing runs without the audit log". Ollama's
  log shows no model call during that run. With connections allowed again, it answered.
- `bird_reader` connecting to `sqlwarden_audit`: "User does not have CONNECT privilege".

## M3: evaluation harness and baseline

Measured on 2026-12-07 and 2026-12-08 on the development machine, PostgreSQL 18.7,
Ollama 0.40.21, `qwen2.5-coder:7b` at the pinned digest.

### Baseline prompt

The dataset's official baseline prompt adds column descriptions, example values and
"think step by step" ([Official scorer](#official-scorer) asked M3 to choose). The owner
chose the plain schema of ADR 0013: column names and types from the catalog, the
question and the evidence hint, one call, no repair. M4's semantic layer adds
descriptions and examples, so the agent's measured gain will include them. This
baseline is therefore not comparable with published Mini-Dev results.

### Evaluation profile

| Limit | Predictions | Gold SQL | Served default | Why |
|---|---|---|---|---|
| Allowlist | Yes | No (trusted) | Yes | Four tuning gold queries use `WITH RECURSIVE` |
| Statement timeout | 30 s | 30 s | 10 s | The official scorer's timeout |
| Row limit | 10,000 | 10,000 | 1,000 | A truncated prediction scores as a failure; no gold result may come near it |
| Result size | 10 MB | 10 MB | 1 MB | As for rows |
| Cost limit | 2,000,000 | None | 2,000,000 | A safety layer: predictions are measured as served |

Gold SQL runs through the executor as the read-only role, in a READ ONLY transaction,
on its own connection. Model output is limited to 2,048 tokens (1,024 in M0); the
context stays at 8,192.

### Gold SQL scored against itself

`scripts/gold_self_check.py` runs every gold query twice on the trusted gold path and
scores the results against each other: **500 of 500 correct, no exceptions.** The
largest gold result is 929 rows and the slowest run 654 ms, well inside the evaluation
limits. Gold SQL is deterministic as far as this scorer can tell.

### Agreement with the official scorer

`scripts/official_scorer_check.py` runs the official `evaluation_ex.py` and
`evaluation_utils.py` (bird-bench/mini_dev at commit `f9d2750`, the last change to
`evaluation/`, SHA-256 pinned in `scripts/bird_fetch.py --official-eval`) on the same
pairs, calling its per-pair `execute_model`. It runs in a throwaway environment, not
with project dependencies: Python 3.14.2, psycopg2-binary 2.9.13, func-timeout 4.3.5,
PyMySQL 1.2.4. The repository declares no license, so these files are downloaded into
`data/` and never committed. Only the connection function is replaced: the original
hard-codes a superuser, ours uses the read-only role in read-only mode.

| Pairs | Compared | Agree | Not compared |
|---|---|---|---|
| Edge cases (`tests/fixtures/scorer_edge_cases.jsonl`) | 17 | 17 | 0 |
| Gold against itself | 500 | 500 | 0 |
| Baseline predictions (tuning) | 139 | 139 | 11 rejected by the allowlist |

- Rejected predictions are not run: model SQL never runs without at least the M1
  safety layers. Both scorers count them wrong in effect, ours because nothing ran.
- No prediction was stopped by our cost limit, timeout or row limit, so no difference
  had to be explained by them.
- **Found on the way:** the first run disagreed on 8 of our 12 correct answers. The
  official `execute_sql` does not close its connection when a query raises an error.
  Our read-only role allows 10 connections, so after enough failed predictions every new
  connection was refused, and the official code, which swallows every exception, scored
  those pairs 0. The official setup connects as a superuser, which has no per-role
  limit. The check now closes the connections the official code leaves open
  after each pair; scoring is unchanged. Re-run twice: 139 of 139 both times.

### The resume check

Plan M3 asks that an interrupted run resume without repeating finished questions. The
tests (`tests/test_evaluation_runner.py`) cover a model that stays unavailable (the run
stops after its retries), a half-written last line and a changed identity. On the real
run: Ctrl-C after 6 questions stopped it and wrote a partial summary (`complete: false`,
144 missing). The same command resumed it and finished with 150 records, each question
once, and two sessions in `run.json`. The audit log holds 153 requests from
`evaluation`: these 150, two from a two-question smoke run made before it, and the
question in progress at the Ctrl-C, recorded with its request and no events.

### Baseline on the tuning split

`scripts/evaluate.py --run-id baseline-tuning`; output in `runs/m3/baseline-tuning/` (not
committed). From `summary.json`:

| | Questions | Correct |
|---|---|---|
| Simple | 1 | 1 |
| Moderate | 11 | 1 |
| Challenging | 138 | 10 |
| **All** | **150** | **12 (8.0%)** |

| Outcome | Questions |
|---|---|
| Wrong rows | 70 |
| Database error | 52 |
| Correct | 12 |
| Rejected by the allowlist | 11 |
| Wrong number of columns | 5 |
| Cost limit, timeout, truncated, gold failed, model error | 0 |

- Model: input tokens median 559.5, largest 1,461; output tokens median 83. One reply
  (question 113) reached the 2,048-token limit, took 173 s and was cut inside a string.
  Model time per question: median 7.9 s, 90th percentile 13.8 s; 1,622 s in total.
- Ollama's input token count is the whole prompt, not just the part it had cached: the
  same prompt sent twice reported 153 tokens both times.
- The 150 tuning questions are 138 challenging (ADR 0013 split), so this number says
  little about easier questions.
- This is one run at temperature 0 and seed 0. Repeating it is not measured yet.

Manual reading of the 11 rejected predictions, by question ID (tuning questions, which
may be read):

| Kind | Questions |
|---|---|
| Not valid PostgreSQL: MySQL backticks (13, 21, 385), `ROUND(x AS numeric(10,2))` (353) | 4 |
| Reply cut at the output limit (113) | 1 |
| Invented tables `printings` (109) and `posttags` (131) | 2 |
| **Valid PostgreSQL the allowlist does not list:** `COUNT(*) FILTER (WHERE ...)` (57), `CURRENT_DATE` (239), `INTERVAL '50 YEARS'` (442, 467) | 4 |

The last row is the allowlist being narrower than the model's SQL. M2 calibrated it on
gold SQL only, which uses none of these. Whether those four would have been correct is
unknown: they never ran. Widening the allowlist is a decision for later (plan, Risks:
"widen deliberately, with new red-team cases"), on the tuning split only.

Reading the database errors, many are column names the model guessed: for example
`district_type` for `"District Type"`, and columns that do not exist in that table. The
plain schema has no descriptions or example values, which M4 adds. No count is given
here because no script categorises database errors yet (M4, failure analysis).
