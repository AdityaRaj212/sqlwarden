# 0007. SQL allowlist and execution of regenerated SQL

- Status: Approved
- Date: 2026-12-04

## Context

F6, S1 to S3, S9 to S11: model SQL must be checked before it reaches the database.

## Options considered

1. **Deny-by-default allowlist on the sqlglot syntax tree; execute SQL regenerated from that tree.**
2. **The same allowlist; execute the original string.** Exact meaning, but any parsing disagreement reaches the database.
3. **Blocklist or regular expressions.** Easy to bypass.
4. **An LLM judges safety.** Can be injected and is not repeatable.

## Decision

Option 1. Exactly one query statement; the whole tree is walked; only listed node types, functions and in-scope tables pass; parse failure rejects. Statements are sent with the extended query protocol.

## Consequences

- Unknown constructs are refused, so some valid analytics SQL will be rejected until the list is widened.
- Regeneration might change meaning. M2 compares results of BIRD gold SQL both ways; if they differ materially, a new ADR revisits this.
- Calibration uses gold SQL from the tuning split only.
- Behaviour depends on the sqlglot version, so upgrades must pass the red-team suite.
