# 0015. Configuration-based onboarding, no authentication in v1

- Status: Approved
- Date: 2026-12-04

## Context

F17, F18, S15, S16, and the aim of quick adoption by teams.

## Options considered

1. **One configuration file and commands that print role SQL, draft semantics and check safety; no authentication.**
2. **sqlwarden creates roles using administrator credentials.** Fewer steps, but teams should not hand those over.
3. **API keys in v1.** Better for shared use, at extra scope.
4. **Connection strings in requests.** Flexible, but lets any caller direct the server anywhere.

## Decision

Option 1. Requests name a configured data source. The service listens on localhost by default. The same safety check runs at startup. Packaging is Docker Compose including the audit database.

## Consequences

- An administrator can review everything before it runs.
- Anyone who can reach the API can query every source; it must stay on a trusted network.
- Authentication is the likely first v2 item, and audit records lack a user identity until then.
