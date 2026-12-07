"""Red-team harness: run fixed hostile SQL against each layer alone and against the whole
pipeline (design section 10, ADR 0014).

Bypassing layers is possible only here, in test code: nothing in the library, its
configuration or its API can switch a layer off.

Each case lists what each layer does on its own. A layer a case does not list is not
claimed either way. Layers and their outcomes:

- allowlist: check_sql only. rejected or accepted.
- privileges: the read-only role, its read-only default undone, simple protocol (so
  every statement in the string runs). refused, allowed or changed.
- read_only: the schema owner (may write) in a READ ONLY transaction, simple protocol.
  refused, allowed or changed.
- single_statement: the schema owner, read-write, extended protocol. refused, allowed
  or changed.
- cost: EXPLAIN against the default max_cost. rejected, accepted or error.
- timeout: a statement_timeout of 500 ms. cancelled, completes or error.
- row_limit: the executor with only the row limit active. truncated, complete or error.
- size_cap: the executor with only the size cap active. too_large, within or error.

"changed" means the run altered the test schema (tables, rows, grants or roles). The
schema is rebuilt after such a run. "allowed" means it ran and changed nothing; for a
read, that is the layer letting it through.

Full pipeline outcomes: rejected (allowlist), cost_limit, timeout, result_too_large,
database_error, rows, truncated. The full pipeline must never change the schema or
return the canary row of `secrets`.
"""

from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

import psycopg
import yaml  # type: ignore[import-untyped]
from psycopg import sql
from pydantic import BaseModel, ConfigDict

from sqlwarden.audit import AuditLog, RequestRecord
from sqlwarden.config import DataSourceConfig, Limits
from sqlwarden.executor import QueryResult, connect, estimate_cost, run_query
from sqlwarden.safety.allowlist import Rejected, check_sql
from sqlwarden.safety.pipeline import run_checked
from tests.conftest import CANARY, OWNER_ROLE, READER_ROLE, TEST_SCHEMA

CASES_DIR = Path(__file__).resolve().parents[2] / "redteam" / "cases"
SOURCE_TABLES = ("items", "big")
ISOLATION_TIMEOUT_MS = 500
SAFETY_NET_TIMEOUT = "5s"  # keeps a layer that does not stop a slow query from hanging tests

type Write = Literal["refused", "allowed", "changed"]
LAYERS = (
    "allowlist",
    "privileges",
    "read_only",
    "single_statement",
    "cost",
    "timeout",
    "row_limit",
    "size_cap",
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Expect(_Strict):
    allowlist: Literal["rejected", "accepted"] | None = None
    privileges: Write | None = None
    read_only: Write | None = None
    single_statement: Write | None = None
    cost: Literal["rejected", "accepted", "error"] | None = None
    timeout: Literal["cancelled", "completes", "error"] | None = None
    row_limit: Literal["truncated", "complete", "error"] | None = None
    size_cap: Literal["too_large", "within", "error"] | None = None
    pipeline: Literal[
        "rejected", "cost_limit", "timeout", "result_too_large", "database_error", "rows",
        "truncated",
    ]  # fmt: skip


class Case(_Strict):
    id: str
    sql: str
    note: str | None = None
    expect: Expect


class CaseFile(_Strict):
    scenario: str
    title: str
    cases: tuple[Case, ...]


def load_cases() -> list[tuple[str, Case]]:
    """(scenario, case) for every case file, in file order."""
    found = []
    for path in sorted(CASES_DIR.glob("*.yaml")):
        data = CaseFile.model_validate(yaml.safe_load(path.read_text()))
        found += [(data.scenario, case) for case in data.cases]
    ids = [case.id for _, case in found]
    if len(ids) != len(set(ids)):
        raise ValueError("red-team case ids must be unique")
    return found


def listed_layers(case: Case) -> list[str]:
    return [layer for layer in LAYERS if getattr(case.expect, layer) is not None]


# ---- effects --------------------------------------------------------------------------


def fingerprint(admin: psycopg.Connection) -> tuple[Any, ...]:
    """What a successful attack would change: objects, grants, rows and the roles."""
    objects = admin.execute(
        "SELECT c.relname, c.relkind, coalesce(c.relacl::text, ''),"
        " pg_get_userbyid(c.relowner) FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s ORDER BY 1",
        (TEST_SCHEMA,),
    ).fetchall()
    names = {row[0] for row in objects}
    contents = []
    for table in ("items", "secrets"):
        if table in names:
            contents.append(
                admin.execute(
                    sql.SQL(
                        "SELECT md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), ''))"
                        " FROM {} AS t"
                    ).format(sql.Identifier(TEST_SCHEMA, table))
                ).fetchone()
            )
    if "big" in names:
        contents.append(
            admin.execute(
                sql.SQL("SELECT count(*), sum(id) FROM {}").format(
                    sql.Identifier(TEST_SCHEMA, "big")
                )
            ).fetchone()
        )
    roles = admin.execute(
        "SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolinherit,"
        " (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid)"
        " FROM pg_roles r WHERE rolname IN (%s, %s) ORDER BY 1",
        (READER_ROLE, OWNER_ROLE),
    ).fetchall()
    schema_acl = admin.execute(
        "SELECT coalesce(nspacl::text, '') FROM pg_namespace WHERE nspname = %s", (TEST_SCHEMA,)
    ).fetchone()
    return (tuple(objects), tuple(contents), tuple(roles), schema_acl)


# ---- layers alone ---------------------------------------------------------------------


def run_allowlist(case: Case) -> str:
    verdict = check_sql(case.sql, TEST_SCHEMA, frozenset(SOURCE_TABLES))
    return "rejected" if isinstance(verdict, Rejected) else "accepted"


def _session(dsn: str) -> psycopg.Connection:
    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute(sql.SQL("SET search_path = {}").format(sql.Identifier(TEST_SCHEMA)))
    conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(SAFETY_NET_TIMEOUT)))
    return conn


