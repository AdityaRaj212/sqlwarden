"""The audit log: append-only for the application, closed to data source roles, fail
closed when it cannot be written (design 8.2, ADR 0009)."""

from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from sqlwarden.audit import (
    AuditUnavailable,
    EventRecord,
    LlmCallRecord,
    PostgresAuditLog,
    RequestRecord,
    set_up,
)
from tests.conftest import AUDIT_TEST_DATABASE, AUDIT_WRITER, audit_admin_dsn

pytestmark = pytest.mark.db


def request() -> RequestRecord:
    return RequestRecord(uuid4(), "test", "superhero", "How many?", "abc123")


def test_records_are_written(audit_dsn: str, audit_admin: psycopg.Connection) -> None:
    r = request()
    step = uuid4()
    with PostgresAuditLog(audit_dsn) as log:
        log.write(r)
        log.write(LlmCallRecord(r.request_id, step, "generate", "local", "free", "ok", None, 9, 3))
        log.write(
            EventRecord(
                r.request_id, step, 1, "allowlist", "rejected", reason="write", sql_original="X"
            )
        )
    rows = audit_admin.execute(
        "SELECT stage, decision, reason, sql_original FROM audit_event WHERE request_id = %s",
        (r.request_id,),
    ).fetchall()
    assert rows == [("allowlist", "rejected", "write", "X")]
    calls = audit_admin.execute(
        "SELECT model_id, input_tokens FROM llm_call WHERE request_id = %s", (r.request_id,)
    ).fetchall()
    assert calls == [("local", 9)]


class TestAppendOnly:
    """The writer role can add records and do nothing else with them."""

    @pytest.fixture
    def writer(self, audit_dsn: str) -> psycopg.Connection:
        with PostgresAuditLog(audit_dsn) as log:
            log.write(request())
        return psycopg.connect(audit_dsn, autocommit=True)

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE audit_request SET question = 'changed'",
            "DELETE FROM audit_request",
            "TRUNCATE audit_event",
            "SELECT * FROM audit_request",
            "DROP TABLE audit_event",
            "ALTER TABLE audit_event DROP COLUMN sql_original",
            "CREATE TABLE public.extra (x int)",
        ],
    )
    def test_writer_cannot(self, writer: psycopg.Connection, statement: str) -> None:
        with writer, pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement)

    def test_writer_has_no_special_attributes(self, audit_admin: psycopg.Connection) -> None:
        row = audit_admin.execute(
            "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls"
            " FROM pg_roles WHERE rolname = %s",
            (AUDIT_WRITER,),
        ).fetchone()
        assert row == (False, False, False, False, False)


def test_data_source_role_cannot_reach_the_audit_database(audit_dsn: str, reader_dsn: str) -> None:
    with pytest.raises(psycopg.OperationalError, match="permission denied"):
        psycopg.connect(make_conninfo(reader_dsn, dbname=AUDIT_TEST_DATABASE)).close()


class TestFailClosed:
    def test_unreachable_database(self, audit_dsn: str) -> None:
        with pytest.raises(AuditUnavailable):
            PostgresAuditLog(make_conninfo(audit_dsn, port=1))

    def test_connection_lost_before_a_write(
        self, audit_dsn: str, audit_admin: psycopg.Connection
    ) -> None:
        with PostgresAuditLog(audit_dsn) as log:
            audit_admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE usename = %s AND application_name = 'sqlwarden-audit'",
                (AUDIT_WRITER,),
            )
            with pytest.raises(AuditUnavailable):
                log.write(request())

    def test_rejected_write(self, audit_dsn: str) -> None:
        # An event for a request that was never recorded breaks the foreign key.
        with PostgresAuditLog(audit_dsn) as log, pytest.raises(AuditUnavailable):
            log.write(EventRecord(uuid4(), uuid4(), 1, "allowlist", "accepted"))


# --- Setup and upgrade (M6: audit-setup, deploy/compose.yaml) -------------------------


@pytest.mark.db
def test_setup_runs_again_and_upgrades_an_older_log(
    audit_dsn: str, audit_admin: psycopg.Connection
) -> None:
    # An audit database from before M6 has no retry_of column; setup adds it back.
    audit_admin.execute("ALTER TABLE audit_request DROP COLUMN retry_of")
    try:
        assert set_up(audit_admin_dsn(), audit_dsn) == AUDIT_WRITER
    finally:
        audit_admin.execute("ALTER TABLE audit_request ADD COLUMN IF NOT EXISTS retry_of uuid")
    retry_of = uuid4()
    request = RequestRecord(uuid4(), "cli", "shop", "q", "hash", retry_of)
    with PostgresAuditLog(audit_dsn) as log:
        log.write(request)
    row = audit_admin.execute(
        "SELECT retry_of FROM audit_request WHERE request_id = %s", (request.request_id,)
    ).fetchone()
    assert row == (retry_of,)
    with psycopg.connect(audit_dsn) as writer, pytest.raises(psycopg.errors.InsufficientPrivilege):
        writer.execute("SELECT * FROM audit_request")


@pytest.mark.db
def test_setup_needs_a_writer_role_in_the_dsn(audit_dsn: str) -> None:
    with pytest.raises(ValueError, match="no user"):
        set_up(audit_admin_dsn(), make_conninfo(audit_dsn, user=""))


@pytest.mark.db
def test_setup_with_an_unreachable_server_fails_closed(audit_dsn: str) -> None:
    with pytest.raises(AuditUnavailable, match="cannot set up"):
        set_up("postgresql://nobody@127.0.0.1:1/none", audit_dsn)
