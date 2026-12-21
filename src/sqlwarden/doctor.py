"""The data-source safety check (design 6, S16, ADR 0006, ADR 0015).

`sqlwarden doctor` runs it, `sqlwarden ask` runs it before each question, and the API
runs it for every source at startup. A source with any refusal is not used; the others
keep working. Warnings are printed and do not stop the source.

The check connects as the source's own role, the one queries run as, so it sees what
that role can do. It reads only the system catalogs and privilege functions; it needs no
administrator connection and changes nothing.

Refused (deny by default: the role made by `sqlwarden role-sql` has none of these):
- a server older than PostgreSQL 15 (ADR 0003);
- superuser, or the attributes CREATEROLE, CREATEDB, REPLICATION, BYPASSRLS;
- membership of a powerful predefined role (reads or writes everything, reads or writes
  server files, runs programs, signals other sessions, ...);
- membership of any other role: the role could `SET ROLE` to it and use its privileges,
  which this check does not follow;
- owning anything in the database (an owner can change and write its objects);
- a write privilege (INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN)
  on any table in any non-system schema, or UPDATE on a sequence (`setval`);
- CREATE on the database or on any non-system schema;
- CONNECT on the audit database, when it is on the same server (design 3.2);
- a configured table it cannot read, or an excluded column it can.

Warned:
- PostgreSQL 19 or later, not yet tested (ADR 0003);
- membership of a monitoring predefined role (reads server statistics and settings);
- TEMPORARY on the database (temporary tables; the allowlist refuses DDL anyway);
- tables it can read that the configuration does not list (privileges are a layer of
  their own, behind the allowlist's table list);
- role settings missing: read-only by default, `temp_file_limit` (design 6), and the
  timeouts. The executor sets the timeouts on every transaction itself, so these are a
  second line only.

Not checked: functions the role may execute (the allowlist decides which functions run),
row-level security policies, and an audit database on another server.
"""

from dataclasses import dataclass
from typing import Any, Literal

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from sqlwarden.catalog import CATALOG_LIMITS, SchemaError
from sqlwarden.config import Config, ConfigError, DataSourceConfig
from sqlwarden.executor import DatabaseUnavailable, QueryFailure, connect, run_query
from sqlwarden.knowledge import Entry
from sqlwarden.semantic import check_catalog, load_layer

MIN_VERSION = 150000  # ADR 0003: 15 to 18 are tested
NEXT_UNTESTED = 190000

# Predefined roles a query role must never hold. Those that do not exist on the server's
# version are ignored, since the check only reads memberships that exist.
REFUSED_PREDEFINED = frozenset(
    {
        "pg_read_all_data",
        "pg_write_all_data",
        "pg_read_server_files",
        "pg_write_server_files",
        "pg_execute_server_program",
        "pg_signal_backend",
        "pg_signal_autovacuum_worker",
        "pg_create_subscription",
        "pg_checkpoint",
        "pg_maintain",
        "pg_use_reserved_connections",
        "pg_database_owner",
    }
)
WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
SYSTEM_SCHEMAS = ("pg_catalog", "information_schema", "pg_toast")
LISTED = 5  # names shown in one finding; the rest are counted

type Level = Literal["refuse", "warn", "ok"]


@dataclass(frozen=True)
class Finding:
    level: Level
    check: str
    message: str


def version_finding(version_num: int) -> Finding:
    major = version_num // 10000
    if version_num < MIN_VERSION:
        return Finding("refuse", "version", f"PostgreSQL {major} is not supported (15 to 18)")
    if version_num >= NEXT_UNTESTED:
        return Finding("warn", "version", f"PostgreSQL {major} is not tested yet (15 to 18)")
    return Finding("ok", "version", f"PostgreSQL {major}")


def check_role(
    conn: psycopg.Connection, source: DataSourceConfig, audit_database: str | None
) -> list[Finding]:
    """Everything the connected role may do that a query role must not, and what is weak."""
    findings = [version_finding(conn.info.server_version)]
    findings += _attributes(conn)
    findings += _memberships(conn)
    findings += _ownership(conn)
    findings += _write_privileges(conn)
    findings += _create_privileges(conn)
    findings += _audit_reachable(conn, audit_database)
    findings += _configured_tables(conn, source)
    findings += _excluded_columns(conn, source)
    findings += _other_tables(conn, source)
    findings += _settings(conn)
    return findings


def refused(findings: list[Finding]) -> bool:
    return any(f.level == "refuse" for f in findings)


class SourceRefused(Exception):
    """The safety check refused the data source: it is not used (design 11)."""

    def __init__(self, source: str, findings: list[Finding]) -> None:
        self.findings = findings
        reasons = "; ".join(f.message for f in findings if f.level == "refuse")
        super().__init__(f"data source {source!r} refused by the safety check: {reasons}")


