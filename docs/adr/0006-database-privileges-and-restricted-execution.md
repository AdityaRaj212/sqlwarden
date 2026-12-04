# 0006. Database privileges and restricted execution

- Status: Approved
- Date: 2026-12-04

## Context

F4 and F5: generated SQL must run with the least power possible, enforced by the database.

## Options considered

1. **Dedicated read-only role per data source, plus a read-only transaction and timeouts.**
2. **Read-only transaction with the team's existing user.** Easy setup, but the user can write and some protections can be switched off by a session.
3. **Application checks only.** A single failure exposes the database.

## Decision

Option 1.

- One role per data source with `SELECT` on exposed tables and columns only.
- Each query runs in a `READ ONLY` transaction with `statement_timeout`, `lock_timeout` and `idle_in_transaction_session_timeout` set locally, and is always rolled back.
- A data source whose role is a superuser, can write or create in exposed schemas, holds powerful predefined roles, can read excluded columns or can reach the audit database is refused.

## Consequences

- Writes are blocked even if every parser check fails.
- Onboarding needs an administrator to create a role.
- System catalogs remain readable to the role; only the allowlist covers them.
- The BIRD data sources share one role, so isolation between them rests on the allowlist alone.
