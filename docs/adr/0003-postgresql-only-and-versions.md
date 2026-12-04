# 0003. PostgreSQL only, and supported versions

- Status: Approved
- Date: 2026-12-04

## Context

F17 requires connecting any PostgreSQL database. Safety layers depend on database behaviour. The BIRD Mini-Dev repository states 14.12 or later, but PostgreSQL 14 received its final release in November 2026.

## Options considered

1. **PostgreSQL only, currently supported versions.** Every layer is built and attacked once.
2. **Include end-of-life versions.** Wider reach, but encourages unpatched servers and adds test cases.
3. **Several database engines.** Wider adoption, but each safety layer is built and red-teamed again.

## Decision

PostgreSQL only. Develop on **PostgreSQL 18**, and test versions **15 to 18**. Version 19 is added once the tests pass on it. Older versions are refused by the safety check. Database-specific code stays in one module, with no multi-engine abstraction.

## Consequences

- The BIRD requirement (14.12 or later) is satisfied by 18, though loading the dump there is verified in M0.
- Teams on version 14 or older must upgrade.
- Version 15 reaches end of life in late 2027 and the list will need revisiting.
- Until the multi-version tests exist (M6), only 18 may be claimed as supported.
