"""Fixed, stratified tuning/held-out split of benchmark questions (ADR 0013).

Tuning questions may be looked at and used to calibrate the system. Held-out questions
are used only for reported results. The split is made once, before any tuning, and is
reproducible from the question file, the percentage and the seed.
"""

import random
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

type Stratum = tuple[str, str]


@dataclass(frozen=True)
class Question:
    question_id: int
    db_id: str
    difficulty: str


@dataclass(frozen=True)
class Split:
    tuning: tuple[int, ...]
    held_out: tuple[int, ...]


def stratified_split(questions: Iterable[Question], tuning_percent: int, seed: int) -> Split:
    """Split questions so each (database, difficulty) stratum keeps its share.

    Integer arithmetic only, so no floating-point rounding can move a question. Each
    stratum gets the floor of its share; the leftover places go to the strata with the
    largest remainders (the largest remainder method), so the total is the rounded share
    of all questions. Ties are broken by the seeded generator, not by name order.
    """
    if not 1 <= tuning_percent <= 99:
        raise ValueError(f"tuning percent must be between 1 and 99, got {tuning_percent}")

    strata: dict[Stratum, list[int]] = defaultdict(list)
    seen: set[int] = set()
    for q in questions:
        if q.question_id in seen:
            raise ValueError(f"duplicate question_id {q.question_id}")
        seen.add(q.question_id)
        strata[(q.db_id, q.difficulty)].append(q.question_id)

    rng = random.Random(seed)  # noqa: S311 (reproducibility, not security)
    keys = sorted(strata)  # fixed order, independent of input order
    for key in keys:
        strata[key].sort()
        rng.shuffle(strata[key])

    total = len(seen)
    target = (total * tuning_percent + 50) // 100  # round half up
    quota = {key: len(strata[key]) * tuning_percent // 100 for key in keys}
    remainder = {key: len(strata[key]) * tuning_percent % 100 for key in keys}
    tie_break = {key: rng.random() for key in keys}
    leftover = target - sum(quota.values())
    for key in sorted(keys, key=lambda k: (-remainder[k], tie_break[k]))[:leftover]:
        quota[key] += 1

    tuning = sorted(i for key in keys for i in strata[key][: quota[key]])
    held_out = sorted(i for key in keys for i in strata[key][quota[key] :])
    return Split(tuple(tuning), tuple(held_out))
