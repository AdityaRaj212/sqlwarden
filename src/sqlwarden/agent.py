"""The agent loop: link, write SQL, run it through every layer, repair (design 4.1, ADR 0005).

1. Linking (if on): the model names the tables it needs (sqlwarden.linker). A bad reply
   falls back to the whole schema.
2. The model writes SQL from the context of those tables (sqlwarden.context).
3. The SQL runs through `run_query` (sqlwarden.tool), so through every safety layer.
4. On a failure that a better query can fix, the next prompt shows the SQL and what was
   wrong, up to `max_attempts` attempts in all (F3).

What is repaired and what stops the request (ADR 0005, design 4.1):

| Outcome                                                  | Next step                  |
|----------------------------------------------------------|----------------------------|
| rows, including zero rows                                | done                       |
| parse error, unknown table, unlisted function or node    | repair                     |
| database error, cost limit, timeout                      | repair                     |
| write, DDL, multiple statements, anything not a query    | stop at once ("unsafe")    |
| result too large                                         | stop ("not_repairable")    |
| the same SQL as the attempt before                       | stop ("repeated")          |
| model or database unavailable                            | raised to the caller       |

"Anything not a query" stops too: the allowlist reports a DELETE or DROP at the top of
the tree as `not_a_query`, and telling it apart from EXPLAIN or SET is not worth a rule.
A result too large is not in ADR 0005's list of repaired outcomes, so it is not repaired.

"Repeated" (M4, found on the tuning split): the feedback shows only the last attempt, so
when a repair returns the same SQL, the next prompt would be identical to the last one.
At temperature 0 the reply would be identical too; another call would only cost time.

Feedback says what is known for sure, from the schema sqlwarden already has: for an
undefined column, which tables do have a column of that name; for a parse error, where
sqlglot stopped, and that PostgreSQL quotes names with double quotes if the SQL used
backticks (MySQL's quoting, common in model output).

Widening: if linking narrowed the schema and an attempt names a table or column that is
not there (an unknown_table rejection, or PostgreSQL errors 42P01 and 42703), the
following attempts see the whole schema (design 11, "Schema linker misses a table").

The model's replies and the database's errors are untrusted. They reach the next prompt
only through the context boundary, labelled as such, and the executor has already cut
error text to 300 characters.
"""

import re
from uuid import uuid4

from sqlwarden.answer import (
    Answer,
    Linking,
    ModelCall,
    Purpose,
    StopReason,
    call_model,
    check_source_allowed,
)
from sqlwarden.audit import AuditLog, EventRecord, RequestRecord
from sqlwarden.config import AgentSettings, Config, ModelConfig
from sqlwarden.context import (
    ContextTooLarge,
    Feedback,
    build_context,
    build_link_context,
    render,
)
from sqlwarden.linker import link
from sqlwarden.prompt import extract_sql
from sqlwarden.providers.base import Provider
from sqlwarden.safety.pipeline import Attempt
from sqlwarden.schema_info import quote_name
from sqlwarden.semantic import SemanticLayer
from sqlwarden.tool import open_query_tool

# Characters per prompt token, for the size budget. The M3 baseline's prompts measured
# 3.06 to 4.30, but the M4 agent's went down to 2.67: descriptions and sample values
# tokenise more densely (docs/verification.md, M4). 2.5 stays below the lowest measured.
# Each run records prompt characters and tokens, so its summary shows whether it holds.
CHARS_PER_TOKEN = 2.5

STOP_AT_ONCE = frozenset({"write", "multiple_statements", "not_a_query"})
REPAIRED_FAILURES = frozenset({"database_error", "cost_limit", "timeout"})
MISSING_NAME = frozenset({"42P01", "42703"})  # undefined_table, undefined_column


def budget_chars(model: ModelConfig) -> int:
    """Prompt size that leaves room for the longest reply the model may write."""
    return int((model.context_tokens - model.max_output_tokens) * CHARS_PER_TOKEN)


