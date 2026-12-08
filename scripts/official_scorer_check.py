"""Run the official BIRD scorer on the same pairs as ours, question by question (plan M3).

Runs in a separate, throwaway environment with the official scorer's own packages. They
are not project dependencies, and this script does not import sqlwarden:

    uv run --no-project --python 3.14 --with psycopg2-binary --with pymysql \\
        --with func-timeout python scripts/official_scorer_check.py PAIRS.jsonl ...

Inputs are JSON lines holding the SQL that was scored, the gold SQL and our verdict:
evaluation records (runs/m3/<run>/records.jsonl), runs/m3/gold_self_check.jsonl, or
tests/fixtures/scorer_edge_cases.jsonl.

The official code (scripts/bird_fetch.py --official-eval) is imported unchanged. Only
its connection function is replaced: the original hard-codes a superuser on port 5432.
Ours connects as the read-only role, in read-only mode, with a server timeout above the
official 30 s, so the official timeout is the one that applies.

For each pair it calls `execute_model` from evaluation_ex.py, the function the official
`run_sqls_parallel` calls per pair, so errors and timeouts count exactly as there.

The official `execute_sql` does not close its connection when a query raises an error.
With a superuser that goes unnoticed; our read-only role allows 10 connections, so after
about 10 failed predictions every new connection was refused, and the official code
scored those pairs 0 (found in M3: 8 false disagreements). So after each pair, this
script closes any connection the official code left open. Scoring is unchanged.

Which SQL is run: only SQL our pipeline executed (`sql_executed`). A prediction the
allowlist rejected was never run, and model SQL never runs without at least the M1
safety layers (docs/plan.md), so it is listed as not compared. A prediction our cost
limit stopped had passed the allowlist and is run here; if the official scorer counts
it correct, the difference comes from the cost limit, not from the scorer.

Writes runs/m3/official_check/<input name>.jsonl. Exits 1 if any difference is not
explained by one of our limits.

Needs BIRD_READER_DSN (default: the development bird_reader role).
"""

import argparse
import importlib
import json
import os
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
OFFICIAL = ROOT / "data" / "bird" / "official_eval"
OUT = ROOT / "runs" / "m3" / "official_check"
DEFAULT_DSN = "postgresql://bird_reader:bird_reader_dev_only@127.0.0.1:54318/bird"
OFFICIAL_TIMEOUT_S = 30.0  # run_evaluation.sh: meta_time_out=30.0, "DO NOT CHANGE THIS"
# Our outcomes where a limit of ours, not the comparison, decided the verdict.
OUR_LIMITS = {"cost_limit", "timeout", "result_too_large", "truncated"}


class Connections:
    """Every connection the official code opens, so leaked ones can be closed."""

    def __init__(self) -> None:
        self.opened: list[Any] = []

    def close_all(self) -> None:
        for conn in self.opened:
            conn.close()  # closing a closed psycopg2 connection is a no-op
        self.opened.clear()


def load_official(dsn: str, connections: Connections) -> ModuleType:
    if not (OFFICIAL / "evaluation_ex.py").exists():
        sys.exit("official scorer missing: run scripts/bird_fetch.py --official-eval")
    psycopg2 = importlib.import_module("psycopg2")  # only in the throwaway environment
    sys.path.insert(0, str(OFFICIAL))
    utils: Any = importlib.import_module("evaluation_utils")
    official = importlib.import_module("evaluation_ex")

    def connect_postgresql() -> Any:
        options = "-c default_transaction_read_only=on -c statement_timeout=60000"
        conn = psycopg2.connect(dsn, options=options)
        connections.opened.append(conn)
        return conn

    utils.connect_postgresql = connect_postgresql  # the only change to the official code
    versions = {name: version(name) for name in ("psycopg2-binary", "func-timeout", "pymysql")}
    python = sys.version.split()[0]
    print(f"official scorer at {OFFICIAL.relative_to(ROOT)}, Python {python}, {versions}")
    return official


def check(official: ModuleType, connections: Connections, path: Path) -> list[dict[str, Any]]:
    results = []
    for index, line in enumerate(path.read_text().splitlines()):
        record = json.loads(line)
        key = record.get("question_id", record.get("name"))
        predicted = record.get("sql_executed", record.get("predicted_sql"))
        result: dict[str, Any] = {"key": key, "ours": bool(record["correct"])}
        result["our_outcome"] = record.get("outcome")
        if predicted is None:
            result["official"] = None  # never executed by our pipeline
        else:
            verdict = official.execute_model(
                predicted, record["gold_sql"], None, index, OFFICIAL_TIMEOUT_S, "PostgreSQL"
            )
            result["official"] = verdict["res"] == 1
            connections.close_all()
        results.append(result)
    return results


def report(path: Path, results: list[dict[str, Any]]) -> bool:
    compared = [r for r in results if r["official"] is not None]
    differ = [r for r in compared if r["official"] != r["ours"]]
    explained = [r for r in differ if r["our_outcome"] in OUR_LIMITS]
    unexplained = [r for r in differ if r not in explained]
    skipped = Counter(str(r["our_outcome"]) for r in results if r["official"] is None)
    print(f"{path}: {len(results)} pairs")
    print(f"  compared {len(compared)}: agree {len(compared) - len(differ)}, differ {len(differ)}")
    print(f"  not compared, never executed by us: {sum(skipped.values())} {dict(skipped)}")
    print(f"  official correct, ours not: {sum(r['official'] and not r['ours'] for r in differ)}")
    for r in explained:
        print(f"  explained by our limit: {r['key']} ({r['our_outcome']})")
    for r in unexplained:
        verdicts = f"ours {r['ours']}, official {r['official']}"
        print(f"  UNEXPLAINED: {r['key']} ({r['our_outcome']}): {verdicts}")
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"{path.parent.name}_{path.stem}.jsonl"
    out.write_text("".join(json.dumps(r) + "\n" for r in results))
    print(f"  details: {out.relative_to(ROOT)}")
    return not unexplained


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("pairs", nargs="+", type=Path)
    args = parser.parse_args()
    connections = Connections()
    official = load_official(os.environ.get("BIRD_READER_DSN", DEFAULT_DSN), connections)
    ok = all([report(path, check(official, connections, path)) for path in args.pairs])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
