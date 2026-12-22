"""Progress is read from the audit log, after the write (ADR 0030)."""

from uuid import uuid4

import pytest

from sqlwarden.audit import AuditUnavailable, EventRecord, LlmCallRecord, Record, RequestRecord
from sqlwarden.progress import ProgressLog, Step
from tests.audit_fakes import RecordingAudit

ID = uuid4()
REQUEST = RequestRecord(ID, "api", "s", "q", "h")


def event(stage: str, decision: str, **fields: object) -> EventRecord:
    return EventRecord(ID, uuid4(), 1, stage, decision, **fields)  # type: ignore[arg-type]


def call(purpose: str, outcome: str = "ok") -> LlmCallRecord:
    return LlmCallRecord(ID, uuid4(), purpose, "m", "free", outcome)


def steps(*records: Record, linking: bool = True, review: bool = False) -> list[Step]:
    seen: list[Step] = []
    log = ProgressLog(RecordingAudit(), seen.append, linking, review)
    for record in records:
        log.write(record)
    return seen


def test_a_record_that_cannot_be_written_is_not_reported() -> None:
    class Down:
        def write(self, record: Record) -> None:
            raise AuditUnavailable("down")

    seen: list[Step] = []
    with pytest.raises(AuditUnavailable):
        ProgressLog(Down(), seen.append, linking=True).write(REQUEST)
    assert seen == []


def test_every_record_reaches_the_real_log_unchanged() -> None:
    log = RecordingAudit()
    records: list[Record] = [
        REQUEST,
        call("generate"),
        event("allowlist", "rejected", reason="write"),
    ]
    progress = ProgressLog(log, lambda step: None, linking=True)
    for record in records:
        progress.write(record)
    assert log.records == records


def test_without_linking_the_first_phase_is_writing_sql() -> None:
    assert [s.next for s in steps(REQUEST, linking=False)] == ["generate"]


def test_a_failed_model_call_is_still_the_same_phase() -> None:
    # The router asks again or moves on; the moves themselves change nothing.
    got = steps(REQUEST, call("link", "rate_limited"), event("route", "left"), call("link"))
    assert [s.next for s in got] == ["link", "link", "link", "link"]
    got = steps(call("generate", "error"), event("route", "left"))
    assert [s.next for s in got] == ["generate", "generate"]


def test_after_a_refusal_only_an_escalation_is_certain() -> None:
    got = steps(event("allowlist", "rejected"), event("cost", "rejected"))
    assert [s.next for s in got] == [None, None]
    assert steps(event("route", "escalated"))[0].next == "generate"


def test_the_knowledge_search_does_not_change_what_comes_next() -> None:
    # ADR 0032: the search runs before linking, so the next phase is still linking.
    got = steps(REQUEST, event("knowledge", "found", detail="entries: A"))
    assert [s.next for s in got] == ["link", "link"]
    assert steps(REQUEST, event("knowledge", "none"), linking=False)[1].next == "generate"


def test_with_the_reviewer_rows_are_followed_by_a_review() -> None:  # ADR 0033
    ran = (event("allowlist", "accepted"), event("execute", "succeeded"))
    assert [s.next for s in steps(*ran)] == ["run", "answer"]
    got = steps(*ran, call("review"), event("review", "accept"), review=True)
    assert [s.next for s in got] == ["run", "review", "review", "answer"]
    rejected = steps(call("review"), event("review", "reject"), review=True)
    assert [s.next for s in rejected] == ["review", "generate"]
    failed = steps(call("review", "unavailable"), event("review", "not_reviewed"), review=True)
    assert [s.next for s in failed] == ["answer", "answer"]
    assert steps(event("review", "kept_first"), review=True)[0].next == "answer"
    assert got[2].purpose == "review"
