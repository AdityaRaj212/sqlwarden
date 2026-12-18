# 0005. Hand-written agent loop, repair policy and v2 boundaries

- Status: Approved. One point superseded by [0034](0034-langgraph-waits-for-the-clarifier.md): the loop no longer moves to LangGraph before version 2's features
- Date: 2026-12-04

## Context

F2 and F3 need a bounded loop with self-repair. RAG and more agents are planned for v2.

## Options considered

1. **Hand-written loop with two function boundaries** (context and `run_query`).
2. **An agent framework such as LangGraph, in v1.** Ready-made orchestration, but extra dependencies and less visible control flow while the safety core is being built.
3. **Build for RAG and multiple agents now.** Delays the safety core and guesses at v2 needs.

## Decision

Option 1.

- Parse errors, database errors, unsupported constructs, cost limit and timeout are repaired, within a fixed limit.
- A write, DDL or multiple statements stop the request. This narrows F2.
- Zero rows is a valid result. A database outage is not repaired.
- The response holds rows and SQL, with no model-written summary.
- Context reaches the model only through the context boundary, each item labelled with origin and trust. Data is reached only through `run_query`, which includes every safety layer.

## Consequences

- Every prompt and transition is readable and testable.
- Some legitimate requests that first produce a forbidden statement fail without a second try.
- v2 agents cannot bypass safety by construction, as long as no other code path gets a connection. Tests enforce this.
- v2 plans to move orchestration to LangGraph. The v1 flow is first ported unchanged and compared with v1 using the same tests and evaluation; only then are new v2 features added. The context boundary and `run_query` become the framework's context step and tool, so the safety layers stay where they are. That change will be recorded in a new ADR.
