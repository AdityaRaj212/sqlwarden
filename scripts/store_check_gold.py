"""Check the store test set's gold SQL (ADR 0042) on the loaded database.

Every gold query must run within the gold limits, return at least one row, not be
truncated, contain no all-NULL row, and return the same rows when run again. For a query
with ORDER BY ... LIMIT n, it also runs LIMIT n + 1 and prints rows n and n + 1, so a tie
at the cut-off (where another correct query could keep a different row) can be seen.

Usage: STORE_READER_DSN=... uv run python scripts/store_check_gold.py
"""

import os
import re
import sys
from pathlib import Path

from sqlwarden.evaluation.result_compare import strict_equal
from sqlwarden.evaluation.scorer import GOLD_LIMITS, run_gold
from sqlwarden.evaluation.store_set import load_store_questions
from sqlwarden.executor import QueryResult, connect

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "data" / "store" / "questions.yaml"
LIMIT = re.compile(r"\bLIMIT\s+(\d+)\s*$", re.IGNORECASE)


def main() -> None:
    dsn = os.environ.get("STORE_READER_DSN")
    if not dsn:
        sys.exit("set STORE_READER_DSN (scripts/store_setup.py prints it)")
    problems = 0
    with connect(dsn) as conn:
        for q in load_store_questions(QUESTIONS):
            first = run_gold(conn, q.gold_sql, GOLD_LIMITS)
            again = run_gold(conn, q.gold_sql, GOLD_LIMITS)
            if not isinstance(first, QueryResult) or not isinstance(again, QueryResult):
                failure = again if isinstance(first, QueryResult) else first
                message = failure.message if not isinstance(failure, QueryResult) else ""
                print(f"q{q.question_id}: FAILS: {message}")
                problems += 1
                continue
            issues = []
            if not first.rows:
                issues.append("no rows")
            if first.truncated:
                issues.append("truncated")
            if any(all(v is None for v in row) for row in first.rows):
                issues.append("an all-NULL row")
            if not strict_equal(first.rows, again.rows):
                issues.append("different rows on a second run")
            shown = first.rows[:3] if len(first.rows) > 3 else first.rows
            print(f"q{q.question_id}: {len(first.rows)} row(s) {first.columns} {shown}"
                  + (f"  PROBLEM: {', '.join(issues)}" if issues else ""))  # fmt: skip
            problems += bool(issues)
            if m := LIMIT.search(q.gold_sql):
                n = int(m.group(1))
                wider = run_gold(conn, LIMIT.sub(f"LIMIT {n + 1}", q.gold_sql), GOLD_LIMITS)
                if isinstance(wider, QueryResult) and len(wider.rows) > n:
                    print(f"    cut-off: row {n} {wider.rows[n - 1]}, row {n + 1} {wider.rows[n]}")
    print(f"{problems} problem(s)")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
