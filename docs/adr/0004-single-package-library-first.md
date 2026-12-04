# 0004. One package, library first, synchronous

- Status: Approved
- Date: 2026-12-04

## Context

The API, command line, evaluation harness and red-team suite need the same behaviour (F10 to F12, adoptability).

## Options considered

1. **One package; entry points import a core library.** What is measured is what is served.
2. **Separate services.** Independent deployment, with more moving parts and no scaling need.
3. **Tools call the HTTP API.** One path, but slower, harder to debug and tests the web layer.

## Decision

Option 1, with synchronous request handling.

## Consequences

- Simple debugging and transaction handling.
- Concurrency is limited; acceptable for one team, with no throughput target.
- A later move to asynchronous handling would touch the driver and adapters and needs a new ADR.
