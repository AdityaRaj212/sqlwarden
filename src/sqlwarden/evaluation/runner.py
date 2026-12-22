"""The evaluation runner: every question answered as served, scored against gold (M3, M4).

- Each question is answered by the baseline (sqlwarden.baseline) or the agent
  (sqlwarden.agent), the same code the command line uses, so the model calls, allowlist,
  executor and audit log are the served ones (design 9). Requests are recorded in the
  audit log with entry point `evaluation`.
- Gold SQL runs on a separate, trusted connection with the gold limits (scorer.py).
- One JSON line per question is appended and synced to disk as soon as the question is
  finished. A stopped run resumes by skipping the questions already in the file.
- `run.json` holds the run's identity (dataset, split, model, prompt, limits, code). A
  resumed run must have the same identity, so one run never mixes two configurations.

When to stop and when to record a failure:
- The model is unavailable (rate limit, server error, timeout): wait and try again, as
  `RetryPolicy` says; after the last try the run stops. Counting it as a wrong answer
  would score the provider's outage as the system's mistake.
- Any other model error (such as a prompt too long for the context): it would happen
  again, so it is recorded as the question's outcome, `model_error`.
- The audit log, the database or the configuration fails: the run stops.
"""

import json
import os
import time
import warnings
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

import psycopg

from sqlwarden import agent
from sqlwarden.answer import Answer, SourceNotAllowed
from sqlwarden.audit import AuditLog, AuditUnavailable
from sqlwarden.baseline import answer_baseline
from sqlwarden.catalog import SchemaError
from sqlwarden.config import AgentSettings, Config, ConfigError, Limits
from sqlwarden.evaluation.dataset import BirdQuestion
from sqlwarden.evaluation.scorer import GOLD_LIMITS, compare, run_gold
from sqlwarden.executor import DatabaseUnavailable, QueryFailure, QueryResult
from sqlwarden.providers.base import Provider, ProviderError, ProviderUnavailable
from sqlwarden.router import Router
from sqlwarden.safety.pipeline import Attempt
from sqlwarden.semantic import SemanticLayer

type AnswerFn = Callable[[BirdQuestion], Answer]
# How BIRD's hint reaches the agent (ADR 0035's runs): handed over with the question, as
# in version 1 (run A); left out (run B); or found by knowledge search in the source's
# knowledge file, which holds every hint of its database (run C, scripts/bird_knowledge.py).
type Hints = Literal["handed", "none", "retrieved"]


class RunStopped(Exception):
    """The run cannot go on. Finished questions are kept; run again to resume."""


@dataclass(frozen=True)
class RetryPolicy:
    """Seconds to wait before each further try while the model is unavailable."""

    delays_s: tuple[float, ...] = (10.0, 60.0, 300.0)


@dataclass(frozen=True)
class QuestionRecord:
    question_id: int
    db_id: str
    difficulty: str
    outcome: str
    correct: bool
    model_tries: int
    total_ms: int
    gold_sql: str
    gold_rows: int | None = None
    gold_columns: int | None = None
    gold_ms: int | None = None
    gold_failure: str | None = None
    request_id: str | None = None
    model_id: str | None = None
    model_reply: str | None = None
    model_output_truncated: bool | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    model_ms: int | None = None
    model_calls: int | None = None
    attempts_used: int | None = None
    stop_reason: str | None = None
    linked_tables: list[str] | None = None
    link_fallback: str | None = None
    widened_at: int | None = None
    context_dropped: list[str] | None = None
    matched_values: list[str] | None = None
    knowledge: list[str] | None = None  # headings of the knowledge entries found (M10)
    sql_from_model: str | None = None
    sql_executed: str | None = None
    rejection_reason: str | None = None
    rejection_detail: str | None = None
    failure_kind: str | None = None
    failure_message: str | None = None
    failure_sqlstate: str | None = None
    estimated_cost: float | None = None
    predicted_rows: int | None = None
    predicted_columns: int | None = None
    predicted_truncated: bool | None = None
    execute_ms: int | None = None
    calls: list[dict[str, Any]] | None = None  # every model call, its reply included
    attempts: list[dict[str, Any]] | None = None  # every attempt, the final one last
    route: list[dict[str, Any]] | None = None  # every move along the model chain (M5)
    # The reviewer (ADR 0033): what it said, and how the answer it first reviewed scored,
    # so wrong answers caught and right answers spoiled can both be counted.
    review: dict[str, Any] | None = None
    reviewed_outcome: str | None = None


def baseline_answers(config: Config, provider: Provider, audit: AuditLog) -> AnswerFn:
    def answer(q: BirdQuestion) -> Answer:
        return answer_baseline(
            config, q.db_id, q.question, provider, audit, q.evidence, entry_point="evaluation"
        )

    return answer


