"""Metrics for comparing models on the same questions (ADR 0025), from a run's records
and, for paced runs, its call log.

- Execution accuracy: correct answers over questions (BIRD's rule, as in every run).
- Syntax success: the final SQL ran with no rejection and no database error; and the
  same for the first attempt.
- Exact match: the final SQL from the model equals gold after both are parsed by sqlglot
  (PostgreSQL), stripped of schema qualifiers, and printed in one normal form. Different
  but correct SQL never matches, so this is secondary.
- Latency: model time per question (its calls added up) and per call: mean and 95th
  percentile. From the call log when there is one, so pacing waits are excluded.
- Tokens: mean input and output per question, as each provider counts them.
- Cost: mean tokens per question times the paid list price, for 150 questions.
- Retries: questions that needed another attempt, mean attempts, and transport retries
  (429 or unavailable) per 100 calls.
"""

import math
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlglot
from sqlglot import exp

QUESTIONS_FOR_COST = 150


@dataclass(frozen=True)
class Price:
    input_per_m: float  # US dollars per million tokens
    output_per_m: float


def exact_match(model_sql: str | None, gold_sql: str) -> bool:
    if not model_sql:
        return False
    try:
        return _normal(model_sql) == _normal(gold_sql)
    except sqlglot.errors.SqlglotError:
        return False


def _normal(sql: str) -> str:
    tree = sqlglot.parse_one(sql.strip().rstrip(";"), read="postgres")
    for table in tree.find_all(exp.Table):
        table.set("db", None)
        table.set("catalog", None)
    return tree.sql(dialect="postgres", normalize=True, comments=False)


def model_metrics(
    records: Sequence[Mapping[str, Any]],
    question_ids: Sequence[int],
    calls_log: Sequence[Mapping[str, Any]] | None = None,
    price: Price | None = None,
) -> dict[str, Any]:
    by_id = {int(r["question_id"]): r for r in records}
    missing = [q for q in question_ids if q not in by_id]
    if missing:
        raise ValueError(f"questions missing from the records: {missing}")
    rs = [by_id[q] for q in question_ids]
    n = len(rs)
    correct = sum(bool(r["correct"]) for r in rs)
    input_mean = _mean(r.get("input_tokens") for r in rs)
    output_mean = _mean(r.get("output_tokens") for r in rs)
    per_question, per_call, retries, waited = _latency(rs, set(question_ids), calls_log)
    cost = None
    if price is not None and input_mean is not None and output_mean is not None:
        per_q = (input_mean * price.input_per_m + output_mean * price.output_per_m) / 1e6
        cost = round(per_q * QUESTIONS_FOR_COST, 4)
    return {
        "questions": n,
        "correct": correct,
        "execution_accuracy": round(correct / n, 4),
        "syntax_success": round(sum(r.get("predicted_rows") is not None for r in rs) / n, 4),
        "syntax_success_first_attempt": round(
            sum(bool(r.get("attempts")) and _ran(r["attempts"][0]) for r in rs) / n, 4
        ),
        "exact_match": round(
            sum(exact_match(r.get("sql_from_model"), r["gold_sql"]) for r in rs) / n, 4
        ),
        "latency_s": {
            "per_question_mean": _round(_mean(per_question)),
            "per_question_p95": _round(_p95(per_question)),
            "per_call_mean": _round(_mean(per_call)),
            "per_call_p95": _round(_p95(per_call)),
        },
        "tokens": {"input_mean": _round(input_mean, 0), "output_mean": _round(output_mean, 0)},
        "cost_150_usd": cost,
        "needed_another_attempt": round(sum((r.get("attempts_used") or 0) > 1 for r in rs) / n, 4),
        "mean_attempts": round(sum(r.get("attempts_used") or 0 for r in rs) / n, 4),
        "transport_retries_per_100_calls": retries,
        "waited_s_total": waited,
        "model_errors": sum(r["outcome"] == "model_error" for r in rs),
        "outcomes": dict(sorted(_count(r["outcome"] for r in rs).items())),
    }


def _ran(attempt: Mapping[str, Any]) -> bool:
    return attempt.get("sql_executed") is not None and not attempt.get("failure_kind")


def _latency(
    rs: Sequence[Mapping[str, Any]],
    ids: set[int],
    log: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[float], list[float], float | None, float | None]:
    if log is None:
        calls = [[c["duration_ms"] / 1000 for c in r.get("calls") or ()] for r in rs]
        moves = sum(1 for r in rs for m in r.get("route") or () if m["action"] == "retried")
        total = sum(len(c) for c in calls) + moves
        retries = round(100 * moves / total, 2) if total else None
        return [sum(c) for c in calls if c], [x for c in calls for x in c], retries, None
    kept: dict[int, list[Mapping[str, Any]]] = defaultdict(list)
    for e in log:  # in order; a question's last start begins the attempt that was recorded
        q = e.get("question_id")
        if q not in ids:
            continue
        if e["outcome"] == "start":
            kept[int(q)] = []
        else:
            kept[int(q)].append(e)
    entries = [e for q in kept.values() for e in q]
    by_question: dict[int, list[float]] = defaultdict(list)
    for e in entries:
        if e["outcome"] == "ok":
            by_question[int(e["question_id"])].append(e["call_ms"] / 1000)
    failed = sum(e["outcome"] in ("rate_limited", "unavailable") for e in entries)
    retries = round(100 * failed / len(entries), 2) if entries else None
    waited = round(sum(e.get("waited_ms") or 0 for e in entries) / 1000, 1)
    per_question = [sum(c) for c in by_question.values()]
    return per_question, [x for c in by_question.values() for x in c], retries, waited


def _mean(values: Any) -> float | None:
    xs = [float(v) for v in values if v is not None]
    return statistics.fmean(xs) if xs else None


def _p95(xs: Sequence[float]) -> float | None:
    """Nearest-rank 95th percentile."""
    if not xs:
        return None
    ordered = sorted(xs)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _round(x: float | None, places: int = 2) -> float | None:
    return None if x is None else round(x, places)


def _count(values: Any) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for v in values:
        counts[str(v)] += 1
    return dict(counts)
