"""Paired comparison of runs (ADR 0018), checked against values worked out by hand."""

from typing import Any

import pytest

from sqlwarden.evaluation.compare import (
    NotComparable,
    compare,
    mcnemar_exact,
    paired_interval,
)


class TestMcNemarExact:
    def test_m4_agent_against_baseline(self) -> None:
        # 3 and 6 disagreements: 2 * (C(9,0)+C(9,1)+C(9,2)+C(9,3)) / 2**9 = 260/512
        assert mcnemar_exact(3, 6) == pytest.approx(260 / 512)
        assert mcnemar_exact(6, 3) == mcnemar_exact(3, 6)

    def test_one_sided_split(self) -> None:
        assert mcnemar_exact(0, 6) == pytest.approx(2 / 64)

    def test_even_split_is_capped_at_one(self) -> None:
        assert mcnemar_exact(5, 5) == 1.0

    def test_no_disagreement(self) -> None:
        assert mcnemar_exact(0, 0) == 1.0


class TestPairedInterval:
    def test_identical_runs(self) -> None:
        a = [True, False, True, False]
        assert paired_interval(a, a, resamples=500) == (0.0, 0.0)

    def test_one_run_always_better(self) -> None:
        assert paired_interval([True] * 5, [False] * 5, resamples=500) == (1.0, 1.0)

    def test_contains_the_observed_difference_and_repeats(self) -> None:
        a = [True] * 30 + [False] * 70
        b = [True] * 20 + [False] * 80
        low, high = paired_interval(a, b, resamples=2000)
        assert low <= 0.10 <= high
        assert paired_interval(a, b, resamples=2000) == (low, high)


def run(ids: list[int], gold_limits: Any = "g") -> dict[str, Any]:
    return {"identity": {"question_ids": ids, "gold_limits": gold_limits}}


def records(correct: dict[int, bool], outcome: dict[int, str] | None = None) -> dict[int, Any]:
    outcome = outcome or {}
    return {
        i: {"correct": c, "outcome": outcome.get(i, "correct" if c else "wrong_rows")}
        for i, c in correct.items()
    }


class TestCompare:
    def test_counts_and_moves(self) -> None:
        a = records({1: True, 2: True, 3: False, 4: False, 5: False})
        b = records({1: True, 2: False, 3: True, 4: False, 5: False}, {5: "database_error"})
        c = compare(run([1, 2, 3, 4, 5]), a, run([5, 4, 3, 2, 1]), b)
        assert (c.correct_a, c.correct_b) == (2, 2)
        assert (c.both, c.only_a, c.only_b, c.neither) == (1, 1, 1, 2)
        assert c.p_value == 1.0
        assert c.moved == {
            "correct -> wrong_rows": [2],
            "wrong_rows -> correct": [3],
            "wrong_rows -> database_error": [5],
        }
        assert c.verdict.startswith("no measurable difference")

    def test_measured_difference(self) -> None:
        ids = list(range(10))
        a = records({i: i < 8 for i in ids})
        b = records({i: False for i in ids})
        c = compare(run(ids), a, run(ids), b)
        assert c.p_value == pytest.approx(2 / 256)
        assert c.verdict.startswith("measured: the first run is better")

    def test_refuses_different_questions(self) -> None:
        with pytest.raises(NotComparable, match="different questions"):
            compare(run([1, 2]), records({1: True, 2: True}), run([1, 3]), records({1: True}))

    def test_refuses_different_gold_limits(self) -> None:
        r = records({1: True})
        with pytest.raises(NotComparable, match="gold"):
            compare(run([1], "x"), r, run([1], "y"), r)

    def test_refuses_an_incomplete_run(self) -> None:
        with pytest.raises(NotComparable, match="second run is incomplete: 1"):
            compare(run([1, 2]), records({1: True, 2: False}), run([1, 2]), records({1: True}))
