"""One question, one attempt: schema, prompt, SQL, safety pipeline (M1, M2).

M4 replaces this with the agent loop (linking, repair); M5 adds the router and the data
policy. Until then only data sources marked `public` are accepted (docs/plan.md).

Every request is recorded in the audit log before anything else happens, and every
model call and attempt after it. If a write fails, AuditUnavailable propagates: nothing
runs, or no result is returned (ADR 0009).
"""

import time
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlwarden.audit import AuditLog, LlmCallRecord, RequestRecord
from sqlwarden.config import Config
from sqlwarden.executor import QueryFailure, QueryResult, connect
from sqlwarden.prompt import build_prompt, extract_sql
from sqlwarden.providers.base import Provider, ProviderError, ProviderUnavailable
from sqlwarden.safety.allowlist import Rejected
from sqlwarden.safety.pipeline import run_checked
from sqlwarden.schema_info import describe_tables


class SourceNotAllowed(Exception):
    """The data source may not be used yet."""


@dataclass(frozen=True)
class AskResult:
    request_id: UUID
    data_source: str
    model_id: str
    sql_from_model: str
    sql_executed: str | None
    rejection: Rejected | None
    failure: QueryFailure | None
    result: QueryResult | None
    model_output_truncated: bool
    model_reply: str  # the raw reply, before the SQL is extracted
    input_tokens: int | None
    output_tokens: int | None
    model_ms: int


def ask(
    config: Config,
    source_name: str,
    question: str,
    provider: Provider,
    audit: AuditLog,
    evidence: str | None = None,
    entry_point: str = "cli",
) -> AskResult:
    source = config.data_source(source_name)
    # Checked before anything connects or any prompt is built.
    if source.data_policy != "public":
        raise SourceNotAllowed(
            f"data source {source.name!r} is {source.data_policy}; until the data policy "
            "is enforced (milestone M5) only public data sources are accepted"
        )
    request_id = uuid4()
    audit.write(RequestRecord(request_id, entry_point, source.name, question, config.config_hash()))
    tier = next((m.tier for m in config.models if m.id == provider.model_id), "unknown")
    with connect(source.dsn()) as conn:
        schema = describe_tables(conn, source.db_schema, source.tables)
        step_id = uuid4()
        start = time.perf_counter()
        try:
            completion = provider.complete(build_prompt(schema, question, evidence))
        except ProviderError as exc:
            outcome = "unavailable" if isinstance(exc, ProviderUnavailable) else "error"
            audit.write(
                LlmCallRecord(
                    request_id, step_id, "generate", provider.model_id, tier, outcome,
                    duration_ms=_ms(start),
                )
            )  # fmt: skip
            raise
        model_ms = _ms(start)
        audit.write(
            LlmCallRecord(
                request_id,
                step_id,
                "generate",
                completion.model_id,
                tier,
                "ok",
                input_tokens=completion.input_tokens,
                output_tokens=completion.output_tokens,
                duration_ms=model_ms,
            )
        )
        sql = extract_sql(completion.text)
        attempt = run_checked(conn, sql, source, audit, request_id, parent_step_id=step_id)
    return AskResult(
        request_id=request_id,
        data_source=source.name,
        model_id=completion.model_id,
        sql_from_model=sql,
        sql_executed=attempt.sql_executed,
        rejection=attempt.rejection,
        failure=attempt.failure,
        result=attempt.result,
        model_output_truncated=completion.output_truncated,
        model_reply=completion.text,
        input_tokens=completion.input_tokens,
        output_tokens=completion.output_tokens,
        model_ms=model_ms,
    )


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)
