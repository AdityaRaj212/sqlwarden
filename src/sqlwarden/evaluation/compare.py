"""Paired comparison of two evaluation runs over the same questions (ADR 0018).

At temperature 0 a rerun repeats itself, so the noise left is which questions are in the
set. Only the questions where the runs disagree carry information: the exact McNemar
test asks how often chance alone, with each disagreement equally likely to go either
way, would split them at least as unevenly. The paired bootstrap resamples questions to
give an interval for the difference in execution accuracy.
"""

import math
import random
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

MEASURED_BELOW = 0.05  # ADR 0018: a difference is "measured" only when p is below this
RESAMPLES = 10_000
SEED = 0


class NotComparable(Exception):
    """The two runs cannot be compared question by question."""


@dataclass(frozen=True)
class Comparison:
    questions: int
    correct_a: int
    correct_b: int
    both: int
    only_a: int
    only_b: int
    neither: int
    p_value: float
    interval: tuple[float, float]  # 95%, for accuracy of A minus accuracy of B
    resamples: int
    seed: int
    moved: dict[str, list[int]]  # "outcome in A -> outcome in B": question IDs

    @property
    def verdict(self) -> str:
        if self.p_value < MEASURED_BELOW:
            better = "first" if self.only_a > self.only_b else "second"
            return f"measured: the {better} run is better (p = {self.p_value:.3g})"
        return f"no measurable difference (p = {self.p_value:.3g})"


def mcnemar_exact(only_a: int, only_b: int) -> float:
    """Two-sided exact McNemar p-value: a binomial test of the disagreements at 1/2."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(min(only_a, only_b) + 1)) / (1 << n)
    return min(1.0, 2 * tail)


@dataclass(frozen=True)
class OverRuns:
    more_a: int  # questions A answered correctly in more of its runs than B
    more_b: int
    ties: int
    p_value: float


def over_runs(
    a_runs: Sequence[Mapping[int, bool]],
    b_runs: Sequence[Mapping[int, bool]],
    questions: Sequence[int],
) -> OverRuns:
    """Paired test over repeated runs (ADR 0025): per question, count each model's
    correct runs, and test the questions where one is ahead with the same exact binomial
    test at 1/2. Questions stay the unit, so repeats are not counted as new questions;
    with one run each it is McNemar's test."""
    if len(a_runs) != len(b_runs) or not a_runs:
        raise NotComparable("both models need the same number of runs, at least one")
    runs = [*a_runs, *b_runs]
    if any(q not in r for r in runs for q in questions):
        raise NotComparable("every run must have every question")
    more_a = more_b = 0
    for q in questions:
        a, b = sum(r[q] for r in a_runs), sum(r[q] for r in b_runs)
        more_a += a > b
        more_b += b > a
    ties = len(questions) - more_a - more_b
    return OverRuns(more_a, more_b, ties, mcnemar_exact(more_a, more_b))


def paired_interval(
    a: Sequence[bool], b: Sequence[bool], resamples: int = RESAMPLES, seed: int = SEED
) -> tuple[float, float]:
    """95% percentile interval of accuracy(a) - accuracy(b), resampling questions."""
    n = len(a)
    diffs = [int(x) - int(y) for x, y in zip(a, b, strict=True)]
    rng = random.Random(seed)  # noqa: S311 (statistics, not secrets)
    stats = sorted(sum(rng.choices(diffs, k=n)) / n for _ in range(resamples))
    return stats[int(0.025 * resamples)], stats[int(0.975 * resamples) - 1]


def compare(
    run_a: Mapping[str, Any],
    records_a: Mapping[int, Mapping[str, Any]],
    run_b: Mapping[str, Any],
    records_b: Mapping[int, Mapping[str, Any]],
) -> Comparison:
    """Compare two complete runs (their run.json and records by question ID)."""
    ids_a = list(run_a["identity"]["question_ids"])
    ids_b = list(run_b["identity"]["question_ids"])
    if sorted(ids_a) != sorted(ids_b):
        raise NotComparable("the runs have different questions")
    if run_a["identity"]["gold_limits"] != run_b["identity"]["gold_limits"]:
        raise NotComparable("the runs score gold SQL with different limits")
    for name, ids, records in (("first", ids_a, records_a), ("second", ids_b, records_b)):
        missing = [i for i in ids if i not in records]
        if missing:
            raise NotComparable(f"the {name} run is incomplete: {len(missing)} questions missing")

    ids = sorted(ids_a)
    a = [bool(records_a[i]["correct"]) for i in ids]
    b = [bool(records_b[i]["correct"]) for i in ids]
    pairs = Counter(zip(a, b, strict=True))
    moved: dict[str, list[int]] = {}
    for i in ids:
        before, after = records_a[i]["outcome"], records_b[i]["outcome"]
        if before != after:
            moved.setdefault(f"{before} -> {after}", []).append(i)
    return Comparison(
        questions=len(ids),
        correct_a=sum(a),
        correct_b=sum(b),
        both=pairs[True, True],
        only_a=pairs[True, False],
        only_b=pairs[False, True],
        neither=pairs[False, False],
        p_value=mcnemar_exact(pairs[True, False], pairs[False, True]),
        interval=paired_interval(a, b),
        resamples=RESAMPLES,
        seed=SEED,
        moved=dict(sorted(moved.items(), key=lambda kv: -len(kv[1]))),
    )
