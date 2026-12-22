"""Command line: `role-sql`, `init`, `doctor`, `ask`, `retry` and `serve` (design 6).

- `role-sql` prints the SQL for a source's read-only role (ADR 0006, ADR 0015). It runs
  nothing and needs no administrator credentials: an administrator reviews and runs it.
  The role and database names come from the source's connection string when it is set,
  or from `--role` and `--database`. Changes that affect every role (revoking PUBLIC
  defaults) are printed commented out, for the administrator to decide.
- `doctor` runs the safety check on one source, or on every source (sqlwarden.doctor):
  data policy, connection, the role's privileges and the semantic files.
- `audit-setup` creates or upgrades the audit tables and the insert-only writer role, for
  a setup that owns its audit database (deploy/compose.yaml). It connects with the
  administrator DSN in `SQLWARDEN_AUDIT_ADMIN_DSN`; the writer role and its password are
  taken from the configured audit DSN, so they match what sqlwarden connects with.
- `serve` starts the HTTP API (sqlwarden.api) with Uvicorn, on 127.0.0.1:8000 unless
  told otherwise. There is no authentication in v1 (ADR 0015): any other address is
  allowed, with a warning.

- `init` drafts the source's semantic file from the catalog with the source's read-only
  role, and lists the columns it sampled so the owner can review them (design 6). It
  writes the overrides starter only if there is none, so hand edits are never lost.
  When samples are allowed it also writes the value index (ADR 0019), from the same
  columns; when they are not, it removes an old index.
- `ask` answers with the agent (link, generate, repair; ADR 0005) on the configured
  model chain (design 5): the data policy removes the models the source may not use
  before any call, and every move along the chain is printed with its reason, so a
  fallback is never silent. Before the request, the semantic files are checked against
  the configuration and the database.

- `retry` asks a question again from the token `ask` printed, on the model after the one
  that answered, or on the same model if it was the last (ADR 0029). Both commands need
  `SQLWARDEN_RETRY_KEY`: a command line process ends with its answer, so a random key
  would make a token nobody can use. The API reads the same variable, so a token from
  one works with the other.

`ask` and `retry` also run the role part of the safety check before each question, and
refuse an over-privileged source the same way the API does at startup (S16).

Exit codes: `ask` and `retry` return 0 when rows are returned, 1 when the query was
rejected or failed, and 2 when the request could not be made (configuration, semantic
files, a source refused by the safety check, no allowed or no remaining model, database
or audit log unavailable, a retry token changed or expired). A request that reaches its
call, paid-call or time limit returns 1, like a failed query. `doctor` returns 0 when
every checked source is usable and 1 otherwise.
"""

import argparse
import logging
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from psycopg.conninfo import conninfo_to_dict

from sqlwarden.agent import answer
from sqlwarden.answer import Answer, SourceNotAllowed, check_source_allowed
from sqlwarden.audit import AuditUnavailable, PostgresAuditLog, set_up
from sqlwarden.catalog import SchemaError
from sqlwarden.config import Config, ConfigError, ModelConfig, load_config
from sqlwarden.doctor import (
    Finding,
    SourceRefused,
    audit_database,
    check_role,
    check_source,
    refused,
)
from sqlwarden.executor import DatabaseUnavailable, connect
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import Provider, ProviderError
from sqlwarden.retry import KEY_ENV, InvalidToken, Signer
from sqlwarden.roles import public_revoke_sql, read_only_role_sql
from sqlwarden.router import RetryOf, Router
from sqlwarden.safety.pipeline import Attempt
from sqlwarden.semantic import (
    build_values,
    check_catalog,
    generate,
    load_layer,
    overrides_path,
    write_generated,
    write_values,
)
from sqlwarden.service import ReviewNotConfigured, settings_for

MAX_ROWS_SHOWN = 50
LOOPBACK = ("127.0.0.1", "::1", "localhost")
AUDIT_ADMIN_ENV = "SQLWARDEN_AUDIT_ADMIN_DSN"


