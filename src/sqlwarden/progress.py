"""What a request is doing now, for a client that is waiting (ADR 0030).

The agent already records every stage in the audit log, so progress is read from there:
`ProgressLog` writes each record to the real log first, and only then reports it. The
agent does not know it is being watched, and three properties follow:

- **Nothing is shown that was not logged.** If the write fails, AuditUnavailable
  propagates as always, and no step is reported.
- **No rows.** The audit log never holds result rows, so a step cannot leak one. The rows
  leave only with the finished answer, after the last record is written.
- **No invented progress.** A step is something that has happened.

A model call is recorded when it ends, not when it starts, so each step also says what
comes `next`. It is None after a refused or failed query: the agent then either lets the
model try again or stops, and only the agent knows which. With the reviewer on (ADR 0033),
a query that returned rows is followed by `review`; its verdict says what comes after it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from sqlwarden.audit import AuditLog, EventRecord, LlmCallRecord, Record, RequestRecord

type Next = Literal["link", "generate", "check", "run", "review", "answer"]


@dataclass(frozen=True)
class Step:
    stage: str  # request, model, or an audit event's stage: link, allowlist, cost, execute, route
    decision: str  # the audit log's word: recorded, ok, linked, accepted, rejected, succeeded, ...
    next: Next | None
    attempt: int | None = None
    purpose: str | None = None  # of a model call: link, generate, repair or review
    model: str | None = None
    reason: str | None = None
    detail: str | None = None
    sql: str | None = None
    row_count: int | None = None
    duration_ms: int | None = None


class ProgressLog:
    """An AuditLog that reports each record after the real log has accepted it."""

    def __init__(
        self, log: AuditLog, report: Callable[[Step], None], linking: bool, review: bool = False
    ) -> None:
        self._log = log
        self._report = report
        self._review = review
        self._next: Next | None = "link" if linking else "generate"

    def write(self, record: Record) -> None:
        self._log.write(record)
        self._report(self._step(record))

    def _step(self, record: Record) -> Step:
        match record:
            case RequestRecord():
                return Step("request", "recorded", self._next)
            case LlmCallRecord() if record.purpose == "review":
                # The verdict follows at once; a failed call means "not reviewed".
                self._next = "review" if record.outcome == "ok" else "answer"
                return Step(
                    "model", record.outcome, self._next, purpose=record.purpose,
                    model=record.model_id, duration_ms=record.duration_ms,
                )  # fmt: skip
            case LlmCallRecord():
                linking = record.purpose == "link"
                if record.outcome != "ok":  # the router tries again or moves to another model
                    self._next = "link" if linking else "generate"
                else:
                    self._next = "link" if linking else "check"
                return Step(
                    "model", record.outcome, self._next, purpose=record.purpose,
                    model=record.model_id, duration_ms=record.duration_ms,
                )  # fmt: skip
            case EventRecord():
                # Other moves along the chain, and the knowledge search before linking
                # (ADR 0032), do not change what comes next.
                moved = record.stage == "route" and record.decision != "escalated"
                if record.stage == "review":
                    self._next = "generate" if record.decision == "reject" else "answer"
                elif not moved and record.stage != "knowledge":
                    self._next = _AFTER.get((record.stage, record.decision))
                    if self._next == "answer" and self._review:
                        self._next = "review"
                return Step(
                    record.stage, record.decision, self._next,
                    attempt=record.attempt or None, reason=record.reason, detail=record.detail,
                    sql=record.sql_executed or record.sql_original,
                    row_count=record.row_count, duration_ms=record.duration_ms,
                )  # fmt: skip


_AFTER: dict[tuple[str, str], Next] = {
    ("link", "linked"): "generate",
    ("link", "fallback"): "generate",
    ("allowlist", "accepted"): "run",
    ("execute", "succeeded"): "answer",
    ("route", "escalated"): "generate",  # the next model takes over
}
