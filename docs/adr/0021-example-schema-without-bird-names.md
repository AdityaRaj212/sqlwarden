# 0021. PostgreSQL rules and fixed examples, on a schema with no BIRD names

- Status: Superseded by [0022](0022-percentage-example-casts-to-numeric.md) for the first example's SQL; otherwise approved (2026-12-09). Supersedes [0020](0020-postgresql-rules-and-fixed-examples.md)
- Date: 2026-12-09

## Context

[ADR 0020](0020-postgresql-rules-and-fixed-examples.md) chose five PostgreSQL rules and three fixed examples for the agent's prompt. It also made two commitments that turned out to contradict each other:

- The examples' schema "is the test fixtures' `customers` and `orders`".
- "No rule or example may name a BIRD database, table, column or value."

Building it showed that BIRD's `debit_card_specializing` database has a table named `customers`, `financial` has a table `order`, and `formula_1` has a table `status`. So the fixture schema names a BIRD table.

The second commitment is also stricter than any schema can meet. Generic column names such as `id`, `name` and `status` exist in BIRD too, and SQL keywords such as `ORDER` are not names at all. What matters is that the examples point at nothing in the databases being evaluated: no BIRD database or table name, and no BIRD-specific column or value.

The owner approved M4b and asked for the build and the tuning runs to continue while they were away. This change keeps 0020's decision and intent, and changes only the schema's names and the wording of the check. It is recorded here instead of being made silently. It is reported to the owner with the results, for approval or reversal.

## Options considered

1. **Two new fixture tables, `buyers` and `purchases`,** shaped like `customers` and `orders` (a key between them, a status and a note), whose names are not BIRD tables. A test checks this against BIRD's table list, and every example still runs on the fixture database.
2. **Keep `customers` and `orders`.** No change to the fixtures, but the examples would name a table the model also sees in one BIRD database, with other columns, which could mislead it.
3. **Examples shown with their schema but never run.** Any names could be chosen, but a broken example would go unnoticed.

## Decision

Option 1. Everything else in ADR 0020 stands: the five rules, three examples in the generate and repair prompts, trusted items, examples dropped first over the budget, rules never dropped, the `rules` and `examples` settings, and an unchanged baseline prompt. The rules, as built:

1. Use only the tables and columns listed.
2. Write names with capitals, spaces or punctuation in double quotes, exactly as listed. Write strings in single quotes.
3. Dividing two integers drops the fraction: cast one side to REAL or NUMERIC first.
4. Text comparison is case-sensitive: write values exactly as stored, as the stored values show.
5. Return only the columns the question asks for, in the order it asks for them.

The constraint, as tests check it:

- The examples' SQL reads only `buyers` and `purchases`. No example table name (singular or plural) is a BIRD table name. No word of the rules or examples is a BIRD database name.
- Every example passes the allowlist and runs on the fixture database.
- No BIRD-specific column or value appears. This is checked by review, because generic names cannot be told apart from specific ones by a test.

## Consequences

- The test fixtures gain two small tables, granted to the read-only role.
- The constraint is now one a test can check. The part a test cannot check (BIRD-specific columns or values) is stated as review.
- Everything ADR 0020 said about prompt size, template hashes, ablations and the tuning split still applies.
