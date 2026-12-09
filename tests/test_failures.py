"""Rule-based failure categories (F13, design 9)."""

from typing import Any

import pytest

from sqlwarden.evaluation.failures import category, gold_tables_covered, tables_in


def record(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "outcome": "wrong_rows",
        "gold_sql": "SELECT name FROM customers",
        "sql_executed": "SELECT name FROM public.customers",
    }
    return base | fields


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"outcome": "correct"}, "correct"),
        ({"outcome": "gold_failed"}, "gold_failed"),
        ({"outcome": "model_error"}, "model_error"),
        ({"outcome": "context_too_large"}, "context_too_large"),
        ({"outcome": "rejected", "rejection_reason": "parse_error"}, "rejected:parse_error"),
        ({"outcome": "cost_limit"}, "limit:cost_limit"),
        ({"outcome": "timeout"}, "limit:timeout"),
        ({"outcome": "truncated"}, "limit:truncated"),
        ({"outcome": "database_error", "failure_sqlstate": "42703"}, "database:undefined_column"),
        ({"outcome": "database_error", "failure_sqlstate": "42883"}, "database:undefined_function"),
        ({"outcome": "database_error", "failure_sqlstate": "42804"}, "database:type_mismatch"),
        ({"outcome": "database_error", "failure_sqlstate": "99999"}, "database:other"),
        ({"outcome": "database_error"}, "database:other"),  # M3 records have no code
        ({}, "wrong_rows"),
        ({"outcome": "wrong_columns"}, "wrong_columns"),
        (
            {"sql_executed": "SELECT c.name FROM public.customers c JOIN public.orders o ON TRUE"},
            "wrong_tables",
        ),
    ],
)
def test_category(fields: dict[str, Any], expected: str) -> None:
    assert category(record(**fields)) == expected


def test_tables_ignore_schema_case_and_ctes() -> None:
    sql = 'WITH t AS (SELECT * FROM public."Orders") SELECT * FROM t JOIN Customers c ON TRUE'
    assert tables_in(sql) == frozenset({"Orders", "customers"})
    assert tables_in("not sql at all (") is None


def test_wrong_tables_needs_both_sides_readable() -> None:
    assert category(record(gold_sql="SELEC broken")) == "wrong_rows"


def test_gold_tables_covered_by_linking() -> None:
    assert gold_tables_covered(record(linked_tables=["customers", "orders"])) is True
    assert gold_tables_covered(record(linked_tables=["orders"])) is False
    assert gold_tables_covered(record()) is None  # no linking step
