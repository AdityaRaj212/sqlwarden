"""The agent loop: link, write SQL, run it through every layer, repair (design 4.1, ADR 0005).

1. Linking (if on): the model names the tables it needs (sqlwarden.linker). A bad reply
   falls back to the whole schema.
2. The model writes SQL from the context of those tables (sqlwarden.context).
3. The SQL runs through `run_query` (sqlwarden.tool), so through every safety layer.
4. On a failure that a better query can fix, the next prompt shows the SQL and what was
   wrong, up to `max_attempts` attempts per model (F3).
5. When a model's attempts run out, or it repeats its SQL, the request escalates to the
   next model of the chain (sqlwarden.router), which gets the same feedback: the last SQL
   and what was wrong with it (design 5.3). With a chain of one model this is where the
   request stops, as before M5.

What is repaired and what stops the request (ADR 0005, design 4.1):

| Outcome                                                  | Next step                  |
|----------------------------------------------------------|----------------------------|
| rows, including zero rows                                | done                       |
| parse error, unknown table, unlisted function or node    | repair                     |
| database error, cost limit, timeout                      | repair                     |
| write, DDL, multiple statements, anything not a query    | stop at once ("unsafe")    |
| result too large                                         | stop ("not_repairable")    |
| the same SQL as the attempt before                       | escalate, or stop ("repeated") |
| this model's `max_attempts` used                         | escalate, or stop ("attempt_limit") |
| a per-request limit of `routing` (S17)                   | stop ("request_limit")     |
| no model left, or the database unavailable               | raised to the caller       |

A security stop never escalates: another model would only give an attacker another try.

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
from collections.abc import Callable
from uuid import UUID, uuid4

from sqlwarden.answer import (
    Answer,
    Linking,
    ModelCall,
    Purpose,
    Review,
    ReviewStatus,
    StopReason,
    check_source_allowed,
)
from sqlwarden.audit import AuditLog, EventRecord, RequestRecord
from sqlwarden.config import AgentSettings, Config, ConfigError, DataSourceConfig, ModelConfig
from sqlwarden.context import (
    Context,
    ContextTooLarge,
    Feedback,
    build_context,
    build_link_context,
    render,
)
from sqlwarden.embeddings import EmbeddingError
from sqlwarden.hybrid import rank_by_meaning, vectors_path
from sqlwarden.knowledge import Entry, KeywordIndex, rrf
from sqlwarden.linker import link
from sqlwarden.prompt import extract_sql
from sqlwarden.providers.base import ProviderError
from sqlwarden.reviewer import (
    Unreadable,
    Verdict,
    read_verdict,
    redact,
    review_prompt,
    shown_values,
)
from sqlwarden.router import RequestLimitReached, RetryOf, Router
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
    router: Router,
    audit: AuditLog,
    layer: SemanticLayer,
    evidence: str | None = None,
    entry_point: str = "cli",
    settings: AgentSettings | None = None,
    retry: RetryOf | None = None,
) -> Answer:
    settings = settings or config.agent
    source = config.data_source(source_name)
    check_source_allowed(config, source)
    if layer.source != source.name:
        raise ValueError(f"semantic layer of {layer.source!r} given for {source.name!r}")
    request_id = uuid4()
    retry_of = retry.request_id if retry else None
    audit.write(
        RequestRecord(
            request_id, entry_point, source.name, question, config.config_hash(), retry_of
        )
    )
    route = router.start(source, audit, request_id, retry)

    calls: list[ModelCall] = []
    attempts: list[Attempt] = []
    dropped: list[str] = []
    matched: list[str] = []
    stop: StopReason | None = None
    stop_detail: str | None = None
    every_table = tuple(layer.tables)
    tables = every_table
    linking: Linking | None = None
    feedback: Feedback | None = None
    widened_at: int | None = None
    review: Review | None = None
    returned: int | None = None
    if settings.review and config.review is None:
        raise ConfigError("agent.review needs a review section naming the reviewer model")
    found, fallback = _find_knowledge(config, source, layer, question, settings, audit, request_id)
    try:
        if settings.linking:
            link_prompt = render(build_link_context(layer, question, evidence, found))
            completion, call, step_id = route.call(lambda _: link_prompt, "link")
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

        on_model: dict[str, int] = {}  # attempts per model, for max_attempts
        with open_query_tool(source, audit, request_id) as tool:

            def write(repair: Feedback | None) -> Attempt:
                """One model call for SQL, then one run through every layer."""
                built: list[Context] = []

                def prompt_for(model: ModelConfig, visible: tuple[str, ...] = tables) -> str:
                    # Built for the model that gets it: the budget depends on its context.
                    context = build_context(
                        layer, visible, question, evidence,
                        semantic=settings.semantic, feedback=repair,
                        budget_chars=budget_chars(model),
                        rules=settings.rules, examples=settings.examples,
                        values=settings.values, knowledge=found,
                    )  # fmt: skip
                    built.append(context)
                    return render(context)

                purpose: Purpose = "generate" if repair is None else "repair"
                completion, call, step_id = route.call(prompt_for, purpose)
                calls.append(call)
                context = built[-1]
                dropped.extend(d for d in context.dropped if d not in dropped)
                shown = [f"{m.table}.{m.column}: {m.value}" for m in context.matches]
                matched.extend(m for m in shown if m not in matched)
                sql = extract_sql(completion.text)
                attempt = tool.run_query(sql, len(attempts) + 1, parent_step_id=step_id)
                attempts.append(attempt)
                return attempt

            while True:
                try:
                    attempt = write(feedback)
                except ContextTooLarge as exc:
                    stop, stop_detail = "context_too_large", str(exc)
                    break
                if attempt.result is not None:
                    break
                if attempt.rejection is not None and attempt.rejection.reason in STOP_AT_ONCE:
                    stop = "unsafe"
                    break
                if attempt.failure is not None and attempt.failure.kind not in REPAIRED_FAILURES:
                    stop = "not_repairable"
                    break
                model_id = calls[-1].model_id
                on_model[model_id] = on_model.get(model_id, 0) + 1
                ran_out: StopReason | None = None
                sql = attempt.sql_original
                if len(attempts) > 1 and _same_sql(attempts[-2].sql_original, sql):
                    ran_out = "repeated"
                elif on_model[model_id] >= settings.max_attempts:
                    ran_out = "attempt_limit"
                if ran_out is not None and not route.escalate(ran_out):
                    stop = ran_out
                    break
                feedback = Feedback(sql or "(no SQL found in the reply)", _problem(attempt, layer))
                if tables != every_table and _names_something_missing(attempt):
                    tables, widened_at = every_table, len(attempts) + 1

            if settings.review and stop is None and attempts and attempts[-1].result is not None:
                reviewer = config.reviewer_for(source)
                rows_allowed = config.review_rows_allowed(source)
                sent: list[bool] = []  # whether a review prompt reached the reviewer model
                values: list[str] = []  # every value shown to the reviewer, for the log

                def verdict_of(reviewer: ModelConfig, a: Attempt) -> Verdict | str:
                    try:
                        prompt = review_prompt(
                            layer, a, question, evidence, found, rows_allowed,
                            budget_chars(reviewer),
                        )  # fmt: skip
                        if rows_allowed:
                            values.extend(shown_values(a))
                        completion, call, _ = route.call_one(reviewer, prompt, "review")
                    except ContextTooLarge as exc:
                        return f"the review prompt does not fit the reviewer model: {exc}"
                    except RequestLimitReached as exc:
                        return f"the request reached a limit ({exc})"
                    except ProviderError as exc:
                        sent.append(True)
                        return f"the reviewer model failed: {exc}"
                    sent.append(True)
                    calls.append(call)
                    try:
                        return read_verdict(completion.text)
                    except Unreadable:
                        return "the reviewer's reply could not be read"

                def record(decision: str, reason: str) -> None:
                    shown = "yes" if rows_allowed and sent else "no"
                    audit.write(
                        EventRecord(
                            request_id, uuid4(), attempt=len(attempts), stage="review",
                            decision=decision, reason=redact(reason, values)[:300],
                            detail=f"rows shown: {shown}",
                        )
                    )  # fmt: skip

                review, returned, stop = _review(
                    reviewer, attempts, verdict_of, write, record, layer,
                    lambda: rows_allowed and bool(sent),
                )  # fmt: skip
    except RequestLimitReached as exc:
        stop, stop_detail = "request_limit", str(exc)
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
        route=tuple(route.events),
        retry_of=retry_of,
        knowledge=tuple(e.heading for e in found),
        knowledge_fallback=fallback,
        review=review,
        returned=returned,
    )


def _review(
    reviewer: ModelConfig | None,
    attempts: list[Attempt],
    verdict_of: Callable[[ModelConfig, Attempt], Verdict | str],
    rewrite: Callable[[Feedback], Attempt],
    record: Callable[[str, str], None],
    layer: SemanticLayer,
    rows_shown: Callable[[], bool],
) -> tuple[Review, int | None, StopReason | None]:
    """One review of the last attempt, and at most one rewrite and second review
    (ADR 0033, design-v2 section 4). Returns the review, the attempt to return if not the
    last, and a stop reason if the rewrite tried to write."""
    first = len(attempts) - 1
    answer = attempts[first]

    def done(
        status: ReviewStatus, detail: str, verdicts: tuple[str, ...],
        returned: int | None = None, stop: StopReason | None = None,
    ) -> tuple[Review, int | None, StopReason | None]:  # fmt: skip
        return Review(status, detail, rows_shown(), verdicts, first), returned, stop

    def unreviewed(why: str, verdicts: tuple[str, ...] = ()) -> tuple[
        Review, int | None, StopReason | None
    ]:  # fmt: skip
        record("not_reviewed", why)
        return done("not_reviewed", why, verdicts)

    if reviewer is None:
        return unreviewed("the data policy does not allow the reviewer model")  # S21
    if not answer.tables:
        return unreviewed("the query read no table")
    verdict = verdict_of(reviewer, answer)
    if isinstance(verdict, str):
        return unreviewed(verdict)
    record("accept" if verdict.accept else "reject", verdict.reason)
    if verdict.accept:
        return done("accepted", verdict.reason, ("accept",))

    objection = verdict.reason

    def keep_first(why: str) -> tuple[Review, int | None, StopReason | None]:
        record("kept_first", why)
        return done("rejected", f"{objection} ({why})", ("reject",), returned=first)

    try:
        second = rewrite(Feedback(answer.sql_original, verdict.reason, objection=True))
    except RequestLimitReached as exc:
        return keep_first(f"no second attempt: the request reached a limit ({exc})")
    except (ContextTooLarge, ProviderError) as exc:
        return keep_first(f"no second attempt: {exc}")
    if second.rejection is not None and second.rejection.reason in STOP_AT_ONCE:
        return done("rejected", verdict.reason, ("reject",), stop="unsafe")
    if second.result is None:
        return keep_first(f"the second attempt failed: {_problem(second, layer)}")
    if _same_sql(answer.sql_original, second.sql_original):
        return keep_first("the writer kept its query")
    again = verdict_of(reviewer, second)
    if isinstance(again, str):
        why = f"the second answer was not reviewed: {again}; the first was rejected: {objection}"
        return unreviewed(why, ("reject",))
    record("accept" if again.accept else "reject", again.reason)
    status: ReviewStatus = "accepted" if again.accept else "rejected"
    return done(status, again.reason, ("reject", "accept" if again.accept else "reject"))


def _find_knowledge(
    config: Config,
    source: DataSourceConfig,
    layer: SemanticLayer,
    question: str,
    settings: AgentSettings,
    audit: AuditLog,
    request_id: UUID,
) -> tuple[tuple[Entry, ...], str | None]:
    """Search the source's knowledge once per request (ADR 0032, 0040).

    Nothing happens, and nothing is recorded, when the setting is off or the source has no
    knowledge file: the prompts are then exactly version 1's. Hybrid search merges the
    keyword ranking with a ranking by meaning; when no embedding model is allowed for the
    source (S21), or the call fails, it is keyword search alone, and the audit event says
    why. Returns the entries and, if an embedding call failed, the reason.
    """
    if not settings.knowledge or not layer.knowledge:
        return (), None
    ranking = KeywordIndex(layer.knowledge).ranking(question)
    method, why, failed = "keyword", None, None
    if settings.knowledge_search == "hybrid":
        embedding = config.embedding_for(source)
        if config.embedding is None:
            why = "no embedding model configured"
        elif embedding is None:
            why = "the data policy does not allow the embedding model"
        else:
            path = vectors_path(config.semantic_dir, source.name)
            try:
                meaning = rank_by_meaning(embedding, path, layer.knowledge, question)
            except EmbeddingError as exc:
                why = failed = str(exc)
            else:
                ranking, method = rrf(ranking, meaning), "hybrid"
    found = tuple(layer.knowledge[i] for i in ranking[: settings.knowledge_entries])
    parts = [f"method: {method}" + (f" ({why})" if why else "")]
    if found:
        parts.append("entries: " + "; ".join(e.heading for e in found))
    audit.write(
        EventRecord(
            request_id, uuid4(), attempt=0, stage="knowledge",
            decision="found" if found else "none", detail="; ".join(parts),
        )
    )  # fmt: skip
    return found, failed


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
