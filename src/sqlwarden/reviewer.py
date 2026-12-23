"""The reviewer: its prompt and its verdict (ADR 0033, design-v2 section 4).

After a query returns rows, a separate model call checks whether the SQL answers the
question. This module only builds the prompt (through the context boundary) and reads the
reply; the agent loop (sqlwarden.agent) decides what happens next, and every call goes
through the router, so the data policy, the limits and the audit log apply to it.

The reply is one JSON object, `{"verdict": "accept" | "reject", "reason": "..."}`. The
last such object in the reply counts, so a model that thinks aloud before answering is
still read. Anything else is `Unreadable`, and the answer is returned "not reviewed":
reviewing is about quality, not safety, so it may fail open.

`accept` is not proof that an answer is right, and nothing here words it that way.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

from sqlwarden.context import REVIEW_ROWS, build_review_context, render, shown_text
from sqlwarden.knowledge import Entry
from sqlwarden.safety.pipeline import Attempt
from sqlwarden.semantic import SemanticLayer

REASON_CHARS = 300  # as the executor cuts error text, before it reaches a prompt or the log
_DECODER = json.JSONDecoder()


class Unreadable(Exception):
    """The reviewer's reply holds no verdict."""


@dataclass(frozen=True)
class Verdict:
    accept: bool
    reason: str


def review_prompt(
    layer: SemanticLayer,
    attempt: Attempt,
    question: str,
    evidence: str | None,
    knowledge: tuple[Entry, ...],
    rows_shown: bool,
    budget_chars: int | None = None,
) -> str:
    """The review prompt for an attempt that returned rows. Raises ContextTooLarge."""
    if attempt.result is None:
        raise ValueError("only an attempt with a result is reviewed")
    context = build_review_context(
        layer, attempt.sql_executed or attempt.sql_original, attempt.tables, attempt.result,
        question, evidence, knowledge, rows_shown, budget_chars,
    )  # fmt: skip
    return render(context)


def read_verdict(reply: str) -> Verdict:
    """The last JSON object in the reply that holds a verdict. Each `{` is tried as the start
    of an object with a real JSON decoder, so braces inside strings do not confuse it."""
    found: Verdict | None = None
    for start in (i for i, c in enumerate(reply) if c == "{"):
        try:
            value, _ = _DECODER.raw_decode(reply, start)
        except json.JSONDecodeError:
            continue
        verdict = value.get("verdict") if isinstance(value, dict) else None
        if isinstance(verdict, str) and verdict.lower() in ("accept", "reject"):
            reason = " ".join(str(value.get("reason") or "").split()) or "no reason given"
            found = Verdict(verdict.lower() == "accept", reason[:REASON_CHARS])
    if found is None:
        raise Unreadable(f"no verdict in the reviewer's reply ({len(reply):,} characters)")
    return found


def shown_values(attempt: Attempt) -> tuple[str, ...]:
    """The text of every value a review prompt shows from the attempt's rows, as shown
    (cut values: the part shown). With `redact`, it keeps them out of the audit log."""
    if attempt.result is None:
        return ()
    rows = attempt.result.rows[:REVIEW_ROWS]
    return tuple(shown_text(v) for row in rows for v in row if v is not None)


def redact(text: str, values: Iterable[str]) -> str:
    """`text` with each value it quotes replaced by "…": whole words, any case, the
    longest value first (S33). A value the reviewer reworded or quoted in part is not
    found: this narrows what the log can hold, it does not prove the log holds none."""
    for value in sorted({v.strip() for v in values if v.strip()}, key=len, reverse=True):
        start = r"(?<!\w)" if _word(value[0]) else ""
        end = r"(?!\w)" if _word(value[-1]) else ""
        text = re.sub(start + re.escape(value) + end, "…", text, flags=re.IGNORECASE)
    return text


def _word(char: str) -> bool:
    return char.isalnum() or char == "_"
