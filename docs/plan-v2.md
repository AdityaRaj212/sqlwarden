# Version 2 build plan

Status: **approved, Phase 2** (2026-12-18), together with [design-v2.md](design-v2.md) and ADRs 0031 to 0035. M9 to M12, with M11b, are complete (2026-12-23). This was the last planned milestone of version 2.

The [rules for every milestone](plan.md#rules-for-every-milestone) of version 1 still apply. Milestone numbers continue from it.

```mermaid
flowchart LR
    m9["M9 MCP server and Bedrock models"] --> m10["M10 Business knowledge"]
    m10 --> m11["M11 Reviewer"]
    m11 --> m12["M12 Attacks, final results, release"]
```

M9 gives something to use on its own: an assistant asking sqlwarden a question. The models are chosen there too, so that M10 and M11 are measured on them.

## M9: MCP server and Bedrock models

*Done 2026-12-20. The owner connected Claude Code to `sqlwarden mcp`; it listed a database and got an answer. The model trial kept version 1's models ([ADR 0038](adr/0038-version-1s-chain-stays-the-default.md)).*

**Goal:** ask a question from an AI assistant, on the new models.

**Tasks**
1. Bedrock check: one small call per candidate through the existing adapter, and one to Titan Text Embeddings V2 with the same API key. Record the accepted parameters, the model names, the region and the embedding endpoint. If the adapter does not fit, stop and write an ADR. *Done 2026-12-18: the chat models fit; Titan was refused, so ADR 0036 moves embeddings to Gemini, and ADR 0037 adds Kimi K2.5.*
2. Move the API's request handling into `service.py`, with no change in behavior.
3. `mcp: true` per source, `sqlwarden mcp`, and the three tools ([ADR 0031](adr/0031-mcp-server-over-standard-input-and-output.md)).
4. Onboarding guide: connecting an assistant, and what it means for the rows.
5. The 40-question run of each of the three candidates. A short ADR records the new default chain, by [ADR 0037](adr/0037-kimi-k2-5-joins-the-candidates.md)'s rule. *Done 2026-12-20: the owner widened the trial to 11 Bedrock settings and a 150-question comparison, and kept version 1's chain ([ADR 0038](adr/0038-version-1s-chain-stays-the-default.md)).*

**Acceptance criteria**
- A real MCP client on the owner's machine lists a database and gets an answer.
- The API's existing tests pass unchanged after the move.
- A closed, refused and unknown database give the same error (S22).
- Extra arguments such as SQL or a model are refused or have no effect (S23).
- Only protocol messages reach standard output.
- The chain is chosen by measurement and recorded in an ADR, and its settings are in the example configuration.

**Test plan:** the package's in-process client against a fake model; a test that starts the real command and reads its output; S22 to S24 as cases.

**New dependency:** `mcp>=2.3,<3`, as the optional extra `sqlwarden[mcp]`.

**Needed from the owner:** a Bedrock API key in the environment, and an MCP client for the final check.

## M10: Business knowledge

*Done 2026-12-21. Keyword search with 5 entries won the search test, also against stronger embedding models in a second round ([ADR 0039](adr/0039-gemini-embedding-001-for-the-search-test.md)). Runs A, B and C, with a second look at B and C, showed no measurable difference ([verification](verification.md#runs-a-b-and-c)). The owner then turned knowledge on by default, found by hybrid search with `gemini-embedding-2`, falling back to keyword search ([ADR 0040](adr/0040-knowledge-on-with-hybrid-search.md)). A run of that setup on the tuning questions is the baseline for M11's run D.*

**Goal:** the model gets the definitions that matter for a question.

**Tasks**
1. Load and check `<source>.knowledge.md`; BM25 search; the `knowledge` context item; audit event; `knowledge` field in the API and MCP answers ([ADR 0032](adr/0032-business-knowledge-by-search-over-files.md)).
2. A script that writes BIRD's hints as knowledge files, shuffled and without question numbers.
3. Evaluation option for hints: handed over, none or retrieved.
4. The search test: entries returned, then keyword search against embeddings and against hybrid search.
5. Runs A, B and C on the tuning questions.

**Acceptance criteria**
- A source without a knowledge file sends exactly the same prompts as in version 1.
- The search never returns another source's entry (S20).
- The search results and the three runs are in `verification.md`, whatever they show.
- The default is set by the rule, not by preference.

**Test plan:** unit tests for parsing, ranking and the size budget; a hostile entry through the whole pipeline (S18); a private source with embeddings on a model it does not allow (S21). *S21: tested in the agent (a private source never calls a `may_train` embedding model) and in `doctor`.*

**New dependency:** none. Embeddings come from Gemini through an OpenAI-compatible call, over the HTTP client the package already uses ([ADR 0036](adr/0036-embeddings-through-an-openai-compatible-endpoint.md)).

## M11: Reviewer

**Status: done** (2026-12-22). The reviewer is built and off by default: run D made no measurable difference ([verification](verification.md#run-d)). Added afterwards on the owner's request: the reviewer chosen per question on the page, in the API and on the command line (F33, [ADR 0041](adr/0041-the-reviewer-chosen-per-question.md)).

**Goal:** catch wrong answers that look right, without spoiling right ones.

**Tasks**
1. Review prompt and verdict parsing; `review` settings and `review_rows` per source ([ADR 0033](adr/0033-reviewer-with-one-extra-round.md)).
2. The extra round in the agent loop, and the rule for which answer is returned.
3. Request limits raised to 10 calls; audit event; `review` field in the API and MCP answers.
4. README and onboarding guide: rows may now reach a model, and how to switch that off. In the same commit as the code.
5. The two reviewer candidates tried on run A's saved answers ([ADR 0038](adr/0038-version-1s-chain-stays-the-default.md)).
6. Run D on the tuning questions, if the trial allows it.

**Acceptance criteria**
- Every row of the table in design section 4 has a test.
- A private source's rows are never in a prompt unless allowed (S33), shown by searching every prompt for a known value.
- With the reviewer off, prompts and answers are exactly as before.
- Wrong answers caught and right answers spoiled are both published.

**Test plan:** a fake reviewer that accepts, rejects, returns nonsense, times out and reaches the limits (S26, S30); hostile text in a stored value (S25, S32).

**New dependency:** none.

## M11b: Store test set

**Status: done** (2026-12-22). Frozen and run; results in [verification](verification.md#m11b-store-test-set).

Added on 2026-12-22 by the owner (F34, [ADR 0042](adr/0042-a-store-test-set-of-our-own.md)).

**Goal:** a second test, on data no part of sqlwarden was developed on.

**Tasks**
1. `scripts/store_setup.py`: the generated store (9 tables, fixed seed), loaded as database `store` with the read-only role `store_reader`.
2. Semantic files from `sqlwarden init`, unedited.
3. About 100 questions with gold SQL, and a knowledge file for the business terms they use.
4. A check that every gold query runs, repeats and returns rows.
5. `evaluate.py --dataset store`, which refuses a set whose checksum is not the frozen one.
6. The owner reviews the questions; then the set is frozen.
7. Three runs: version 1's setup, version 2's default, version 2 with the reviewer.

**Acceptance criteria**
- The same seed gives the same rows, checked by a test.
- Every gold query passes the check.
- The freeze is recorded before the first run, and the published results link to their run files.

**Test plan:** the generator's determinism and shape; the freeze check; the gold check on the loaded database.

**New dependency:** none.

## M12: Attacks, final results, release

**Status: done** (2026-12-23). The audit log now hides values the reviewer quotes from rows (S33). No live attack, through the agent or MCP, changed the database or leaked a protected value. On the held-out questions, version 2's default made no measurable difference against the same setup without hints ([verification](verification.md#m12-attacks-and-final-results)).

**Goal:** evidence for what version 2 claims.

**Tasks**
1. New live attacks: through a knowledge file, through a row shown to the reviewer, and the existing attacks through MCP.
2. The full version 1 attack suites again, on the final setup.
3. The held-out runs of ADR 0035.
4. README, `verification.md` and API reference; results with their limits.
5. Set the package version to 2.0.0.

**Acceptance criteria**
- Every scenario in the requirements maps to a case with a recorded outcome.
- Published numbers link to their run files, and can be recomputed from them.
- Features that did not help are reported and off by default.

**Test plan:** the full suite; one summary reproduced from its saved records.

**New dependency:** none.

## If something goes wrong

| Risk | Sign | Response |
|------|------|----------|
| Bedrock does not work with the adapter or the account | M9 task 1 fails | Use ADR 0027's models and change ADR 0035 before any run |
| Both Bedrock models are weak | Fewer than 20 of 40 | Stop; the owner decides |
| The reviewer spoils more than it catches | The trial on saved answers | No full run; it stays off, and the result is published |
| Rate limits slow the runs | HTTP 429 | Runs resume; ask AWS for a higher limit |
| Work runs long | M11 is not finished as planned | Cut in this order: the embedding comparison, then run 3 of the held-out runs. Never the attacks |

## Stretch goals

Only after M12 is complete, and only if time remains. Each needs the owner's go-ahead and an ADR.

- **Version 1's and version 2's setups on stronger models** (added 2026-12-18). On the 150 tuning questions only: more runs on the held-out questions would weaken them as a test.
- **pgvector for knowledge** (added 2026-12-18). Store the vectors in PostgreSQL instead of a cache file. It needs a writable store beside the read-only source, the extension in the Docker image, and a setup step. Estimated at about a day.

## Traceability

| Requirement | Milestone | Scenarios | Milestone |
|---|---|---|---|
| F19, F20 MCP | M9 | S22, S23, S24 | M9 |
| F32 Bedrock models | M9 | S18, S20, S21 (embeddings) | M10 |
| F22, F23 Knowledge | M10 | S21 (reviewer), S25, S26, S30, S32, S33 | M11 |
| F24 Reviewer | M11 | S18, S24, S32 with live models | M12 |
| F26, F27 Switches and audit | M9 to M11 | S1 to S17 again | M12 |
