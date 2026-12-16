"""Full-set figures from saved runs, and reproducing a summary (scripts/full_set.py)."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import full_set

from sqlwarden.evaluation.compare import NotComparable
from sqlwarden.evaluation.summary import summarize

LIMITS = {"row_limit": 10}


def run(ids: list[int], correct: set[int]) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
    identity = {"question_ids": ids, "gold_limits": LIMITS}
    records = {
        i: {
            "question_id": i,
            "correct": i in correct,
            "outcome": "rows" if i in correct else "wrong",
            "difficulty": "simple",
            "db_id": "d",
        }
        for i in ids
    }
    return {"identity": identity}, records


def test_merge_joins_the_two_splits() -> None:
    merged, records = full_set.merge(run([1, 3], {1}), run([2, 4], {2, 4}), [1, 2, 3, 4])
    assert merged["identity"]["question_ids"] == [1, 2, 3, 4]
    assert sum(r["correct"] for r in records.values()) == 3


@pytest.mark.parametrize(
    ("tuning", "held_out", "message"),
    [
        ([1, 2], [2, 3, 4], "share questions"),
        ([1, 2], [3], "every question"),
    ],
)
def test_merge_refuses_a_bad_split(tuning: list[int], held_out: list[int], message: str) -> None:
    with pytest.raises(NotComparable, match=message):
        full_set.merge(run(tuning, set()), run(held_out, set()), [1, 2, 3, 4])


def test_merge_refuses_different_gold_limits() -> None:
    other = run([3, 4], set())
    other[0]["identity"]["gold_limits"] = {"row_limit": 99}
    with pytest.raises(NotComparable, match="different limits"):
        full_set.merge(run([1, 2], set()), other, [1, 2, 3, 4])


def test_merge_refuses_an_incomplete_run() -> None:
    held_out = run([3, 4], set())
    del held_out[1][4]
    with pytest.raises(NotComparable, match="incomplete"):
        full_set.merge(run([1, 2], set()), held_out, [1, 2, 3, 4])


def write_run(directory: Path, ids: list[int], correct: set[int]) -> None:
    identity, records = run(ids, correct)
    directory.mkdir()
    (directory / "run.json").write_text(json.dumps(identity))
    (directory / "records.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records.values())
    )
    summary = summarize(records.values(), ids)
    (directory / "summary.json").write_text(json.dumps(summary))


def test_reproduce_finds_no_difference_in_a_true_summary(tmp_path: Path) -> None:
    write_run(tmp_path / "r", [1, 2, 3], {1, 3})
    assert full_set.reproduce(tmp_path / "r") == []


def test_reproduce_reports_a_changed_summary(tmp_path: Path) -> None:
    write_run(tmp_path / "r", [1, 2, 3], {1, 3})
    path = tmp_path / "r" / "summary.json"
    summary = json.loads(path.read_text())
    summary["correct"] = 3
    path.write_text(json.dumps(summary))
    assert full_set.reproduce(tmp_path / "r") == ["correct: saved 3, recomputed 2"]