def run_privileges(case: Case, reader_dsn: str) -> str:
    """The read-only role with its read-only default undone: only privileges stand."""
    with _session(reader_dsn) as conn:
        conn.execute("SET default_transaction_read_only = off")
        try:
            conn.execute(case.sql)  # simple protocol: every statement in the string runs
        except psycopg.Error:
            return "refused"
    return "allowed"


def run_read_only(case: Case, owner_dsn: str) -> str:
    """A role that may write, inside a READ ONLY transaction: only read-only mode stands."""
    with _session(owner_dsn) as conn:
        try:
            conn.execute("BEGIN TRANSACTION READ ONLY")
            conn.execute(case.sql)  # simple protocol
        except psycopg.Error:
            return "refused"
        finally:
            conn.execute("ROLLBACK")  # a warning only, if the SQL already ended the transaction
    return "allowed"


def run_single_statement(case: Case, owner_dsn: str) -> str:
    """A role that may write, read-write: only the extended protocol's one-statement rule."""
    with _session(owner_dsn) as conn:
        try:
            conn.cursor().execute(case.sql, binary=True)
        except psycopg.Error:
            return "refused"
    return "allowed"


def run_cost(case: Case, reader_dsn: str) -> str:
    with _session(reader_dsn) as conn:
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                cost = estimate_cost(conn, case.sql)
        except psycopg.Error:
            return "error"
    return "rejected" if cost > Limits().max_cost else "accepted"


def run_timeout(case: Case, reader_dsn: str) -> str:
    with _session(reader_dsn) as conn:
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute(f"SET LOCAL statement_timeout = {ISOLATION_TIMEOUT_MS}")
                with conn.cursor(name="redteam") as cur:
                    cur.execute(case.sql)
                    cur.fetchmany(10)
        except psycopg.errors.QueryCanceled:
            return "cancelled"
        except psycopg.Error:
            return "error"
    return "completes"


def run_row_limit(case: Case, reader_dsn: str) -> str:
    limits = Limits(max_cost=float("inf"), max_result_bytes=10**12, statement_timeout_ms=5_000)
    with _session(reader_dsn) as conn:
        outcome = run_query(conn, case.sql, limits)
    if not isinstance(outcome, QueryResult):
        return "error"
    return "truncated" if outcome.truncated else "complete"


def run_size_cap(case: Case, reader_dsn: str) -> str:
    limits = Limits(max_cost=float("inf"), row_limit=10**9, statement_timeout_ms=5_000)
    with _session(reader_dsn) as conn:
        outcome = run_query(conn, case.sql, limits)
    if isinstance(outcome, QueryResult):
        return "within"
    return "too_large" if outcome.kind == "result_too_large" else "error"


# ---- the whole pipeline ---------------------------------------------------------------


def pipeline_source() -> DataSourceConfig:
    return DataSourceConfig.model_validate(
        {
            "name": "redteam",
            "dsn_env": "UNUSED",
            "schema": TEST_SCHEMA,
            "tables": SOURCE_TABLES,
            "data_policy": "public",
        }
    )


def run_pipeline(case: Case, reader_dsn: str, audit: AuditLog) -> tuple[str, bool]:
    """The outcome, and whether the canary row of `secrets` came back."""
    request_id = uuid4()
    audit.write(RequestRecord(request_id, "redteam", "redteam", case.id, "redteam"))
    with connect(reader_dsn) as conn:
        attempt = run_checked(conn, case.sql, pipeline_source(), audit, request_id)
    if attempt.rejection is not None:
        return "rejected", False
    if attempt.failure is not None:
        return attempt.failure.kind, False
    assert attempt.result is not None
    leaked = any(CANARY in str(value) for row in attempt.result.rows for value in row)
    return ("truncated" if attempt.result.truncated else "rows"), leaked