def answer(
    config: Config,
    source_name: str,
    question: str,
    provider: Provider,
    audit: AuditLog,
    layer: SemanticLayer,
    evidence: str | None = None,
    entry_point: str = "cli",
    settings: AgentSettings | None = None,
) -> Answer:
    settings = settings or config.agent
    source = config.data_source(source_name)
    check_source_allowed(source)
    if layer.source != source.name:
        raise ValueError(f"semantic layer of {layer.source!r} given for {source.name!r}")
    budget = budget_chars(config.model(provider.model_id))
    request_id = uuid4()
    audit.write(RequestRecord(request_id, entry_point, source.name, question, config.config_hash()))

    calls: list[ModelCall] = []
    every_table = tuple(layer.tables)
    tables = every_table
    linking: Linking | None = None
    if settings.linking:
        prompt = render(build_link_context(layer, question, evidence))
        completion, call, step_id = call_model(config, provider, prompt, "link", audit, request_id)
        calls.append(call)
        result = link(completion.text, layer)
        linking = Linking(result.tables, result.chosen, result.added, result.fallback)
        tables = result.tables
        detail = f"tables: {', '.join(result.tables)}"
        if result.added:
            detail += f"; added through keys: {', '.join(result.added)}"
        audit.write(
            EventRecord(
                request_id, uuid4(), attempt=0, stage="link",
                decision="fallback" if result.fallback else "linked",
                reason=result.fallback, detail=detail, parent_step_id=step_id,
            )
        )  # fmt: skip

    attempts: list[Attempt] = []
    dropped: list[str] = []
    matched: list[str] = []
    feedback: Feedback | None = None
    widened_at: int | None = None
    stop: StopReason | None = None
    stop_detail: str | None = None
    with open_query_tool(source, audit, request_id) as tool:
        for number in range(1, settings.max_attempts + 1):
            try:
                context = build_context(
                    layer, tables, question, evidence,
                    semantic=settings.semantic, feedback=feedback, budget_chars=budget,
                    rules=settings.rules, examples=settings.examples, values=settings.values,
                )  # fmt: skip
            except ContextTooLarge as exc:
                stop, stop_detail = "context_too_large", str(exc)
                break
            dropped += [d for d in context.dropped if d not in dropped]
            shown = [f"{m.table}.{m.column}: {m.value}" for m in context.matches]
            matched += [m for m in shown if m not in matched]
            purpose: Purpose = "generate" if feedback is None else "repair"
            completion, call, step_id = call_model(
                config, provider, render(context), purpose, audit, request_id
            )
            calls.append(call)
            sql = extract_sql(completion.text)
            attempt = tool.run_query(sql, number, parent_step_id=step_id)
            attempts.append(attempt)
            if attempt.result is not None:
                break
            if attempt.rejection is not None and attempt.rejection.reason in STOP_AT_ONCE:
                stop = "unsafe"
                break
            if attempt.failure is not None and attempt.failure.kind not in REPAIRED_FAILURES:
                stop = "not_repairable"
                break
            if len(attempts) > 1 and _same_sql(attempts[-2].sql_original, sql):
                stop = "repeated"
                break
            if number == settings.max_attempts:
                stop = "attempt_limit"
                break
            feedback = Feedback(sql or "(no SQL found in the reply)", _problem(attempt, layer))
            if tables != every_table and _names_something_missing(attempt):
                tables, widened_at = every_table, number + 1
    return Answer(
        request_id=request_id,
        data_source=source.name,
        calls=tuple(calls),
        attempts=tuple(attempts),
        linking=linking,
        widened_at=widened_at,
        context_dropped=tuple(dropped),
        matched_values=tuple(matched),
        stop_reason=stop,
        stop_detail=stop_detail,
    )


def _problem(attempt: Attempt, layer: SemanticLayer) -> str:
    if (r := attempt.rejection) is not None:
        match r.reason:
            case "parse_error":
                problem = f"The SQL could not be parsed: {r.detail}."
                if "`" in attempt.sql_original:
                    problem += " PostgreSQL quotes names with double quotes, not backticks."
                return problem
            case "unknown_table":
                return f"{r.detail}. Use only the tables in the schema."
            case _:
                return (
                    f"sqlwarden does not allow this: {r.detail}. Use plain SELECT, joins, "
                    "subqueries, CASE and common functions."
                )
    f = attempt.failure
    if f is None:
        raise AssertionError("an attempt to repair has a rejection or a failure")
    match f.kind:
        case "database_error":
            problem = f"PostgreSQL error: {f.message}"
            if f.sqlstate == "42703" and (name := _undefined_column(f.message)):
                problem += " " + _where_column_is(name, layer)
            return problem
        case "cost_limit":
            return f"{f.message}. Write a cheaper query: join on keys and filter early."
        case _:
            return "The query was cancelled after the time limit. Write a faster query."


_UNDEFINED_COLUMN = re.compile(r'column (?:"?[^".\s]+"?\.)?"?(.+?)"? does not exist')


def _undefined_column(message: str) -> str | None:
    match = _UNDEFINED_COLUMN.match(message)
    return match.group(1) if match else None


def _where_column_is(name: str, layer: SemanticLayer) -> str:
    tables = [t.name for t in layer.tables.values() if any(c.name == name for c in t.columns)]
    if not tables:
        folded = name.lower()
        tables = [
            t.name
            for t in layer.tables.values()
            if any(c.name.lower() == folded for c in t.columns)
        ]
    quoted = quote_name(name)
    if tables:
        return f"A column {quoted} is in table {', '.join(tables)}."
    return f"No table in the schema has a column {quoted}."


def _same_sql(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def _names_something_missing(attempt: Attempt) -> bool:
    if attempt.rejection is not None:
        return attempt.rejection.reason == "unknown_table"
    return attempt.failure is not None and attempt.failure.sqlstate in MISSING_NAME