def agent_answers(
    config: Config,
    provider: Provider,
    audit: AuditLog,
    layers: dict[str, SemanticLayer],
    settings: AgentSettings,
) -> AnswerFn:
    """The agent on one pinned model: a chain of one, so nothing changes models mid-run."""
    if len(config.chain) != 1 or config.chain[0] != provider.model_id:
        raise ValueError("an evaluation run uses one model: the chain must be that model")
    return chain_answers(config, Router(config, lambda _: provider), audit, layers, settings)


def chain_answers(
    config: Config,
    router: Router,
    audit: AuditLog,
    layers: dict[str, SemanticLayer],
    settings: AgentSettings,
    hints: Hints = "handed",
) -> AnswerFn:
    """The agent on the configured model chain, as served (M5). Which model answered each
    question, and why the request moved along the chain, is in its record's `route`."""

    used = with_hints(settings, hints)

    def answer(q: BirdQuestion) -> Answer:
        return agent.answer(
            config, q.db_id, q.question, router, audit, layers[q.db_id],
            q.evidence if hints == "handed" else None, entry_point="evaluation", settings=used,
        )  # fmt: skip

    return answer


def with_hints(settings: AgentSettings, hints: Hints) -> AgentSettings:
    """The agent's settings for a hints mode: knowledge search on only when retrieving."""
    return settings.model_copy(update={"knowledge": hints == "retrieved"})


def evaluate(
    questions: Sequence[BirdQuestion],
    answer: AnswerFn,
    gold_conn: psycopg.Connection,
    records_path: Path,
    *,
    gold_limits: Limits = GOLD_LIMITS,
    retry: RetryPolicy = RetryPolicy(),
    sleep: Callable[[float], None] = time.sleep,
    on_record: Callable[[QuestionRecord], None] | None = None,
) -> None:
    done = load_records(records_path)
    for question in questions:
        if question.question_id in done:
            continue
        record = _evaluate_one(question, answer, gold_conn, gold_limits, retry, sleep)
        _append(records_path, record)
        if on_record is not None:
            on_record(record)


def _evaluate_one(
    q: BirdQuestion,
    answer_fn: AnswerFn,
    gold_conn: psycopg.Connection,
    gold_limits: Limits,
    retry: RetryPolicy,
    sleep: Callable[[float], None],
) -> QuestionRecord:
    start = time.perf_counter()
    answer: Answer | None = None
    model_error: ProviderError | None = None
    tries = 0
    for delay in (*retry.delays_s, None):
        tries += 1
        try:
            answer = answer_fn(q)
            break
        except ProviderUnavailable as exc:
            if delay is None:
                raise RunStopped(
                    f"question {q.question_id}: the model was unavailable {tries} times ({exc})"
                ) from exc
            sleep(delay)
        except ProviderError as exc:
            model_error = exc
            break
        except (AuditUnavailable, DatabaseUnavailable, SchemaError, ConfigError) as exc:
            raise RunStopped(f"question {q.question_id}: {type(exc).__name__}: {exc}") from exc
        except SourceNotAllowed as exc:
            raise RunStopped(f"question {q.question_id}: {exc}") from exc

    try:
        gold = run_gold(gold_conn, q.gold_sql, gold_limits)
    except DatabaseUnavailable as exc:
        raise RunStopped(f"question {q.question_id}: gold connection lost: {exc}") from exc

    fields: dict[str, Any] = _gold_fields(gold)
    if answer is None:
        outcome = "model_error"
        fields["failure_message"] = str(model_error)
    else:
        fields |= _answer_fields(answer)
        outcome = _outcome(answer, gold)
        if answer.review is not None:
            first = answer.attempts[answer.review.reviewed]
            fields["reviewed_outcome"] = _outcome(
                replace(answer, attempts=(first,), returned=None), gold
            )
    return QuestionRecord(
        question_id=q.question_id,
        db_id=q.db_id,
        difficulty=q.difficulty,
        outcome=outcome,
        correct=outcome == "correct",
        model_tries=tries,
        total_ms=round((time.perf_counter() - start) * 1000),
        gold_sql=q.gold_sql,
        **fields,
    )


def _outcome(answer: Answer, gold: QueryResult | QueryFailure) -> str:
    if answer.final is None:
        return "context_too_large"  # stopped before any attempt (the only such stop)
    if answer.rejection is not None:
        return "rejected"
    if answer.failure is not None:
        return answer.failure.kind
    if answer.result is None:
        raise AssertionError("an attempt has no rejection, failure or result")
    if isinstance(gold, QueryFailure) or gold.truncated:
        return "gold_failed"  # cannot be scored; listed in the summary
    return compare(answer.result, gold)