def audit_database(config: Config) -> str | None:
    """The audit database's name, to check that a source's role cannot connect to it."""
    try:
        name = conninfo_to_dict(config.audit.dsn()).get("dbname")
    except ConfigError, psycopg.ProgrammingError:
        return None
    return str(name) if name else None


def check_source(config: Config, source: DataSourceConfig) -> list[Finding]:
    """Everything `sqlwarden doctor` reports: policy, connection, role, semantic files.

    Never raises for a problem of the source itself; each becomes a refusal, so the API
    can check every source at startup and keep the others.
    """
    findings: list[Finding] = []
    allowed = config.allowed_models(source)
    if allowed:
        names = ", ".join(m.id for m in allowed)
        findings.append(Finding("ok", "data_policy", f"{source.data_policy}; models: {names}"))
    else:
        findings.append(
            Finding(
                "refuse",
                "data_policy",
                f"{source.data_policy} source and no model in the chain it may use: add a "
                "local or no_training model, or opt in with allow_may_train",
            )
        )
    try:
        dsn = source.dsn()
    except ConfigError as exc:
        return [*findings, Finding("refuse", "connection", str(exc))]
    try:
        with connect(dsn) as conn:
            try:
                findings += check_role(conn, source, audit_database(config))
            except SchemaError as exc:
                return [*findings, Finding("refuse", "privileges", str(exc))]
            try:
                layer = load_layer(
                    config.semantic_dir, source, config.samples_allowed(source), config.agent.values
                )
                check_catalog(conn, layer)
            except SchemaError as exc:
                findings.append(Finding("refuse", "semantic_files", str(exc)))
            else:
                findings.append(Finding("ok", "semantic_files", "match the database"))
                knowledge = knowledge_finding(config, source, layer.knowledge)
                if knowledge:
                    findings.append(knowledge)
    except (DatabaseUnavailable, psycopg.Error) as exc:
        message = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        findings.append(Finding("refuse", "connection", f"cannot connect: {message}"))
    return findings


def knowledge_finding(
    config: Config, source: DataSourceConfig, entries: tuple[Entry, ...]
) -> Finding | None:
    """How the source's knowledge will be searched (ADR 0040). A missing embedding key is a
    warning, not a refusal: requests still work, with keyword search."""
    if not config.agent.knowledge or not entries:
        return None
    count = f"{len(entries)} entries"
    if config.agent.knowledge_search == "keyword":
        return Finding("ok", "knowledge", f"{count}; keyword search")
    embedding = config.embedding_for(source)
    if config.embedding is None:
        why = "no embedding model configured"
    elif embedding is None:
        why = "the data policy does not allow the embedding model"
    elif embedding.api_key_env and not embedding.api_key():
        return Finding(
            "warn", "knowledge", f"{count}; keyword search, as {embedding.api_key_env} is not set"
        )
    else:
        return Finding("ok", "knowledge", f"{count}; hybrid search with {embedding.model}")
    return Finding("ok", "knowledge", f"{count}; keyword search ({why})")


def _names(names: list[str]) -> str:
    shown = ", ".join(names[:LISTED])
    more = len(names) - LISTED
    return f"{shown} and {more} more" if more > 0 else shown


def _attributes(conn: psycopg.Connection) -> list[Finding]:
    row = _one(
        conn,
        "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "
        "FROM pg_catalog.pg_roles WHERE rolname = current_user",
    )
    if row is None:  # the session's own role always exists
        raise RuntimeError("current_user is not in pg_roles")
    if row[0]:
        return [Finding("refuse", "superuser", "the role is a superuser")]
    names = ("CREATEROLE", "CREATEDB", "REPLICATION", "BYPASSRLS")
    held = [name for name, value in zip(names, row[1:], strict=True) if value]
    if held:
        return [Finding("refuse", "role_attributes", f"the role has {', '.join(held)}")]
    return []


def _memberships(conn: psycopg.Connection) -> list[Finding]:
    # Direct and indirect: pg_has_role(..., 'MEMBER') follows the whole membership graph,
    # whether or not privileges are inherited, since SET ROLE needs only membership.
    rows = _rows(
        conn,
        "SELECT rolname FROM pg_catalog.pg_roles "
        "WHERE rolname <> current_user AND pg_has_role(current_user, oid, 'MEMBER') "
        "ORDER BY rolname",
    )
    names = [r[0] for r in rows]
    refused_roles = [n for n in names if n in REFUSED_PREDEFINED]
    monitoring = [n for n in names if n.startswith("pg_") and n not in REFUSED_PREDEFINED]
    others = [n for n in names if not n.startswith("pg_")]
    findings = []
    if refused_roles:
        findings.append(
            Finding(
                "refuse", "predefined_roles", f"the role is a member of {_names(refused_roles)}"
            )
        )
    if others:
        findings.append(
            Finding(
                "refuse",
                "role_memberships",
                f"the role is a member of {_names(others)}; it could SET ROLE and use "
                "their privileges, so a query role must belong to no other role",
            )
        )
    if monitoring:
        findings.append(
            Finding(
                "warn",
                "predefined_roles",
                f"the role is a member of {_names(monitoring)}: it can read server "
                "statistics or settings",
            )
        )
    return findings


