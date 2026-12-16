"""The safety pipeline for one attempt: allowlist, audit, executor, audit (design 3.1).

Order and fail-closed points (design 8.2, ADR 0009):
1. The allowlist judges the model's SQL. Its decision is written to the audit log.
   For an accepted query this write happens before anything is sent to the database:
   if it fails, AuditUnavailable propagates and nothing runs.
2. The executor runs the regenerated SQL (cost check, timeouts, row and size limits,
   rollback).
3. The outcome is written. If that write fails, AuditUnavailable propagates and the
   result is withheld: no answer leaves without a record.

The API, command line, evaluation harness and red-team suite all call this, so what is
measured is what is served.
"""

from dataclasses import dataclass
from uuid import UUID, uuid4

import psycopg

from sqlwarden.audit import AuditLog, EventRecord
from sqlwarden.config import DataSourceConfig
from sqlwarden.executor import DatabaseUnavailable, QueryFailure, QueryResult, run_query
from sqlwarden.safety.allowlist import Accepted, Rejected, check_sql

__all__ = ["Accepted", "Attempt", "run_checked"]


@dataclass(frozen=True)
class Attempt:
    sql_original: str
    sql_executed: str | None
    rejection: Rejected | None = None
    failure: QueryFailure | None = None
    result: QueryResult | None = None
    tables: tuple[str, ...] = ()  # the tables the checked SQL reads


def run_checked(
    conn: psycopg.Connection,
    sql: str,
    source: DataSourceConfig,
    audit: AuditLog,
    request_id: UUID,
    attempt: int = 1,
    parent_step_id: UUID | None = None,
) -> Attempt:
    step_id = uuid4()

    def record(stage: str, decision: str, **fields: object) -> None:
        audit.write(
            EventRecord(
                request_id=request_id,
                step_id=step_id,
                parent_step_id=parent_step_id,
                attempt=attempt,
                stage=stage,
                decision=decision,
                sql_original=sql,
                **fields,  # type: ignore[arg-type]
            )
        )

    verdict = check_sql(sql, source.db_schema, frozenset(source.tables))
    if isinstance(verdict, Rejected):
        record("allowlist", "rejected", reason=verdict.reason, detail=verdict.detail)
        return Attempt(sql, None, rejection=verdict)

    # The pre-execution event: if it cannot be written, the query does not run.
    record("allowlist", "accepted", sql_executed=verdict.sql)
    try:
        outcome = run_query(conn, verdict.sql, source.limits)
    except DatabaseUnavailable as exc:
        record("execute", "failed", reason="database_unavailable", detail=str(exc))
        raise

    if isinstance(outcome, QueryFailure):
        # The cost check rejects before running; everything else failed while running.
        if outcome.kind == "cost_limit":
            stage, decision = "cost", "rejected"
        else:
            stage, decision = "execute", "failed"
        record(
            stage,
            decision,
            reason=outcome.kind,
            detail=outcome.message,
            sql_executed=verdict.sql,
            estimated_cost=outcome.estimated_cost,
            duration_ms=outcome.duration_ms,
        )
        return Attempt(sql, verdict.sql, failure=outcome, tables=verdict.tables)

    # The final event: if it cannot be written, the result is withheld.
    record(
        "execute",
        "succeeded",
        sql_executed=verdict.sql,
        estimated_cost=outcome.estimated_cost,
        row_count=len(outcome.rows),
        truncated=outcome.truncated,
        duration_ms=outcome.duration_ms,
    )
    return Attempt(sql, verdict.sql, result=outcome, tables=verdict.tables)
