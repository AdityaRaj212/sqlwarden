"""A run's summary, computed only from its per-question records (plan M3).

Execution accuracy is correct answers over the questions finished; `complete` says
whether that is every question of the run. Token counts and times are what the model
server and our own clock reported, nothing estimated.
"""

import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


def summarize(records: Iterable[Mapping[str, Any]], question_ids: Sequence[int]) -> dict[str, Any]:
    by_id = {int(r["question_id"]): r for r in records}
    finished = [by_id[i] for i in question_ids if i in by_id]
    correct = sum(bool(r["correct"]) for r in finished)
    return {
        "questions": len(question_ids),
        "finished": len(finished),
        "complete": len(finished) == len(question_ids),
        "missing": [i for i in question_ids if i not in by_id],
        "correct": correct,
        "execution_accuracy": round(correct / len(finished), 4) if finished else None,
        "by_difficulty": _group(finished, "difficulty"),
        "by_db_id": _group(finished, "db_id"),
        "outcomes": dict(Counter(r["outcome"] for r in finished).most_common()),
        "rejection_reasons": dict(
            Counter(
                r["rejection_reason"] for r in finished if r.get("rejection_reason")
            ).most_common()
        ),
        "gold_failed": [r["question_id"] for r in finished if r["outcome"] == "gold_failed"],
        "model_output_truncated": [
            r["question_id"] for r in finished if r.get("model_output_truncated")
        ],
        "input_tokens": _spread(r.get("input_tokens") for r in finished),
        "output_tokens": _spread(r.get("output_tokens") for r in finished),
        "model_ms": _spread(r.get("model_ms") for r in finished),
    }


def _group(records: list[Mapping[str, Any]], key: str) -> dict[str, dict[str, int]]:
    groups: dict[str, dict[str, int]] = {}
    for r in records:
        g = groups.setdefault(str(r[key]), {"questions": 0, "correct": 0})
        g["questions"] += 1
        g["correct"] += bool(r["correct"])
    return dict(sorted(groups.items()))


def _spread(values: Iterable[float | None]) -> dict[str, float] | None:
    known = sorted(v for v in values if v is not None)
    if not known:
        return None
    return {
        "count": len(known),
        "total": sum(known),
        "min": known[0],
        "median": statistics.median(known),
        "p90": known[int(0.9 * (len(known) - 1))],
        "max": known[-1],
    }