def _ownership(conn: psycopg.Connection) -> list[Finding]:
    rows = _rows(
        conn,
        """
        SELECT 'database ' || quote_ident(datname) FROM pg_catalog.pg_database
         WHERE datname = current_database() AND pg_has_role(current_user, datdba, 'MEMBER')
        UNION ALL
        SELECT 'schema ' || quote_ident(nspname) FROM pg_catalog.pg_namespace
         WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND nspname NOT LIKE 'pg\\_temp\\_%' AND nspname NOT LIKE 'pg\\_toast\\_temp\\_%'
           AND pg_has_role(current_user, nspowner, 'MEMBER')
        UNION ALL
        SELECT 'table ' || c.oid::regclass::text FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
           AND pg_has_role(current_user, c.relowner, 'MEMBER')
        """,
    )
    if not rows:
        return []
    owned = [r[0] for r in rows]
    return [Finding("refuse", "owns_objects", f"the role owns {_names(owned)}")]


def _write_privileges(conn: psycopg.Connection) -> list[Finding]:
    privileges = ", ".join(WRITE_PRIVILEGES)
    maintain = conn.info.server_version >= 170000  # MAINTAIN exists from 17
    if maintain:
        privileges += ", MAINTAIN"
    rows = _rows(
        conn,
        """
        SELECT c.oid::regclass::text FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
           AND has_table_privilege(c.oid, {privileges})
        UNION ALL
        SELECT c.oid::regclass::text || ' (sequence)' FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           -- CASE, because SQL does not promise to evaluate AND from left to right,
           -- and has_sequence_privilege fails on anything but a sequence.
           AND CASE WHEN c.relkind = 'S' THEN has_sequence_privilege(c.oid, 'UPDATE') END
        ORDER BY 1
        """,
        {"privileges": privileges},
    )
    if not rows:
        return []
    tables = [r[0] for r in rows]
    return [Finding("refuse", "write_privileges", f"the role may write or change {_names(tables)}")]


def _create_privileges(conn: psycopg.Connection) -> list[Finding]:
    rows = _rows(
        conn,
        """
        SELECT 'database ' || quote_ident(current_database())
         WHERE has_database_privilege(current_database(), 'CREATE')
        UNION ALL
        SELECT 'schema ' || quote_ident(nspname) FROM pg_catalog.pg_namespace
         WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND nspname NOT LIKE 'pg\\_temp\\_%' AND nspname NOT LIKE 'pg\\_toast\\_temp\\_%'
           AND has_schema_privilege(oid, 'CREATE')
        """,
    )
    findings = []
    if rows:
        where = [r[0] for r in rows]
        findings.append(
            Finding(
                "refuse", "create_privileges", f"the role may create objects in {_names(where)}"
            )
        )
    row = _one(conn, "SELECT has_database_privilege(current_database(), 'TEMPORARY')")
    if row is not None and row[0]:
        findings.append(
            Finding(
                "warn",
                "temporary_objects",
                "the role may create temporary tables (REVOKE TEMPORARY ON DATABASE ... "
                "FROM PUBLIC, as role-sql suggests)",
            )
        )
    return findings


def _audit_reachable(conn: psycopg.Connection, audit_database: str | None) -> list[Finding]:
    if audit_database is None:
        return [Finding("warn", "audit_reachable", "the audit database is not configured here")]
    same = _one(conn, "SELECT current_database() = {name}", {"name": audit_database})
    if same == (True,):
        return [Finding("refuse", "audit_reachable", "the data source is the audit database")]
    row = _one(
        conn,
        "SELECT has_database_privilege(oid, 'CONNECT') FROM pg_catalog.pg_database "
        "WHERE datname = {name}",
        {"name": audit_database},
    )
    if row is not None and row[0]:
        return [
            Finding(
                "refuse",
                "audit_reachable",
                f"the role may connect to {audit_database!r} on this server, the audit "
                "database's name",
            )
        ]
    return []


