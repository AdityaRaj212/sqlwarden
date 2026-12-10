# 0020. PostgreSQL rules and fixed examples in the agent's prompt

- Status: Superseded by [0021](0021-example-schema-without-bird-names.md)
- Date: 2026-12-09

## Context

The agent's prompt says what the data looks like, but nothing about writing PostgreSQL. In M4 the model wrote MySQL backticks and guessed column names. It also wrote answers that are only wrong because of PostgreSQL behaviour: integer division drops the fraction, and comparing text is case-sensitive. Some answers also return more columns than the question asks for, and the scorer compares whole rows ([verification.md](../verification.md#m4-semantic-layer-and-agent)).

Two cheap remedies are a few written rules and a few worked examples. Both carry the same risk on a fixed tuning split: rules written from individual failures make the tuning score rise without making the agent better.

## Options considered

1. **A short fixed list of general PostgreSQL rules, plus three hand-written examples on a small fictional schema.** Each example shows its own schema, a question and the SQL. The schema is the test fixtures' `customers` and `orders`, so a test can run every example. Nothing comes from BIRD.
2. **Examples from BIRD's training set.** Real questions on other databases. But the gold SQL is SQLite, choosing relevant ones needs retrieval (a v2 feature of the context boundary, [design, section 7](../design.md)), and the files carry BIRD's license duties.
3. **Examples from the tuning split.** The questions they come from would score correctly by construction, and the tuning results would overstate quality ([ADR 0013](0013-evaluation-methodology.md)).
4. **A rule for each kind of failure found.** Fits the tuning split, not PostgreSQL.
5. **Rules only, no examples.** Shorter prompts. But small models often follow an example better than an instruction.

## Decision

Option 1, in the generate and repair prompts only (linking is unchanged), as trusted context items. The baseline prompt does not change (ADR 0013).

The rules, each a fact about PostgreSQL or about the answer's form:

1. Use only the tables and columns listed.
2. Write names with capitals, spaces or punctuation in double quotes, exactly as listed. Write strings in single quotes.
3. Dividing two integers drops the fraction: cast one side to `REAL` or `NUMERIC` first.
4. Text comparison is case-sensitive: write values exactly as stored, as the matched values show.
5. Return only the columns the question asks for, in the order it asks for them.

Constraints that keep them general:

- No rule or example may name a BIRD database, table, column or value. A test checks the examples' tables against the fixture schema.
- Every example's SQL passes the allowlist and runs on the fixture database in a test.
- Adding a rule later needs the same justification: a PostgreSQL fact or the answer's form, never a single question.

Over the size budget, the examples are dropped first. The rules are kept. Agent settings `rules` and `examples` (default on) give the `no-rules` and `no-examples` ablations.

## Consequences

- Prompts grow by about the length of the examples. The prompt template hash changes, so earlier agent runs are not resumed by mistake.
- Rule 5 also helps with the scorer's whole-row comparison. It is still a rule about the answer's form, not about BIRD.
- Whether the examples help a 7B model is an empirical question, settled by its ablation under [ADR 0018](0018-comparing-evaluation-runs.md).
- The tuning split is still used to choose. The held-out run of M7 is the check on fitting it.
