"""The reviewer trial of ADR 0033 (M11, task 5): each candidate reviews run A's answers.

    uv run python scripts/review_trial.py --dry-run     # prompt sizes and a cost estimate
    uv run python scripts/review_trial.py               # both candidates, resumable
    uv run python scripts/review_trial.py --reread      # re-read unreadable replies
    uv run python scripts/review_trial.py --summary     # the tallies and ADR 0033's choice

Run A (M10, version 1's setup: BIRD's hint handed over) saved its answers but not its
rows, so each answer's SQL runs again through the safety pipeline, on the same read-only
role, to rebuild exactly what the agent's reviewer would see (sqlwarden.reviewer). Nothing
is written to the audit log: this is not a request. BIRD's sources are public, so the
reviewer sees rows, as it would for them when served.

One JSON line per verdict in runs/m11/review-trial/<model>.jsonl, written as it arrives: a
stopped run resumes where it was. The candidates and their prices are the M9 trial's
entries (scripts/model_comparison_m9.yaml), so the settings are the measured ones.
"""

import argparse
import json
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml  # type: ignore[import-untyped]
from evaluate import QUESTIONS, ROOT, bird_config, bird_tables, load_bird_layers

from sqlwarden.agent import budget_chars
from sqlwarden.audit import Record
from sqlwarden.config import ModelConfig
from sqlwarden.evaluation.dataset import load_questions
from sqlwarden.evaluation.review_trial import choose, tally
from sqlwarden.executor import connect
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import ProviderError, ProviderUnavailable
from sqlwarden.reviewer import Unreadable, read_verdict, review_prompt
from sqlwarden.safety.pipeline import run_checked

RUN_A = ROOT / "runs" / "m10" / "run-a-handed" / "records.jsonl"
OUT = ROOT / "runs" / "m11" / "review-trial"
SPEC = ROOT / "scripts" / "model_comparison_m9.yaml"
CANDIDATES = ("bedrock-gpt-oss-120b-high", "bedrock-kimi-k2.5-high")  # ADR 0038
WAITS = (10.0, 60.0, 300.0)  # an outage: wait and ask again, as the evaluation runner does
CHARS_PER_TOKEN = 2.67  # the lowest measured on the agent's prompts (M4); an estimate only


class _Discard:
    """The trial is not a request: its re-runs of saved SQL are not audited."""

    def write(self, record: Record) -> None:
        pass


def candidates() -> dict[str, tuple[ModelConfig, dict[str, float]]]:
    spec = yaml.safe_load(SPEC.read_text())
    found = {}
    for entry in spec["models"]:
        model = ModelConfig.model_validate(entry["model"])
        if model.id in CANDIDATES:
            found[model.id] = (model, entry["price"])
    return {m: found[m] for m in CANDIDATES}


def prompts() -> list[dict[str, Any]]:
    """Run A's answers with rows, each with the review prompt the agent would send."""
    saved = [json.loads(line) for line in RUN_A.read_text().splitlines()]
    with_rows = [r for r in saved if r.get("predicted_rows") is not None]
    questions = {
        q.question_id: q for q in load_questions(QUESTIONS, [r["question_id"] for r in with_rows])
    }
    config = bird_config(bird_tables())
    layers = load_bird_layers(config)
    budget = min(budget_chars(m) for m, _ in candidates().values())
    items = []
    with connect(config.data_sources[0].dsn()) as conn:
        for r in with_rows:
            q = questions[r["question_id"]]
            source = config.data_source(q.db_id)
            attempt = run_checked(conn, r["sql_from_model"], source, _Discard(), uuid4())
            if attempt.result is None:
                sys.exit(f"question {q.question_id}: its saved SQL no longer returns rows")
            text = review_prompt(layers[q.db_id], attempt, q.question, q.evidence, (), True, budget)
            items.append({
                "question_id": q.question_id, "correct": bool(r["correct"]),
                "outcome": r["outcome"], "prompt": text,
                "rows_match": len(attempt.result.rows) == r["predicted_rows"],
            })  # fmt: skip
    return items


def done(path: Path) -> dict[int, dict[str, Any]]:
    if not path.exists():
        return {}
    return {json.loads(x)["question_id"]: json.loads(x) for x in path.read_text().splitlines() if x}


