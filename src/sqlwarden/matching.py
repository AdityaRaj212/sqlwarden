"""Match words of the question and hint to stored values (ADR 0019).

The value index (`<source>.values.json`, built by `sqlwarden init`) holds every distinct
value of the short text columns that may be sampled. Here, plain Python looks up the
question's words and phrases in it, for the linked tables only:

1. exact matches, ignoring case and spacing: words and phrases of up to three words,
   and anything quoted in the question or hint (so `'F'` in "female refers to
   sex = 'F'" finds the stored `F`);
2. close spellings (difflib's ratio at least CLOSE) for phrases of at least
   MIN_CLOSE_CHARS characters. Numbers are matched exactly or not at all: `1989` and
   `189` are close spellings but different values.

At most PER_COLUMN matches per column and PER_QUESTION in all, exact ones first. No
database access happens here. Matching is by spelling, not meaning: "female" does not
find `F` unless the hint quotes it.
"""

import difflib
import re
from dataclasses import dataclass

from sqlwarden.semantic import SemanticLayer

PER_COLUMN = 3
PER_QUESTION = 20
CLOSE = 0.85
MIN_CLOSE_CHARS = 4
MAX_WORDS = 3

# Words that would match too much on their own; a phrase made only of these is skipped.
_STOPWORD_TEXT = """
    a an and are as at be by did do does for from has have how in is it its many me much
    of on or than that the their there these this those to was were what when where
    which who whose why with
"""
STOPWORDS = frozenset(_STOPWORD_TEXT.split())

_NUMBER = re.compile(r"[\d\s.,:/+-]+")
_WORD = re.compile(r"\w+(?:[-'./]\w+)*")
_QUOTED = re.compile(r"'([^']+)'|\"([^\"]+)\"|`([^`]+)`")


@dataclass(frozen=True)
class Match:
    table: str
    column: str
    value: str
    exact: bool


def match_values(
    layer: SemanticLayer, tables: tuple[str, ...], question: str, evidence: str | None
) -> tuple[Match, ...]:
    text = question if not evidence else f"{question}\n{evidence}"
    quoted, phrases = _phrases(text)
    exact_keys = quoted | phrases
    close_keys = sorted(
        p for p in phrases if len(p) >= MIN_CLOSE_CHARS and not _NUMBER.fullmatch(p)
    )

    exact: list[Match] = []
    close: list[tuple[float, int, Match]] = []
    order = 0
    for table in tables:
        for column, values in layer.values.get(table, {}).items():
            normal = {_normal(v): v for v in values}
            words = {k: v for k, v in normal.items() if not _NUMBER.fullmatch(k)}
            found = [
                Match(table, column, normal[k], True) for k in sorted(exact_keys) if k in normal
            ]
            exact += found[:PER_COLUMN]
            room = PER_COLUMN - len(found[:PER_COLUMN])
            if room <= 0:
                continue
            seen = {m.value for m in found}
            scored: dict[str, float] = {}
            for phrase in close_keys:
                for key in difflib.get_close_matches(phrase, words, n=room, cutoff=CLOSE):
                    value = normal[key]
                    if value not in seen:
                        ratio = difflib.SequenceMatcher(None, phrase, key).ratio()
                        scored[value] = max(scored.get(value, 0.0), ratio)
            best = sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))[:room]
            for value, ratio in best:
                close.append((ratio, order, Match(table, column, value, False)))
                order += 1
    ranked = exact + [m for _, _, m in sorted(close, key=lambda x: (-x[0], x[1]))]
    return tuple(ranked[:PER_QUESTION])


def _phrases(text: str) -> tuple[set[str], set[str]]:
    """Quoted strings, and word n-grams that are not only stopwords."""
    quoted = {_normal(next(g for g in m.groups() if g)) for m in _QUOTED.finditer(text)}
    words = [w.casefold() for w in _WORD.findall(text)]
    phrases = set()
    for n in range(1, MAX_WORDS + 1):
        for i in range(len(words) - n + 1):
            gram = words[i : i + n]
            if all(w in STOPWORDS for w in gram):
                continue
            phrase = " ".join(gram)
            if len(phrase) >= 2:
                phrases.add(phrase)
    return {q for q in quoted if q}, phrases


def _normal(text: str) -> str:
    return " ".join(text.split()).casefold()
