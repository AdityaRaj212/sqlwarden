"""`run_query`, the tool boundary: the only way the agent reaches data (design 7, ADR 0005).

The agent gets a QueryTool, never a connection. The tool sends SQL through the whole
safety pipeline (allowlist, audit, cost check, read-only transaction, timeouts, row and
size limits, audit again), so whatever calls it, now or in v2, cannot skip a layer.

tests/test_boundaries.py checks the rest of the rule on the source code: only the
executor opens data-source connections and runs statements on them, and only this
module and the baseline hand SQL to the safety pipeline.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg

from sqlwarden.audit import AuditLog
from sqlwarden.config import DataSourceConfig
from sqlwarden.executor import connect
from sqlwarden.safety.pipeline import Attempt, run_checked
from sqlwarden.schema_info import describe_tables


class QueryTool:
    def __init__(
        self,
        conn: psycopg.Connection,
        source: DataSourceConfig,
        audit: AuditLog,
        request_id: UUID,
    ) -> None:
        self._conn = conn
        self._source = source
        self._audit = audit
        self._request_id = request_id

    def run_query(self, sql: str, attempt: int, parent_step_id: UUID | None = None) -> Attempt:
        return run_checked(
            self._conn, sql, self._source, self._audit, self._request_id, attempt, parent_step_id
        )

    def plain_schema(self) -> str:
        """The baseline's schema text: column names and types, read from the catalog."""
        return describe_tables(self._conn, self._source.db_schema, self._source.tables)


@contextmanager
def open_query_tool(
    source: DataSourceConfig, audit: AuditLog, request_id: UUID
) -> Iterator[QueryTool]:
    """A tool for one request, on its own connection with the source's read-only role."""
    with connect(source.dsn()) as conn:
        yield QueryTool(conn, source, audit, request_id)