def main(
    argv: Sequence[str] | None = None,
    provider_factory: Callable[[ModelConfig], Provider] = create_provider,
) -> int:
    parser = argparse.ArgumentParser(
        prog="sqlwarden", description="Safe text-to-SQL for PostgreSQL."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    role_parser = commands.add_parser("role-sql", help="print SQL for a source's read-only role")
    role_parser.add_argument("source", help="data source name from the configuration")
    role_parser.add_argument("--role", help="default: the user of the source's DSN")
    role_parser.add_argument("--database", help="default: the database of the source's DSN")
    init_parser = commands.add_parser("init", help="draft a data source's semantic file")
    init_parser.add_argument("source", help="data source name from the configuration")
    doctor_parser = commands.add_parser("doctor", help="run the safety check on data sources")
    doctor_parser.add_argument("source", nargs="?", help="default: every data source")
    ask_parser = commands.add_parser("ask", help="answer one question about a data source")
    ask_parser.add_argument("source", help="data source name from the configuration")
    ask_parser.add_argument("question")
    ask_parser.add_argument("--evidence", help="optional hint, such as BIRD's evidence")
    setup_parser = commands.add_parser("audit-setup", help="create the audit tables and role")
    retry_parser = commands.add_parser("retry", help="ask again on the next model")
    retry_parser.add_argument("token", help="the retry token printed by ask")
    for chooser in (ask_parser, retry_parser):
        chooser.add_argument(
            "--review",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="have a second model check the answer; default: the configuration's",
        )
    serve_parser = commands.add_parser("serve", help="start the HTTP API")
    serve_parser.add_argument("--host", default="127.0.0.1", help="default: 127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8000, help="default: 8000")
    mcp_parser = commands.add_parser(
        "mcp", help="serve MCP clients over standard input and output (needs sqlwarden[mcp])"
    )
    subs = (
        role_parser, init_parser, doctor_parser, setup_parser, ask_parser, retry_parser,
        serve_parser, mcp_parser,
    )  # fmt: skip
    for sub in subs:
        sub.add_argument(
            "--config", type=Path, default=Path("sqlwarden.yaml"), help="default: sqlwarden.yaml"
        )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        if args.command == "role-sql":
            return _role_sql(config, args)
        if args.command == "init":
            return _init(config, args.source)
        if args.command == "doctor":
            return _doctor(config, args.source)
        if args.command == "serve":
            return _serve(config, args, provider_factory)
        if args.command == "mcp":
            return _mcp(config)
        if args.command == "audit-setup":
            return _audit_setup(config)
        if args.command == "retry":
            signer = _signer()
            if signer is None:
                raise ConfigError(f"{KEY_ENV} is not set: it must be the key that made the token")
            token = signer.read(args.token)
            earlier = RetryOf(token.request_id, token.model_id)
            return _ask(
                config, token.source, token.question, token.evidence, provider_factory, earlier,
                args.review,
            )  # fmt: skip
        return _ask(
            config, args.source, args.question, args.evidence, provider_factory, review=args.review
        )
    except AuditUnavailable as exc:
        print(f"error: {exc}. Nothing runs without the audit log.", file=sys.stderr)
        return 2
    except (
        ConfigError,
        SourceNotAllowed,
        SourceRefused,
        InvalidToken,
        ReviewNotConfigured,
        SchemaError,
        ProviderError,
        DatabaseUnavailable,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _role_sql(config: Config, args: argparse.Namespace) -> int:
    source = config.data_source(args.source)
    role, database = args.role, args.database
    if role is None or database is None:
        try:
            parts = conninfo_to_dict(source.dsn())
        except ConfigError as exc:
            raise ConfigError(f"{exc}; or give --role and --database") from exc
        role = role or parts.get("user")
        database = database or parts.get("dbname")
    if not role or not database:
        raise ConfigError("the DSN names no user or database; give --role and --database")
    statements = read_only_role_sql(
        str(role),
        str(database),
        source.db_schema,
        source.tables,
        source.limits,
        exclude_columns=source.exclude_columns,
    )
    print(f"-- Read-only role for data source {source.name!r}. Review, then run as an")
    print("-- administrator. Running it again repairs a drifted role.")
    for statement in statements:
        print(f"{statement.as_string(None)};")
    print(f"-- Then set a password: ALTER ROLE {_quoted(str(role))} PASSWORD '...';")
    print("-- Optional, and it affects every role: revoke defaults PUBLIC has. The safety")
    print("-- check refuses CREATE on the schema and warns about TEMPORARY.")
    for statement in public_revoke_sql(str(database), source.db_schema):
        print(f"-- {statement.as_string(None)};")
    return 0


def _quoted(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _doctor(config: Config, source_name: str | None) -> int:
    sources = [config.data_source(source_name)] if source_name is not None else config.data_sources
    usable = True
    for source in sources:
        findings = check_source(config, source)
        bad = refused(findings)
        usable = usable and not bad
        print(f"{source.name}: {'refused' if bad else 'usable'}")
        for finding in findings:
            print(f"  {finding.level:<6}  {finding.check}: {finding.message}")
    return 0 if usable else 1


def _serve(
    config: Config, args: argparse.Namespace, provider_factory: Callable[[ModelConfig], Provider]
) -> int:
    import uvicorn  # only the server needs it

    from sqlwarden.api import create_app

    if args.host not in LOOPBACK:
        print(
            f"warning: listening on {args.host}: there is no authentication (ADR 0015), so "
            "anyone who can reach this address can query every usable data source",
            file=sys.stderr,
        )
    app = create_app(config, provider_factory)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def _mcp(config: Config) -> int:
    # Standard output carries the protocol, so everything else goes to standard error.
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    try:
        from sqlwarden.mcp_server import run
    except ModuleNotFoundError as exc:
        if exc.name != "mcp" and not (exc.name or "").startswith("mcp."):
            raise
        print(
            "error: the MCP server needs the extra: pip install 'sqlwarden[mcp]'", file=sys.stderr
        )
        return 2
    run(config)
    return 0


def _audit_setup(config: Config) -> int:
    admin = os.environ.get(AUDIT_ADMIN_ENV)
    if not admin:
        raise ConfigError(
            f"{AUDIT_ADMIN_ENV} is not set: an administrator DSN of the audit database"
        )
    try:
        role = set_up(admin, config.audit.dsn())
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    print(f"audit tables ready; {role} may only INSERT")
    return 0


def _init(config: Config, source_name: str) -> int:
    source = config.data_source(source_name)
    samples = config.samples_allowed(source)
    had_overrides = overrides_path(config.semantic_dir, source.name).exists()
    with connect(source.dsn()) as conn:
        file = generate(conn, source, samples=samples)
        index = build_values(conn, source, file) if samples else None
    path = write_generated(config.semantic_dir, file)
    print(f"wrote {path}")
    values = write_values(config.semantic_dir, index, source.name)
    overrides = overrides_path(config.semantic_dir, source.name)
    print(f"{'kept' if had_overrides else 'created'} {overrides}")
    sampled = [f"{t.name}.{c.name}" for t in file.tables for c in t.columns if c.samples]
    if not samples:
        print("sample values: off for this source")
    else:
        print(f"sampled columns ({len(sampled)}), review them and exclude sensitive ones:")
        for name in sampled:
            print(f"  {name}")
    if index is not None and values is not None:
        indexed = [c for c in index.columns if c.skipped is None]
        print(
            f"wrote {values}: distinct values of {len(indexed)} text columns "
            f"({len(index.columns) - len(indexed)} skipped)"
        )
        for c in index.columns:
            if c.skipped:
                print(f"  skipped {c.table}.{c.column}: {c.skipped}")
    return 0


def _ask(
    config: Config,
    source_name: str,
    question: str,
    evidence: str | None,
    provider_factory: Callable[[ModelConfig], Provider],
    retry: RetryOf | None = None,
    review: bool | None = None,
) -> int:
    source = config.data_source(source_name)
    check_source_allowed(config, source)
    settings = settings_for(config, review)
    signer = _signer()
    router = Router(config, provider_factory)
    with PostgresAuditLog(config.audit.dsn()) as audit:
        layer = load_layer(
            config.semantic_dir, source, config.samples_allowed(source), config.agent.values
        )
        with connect(source.dsn()) as conn:
            _check_role(conn, config, source.name)
            check_catalog(conn, layer)
        result = answer(
            config, source.name, question, router, audit, layer, evidence, retry=retry,
            settings=settings,
        )  # fmt: skip
    _print_answer(result)
    if signer is None:
        print(f"note: set {KEY_ENV} to get a retry token", file=sys.stderr)
    else:
        token = signer.issue(result.request_id, source.name, question, evidence, result.model_id)
        print(f"retry on the next model: sqlwarden retry {token}")
    return 0 if result.result is not None else 1


def _signer() -> Signer | None:
    """The retry signer from SQLWARDEN_RETRY_KEY; never a random key (see the module)."""
    key = os.environ.get(KEY_ENV)
    if not key:
        return None
    try:
        return Signer(key.encode())
    except ConfigError as exc:
        raise ConfigError(f"{KEY_ENV}: {exc}") from exc


def _check_role(conn: Any, config: Config, source_name: str) -> None:
    findings = check_role(conn, config.data_source(source_name), audit_database(config))
    if refused(findings):
        raise SourceRefused(source_name, findings)
    for finding in _warnings(findings):
        print(f"warning: {finding.message}", file=sys.stderr)


def _warnings(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if f.level == "warn"]


def _print_answer(r: Answer) -> None:
    print(f"request: {r.request_id}")
    if r.retry_of is not None:
        print(f"retry of: {r.retry_of}")
    print(f"model: {r.model_id}")
    for note in r.route:
        detail = note.detail.removeprefix(f"{note.model_id}: ")
        reason = f"{note.reason}: {detail}" if detail else note.reason
        print(f"  {note.model_id} {note.action} ({reason})")
    if r.linking is not None:
        if r.linking.fallback:
            print(f"linking: fell back to the whole schema ({r.linking.fallback})")
        else:
            print(f"linking: {', '.join(r.linking.tables)}")
    if r.model_output_truncated:
        print("note: a reply reached the output limit and may be cut short")
    if r.context_dropped:
        print(f"note: left out to fit the model's context: {', '.join(r.context_dropped)}")
    for number, attempt in enumerate(r.attempts, start=1):
        if attempt is not r.final:
            print(f"attempt {number}: {_attempt_problem(attempt)}")
    if r.review is not None:
        verdicts = ", then ".join(r.review.verdicts) or "no verdict"
        print(f"review: {r.review.status.replace('_', ' ')} ({verdicts}): {r.review.detail}")
    if r.final is None:
        print(f"stopped before any attempt ({r.stop_reason}): {r.stop_detail}")
        return
    if r.rejection is not None:
        print(f"SQL from the model:\n{_indent(r.sql_from_model or '')}")
        print(f"rejected by the allowlist ({r.rejection.reason}): {r.rejection.detail}")
        _print_stop(r)
        return
    print(f"SQL:\n{_indent(r.sql_executed or '')}")
    if r.failure is not None:
        print(f"stopped before a result ({r.failure.kind}): {r.failure.message}")
        _print_stop(r)
        return
    res = r.result
    if res is None:
        return
    flag = " (truncated at the row limit)" if res.truncated else ""
    cost = f"estimated cost {res.estimated_cost:,.0f}"
    print(f"rows: {len(res.rows)}{flag}, {res.duration_ms} ms, {cost}")
    print(_table(res.columns, res.rows[:MAX_ROWS_SHOWN]))
    if len(res.rows) > MAX_ROWS_SHOWN:
        print(f"... {len(res.rows) - MAX_ROWS_SHOWN} more rows not shown")


def _print_stop(r: Answer) -> None:
    messages = {
        "unsafe": "not repaired: a write or a statement that is not a query stops the request",
        "not_repairable": "not repaired",
        "attempt_limit": f"stopped after {len(r.attempts)} attempts",
        "repeated": "stopped: the model repeated its previous SQL",
        "request_limit": f"stopped by a per-request limit: {r.stop_detail}",
    }
    if r.stop_reason in messages:
        print(messages[r.stop_reason])


def _attempt_problem(a: Attempt) -> str:
    if a.rejection is not None:
        return f"rejected ({a.rejection.reason}): {a.rejection.detail}"
    if a.failure is not None:
        return f"{a.failure.kind}: {a.failure.message}"
    return "rows"


def _indent(text: str) -> str:
    return "\n".join("  " + line for line in text.splitlines())


def _table(columns: tuple[str, ...], rows: list[tuple[Any, ...]]) -> str:
    cells = [list(columns)] + [["NULL" if v is None else str(v) for v in row] for row in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(columns))]
    lines = [" | ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)) for row in cells]
    lines.insert(1, "-+-".join("-" * w for w in widths))
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
