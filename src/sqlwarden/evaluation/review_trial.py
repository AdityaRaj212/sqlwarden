"""Choosing the reviewer model (ADR 0033, task 5 of M11).

Each candidate reviews the same saved answers: those of the tuning run with version 1's
setup (run A of M10) that returned rows. For each candidate we count the wrong answers it
rejects and the right answers it rejects. The one with the larger difference, wrong
rejected minus right rejected, becomes the reviewer; if neither difference is above zero,
the reviewer is not run further.

ADR 0033 does not say what happens on a tie. Fixed before the trial ran: the cheaper
model, by the trial's measured cost, then the order the candidates were given in.

An unreadable reply rejects nothing: in the agent it means "not reviewed", and the answer
is returned as it was. The trial measures rejection only; the rewrite that follows a
rejection is measured by run D.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Tally:
    model: str
    right: int  # answers that were right, reviewed
    wrong: int
    right_rejected: int  # right answers the reviewer would send back: spoiled, at worst
    wrong_rejected: int  # wrong answers it would send back: caught, at best
    unreadable: int
    cost_usd: float

    @property
    def difference(self) -> int:
        return self.wrong_rejected - self.right_rejected


def tally(model: str, verdicts: Iterable[Mapping[str, Any]], cost_usd: float) -> Tally:
    rows = list(verdicts)
    right = [r for r in rows if r["correct"]]
    wrong = [r for r in rows if not r["correct"]]
    return Tally(
        model=model,
        right=len(right),
        wrong=len(wrong),
        right_rejected=sum(r["verdict"] == "reject" for r in right),
        wrong_rejected=sum(r["verdict"] == "reject" for r in wrong),
        unreadable=sum(r["verdict"] == "unreadable" for r in rows),
        cost_usd=cost_usd,
    )


def choose(tallies: Sequence[Tally]) -> str | None:
    """The reviewer by ADR 0033's rule, or None: no candidate's difference is above zero."""
    useful = [t for t in tallies if t.difference > 0]
    if not useful:
        return None
    order = {t.model: i for i, t in enumerate(tallies)}
    return min(useful, key=lambda t: (-t.difference, t.cost_usd, order[t.model])).model