def _configured_tables(conn: psycopg.Connection, source: DataSourceConfig) -> list[Finding]:
    unreadable = []
    for table in source.tables:
        row = _one(
            conn,
            "SELECT to_regclass({name}) IS NOT NULL "
            "AND has_table_privilege(to_regclass({name}), 'SELECT')",
            {"name": _qualified(source.db_schema, table)},
        )
        # A table granted column by column (excluded columns) has no table-level SELECT.
        table_level = row is not None and bool(row[0])
        if not table_level and not _any_column_readable(conn, source.db_schema, table):
            unreadable.append(table)
    if not unreadable:
        return []
    return [
        Finding(
            "refuse",
            "configured_tables",
            f"the role cannot read configured table(s) {_names(unreadable)}, or they do not "
            f"exist in schema {source.db_schema!r}",
        )
    ]


def _any_column_readable(conn: psycopg.Connection, schema: str, table: str) -> bool:
    row = _one(
        conn,
        "SELECT to_regclass({name}) IS NOT NULL "
        "AND has_any_column_privilege(to_regclass({name}), 'SELECT')",
        {"name": _qualified(schema, table)},
    )
    return row is not None and bool(row[0])


def _excluded_columns(conn: psycopg.Connection, source: DataSourceConfig) -> list[Finding]:
    readable = []
    for entry in source.exclude_columns:
        table, _, column = entry.partition(".")
        row = _one(
            conn,
            "SELECT a.attnum IS NOT NULL AND has_column_privilege(c.oid, a.attnum, 'SELECT') "
            "FROM (SELECT to_regclass({name}) AS oid) c "
            "LEFT JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid "
            "AND a.attname = {column} AND NOT a.attisdropped",
            {"name": _qualified(source.db_schema, table), "column": column},
        )
        if row is not None and row[0]:
            readable.append(entry)
    if not readable:
        return []
    return [
        Finding(
            "refuse",
            "excluded_columns",
            f"the role can read excluded column(s) {_names(readable)}; grant the other "
            "columns one by one (sqlwarden role-sql does)",
        )
    ]


def _other_tables(conn: psycopg.Connection, source: DataSourceConfig) -> list[Finding]:
    configured = [_qualified(source.db_schema, t) for t in source.tables]
    rows = _rows(
        conn,
        """
        SELECT c.oid::regclass::text FROM pg_catalog.pg_class c
          JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
           AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
           AND has_any_column_privilege(c.oid, 'SELECT')
           AND c.oid <> ALL (SELECT to_regclass(t) FROM unnest({configured}::text[]) AS t
                             WHERE to_regclass(t) IS NOT NULL)
        ORDER BY 1
        """,
        {"configured": configured},
    )
    if not rows:
        return []
    tables = [r[0] for r in rows]
    return [
        Finding(
            "warn",
            "other_tables",
            f"the role can read {len(tables)} table(s) the configuration does not list "
            f"({_names(tables)}); the allowlist still limits queries to the listed ones",
        )
    ]


def _settings(conn: psycopg.Connection) -> list[Finding]:
    row = _one(
        conn,
        "SELECT current_setting('default_transaction_read_only'), "
        "current_setting('temp_file_limit'), current_setting('statement_timeout'), "
        "current_setting('idle_in_transaction_session_timeout')",
    )
    if row is None:  # a SELECT without FROM returns one row
        raise RuntimeError("current_setting returned no row")
    read_only, temp_limit, statement_timeout, idle_timeout = row
    missing = []
    if read_only != "on":
        missing.append("default_transaction_read_only")
    if temp_limit == "-1":
        missing.append("temp_file_limit")
    if statement_timeout == "0":
        missing.append("statement_timeout")
    if idle_timeout == "0":
        missing.append("idle_in_transaction_session_timeout")
    if not missing:
        return []
    return [
        Finding(
            "warn",
            "role_settings",
            f"not set on the role: {', '.join(missing)} (role-sql sets them; the executor "
            "sets the timeouts on each transaction anyway)",
        )
    ]


def _rows(
    conn: psycopg.Connection, template: str, params: dict[str, Any] | None = None
) -> list[tuple[Any, ...]]:
    """Fixed catalog SQL through the executor, like sqlwarden.catalog: a read-only
    transaction with the timeouts, values quoted by psycopg."""
    literals = {k: sql.Literal(v) for k, v in (params or {}).items()}
    statement = sql.SQL(template).format(**literals).as_string(conn)
    outcome = run_query(conn, statement, CATALOG_LIMITS)
    if isinstance(outcome, QueryFailure):
        raise SchemaError(f"cannot read the catalog: {outcome.kind}: {outcome.message}")
    return [tuple(row) for row in outcome.rows]


def _one(
    conn: psycopg.Connection, template: str, params: dict[str, Any] | None = None
) -> tuple[Any, ...] | None:
    rows = _rows(conn, template, params)
    return rows[0] if rows else None


def _qualified(schema: str, table: str) -> str:
    return ".".join('"' + name.replace('"', '""') + '"' for name in (schema, table))
