"""Full-set figures and summary checks for the M7 results (plan M7).

- `merge`: a tuning run and a held-out run of the same harness and model, joined into the
  full set of 500 questions. Nothing is run again: the records are read as saved. The
  two parts must cover every question exactly once and score gold SQL with the same
  limits. Each part's code hash and dates are listed, so a reader can see whether the
  two parts ran on the same code.
- `compare`: two such full sets, question by question (ADR 0018's paired test).
- `reproduce`: recompute a run's summary.json from its records.jsonl and report any
  difference (the M7 test plan: "reproduce one reported summary from its saved records").

Usage: uv run python scripts/full_set.py merge agent TUNING_DIR HELD_OUT_DIR
       uv run python scripts/full_set.py compare agent TUNING HELD_OUT baseline TUNING HELD_OUT
       uv run python scripts/full_set.py reproduce RUN_DIR

`merge` and `compare` write runs/m7/full-set-<name>.json and
runs/m7/full-set-<a>-vs-<b>.json.
"""

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from compare_runs import read_run
from evaluate import QUESTIONS, ROOT

from sqlwarden.evaluation.compare import NotComparable, compare
from sqlwarden.evaluation.summary import summarize

OUT = ROOT / "runs" / "m7"


def all_question_ids() -> list[int]:
    return sorted(
        int(json.loads(line)["question_id"])
        for line in QUESTIONS.read_text().splitlines()
        if line.strip()
    )


def part(run: dict[str, Any], directory: Path) -> dict[str, Any]:
    identity = run["identity"]
    return {
        "run": str(directory),
        "split": identity.get("split"),
        "questions": len(identity["question_ids"]),
        "source_sha256": identity.get("source_sha256"),
        "prompt_template_sha256": identity.get("prompt_template_sha256"),
        "config_hash": identity.get("config_hash"),
        "sessions": [s.get("started_at") for s in run.get("sessions", [])],
    }


def merge(
    tuning: tuple[dict[str, Any], dict[int, dict[str, Any]]],
    held_out: tuple[dict[str, Any], dict[int, dict[str, Any]]],
    every_id: list[int],
) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    """One run.json-like identity and one record set over the full set."""
    (run_t, rec_t), (run_h, rec_h) = tuning, held_out
    ids_t, ids_h = run_t["identity"]["question_ids"], run_h["identity"]["question_ids"]
    if set(ids_t) & set(ids_h):
        raise NotComparable("the two runs share questions")
    if sorted([*ids_t, *ids_h]) != every_id:
        raise NotComparable("the two runs do not cover every question exactly once")
    if run_t["identity"]["gold_limits"] != run_h["identity"]["gold_limits"]:
        raise NotComparable("the two runs score gold SQL with different limits")
    missing = [i for i in ids_t if i not in rec_t] + [i for i in ids_h if i not in rec_h]
    if missing:
        raise NotComparable(f"incomplete: no record for questions {missing[:10]}")
    identity = {"question_ids": every_id, "gold_limits": run_t["identity"]["gold_limits"]}
    return {"identity": identity}, {**rec_t, **rec_h}


def load_full(
    tuning_dir: Path, held_out_dir: Path
) -> tuple[dict[str, Any], dict[int, dict[str, Any]], list[dict[str, Any]]]:
    tuning, held_out = read_run(tuning_dir), read_run(held_out_dir)
    run, records = merge(tuning, held_out, all_question_ids())
    parts = [part(tuning[0], tuning_dir), part(held_out[0], held_out_dir)]
    return run, records, parts


def reproduce(run_dir: Path) -> list[str]:
    """Differences between the saved summary and one recomputed from the records."""
    run, records = read_run(run_dir)
    saved = json.loads((run_dir / "summary.json").read_text())
    again = summarize(records.values(), run["identity"]["question_ids"])
    keys = sorted(set(saved) | set(again))
    return [f"{k}: saved {saved.get(k)!r}, recomputed {again.get(k)!r}" for k in keys
            if saved.get(k) != again.get(k)]  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    m = commands.add_parser("merge")
    m.add_argument("name")
    m.add_argument("tuning", type=Path)
    m.add_argument("held_out", type=Path)
    c = commands.add_parser("compare")
    for side in ("a", "b"):
        c.add_argument(f"name_{side}")
        c.add_argument(f"tuning_{side}", type=Path)
        c.add_argument(f"held_out_{side}", type=Path)
    r = commands.add_parser("reproduce")
    r.add_argument("run", type=Path)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        if args.command == "reproduce":
            differences = reproduce(args.run)
            for line in differences:
                print(line)
            print("reproduced" if not differences else f"{len(differences)} differences")
            sys.exit(1 if differences else 0)
        if args.command == "merge":
            run, records, parts = load_full(args.tuning, args.held_out)
            summary = summarize(records.values(), run["identity"]["question_ids"])
            out = {"name": args.name, "parts": parts, "summary": summary}
            path = OUT / f"full-set-{args.name}.json"
            path.write_text(json.dumps(out, indent=2) + "\n")
            print(json.dumps({k: summary[k] for k in ("finished", "correct")}))
            print(f"wrote {path.relative_to(ROOT)}")
            return
        run_a, rec_a, parts_a = load_full(args.tuning_a, args.held_out_a)
        run_b, rec_b, parts_b = load_full(args.tuning_b, args.held_out_b)
        result = compare(run_a, rec_a, run_b, rec_b)
        out = {
            "a": {"name": args.name_a, "parts": parts_a},
            "b": {"name": args.name_b, "parts": parts_b},
            "comparison": asdict(result),
        }
        path = OUT / f"full-set-{args.name_a}-vs-{args.name_b}.json"
        path.write_text(json.dumps(out, indent=2, default=str) + "\n")
        print(json.dumps(asdict(result), indent=2, default=str))
        print(f"wrote {path.relative_to(ROOT)}")
    except NotComparable as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()
