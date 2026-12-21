"""The M10 search test: does a search return the question's hint? (ADR 0032)

The rules were fixed in ADR 0032 before any run:
- Each tuning question with a hint is a case; it is found at k if the hint's entry is among
  the first k entries returned for the question, from its own database's file.
- k is the smallest of 1, 3 and 5 whose keyword hit rate is within 2 percentage points of
  the best of the three. The methods are compared at that k.
- A challenger replaces keyword search only if it finds the hint on measurably more
  questions: exact McNemar test, p < 0.05 divided by the number of challengers (0.025 for
  the first round's two), so the chance of a false win stays at 5%. If several pass, the
  one with more hits wins; a tie goes to embeddings alone, one search instead of two, then
  to the order given.
- ADR 0039 adds embedding models: each model brings two challengers, `embeddings:<model>`
  and `hybrid:<model>`, and every model ever tried is counted.

Rankings are lists of entry positions in the file, best first. Keyword search lists only
entries that share a word with the question; embeddings rank every entry; hybrid merges
the two by reciprocal rank fusion, 1/(60 + rank) from each list.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlwarden.evaluation.compare import mcnemar_exact
from sqlwarden.knowledge import KeywordIndex, by_meaning
from sqlwarden.knowledge import rrf as rrf  # re-exported for the search test

K_CHOICES = (1, 3, 5)
WITHIN = 0.02  # two percentage points
FALSE_WIN = 0.05  # shared by all challengers (Bonferroni)


def keyword_ranking(index: KeywordIndex, question: str) -> list[int]:
    return index.ranking(question)


embedding_ranking = by_meaning  # the agent's own ranking functions, so the test measures them


def hits_at(
    rankings: Mapping[int, Sequence[int]], targets: Mapping[int, int], k: int
) -> dict[int, bool]:
    """Question ID -> whether its hint's entry is in the first k."""
    return {q: targets[q] in list(r)[:k] for q, r in rankings.items()}


def hit_rates(
    rankings: Mapping[int, Sequence[int]], targets: Mapping[int, int]
) -> dict[int, float]:
    return {k: sum(hits_at(rankings, targets, k).values()) / len(rankings) for k in K_CHOICES}


def choose_k(rates: Mapping[int, float]) -> int:
    best = max(rates.values())
    return min(k for k, rate in rates.items() if rate >= best - WITHIN - 1e-9)


@dataclass(frozen=True)
class Challenge:
    hits: int
    only_keyword: int
    only_challenger: int
    p: float
    alpha: float  # FALSE_WIN shared by the challengers of this decision

    @property
    def wins(self) -> bool:
        return self.only_challenger > self.only_keyword and self.p < self.alpha


@dataclass(frozen=True)
class Decision:
    keyword_hits: int
    challengers: dict[str, Challenge]
    winner: str  # keyword, or the name of the winning challenger


def decide(keyword: Mapping[int, bool], challengers: Mapping[str, Mapping[int, bool]]) -> Decision:
    alpha = FALSE_WIN / len(challengers)
    results = {}
    for name, found in challengers.items():
        only_k = sum(keyword[q] and not found[q] for q in keyword)
        only_c = sum(found[q] and not keyword[q] for q in keyword)
        results[name] = Challenge(
            sum(found.values()), only_k, only_c, mcnemar_exact(only_k, only_c), alpha
        )
    order = list(results)
    passed = sorted(
        (n for n in order if results[n].wins),
        key=lambda n: (-results[n].hits, not n.startswith("embeddings"), order.index(n)),
    )
    return Decision(sum(keyword.values()), results, passed[0] if passed else "keyword")
