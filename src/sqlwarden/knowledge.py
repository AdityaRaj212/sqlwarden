"""Business knowledge: definitions the team writes, and how they are ranked (ADR 0032, 0040).

One optional Markdown file per data source, `<source>.knowledge.md` in `semantic_dir`.
Each `##` heading starts an entry; a `#` title line may come first:

    ## Active customer
    A customer with at least one order in the last 90 days.

An entry, heading and text together, is at most MAX_ENTRY_CHARS characters. A source reads
only its own file, so one source's knowledge never reaches a question about another
(S20). A malformed file raises KnowledgeError; loading the semantic layer turns it into
SemanticError, which refuses the source until it is fixed, as for the other semantic files.

Search is BM25, the standard keyword ranking: an entry scores for each word of the
question it contains, more for rare words and for words repeated in a short entry. An
entry that shares no meaningful word with the question scores nothing and is never
returned. Words are lowercased, stop words dropped and a plural `s` removed, so
"customers" finds "customer". There is no other stemming and no synonyms: an entry that
uses other words for the same thing is missed.

Hybrid search (ADR 0040, the default) adds a ranking by meaning: the cosine similarity of
the question's embedding to each entry's (`by_meaning`), merged with the keyword ranking
by reciprocal rank fusion (`rrf`), exactly as M10's search test measured it. The embedding
calls live in sqlwarden.hybrid; this module only ranks.

Trust: the team chose the file, but its text may have been copied from anywhere, so the
prompt labels it untrusted (sqlwarden.context, S18).
"""

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlwarden.embeddings import cosine

MAX_ENTRY_CHARS = 1_000

# BM25's usual constants: how fast repeats of a word stop adding (k1), and how much a long
# entry is penalised (b).
K1 = 1.2
B = 0.75

# Reciprocal rank fusion: each list gives an entry 1 / (RRF_K + its rank). 60 is the
# constant of the method's paper, and the one M10's search test used.
RRF_K = 60

STOP_WORDS = frozenset(
    """a an and are as at be been but by can could did do does for from had has have how i if
    in into is it its list me much many my name names of on or show tell than that the
    their them then there these they this those to was were what when where which who whom
    whose why will with would you your""".split()  # noqa: SIM905
)

_WORD = re.compile(r"[a-z0-9]+")


class KnowledgeError(Exception):
    """The knowledge file is malformed; the message names the file and the place."""


@dataclass(frozen=True)
class Entry:
    heading: str
    text: str


def knowledge_path(directory: Path, source: str) -> Path:
    return directory / f"{source}.knowledge.md"


def load_knowledge(directory: Path, source: str) -> tuple[Entry, ...]:
    """The source's entries; none if it has no knowledge file."""
    path = knowledge_path(directory, source)
    if not path.exists():
        return ()
    return parse_knowledge(path.read_text(), path.name)


def parse_knowledge(text: str, name: str) -> tuple[Entry, ...]:
    entries: list[Entry] = []
    heading: str | None = None
    body: list[str] = []

    def finish() -> None:
        if heading is None:
            return
        content = "\n".join(body).strip()
        if not content:
            raise KnowledgeError(f"{name}: entry {heading!r} has no text")
        if len(heading) + len(content) > MAX_ENTRY_CHARS:
            raise KnowledgeError(
                f"{name}: entry {heading!r} is longer than {MAX_ENTRY_CHARS:,} characters"
            )
        if any(e.heading == heading for e in entries):
            raise KnowledgeError(f"{name}: entry {heading!r} appears twice")
        entries.append(Entry(heading, content))

    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("## ") or line.rstrip() == "##":
            finish()
            heading, body = line[3:].strip(), []
            if not heading:
                raise KnowledgeError(f"{name}: line {number}: an entry heading is empty")
        elif heading is not None:
            body.append(line)
        elif line.strip() and not (line.startswith("# ") and not entries):
            raise KnowledgeError(f"{name}: line {number}: text before the first '## ' entry")
    finish()
    return tuple(entries)


def words(text: str) -> list[str]:
    """Lowercase words without stop words, and without a plural `s` (`class` keeps it)."""
    out = []
    for word in _WORD.findall(text.lower()):
        if word in STOP_WORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


class KeywordIndex:
    """BM25 over one source's entries, in memory. Built per request: the files are small."""

    def __init__(self, entries: tuple[Entry, ...]) -> None:
        self.entries = entries
        self._docs = [words(f"{e.heading}\n{e.text}") for e in entries]
        self._average = sum(map(len, self._docs)) / len(self._docs) if self._docs else 0.0
        counts: dict[str, int] = {}
        for doc in self._docs:
            for word in set(doc):
                counts[word] = counts.get(word, 0) + 1
        n = len(self._docs)
        # The "+ 1" form of the weight: never negative, even for a word in every entry.
        self._weight = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in counts.items()}

    def scores(self, question: str) -> list[float]:
        terms = set(words(question))
        out = []
        for doc in self._docs:
            score = 0.0
            for term in terms & set(doc):
                tf = doc.count(term)
                norm = K1 * (1 - B + B * len(doc) / self._average)
                score += self._weight[term] * tf * (K1 + 1) / (tf + norm)
            out.append(score)
        return out

    def ranking(self, question: str) -> list[int]:
        """Positions of the entries that share a word with the question, best first; equal
        scores keep the file's order."""
        scores = self.scores(question)
        return sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])

    def search(self, question: str, k: int) -> tuple[Entry, ...]:
        """The best `k` entries that share a word with the question."""
        return tuple(self.entries[i] for i in self.ranking(question)[:k])


def entry_text(entry: Entry) -> str:
    """What is embedded for an entry: its heading and its text."""
    return f"{entry.heading}\n{entry.text}"


def by_meaning(question: Sequence[float], entries: Sequence[Sequence[float]]) -> list[int]:
    """Every entry's position, most similar to the question first; ties keep file order."""
    similarity = [cosine(question, e) for e in entries]
    return sorted(range(len(entries)), key=lambda i: -similarity[i])


def rrf(*rankings: Sequence[int]) -> list[int]:
    """Merge rankings: an entry ranked well by any of them rises. Ties keep file order."""
    score: dict[int, float] = {}
    for ranking in rankings:
        for rank, entry in enumerate(ranking, start=1):
            score[entry] = score.get(entry, 0.0) + 1 / (RRF_K + rank)
    return sorted(score, key=lambda e: (-score[e], e))
