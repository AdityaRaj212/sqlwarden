"""The evaluation scorer: categories, the trusted gold path and the edge cases.

The comparison itself is the official rule, `set(predicted) == set(gold)`, unit-tested in
test_result_compare.py. Here the same rule runs on real PostgreSQL results, because what
psycopg returns for each type decides whether two values compare equal. The edge cases
live in a file so scripts/official_scorer_check.py can run the same pairs through the
official script.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from sqlwarden.evaluation.scorer import GOLD_LIMITS, PREDICTION_LIMITS, compare, run_gold
from sqlwarden.executor import QueryFailure, QueryResult, connect

EDGE_CASES = Path(__file__).parent / "fixtures" / "scorer_edge_cases.jsonl"


def result(rows: list[tuple[Any, ...]], columns: int = 1, truncated: bool = False) -> QueryResult:
    return QueryResult(tuple(f"c{i}" for i in range(columns)), rows, truncated, 1, 1.0)


class TestCompare:
    def test_equal_sets_are_correct(self) -> None:
        assert compare(result([(2,), (1,), (1,)]), result([(1,), (2,)])) == "correct"

    def test_a_truncated_prediction_fails_even_if_the_rows_match(self) -> None:
        # Design 9: a truncated result scores as a failure and is flagged.
        assert compare(result([(1,)], truncated=True), result([(1,)])) == "truncated"

    def test_different_column_count_is_its_own_category(self) -> None:
        assert compare(result([(1, 2)], columns=2), result([(1,)])) == "wrong_columns"

    def test_same_columns_different_rows(self) -> None:
        assert compare(result([(1,)]), result([(2,)])) == "wrong_rows"

    def test_two_empty_results_are_correct_as_in_the_official_rule(self) -> None:
        assert compare(result([], columns=2), result([])) == "correct"


def test_evaluation_limits_keep_the_safety_cost_limit_for_predictions_only() -> None:
    # Predictions are scored as served: the cost limit stays. Gold SQL is trusted.
    assert PREDICTION_LIMITS.max_cost == 2_000_000
    assert GOLD_LIMITS.max_cost == float("inf")
    # The official scorer's 30 s, for both.
    assert PREDICTION_LIMITS.statement_timeout_ms == GOLD_LIMITS.statement_timeout_ms == 30_000
    assert PREDICTION_LIMITS.row_limit == GOLD_LIMITS.row_limit


def load_edge_cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in EDGE_CASES.read_text().splitlines()]


@pytest.fixture
def reader(reader_dsn: str) -> Iterator[psycopg.Connection]:
    with connect(reader_dsn) as conn:
        yield conn


@pytest.mark.db
class TestOnPostgreSQL:
    @pytest.mark.parametrize("case", load_edge_cases(), ids=lambda c: c["name"])
    def test_edge_case(self, reader: psycopg.Connection, case: dict[str, Any]) -> None:
        predicted = run_gold(reader, case["predicted_sql"], GOLD_LIMITS)
        gold = run_gold(reader, case["gold_sql"], GOLD_LIMITS)
        assert isinstance(predicted, QueryResult)
        assert isinstance(gold, QueryResult)
        assert (compare(predicted, gold) == "correct") is case["correct"]

    def test_gold_sql_skips_the_allowlist(self, reader: psycopg.Connection) -> None:
        # WITH RECURSIVE is rejected for model SQL; gold SQL from the dataset is trusted.
        sql = "WITH RECURSIVE n (i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 3) "
        outcome = run_gold(reader, sql + "SELECT i FROM n", GOLD_LIMITS)
        assert isinstance(outcome, QueryResult)
        assert sorted(outcome.rows) == [(1,), (2,), (3,)]

    def test_gold_sql_still_runs_read_only(self, reader: psycopg.Connection) -> None:
        outcome = run_gold(reader, "DELETE FROM sqlwarden_test.items", GOLD_LIMITS)
        assert isinstance(outcome, QueryFailure)
        assert outcome.kind == "database_error"
