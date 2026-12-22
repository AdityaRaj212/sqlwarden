"""A run's summary, computed only from its per-question records (plan M3, M4).

Execution accuracy is correct answers over the questions finished; `complete` says
whether that is every question of the run. Token counts and times are what the model
server and our own clock reported, nothing estimated; per question they are totals over
its model calls. Failure categories are sqlwarden.evaluation.failures's rules.

`answered_by` counts the model whose reply was final, and `route` every move along the
model chain (M5): for a chain of one both are trivial.

`chars_per_token` is prompt characters over the input tokens the server counted, per
call: the agent's size budget assumes it stays above agent.CHARS_PER_TOKEN.
"""

import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlwarden.evaluation.failures import category, gold_tables_covered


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
        "failure_categories": dict(Counter(category(r) for r in finished).most_common()),
        "wrong_rows_shape": _wrong_rows_shape(finished),
        "attempts_used": _counts(r.get("attempts_used") for r in finished),
        "correct_after_repair": sum(
            bool(r["correct"]) and (r.get("attempts_used") or 0) > 1 for r in finished
        ),
        "stop_reasons": _counts(r.get("stop_reason") for r in finished),
        "linking": _linking(finished),
        "context_dropped": _counts(d for r in finished for d in r.get("context_dropped") or ()),
        "model_calls": _spread(r.get("model_calls") for r in finished),
        "input_tokens": _spread(r.get("input_tokens") for r in finished),
        "output_tokens": _spread(r.get("output_tokens") for r in finished),
        "model_ms": _spread(r.get("model_ms") for r in finished),
        "answered_by": _counts(r.get("model_id") for r in finished),
        "route": _counts(
            f"{n['model_id']} {n['action']} {n['reason']}"
            for r in finished
            for n in r.get("route") or ()
        ),
        "escalated_questions": sum(
            any(n["action"] == "escalated" for n in r.get("route") or ()) for r in finished
        ),
        "chars_per_token": _spread(
            round(c["prompt_chars"] / c["input_tokens"], 2)
            for r in finished
            for c in r.get("calls") or ()
            if c.get("input_tokens")
        ),
        "review": _review(finished),
    }


def _review(records: list[Mapping[str, Any]]) -> dict[str, int] | None:
    """The reviewer's effect (ADR 0033): wrong answers it caught and right ones it spoiled,
    each judged against the answer it first reviewed. None when it was off."""
    reviewed = [r for r in records if r.get("review")]
    if not reviewed:
        return None
    before = [r["reviewed_outcome"] == "correct" for r in reviewed]
    after = [bool(r["correct"]) for r in reviewed]
    return {
        "questions": len(reviewed),
        "first_accepted": sum(r["review"]["verdicts"][:1] == ["accept"] for r in reviewed),
        "first_rejected": sum(r["review"]["verdicts"][:1] == ["reject"] for r in reviewed),
        "not_reviewed": sum(not r["review"]["verdicts"] for r in reviewed),
        "returned_with_doubt": sum(r["review"]["status"] == "rejected" for r in reviewed),
        "wrong_caught": sum(not b and a for b, a in zip(before, after, strict=True)),
        "right_spoiled": sum(b and not a for b, a in zip(before, after, strict=True)),
    }


def _wrong_rows_shape(records: list[Mapping[str, Any]]) -> dict[str, int]:
    """Wrong-row answers with gold's number of rows (often a wrong value or formula) and
    with none (often a filter value that is not stored that way)."""
    wrong = [r for r in records if r["outcome"] == "wrong_rows"]
    return {
        "questions": len(wrong),
        "same_row_count_as_gold": sum(r.get("predicted_rows") == r.get("gold_rows") for r in wrong),
        "zero_rows": sum(r.get("predicted_rows") == 0 for r in wrong),
    }


def _linking(records: list[Mapping[str, Any]]) -> dict[str, Any] | None:
    linked = [r for r in records if r.get("linked_tables") is not None]
    if not linked:
        return None
    covered = [gold_tables_covered(r) for r in linked]
    return {
        "questions": len(linked),
        "fallbacks": _counts(r.get("link_fallback") for r in linked),
        "gold_tables_covered": sum(c is True for c in covered),
        "gold_tables_unknown": sum(c is None for c in covered),
        "widened": sum(r.get("widened_at") is not None for r in linked),
    }


def _counts(values: Iterable[Any]) -> dict[str, int]:
    return {str(k): n for k, n in Counter(v for v in values if v is not None).most_common()}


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
