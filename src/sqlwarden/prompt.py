"""The baseline's prompt (M1, ADR 0013) and SQL extraction from a model's reply.

The agent builds its prompts through the context boundary (sqlwarden.context) and
uses extract_sql from here.

The question and the hint are untrusted (design section 1). The prompt does not try to
defend against injection: whatever the model writes still has to pass the allowlist and
the database layers.
"""

import re

TEMPLATE = """You write one PostgreSQL query that answers a question about this database.

Database schema:
{schema}

Question: {question}
{hint}
Reply with exactly one PostgreSQL SELECT statement in a ```sql code block, and nothing else."""

_FENCED = re.compile(r"```[ \t]*(?:sql|postgresql|postgres)?[ \t]*\n?(.*?)```", re.S | re.I)
_OPEN_FENCE = re.compile(r"```[ \t]*(?:sql|postgresql|postgres)?[ \t]*\n?(.*)", re.S | re.I)


def build_prompt(schema: str, question: str, evidence: str | None = None) -> str:
    hint = f"Hint: {evidence}\n" if evidence else ""
    return TEMPLATE.format(schema=schema, question=question, hint=hint)


def extract_sql(text: str) -> str:
    """The first fenced code block; else the rest after an unclosed fence; else the text.

    Prose around the SQL is dropped here. Anything left that is not SQL fails parsing in
    the allowlist and counts as a failed attempt (design section 11).
    """
    if match := _FENCED.search(text):
        return match.group(1).strip()
    if match := _OPEN_FENCE.search(text):
        return match.group(1).strip()
    return text.strip()