def review(model: ModelConfig, items: list[dict[str, Any]], workers: int) -> None:
    path = OUT / f"{model.id}.jsonl"
    finished = done(path)
    todo = [i for i in items if i["question_id"] not in finished]
    provider = create_provider(model)
    lock = threading.Lock()

    def one(item: dict[str, Any]) -> None:
        start = time.perf_counter()
        for wait in (*WAITS, None):
            try:
                completion = provider.complete(item["prompt"])
                break
            except ProviderUnavailable:
                if wait is None:
                    raise
                time.sleep(wait)
        try:
            v = read_verdict(completion.text)
            verdict, reason = ("accept" if v.accept else "reject"), v.reason
        except Unreadable:
            verdict, reason = "unreadable", completion.text[-300:]
        line = {
            "question_id": item["question_id"], "correct": item["correct"],
            "outcome": item["outcome"], "verdict": verdict, "reason": reason,
            "prompt_chars": len(item["prompt"]), "input_tokens": completion.input_tokens,
            "output_tokens": completion.output_tokens,
            "output_truncated": completion.output_truncated,
            "ms": round((time.perf_counter() - start) * 1000), "rows_match": item["rows_match"],
        }  # fmt: skip
        with lock, path.open("a") as f:
            f.write(json.dumps(line) + "\n")
            print(f"{model.id} {len(done(path))}/{len(items)} q{item['question_id']}: {verdict}")

    with ThreadPoolExecutor(workers) as pool:
        for future in [pool.submit(one, item) for item in todo]:
            future.result()


def reread() -> None:
    """Re-read the replies recorded as unreadable with the current verdict reader.

    The first trial run read replies with a pattern that failed on braces inside a string
    (fixed in sqlwarden.reviewer, with a test). An unreadable line keeps the reply's last
    300 characters: a shorter one is the whole reply and is read again; a longer one is
    dropped, so the next run asks that question again. A reply cut at the output limit
    stays unreadable, as the agent would also find no verdict in it."""
    for model_id in CANDIDATES:
        path = OUT / f"{model_id}.jsonl"
        kept = []
        for line in done(path).values():
            if line["verdict"] == "unreadable" and not line["output_truncated"]:
                if len(line["reason"]) >= 300:
                    print(f"{model_id} q{line['question_id']}: dropped, to be asked again")
                    continue
                try:
                    v = read_verdict(line["reason"])
                    line |= {"verdict": "accept" if v.accept else "reject",
                             "reason": v.reason, "reread": True}  # fmt: skip
                    print(f"{model_id} q{line['question_id']}: now {line['verdict']}")
                except Unreadable:
                    pass
            kept.append(line)
        path.write_text("".join(json.dumps(x) + "\n" for x in kept))


def cost(lines: list[dict[str, Any]], price: dict[str, float]) -> float:
    tokens_in = sum(x["input_tokens"] or 0 for x in lines)
    tokens_out = sum(x["output_tokens"] or 0 for x in lines)
    return (tokens_in * price["input_per_m"] + tokens_out * price["output_per_m"]) / 1e6


def summary() -> dict[str, Any]:
    tallies, details = [], {}
    for model_id, (_, price) in candidates().items():
        lines = list(done(OUT / f"{model_id}.jsonl").values())
        found = tally(model_id, lines, round(cost(lines, price), 4))
        tallies.append(found)
        ms = sorted(x["ms"] for x in lines)
        details[model_id] = found.__dict__ | {
            "difference": found.difference,
            "reviewed": len(lines),
            "mean_s": round(statistics.mean(ms) / 1000, 1) if ms else None,
            "p95_s": round(ms[int(0.95 * (len(ms) - 1))] / 1000, 1) if ms else None,
            "output_truncated": sum(bool(x["output_truncated"]) for x in lines),
            "rows_mismatch": [x["question_id"] for x in lines if not x["rows_match"]],
            "reread": [x["question_id"] for x in lines if x.get("reread")],
        }
    return {"candidates": details, "chosen": choose(tallies), "rule": "ADR 0033; tie: cheaper"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="build prompts; call nothing")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--reread", action="store_true", help="re-read unreadable replies")
    parser.add_argument("--model", action="append", choices=CANDIDATES)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.reread:
        reread()
        return
    if args.summary:
        result = summary()
        (OUT / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result, indent=2))
        return
    items = prompts()
    if args.dry_run:
        chars = [len(i["prompt"]) for i in items]
        tokens = sum(chars) / CHARS_PER_TOKEN
        print(f"{len(items)} answers ({sum(i['correct'] for i in items)} right); prompt chars "
              f"mean {statistics.mean(chars):,.0f}, max {max(chars):,}; about {tokens:,.0f} "
              f"input tokens; rows differ from the run: "
              f"{[i['question_id'] for i in items if not i['rows_match']]}")  # fmt: skip
        return
    for model_id in args.model or CANDIDATES:
        model, _ = candidates()[model_id]
        try:
            review(model, items, args.workers)
        except ProviderError as exc:
            sys.exit(f"{model_id}: {exc}. Run again to resume.")


if __name__ == "__main__":
    main()
