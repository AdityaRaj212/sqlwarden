# 0008. Cost estimate before execution, cursor for the row limit

- Status: Approved
- Date: 2026-12-04

## Context

F7 and F8: limit expensive queries and large results.

## Options considered

1. **`EXPLAIN` cost check, statement timeout, and a server-side cursor fetching limit plus one rows.**
2. **Timeout only.** Every bad query consumes the whole time budget.
3. **Rewrite the query to add `LIMIT`.** Changes the SQL and must handle existing limits and set operations.
4. **`EXPLAIN ANALYZE`.** Real figures, but it runs the query.

## Decision

Option 1, with `cursor_tuple_fraction = 1.0`. Limits are configured per data source. Their values are chosen from measurements and recorded; until then they are labelled provisional.

## Consequences

- Cheap rejection of obvious problems, with the timeout as backstop.
- Planner estimates can be wrong in both directions.
- A row limit does not bound bytes; a result size cap helps only after the database has built the value.
