"""An in-memory audit log for tests only. The library has no audit log that can be
switched off: outside tests, every request writes to PostgreSQL (ADR 0009)."""

from sqlwarden.audit import AuditUnavailable, EventRecord, Record


class RecordingAudit:
    def __init__(self, fail_on_write: int | None = None) -> None:
        self.records: list[Record] = []
        self._fail_on = fail_on_write  # 1-based index of the write that fails

    def write(self, record: Record) -> None:
        if self._fail_on is not None and len(self.records) + 1 == self._fail_on:
            raise AuditUnavailable("test: audit write refused")
        self.records.append(record)

    @property
    def events(self) -> list[EventRecord]:
        return [r for r in self.records if isinstance(r, EventRecord)]

    def of[R](self, kind: type[R]) -> list[R]:
        return [r for r in self.records if isinstance(r, kind)]
