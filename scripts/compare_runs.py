"""Compare two evaluation runs question by question (ADR 0018).

Reads each run's run.json and records.jsonl (read-only), refuses runs that are
incomplete or have different questions or gold limits, and prints the paired table, the
exact McNemar p-value, a 95% paired bootstrap interval for the difference in execution
accuracy, the verdict by ADR 0018's rule, and how outcomes moved, by question ID.

Usage: uv run python scripts/compare_runs.py runs/m4/baseline-tuning runs/m4/agent-tuning
       [--json out.json]
"""

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlwarden.evaluation.compare import NotComparable, compare


def read_run(run_dir: Path) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    run = json.loads((run_dir / "run.json").read_text())
    records = {}
    for number, line in enumerate((run_dir / "records.jsonl").read_text().splitlines(), 1):
        if line.strip():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                raise SystemExit(f"{run_dir}: line {number} is not valid JSON") from None
            records[int(record["question_id"])] = record
    return run, records


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("first", type=Path)
    parser.add_argument("second", type=Path)
    parser.add_argument("--json", type=Path, help="also write the comparison here")
    args = parser.parse_args()

    try:
        c = compare(*read_run(args.first), *read_run(args.second))
    except NotComparable as exc:
        raise SystemExit(f"not comparable: {exc}") from None

    a, b = args.first.name, args.second.name
    width = max(len(a), len(b))
    print(f"{c.questions} questions")
    print(f"  {a:<{width}}  {c.correct_a} correct")
    print(f"  {b:<{width}}  {c.correct_b} correct")
    print(f"  both {c.both}, only {a} {c.only_a}, only {b} {c.only_b}, neither {c.neither}")
    low, high = c.interval
    print(
        f"  difference {(c.correct_a - c.correct_b) / c.questions:+.4f}, "
        f"95% interval [{low:+.4f}, {high:+.4f}] ({c.resamples:,} resamples, seed {c.seed})"
    )
    print(f"  {c.verdict}")
    print("outcomes that moved:")
    for move, ids in c.moved.items():
        print(f"  {move}: {len(ids)}  {ids}")
    if args.json:
        args.json.write_text(
            json.dumps({"first": str(args.first), "second": str(args.second)} | asdict(c)) + "\n"
        )


if __name__ == "__main__":
    main()
