# 0022. The percentage example casts to NUMERIC

- Status: Approved (2026-12-10). Supersedes [0021](0021-example-schema-without-bird-names.md) for the first example's SQL only
- Date: 2026-12-10

## Context

[ADR 0021](0021-example-schema-without-bird-names.md) fixed three worked examples for the agent's prompt. The first computes a percentage with `CAST(… AS REAL) * 100 / COUNT(*)`.

The M4b tuning runs ([verification.md](../verification.md#m4b-measured-accuracy-work)) showed the model copying that shape into questions that ask for a rounded result, as `ROUND(CAST(… AS REAL) * 100 / COUNT(*), 2)`. PostgreSQL has `ROUND(value, places)` only for `numeric`. `REAL` times an integer is `double precision`, so the database answers `function round(double precision, integer) does not exist`. The failure category `database:undefined_function` was 13 with the examples and 5 without. Repair did not fix one of them: the model sent the same SQL again each time.

This is a fact about PostgreSQL, not about the questions: any rounded ratio built from the example fails the same way. The owner asked for the example to be fixed before ADR 0018's rule sets the defaults.

## Options considered

1. **Cast to `NUMERIC` in the example.** `ROUND(x, 2)` then works, and `numeric` division is exact. Rule 3 already names NUMERIC as an option. It changes one line and keeps the prompt's size. The risk: scoring compares values exactly, and an unrounded `numeric` result is not equal to the same number computed in `double precision`. In the M4b agent runs, no final SQL that cast to `REAL` was correct, and three that cast to `NUMERIC` or `DECIMAL` were. That doesn't rule the risk out, and the new runs measure it.
2. **Add a fourth example, rounded, next to the unrounded `REAL` one.** It shows both cases, but the prompt is longer, and the model then has two shapes for the same kind of question.
3. **Add a sixth rule: "ROUND with decimal places needs NUMERIC".** It would also cover the five `ROUND` errors without examples. But a rule written after reading a failure is the pattern ADR 0020 warned about, and the runs showed rules having less effect than examples.
4. **Remove the percentage example.** It removes the error and the ratio pattern with it. Dividing integers is a common mistake, and rule 3 alone did not show an effect.

## Decision

Option 1. The first example becomes:

```sql
SELECT CAST(SUM(CASE WHEN status = 'shipped' THEN 1 ELSE 0 END) AS NUMERIC) * 100 / COUNT(*) FROM purchases
```

The rules, the other two examples, the schema, the trust labels and the drop order stay as in ADR 0021. Two tests guard the change:

- no example casts to `REAL`, `DOUBLE PRECISION` or `FLOAT`;
- the percentage example still runs on the fixture database when wrapped in `ROUND(…, 2)`.

## Consequences

- The prompt template hash changes, so the agent runs and their ablations are repeated on the tuning split. The baseline prompt is unchanged, and its M4b run is reused.
- The examples are measured without the known error. ADR 0018's rule then sets the defaults of `values`, `rules` and `examples`.
- `scripts/evaluate.py` now writes out every setting of the evaluated agent instead of using the library's defaults. A change of defaults does not change what a run measures.
- Questions whose gold answers are unrounded `double precision` could now be scored wrong where the model copies `NUMERIC`. The reruns show whether this happens.
