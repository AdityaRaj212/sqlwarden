# 0009. Append-only audit log in a separate database

- Status: Approved
- Date: 2026-12-04

## Context

F9: every decision must be reconstructable, and the query role must not be able to touch the record.

## Options considered

1. **Separate PostgreSQL database; insert-only writer role.**
2. **A schema in the data source.** Creates objects on the team's database, and one wrong grant exposes it.
3. **Log files.** Simple, but hard to query and easy to alter.

## Decision

Option 1, with the schema in plain SQL files and no migration library. The Compose setup provides this database. If the pre-execution event cannot be written, the query does not run; if the final write fails, the result is withheld.

## Consequences

- Complete trail including model calls and fallback reasons.
- The audit database is required for any query to run.
- Questions and SQL may contain sensitive literals, and there is no retention policy in v1.
- Database administrators can still alter records; this is not tamper-proof.
