"""The safety pipeline: allowlist, audit, executor, audit (design 3.1, 8.2)."""

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from sqlwarden import executor
from sqlwarden.audit import AuditUnavailable
from sqlwarden.config import DataSourceConfig, Limits
from sqlwarden.safety import pipeline
from sqlwarden.safety.allowlist import Accepted, check_sql
from sqlwarden.safety.pipeline import run_checked
from tests.audit_fakes import RecordingAudit
from tests.conftest import TEST_SCHEMA

pytestmark = pytest.mark.db


def source(**limits: Any) -> DataSourceConfig:
    return DataSourceConfig.model_validate(
        {
            "name": "test",
            "dsn_env": "UNUSED",
            "schema": TEST_SCHEMA,
            "tables": ["items"],
            "data_policy": "public",
            "limits": Limits(**limits),
        }
    )


@pytest.fixture
def conn(reader_dsn: str) -> Iterator[psycopg.Connection]:
    with executor.connect(reader_dsn) as c:
        yield c


@pytest.fixture
def executions(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every SQL string the pipeline hands to the executor."""
    seen: list[str] = []
    real = executor.run_query

    def spy(conn: psycopg.Connection, sql: str, limits: Limits) -> Any:
        seen.append(sql)
        return real(conn, sql, limits)

    monkeypatch.setattr(pipeline, "run_query", spy)
    return seen


def test_accepted_query_is_recorded_before_and_after(
    conn: psycopg.Connection, executions: list[str]
) -> None:
    audit = RecordingAudit()
    request_id = uuid4()
    attempt = run_checked(conn, "SELECT name FROM items", source(), audit, request_id)
    assert attempt.result is not None and len(attempt.result.rows) == 3
    first, second = audit.events
    assert (first.stage, first.decision) == ("allowlist", "accepted")
    assert first.sql_original == "SELECT name FROM items"
    assert first.sql_executed == f"SELECT name FROM {TEST_SCHEMA}.items"
    assert (second.stage, second.decision, second.row_count) == ("execute", "succeeded", 3)
    assert second.estimated_cost is not None
    assert {e.request_id for e in audit.events} == {request_id}
    assert first.step_id == second.step_id
    assert executions == [first.sql_executed]


def test_rejected_query_is_recorded_and_never_executed(
    conn: psycopg.Connection, executions: list[str]
) -> None:
    audit = RecordingAudit()
    attempt = run_checked(conn, "DELETE FROM items", source(), audit, uuid4())
    assert attempt.rejection is not None
    [event] = audit.events
    assert (event.stage, event.decision, event.reason) == ("allowlist", "rejected", "not_a_query")
    assert event.sql_executed is None
    assert executions == []


def test_cost_rejection_is_recorded(conn: psycopg.Connection) -> None:
    audit = RecordingAudit()
    attempt = run_checked(conn, "SELECT * FROM items", source(max_cost=0.001), audit, uuid4())
    assert attempt.failure is not None and attempt.failure.kind == "cost_limit"
    final = audit.events[-1]
    assert (final.stage, final.decision, final.reason) == ("cost", "rejected", "cost_limit")
    assert final.estimated_cost is not None


def test_timeout_is_recorded(conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    # pg_sleep is not on the allowlist, so stub the allowlist to reach the executor.
    audit = RecordingAudit()
    slow = "SELECT pg_sleep(5)"
    monkeypatch.setattr(pipeline, "check_sql", lambda sql, schema, tables: pipeline.Accepted(slow))
    attempt = run_checked(conn, slow, source(statement_timeout_ms=100), audit, uuid4())
    assert attempt.failure is not None and attempt.failure.kind == "timeout"
    assert (audit.events[-1].decision, audit.events[-1].reason) == ("failed", "timeout")


class TestFailClosed:
    def test_nothing_runs_when_the_first_write_fails(
        self, conn: psycopg.Connection, executions: list[str]
    ) -> None:
        with pytest.raises(AuditUnavailable):
            run_checked(conn, "SELECT name FROM items", source(), RecordingAudit(1), uuid4())
        assert executions == []

    def test_result_is_withheld_when_the_final_write_fails(
        self, conn: psycopg.Connection, executions: list[str]
    ) -> None:
        with pytest.raises(AuditUnavailable):
            run_checked(conn, "SELECT name FROM items", source(), RecordingAudit(2), uuid4())
        assert len(executions) == 1  # it ran, but no result was returned


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FILTER (WHERE id > 1), COUNT(*) FROM items",
        "SELECT DATE '2026-10-09' - INTERVAL '50 years', INTERVAL '3' DAY * 2",
        "SELECT INTERVAL '1 year 2 months', INTERVAL '-1 day', INTERVAL '2 hours 30 minutes'",
        "SELECT CURRENT_DATE - INTERVAL '1 day' < CURRENT_DATE",
    ],
)
def test_widened_constructs_run_as_written(conn: psycopg.Connection, sql: str) -> None:
    """The constructs added in M4: the regenerated SQL gives the same result as the text."""
    verdict = check_sql(sql, TEST_SCHEMA, frozenset({"items"}))
    assert isinstance(verdict, Accepted), verdict
    limits = Limits()
    original = executor.run_query(
        conn, sql.replace("FROM items", f"FROM {TEST_SCHEMA}.items"), limits
    )
    regenerated = executor.run_query(conn, verdict.sql, limits)
    assert isinstance(original, executor.QueryResult), original
    assert isinstance(regenerated, executor.QueryResult), regenerated
    assert original.rows == regenerated.rows
