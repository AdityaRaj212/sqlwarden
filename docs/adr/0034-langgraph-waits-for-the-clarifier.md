# 0034. LangGraph waits for the clarifier

- Status: Accepted (2026-12-18). Supersedes one point of [0005](0005-agent-loop-repair-and-v2-boundaries.md): that the loop moves to LangGraph before any version 2 feature
- Date: 2026-12-17

## Context

ADR 0005 chose a hand-written loop for version 1 and planned to move it, unchanged, to LangGraph before adding version 2 features. Version 2 has since been cut to MCP, knowledge search and a reviewer ([requirements](../requirements-v2.md)).

LangGraph's main benefits are saving a run's state, pausing it for a person and resuming it later, and describing branching flows between agents.

## Options considered

1. **Move first, as planned.** Keeps the plan, and the framework is in place early. But it spends time on a change users cannot see, adds dependencies, and nothing in version 2 pauses or resumes.
2. **Keep the hand-written loop and add the two steps.** Knowledge search is one call before the loop, and the review is one bounded step after it. The loop gets longer.
3. **Never use a framework.** Simplest, but the clarifier of version 2.1 must wait for a person, which is what the framework is for.

## Decision

Option 2. LangGraph is considered again with the clarifier (F25), in a new ADR that compares it with a signed token like the one in [ADR 0029](0029-user-retry-with-a-signed-token.md).

## Consequences

- No new dependency in the core, and version 1's tests keep covering the loop.
- The project cannot claim to use LangGraph, and the documentation must not say so.
- If version 2.1 does choose it, there will be two more steps to move than today. The new steps live in their own modules to keep that small.
