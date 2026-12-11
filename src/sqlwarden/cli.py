"""Command line: `sqlwarden init <source>` and `sqlwarden ask <source> "<question>"`.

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

The other commands of the design (`role-sql`, `doctor`) arrive in later milestones.
Exit codes: 0 rows returned, 1 the query was rejected or failed, 2 the request could
not be made (configuration, semantic files, no allowed or no remaining model, database
or audit log unavailable). A request that reaches its call, paid-call or time limit
returns 1, like a failed query.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from sqlwarden.agent import answer
from sqlwarden.answer import Answer, SourceNotAllowed, check_source_allowed
from sqlwarden.audit import AuditUnavailable, PostgresAuditLog
from sqlwarden.catalog import SchemaError
from sqlwarden.config import Config, ConfigError, ModelConfig, load_config
from sqlwarden.executor import DatabaseUnavailable, connect
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import Provider, ProviderError
from sqlwarden.router import Router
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

MAX_ROWS_SHOWN = 50


def main(
    argv: Sequence[str] | None = None,
    provider_factory: Callable[[ModelConfig], Provider] = create_provider,
) -> int:
    parser = argparse.ArgumentParser(
        prog="sqlwarden", description="Safe text-to-SQL for PostgreSQL."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    init_parser = commands.add_parser("init", help="draft a data source's semantic file")
    init_parser.add_argument("source", help="data source name from the configuration")
    ask_parser = commands.add_parser("ask", help="answer one question about a data source")
    ask_parser.add_argument("source", help="data source name from the configuration")
    ask_parser.add_argument("question")
    ask_parser.add_argument("--evidence", help="optional hint, such as BIRD's evidence")
    for sub in (init_parser, ask_parser):
        sub.add_argument(
            "--config", type=Path, default=Path("sqlwarden.yaml"), help="default: sqlwarden.yaml"
        )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        if args.command == "init":
            return _init(config, args.source)
        return _ask(config, args, provider_factory)
    except AuditUnavailable as exc:
        print(f"error: {exc}. Nothing runs without the audit log.", file=sys.stderr)
        return 2
    except (ConfigError, SourceNotAllowed, SchemaError, ProviderError, DatabaseUnavailable) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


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
    config: Config, args: argparse.Namespace, provider_factory: Callable[[ModelConfig], Provider]
) -> int:
    source = config.data_source(args.source)
    check_source_allowed(config, source)
    router = Router(config, provider_factory)
    with PostgresAuditLog(config.audit.dsn()) as audit:
        layer = load_layer(
            config.semantic_dir, source, config.samples_allowed(source), config.agent.values
        )
        with connect(source.dsn()) as conn:
            check_catalog(conn, layer)
        result = answer(config, source.name, args.question, router, audit, layer, args.evidence)
    _print_answer(result)
    return 0 if result.result is not None else 1


def _print_answer(r: Answer) -> None:
    print(f"request: {r.request_id}")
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
    for number, attempt in enumerate(r.attempts[:-1], start=1):
        print(f"attempt {number}: {_attempt_problem(attempt)}")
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
