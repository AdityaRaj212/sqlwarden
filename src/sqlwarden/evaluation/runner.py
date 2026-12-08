"""The evaluation runner: every question through ask(), scored against gold (plan M3).

- Each question goes through the same `ask()` as the command line, so the model call,
  allowlist, executor and audit log are the served ones (design 9). Requests are
  recorded in the audit log with entry point `evaluation`.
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
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import psycopg

from sqlwarden.ask import AskResult, SourceNotAllowed, ask
from sqlwarden.audit import AuditLog, AuditUnavailable
from sqlwarden.config import Config, ConfigError, Limits
from sqlwarden.evaluation.dataset import BirdQuestion
from sqlwarden.evaluation.scorer import GOLD_LIMITS, compare, run_gold
from sqlwarden.executor import DatabaseUnavailable, QueryFailure, QueryResult
from sqlwarden.providers.base import Provider, ProviderError, ProviderUnavailable
from sqlwarden.schema_info import SchemaError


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
    sql_from_model: str | None = None
    sql_executed: str | None = None
    rejection_reason: str | None = None
    rejection_detail: str | None = None
    failure_message: str | None = None
    estimated_cost: float | None = None
    predicted_rows: int | None = None
    predicted_columns: int | None = None
    execute_ms: int | None = None


def evaluate(
    questions: Sequence[BirdQuestion],
    config: Config,
    provider: Provider,
    audit: AuditLog,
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
        record = _evaluate_one(
            question, config, provider, audit, gold_conn, gold_limits, retry, sleep
        )
        _append(records_path, record)
        if on_record is not None:
            on_record(record)


def _evaluate_one(
    q: BirdQuestion,
    config: Config,
    provider: Provider,
    audit: AuditLog,
    gold_conn: psycopg.Connection,
    gold_limits: Limits,
    retry: RetryPolicy,
    sleep: Callable[[float], None],
) -> QuestionRecord:
    start = time.perf_counter()
    answer: AskResult | None = None
    model_error: ProviderError | None = None
    tries = 0
    for delay in (*retry.delays_s, None):
        tries += 1
        try:
            answer = ask(
                config, q.db_id, q.question, provider, audit, q.evidence, entry_point="evaluation"
            )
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


def _outcome(answer: AskResult, gold: QueryResult | QueryFailure) -> str:
    if answer.rejection is not None:
        return "rejected"
    if answer.failure is not None:
        return answer.failure.kind
    if answer.result is None:
        raise AssertionError("ask() returned no rejection, failure or result")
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


def _answer_fields(answer: AskResult) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "request_id": str(answer.request_id),
        "model_id": answer.model_id,
        "model_reply": answer.model_reply,
        "model_output_truncated": answer.model_output_truncated,
        "input_tokens": answer.input_tokens,
        "output_tokens": answer.output_tokens,
        "model_ms": answer.model_ms,
        "sql_from_model": answer.sql_from_model,
        "sql_executed": answer.sql_executed,
    }
    if answer.rejection is not None:
        fields["rejection_reason"] = answer.rejection.reason
        fields["rejection_detail"] = answer.rejection.detail
    if answer.failure is not None:
        fields["failure_message"] = answer.failure.message
        fields["estimated_cost"] = answer.failure.estimated_cost
        fields["execute_ms"] = answer.failure.duration_ms
    if answer.result is not None:
        fields["estimated_cost"] = answer.result.estimated_cost
        fields["predicted_rows"] = len(answer.result.rows)
        fields["predicted_columns"] = len(answer.result.columns)
        fields["execute_ms"] = answer.result.duration_ms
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
