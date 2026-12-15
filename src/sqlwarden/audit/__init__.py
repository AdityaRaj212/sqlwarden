"""Append-only audit log in its own PostgreSQL database (design 8.2, ADR 0009).

Fail closed: a write that fails raises AuditUnavailable, and callers let it propagate.
The safety pipeline writes an event before anything is sent to the data source, so if
the log cannot be written, nothing runs; if the final event cannot be written, the
result is withheld.

The log stores questions, SQL, decisions and counts, never result rows.
"""

import dataclasses
from dataclasses import dataclass
from importlib import resources
from typing import Protocol
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from sqlwarden.roles import audit_database_sql, audit_writer_role_sql


class AuditUnavailable(Exception):
    """The audit log cannot be written, so nothing may run (fail closed)."""


@dataclass(frozen=True)
class RequestRecord:
    request_id: UUID
    entry_point: str
    data_source: str
    question: str
    config_hash: str
    retry_of: UUID | None = None  # a user retry: the request it repeats (ADR 0029)


@dataclass(frozen=True)
class EventRecord:
    request_id: UUID
    step_id: UUID
    attempt: int
    stage: str
    decision: str
    reason: str | None = None
    detail: str | None = None
    sql_original: str | None = None
    sql_executed: str | None = None
    estimated_cost: float | None = None
    row_count: int | None = None
    truncated: bool | None = None
    duration_ms: int | None = None
    parent_step_id: UUID | None = None


@dataclass(frozen=True)
class LlmCallRecord:
    request_id: UUID
    step_id: UUID
    purpose: str
    model_id: str
    tier: str
    outcome: str
    fallback_reason: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: int | None = None


type Record = RequestRecord | EventRecord | LlmCallRecord

TABLES: dict[type, str] = {
    RequestRecord: "audit_request",
    EventRecord: "audit_event",
    LlmCallRecord: "llm_call",
}


class AuditLog(Protocol):
    def write(self, record: Record) -> None:
        """Append one record, or raise AuditUnavailable."""
        ...


def schema_sql() -> str:
    """The audit tables, for an administrator to apply (idempotent)."""
    return resources.files(__package__).joinpath("schema.sql").read_text()


class PostgresAuditLog:
    """Writes each record in its own autocommitted INSERT, as the insert-only writer role."""

    def __init__(self, dsn: str) -> None:
        try:
            self._conn = psycopg.connect(
                dsn, autocommit=True, connect_timeout=5, application_name="sqlwarden-audit"
            )
        except psycopg.Error as exc:
            raise AuditUnavailable(f"cannot connect to the audit database: {_line(exc)}") from exc

    def write(self, record: Record) -> None:
        values = dataclasses.asdict(record)
        statement = sql.SQL("INSERT INTO {table} ({columns}) VALUES ({values})").format(
            table=sql.Identifier(TABLES[type(record)]),
            columns=sql.SQL(", ").join(map(sql.Identifier, values)),
            values=sql.SQL(", ").join(sql.Placeholder() * len(values)),
        )
        try:
            self._conn.execute(statement, tuple(values.values()))
        except psycopg.Error as exc:
            raise AuditUnavailable(f"cannot write the audit log: {_line(exc)}") from exc

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> PostgresAuditLog:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def set_up(admin_dsn: str, writer_dsn: str) -> str:
    """Create or upgrade the audit tables and the insert-only writer role (idempotent).

    For a setup that owns its audit database, such as deploy/compose.yaml. The database
    is the admin DSN's; the role and its password are the writer DSN's, so they always
    match what the application connects with. Returns the role's name.
    """
    writer = conninfo_to_dict(writer_dsn)
    role, password = writer.get("user"), writer.get("password")
    if not role:
        raise ValueError("the audit DSN names no user, so there is no writer role to set up")
    try:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=10) as conn:
            database = conn.info.dbname
            conn.execute(schema_sql().encode())
            for statement in audit_database_sql(database) + audit_writer_role_sql(
                str(role), database
            ):
                conn.execute(statement)
            if password:
                conn.execute(
                    sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                        sql.Identifier(str(role)), sql.Literal(str(password))
                    )
                )
    except psycopg.Error as exc:
        raise AuditUnavailable(f"cannot set up the audit database: {_line(exc)}") from exc
    return str(role)


def _line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__
