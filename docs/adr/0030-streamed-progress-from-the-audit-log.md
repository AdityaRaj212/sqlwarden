# 0030. Streamed progress, read from the audit log

- Status: Accepted (2026-12-16)
- Date: 2026-12-16

## Context

A question takes from a few seconds to a few minutes, because the model may be called up to 8 times. `POST /v1/ask` returns only when everything is finished, so a client can show nothing but a timer. The demonstration page (M8) should show what is happening: tables picked, SQL written, checked, run, repaired.

The project reports only what it measures or records, so a phase on the screen should be one that happened. The layers must stay as they are: nothing runs without the audit log ([ADR 0009](0009-audit-log.md)), and a request chooses only a source, a question and a hint (S15).

## Options considered

1. **Simulated phases in the page**, on a timer. No server change. But the page would claim a check had passed before it had, and would be wrong exactly when something interesting happens, such as a refusal or a repair.
2. **A callback through the agent.** Exact, including the start of each model call. But it adds reporting code to the agent loop, the router and the safety pipeline, and a second list of stages beside the audit log's.
3. **Read the audit records as they are written.** The agent already writes one record per stage. A wrapper around the audit log passes each record to the real log, and reports it only after the write succeeded. The agent, router and pipeline do not change.
4. **Let the client poll the audit database.** The application's role can only insert, by ADR 0009, and that should not be loosened for a progress bar.

For sending them: Server-Sent Events, WebSockets, or one JSON object per line. Browsers' built-in SSE client cannot send a POST body, and nothing here needs two-way messages. JSON lines need no library on either side.

## Decision

Option 3, as JSON lines, on two new endpoints: `POST /v1/ask/stream` and `POST /v1/retry/stream`. They accept exactly the requests of `/v1/ask` and `/v1/retry` and run the same code. Each line is a `step`; the last line is the `answer` or an `error`. The existing endpoints do not change.

## Consequences

- A step is never shown unless it was logged, and steps never hold result rows, because the audit log does not. Rows leave only in the answer, after the last record is written, as before.
- A model call is recorded when it ends. So each step also says what comes `next`. After a failed query that is unknown (`null`), since only the agent decides between a repair and a stop.
- The HTTP status is sent before the work is done. Requests refused at the start keep their status codes (400, 404, 409, 422). A failure after that arrives as an `error` line with the status it would have had, so a client must read the last line.
- A step shows a failed attempt's SQL and the database's error as they happen. The finished answer already contained both.
- A client that disconnects does not stop the agent, as with `/v1/ask`.
- The audit log's stage and decision names become visible to API clients, so renaming one is now an API change.
