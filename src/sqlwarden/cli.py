"""Command line: `sqlwarden ask <source> "<question>"` (design section 6).

The other commands of the design (`role-sql`, `init`, `doctor`) arrive in later
milestones. Exit codes: 0 rows returned, 1 the query was rejected or failed, 2 the
request could not be made (configuration, model, database or audit log unavailable).
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from sqlwarden.ask import AskResult, SourceNotAllowed, ask
from sqlwarden.audit import AuditUnavailable, PostgresAuditLog
from sqlwarden.config import ConfigError, ModelConfig, load_config
from sqlwarden.executor import DatabaseUnavailable
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import Provider, ProviderError
from sqlwarden.schema_info import SchemaError

MAX_ROWS_SHOWN = 50


def main(
    argv: Sequence[str] | None = None,
    provider_factory: Callable[[ModelConfig], Provider] = create_provider,
) -> int:
    parser = argparse.ArgumentParser(
        prog="sqlwarden", description="Safe text-to-SQL for PostgreSQL."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    ask_parser = commands.add_parser("ask", help="answer one question about a data source")
    ask_parser.add_argument("source", help="data source name from the configuration")
    ask_parser.add_argument("question")
    ask_parser.add_argument("--evidence", help="optional hint, such as BIRD's evidence")
    ask_parser.add_argument(
        "--config", type=Path, default=Path("sqlwarden.yaml"), help="default: sqlwarden.yaml"
    )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        provider = provider_factory(config.model(config.chain[0]))
        with PostgresAuditLog(config.audit.dsn()) as audit:
            result = ask(config, args.source, args.question, provider, audit, args.evidence)
    except AuditUnavailable as exc:
        print(f"error: {exc}. Nothing runs without the audit log.", file=sys.stderr)
        return 2
    except (ConfigError, SourceNotAllowed, SchemaError, ProviderError, DatabaseUnavailable) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    _print_result(result)
    return 0 if result.result is not None else 1


def _print_result(r: AskResult) -> None:
    print(f"request: {r.request_id}")
    print(f"model: {r.model_id}")
    if r.model_output_truncated:
        print("note: the model's reply reached its output limit and may be cut short")
    if r.rejection is not None:
        print(f"SQL from the model:\n{_indent(r.sql_from_model)}")
        print(f"rejected by the allowlist ({r.rejection.reason}): {r.rejection.detail}")
        return
    print(f"SQL:\n{_indent(r.sql_executed or '')}")
    if r.failure is not None:
        print(f"stopped before a result ({r.failure.kind}): {r.failure.message}")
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