def _gold_fields(gold: QueryResult | QueryFailure) -> dict[str, Any]:
    if isinstance(gold, QueryFailure):
        return {"gold_failure": gold.kind, "gold_ms": gold.duration_ms}
    return {
        "gold_rows": len(gold.rows),
        "gold_columns": len(gold.columns),
        "gold_ms": gold.duration_ms,
        "gold_failure": "truncated" if gold.truncated else None,
    }


def _answer_fields(answer: Answer) -> dict[str, Any]:
    """The final attempt's fields at the top level (as in M3), then every call and attempt."""
    fields: dict[str, Any] = {
        "request_id": str(answer.request_id),
        "model_id": answer.model_id,
        "model_reply": answer.model_reply,
        "model_output_truncated": answer.model_output_truncated,
        "input_tokens": answer.input_tokens,
        "output_tokens": answer.output_tokens,
        "model_ms": answer.model_ms,
        "model_calls": len(answer.calls),
        "attempts_used": len(answer.attempts),
        "stop_reason": answer.stop_reason,
        "widened_at": answer.widened_at,
        "context_dropped": list(answer.context_dropped),
        "matched_values": list(answer.matched_values),
        "knowledge": list(answer.knowledge),
        "calls": [asdict(c) for c in answer.calls],
        "attempts": [_attempt_fields(a) for a in answer.attempts],
        "route": [asdict(n) for n in answer.route],
        "review": asdict(answer.review) if answer.review is not None else None,
    }
    if answer.linking is not None:
        fields["linked_tables"] = list(answer.linking.tables)
        fields["link_fallback"] = answer.linking.fallback
    if answer.final is not None:
        fields |= _attempt_fields(answer.final)
    elif answer.stop_detail:
        fields["failure_message"] = answer.stop_detail
    return fields


def _attempt_fields(attempt: Attempt) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "sql_from_model": attempt.sql_original,
        "sql_executed": attempt.sql_executed,
    }
    if attempt.rejection is not None:
        fields["rejection_reason"] = attempt.rejection.reason
        fields["rejection_detail"] = attempt.rejection.detail
    if attempt.failure is not None:
        fields["failure_kind"] = attempt.failure.kind
        fields["failure_message"] = attempt.failure.message
        fields["failure_sqlstate"] = attempt.failure.sqlstate
        fields["estimated_cost"] = attempt.failure.estimated_cost
        fields["execute_ms"] = attempt.failure.duration_ms
    if attempt.result is not None:
        fields["estimated_cost"] = attempt.result.estimated_cost
        fields["predicted_rows"] = len(attempt.result.rows)
        fields["predicted_columns"] = len(attempt.result.columns)
        fields["predicted_truncated"] = attempt.result.truncated
        fields["execute_ms"] = attempt.result.duration_ms
    return fields


def _append(path: Path, record: QuestionRecord) -> None:
    with path.open("a") as f:
        f.write(json.dumps(asdict(record)) + "\n")
        f.flush()
        os.fsync(f.fileno())


def load_records(path: Path) -> dict[int, dict[str, Any]]:
    """Finished questions by ID. A half-written last line (the run was killed while
    writing it) is dropped and the file repaired; damage anywhere else is an error."""
    if not path.exists():
        return {}
    text = path.read_text()
    lines = text.split("\n")
    records: dict[int, dict[str, Any]] = {}
    offset = 0
    for number, line in enumerate(lines, start=1):
        last = number == len(lines)
        if last and line == "":
            break
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if not last:
                raise ValueError(f"{path}: line {number} is not valid JSON") from None
            warnings.warn(f"{path.name}: dropped a half-written last line", stacklevel=2)
            path.write_text(text[:offset])
            break
        qid = int(record["question_id"])
        if qid in records:
            raise ValueError(f"{path}: question {qid} is recorded twice")
        records[qid] = record
        offset += len(line) + 1
        if last:  # complete, but the newline was not written
            with path.open("a") as f:
                f.write("\n")
    return records


def prepare_run(run_dir: Path, identity: dict[str, Any], session: dict[str, Any]) -> None:
    """Create run.json, or check that a resumed run has the same identity.

    `identity` must be equal across sessions; `session` (time, git commit) is appended.
    """
    identity = json.loads(json.dumps(identity))  # compare as stored: tuples become lists
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "run.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if saved["identity"] != identity:
            keys = identity.keys() | saved["identity"].keys()
            changed = sorted(k for k in keys if identity.get(k) != saved["identity"].get(k))
            raise RunStopped(
                f"{run_dir} was started with different settings ({', '.join(changed)}); "
                "use a new run ID"
            )
        saved["sessions"].append(session)
    else:
        saved = {"identity": identity, "sessions": [session]}
    path.write_text(json.dumps(saved, indent=2) + "\n")
