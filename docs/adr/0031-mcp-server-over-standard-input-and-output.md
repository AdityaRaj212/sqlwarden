# 0031. An MCP server on the same machine, with three tools

- Status: Accepted (2026-12-18)
- Date: 2026-12-17

## Context

F19 and F20: AI assistants and editors should be able to ask sqlwarden questions through the Model Context Protocol (MCP). [Design section 7.1](../design.md) left three questions open: which tools, which transport, and what happens to the rows.

An MCP client passes tool results to its own model. sqlwarden does not choose that model, so its data policy ([ADR 0011](0011-data-policy-and-sample-values.md)) cannot cover it. There is no sign-in ([ADR 0015](0015-onboarding-and-no-authentication.md)).

## Options considered

**How to speak the protocol**
1. **The official Python package, `mcp`.** Version 2.3.0 is MIT-licensed, lists Python 3.14 and supports the 2026-07-28 revision. It brings new packages with it, such as `opentelemetry-api`, `pyjwt` and `httpx2`.
2. **By hand.** No dependency, but the 2026-07-28 revision removed the opening handshake and changed how servers ask questions. We would have to follow such changes ourselves.

**Transport**
1. **Standard input and output.** The client starts the server as its own process. Nothing listens on a network.
2. **HTTP.** Reachable by other machines, so it needs sign-in first.

**Tools**
1. **List, describe and ask.** The question goes through the whole agent.
2. **Also run SQL written by the client's model.** Still safe for the database, but it skips linking, knowledge and the reviewer.

## Decision

Option 1 in each case.

- `mcp>=2.3,<3` is an optional extra of the package, `sqlwarden[mcp]`, so the API's Docker image does not carry it.
- A source is closed to MCP unless it sets `mcp: true`, whatever its data policy is.
- A closed, refused or unknown source gives the same error.
- `ask_database` returns at most 100 rows with the full count, because the rows fill the client model's context.

## Consequences

- Setting `mcp: true` means the source's rows may reach whichever model the client uses. The operator decides that per source, and the documentation must say it plainly.
- A hostile stored value can reach the client's model. We mark rows as data but cannot enforce that.
- The API's request handling moves to a shared module, so the API and MCP cannot drift apart.
- The client's environment must hold the connection strings and keys, as the API's does.
- A retry on the next model is not offered through MCP in this version.
