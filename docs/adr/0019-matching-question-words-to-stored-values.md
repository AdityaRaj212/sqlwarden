# 0019. Matching question words to stored values

- Status: Approved
- Date: 2026-12-09

## Context

Reading the M4 agent records on the tuning split, many wrong answers have the right structure and the wrong filter value. For example, question 388 filters `crp LIKE '+%'` where the gold SQL has `'%+'`, and some answers return zero rows because the value they compare with is not written that way in the table. The semantic layer gives each column three sample values: the first distinct values found, chosen without regard to the question ([ADR 0012](0012-semantic-layer-and-schema-linking.md)). They rarely include the value a question needs.

Sample values are already allowed by the data policy ([ADR 0011](0011-data-policy-and-sample-values.md)): on by default, with a `public_only` setting, excluded columns never read, values truncated, and the sampled columns listed by `init`.

## Options considered

1. **A value index built by `init`, matched in code at question time.** For each text column of the configured tables that may be sampled (not excluded, not a key, allowed by `sample_values`), `init` reads its distinct values through `run_query`. A column is indexed only if it has at most 1,000 distinct values of at most 60 characters each. More than that is free text or names, which a question usually spells out anyway. The index is a generated file next to the semantic files. At question time, plain Python (`difflib`, standard library) matches words and phrases of the question and the hint against the indexed values of the linked tables: exact match ignoring case first, then close spellings for phrases of four or more characters. The matches go into the prompt as an untrusted context item, for example `cards.format: 'commander'`. No database access happens at question time.
2. **Search the database per question** (`ILIKE` on each text column of the linked tables). Always current, but many queries per question, slow on large tables, and every query counts against the request's limits.
3. **`pg_trgm` similarity in the database.** Good matching, but it needs an extension installed in the team's database, which a read-only setup cannot assume.
4. **Embeddings of values.** Matches meanings, not just spellings. But it needs an embedding model and a new dependency, and the embedding model falls under the data policy too. The design leaves embedding models to v2 ([design, section 7](../design.md)).
5. **More random samples per column.** No matching code, but longer prompts and still not the value the question needs.

## Decision

Option 1. It is the only option that targets the question, adds no dependency and no query at question time, and stays inside the existing data policy.

- Matches are limited to 3 per column and 20 per question. Over the size budget they are dropped after sample values and before value notes.
- They are untrusted, like sample values, and are recorded in the run's records.
- The index file's hash joins the semantic files' hash in the run identity.
- The agent setting `values` (default on) turns the matching off, giving the `no-values` ablation.

## Consequences

- Real values reach the prompt when they match a question. This is the same exposure ADR 0011 accepted for samples, with the same limits. Onboarding documentation must say so (M6).
- String matching cannot map meanings: "female" will not find `'F'`. BIRD's hints often state such mappings, and value notes in the overrides can too.
- The index is only as fresh as the last `init`. A stale index costs accuracy, never safety, because every query still goes through `run_query`.
- A stored value could carry an injection attempt. It is labelled untrusted, and the model's only output is still SQL through `run_query`, as with samples.
- The 1,000-value and 60-character limits are a first choice and are checked against the BIRD databases when the index is built. The numbers are recorded in verification.md.
