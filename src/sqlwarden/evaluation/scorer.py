"""Scoring a prediction against gold SQL, with the official semantics (ADR 0013).

The rule is BIRD's execution accuracy: the two results are equal as sets of rows
(`strict_equal`; row order and duplicates ignored, column order not). On top of that:
- a prediction cut off at the row limit is a failure, flagged as `truncated` (design 9);
- a wrong result is split into `wrong_columns` and `wrong_rows`, a first, rule-based
  failure category. It does not change the score.

Gold SQL comes from the dataset, not from a model, so it skips the allowlist (four
tuning gold queries use WITH RECURSIVE, which the allowlist rejects). It still runs
through the executor: read-only role, READ ONLY transaction, timeouts, rollback.
"""

from typing import Literal

import psycopg

from sqlwarden.config import Limits
from sqlwarden.evaluation.result_compare import strict_equal
from sqlwarden.executor import QueryFailure, QueryResult, run_query

type Comparison = Literal["correct", "truncated", "wrong_columns", "wrong_rows"]

# The evaluation profile (design 9). Recorded with every run.
# - statement_timeout_ms: the official scorer's 30 s, so a slow but correct query
#   scores as it would there; served queries use 10 s.
# - row_limit and max_result_bytes: wide enough that no gold result is cut (checked
#   for all 500 by scripts/gold_self_check.py), so truncation cannot hide a correct
#   answer. The largest tuning gold result is 295 rows (M2 calibration).
# - max_cost: predictions keep the served cost limit, so what is measured is what is
#   served. Gold SQL is trusted and has none.
PREDICTION_LIMITS = Limits(
    statement_timeout_ms=30_000,
    row_limit=10_000,
    max_result_bytes=10_000_000,
)
GOLD_LIMITS = PREDICTION_LIMITS.model_copy(update={"max_cost": float("inf")})


def run_gold(conn: psycopg.Connection, sql: str, limits: Limits) -> QueryResult | QueryFailure:
    """Run trusted SQL (gold, or the scorer's own checks) without the allowlist."""
    return run_query(conn, sql, limits)


def compare(predicted: QueryResult, gold: QueryResult) -> Comparison:
    if predicted.truncated:
        return "truncated"
    if strict_equal(predicted.rows, gold.rows):
        return "correct"
    if len(predicted.columns) != len(gold.columns):
        return "wrong_columns"
    return "wrong_rows"
