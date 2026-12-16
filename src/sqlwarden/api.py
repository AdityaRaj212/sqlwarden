"""The HTTP API (F10, F18; design 2, 6 and 11; ADR 0015).

A thin layer: it validates requests, calls the same agent as `sqlwarden ask` and shapes
the answer. It holds no business logic, so what is measured is what is served.

- **Startup.** Every data source goes through the safety check (sqlwarden.doctor). A
  refused source is kept out of service with its reasons; the others serve (design 11).
  The configuration itself must load, or nothing starts.
- **Requests carry only a source name, a question and an optional hint.** Unknown fields
  are refused (422), so a request can never supply a connection string, a model, a policy
  or a limit (S15, F18).
- **One router for the process**, so a model that was rate limited stays in its
  cool-down across requests. Each request still opens its own audit connection and its
  own data-source connection, as the command line does.
- **A rejection or a failed query is an answer** (200, with `outcome` and the reason). An
  HTTP error means the request could not be answered at all: 404 unknown source, 409
  source refused or its semantic files out of date, 503 audit log, database or every
  model unavailable, 502 no model left after model errors.
- **User retry** (ADR 0029). Every answer carries a signed `retry_token`. `POST /v1/retry`
  takes only that token and asks the same question on the model after the one that
  answered (the same model, if it was the last). A changed, foreign or expired token is
  refused (400). The key is `SQLWARDEN_RETRY_KEY`; without it a random key is made at
  startup and tokens stop working when the server restarts.
- **Streams** (ADR 0030). `/v1/ask/stream` and `/v1/retry/stream` take the same requests
  and give the same answer, as lines of JSON: one `step` per audit record while the agent
  works, then one `answer` or `error`. The status is sent with the first line, so a
  failure after that arrives as an `error` line carrying the status it would have had.
- **No authentication in v1** (ADR 0015). `sqlwarden serve` listens on 127.0.0.1 unless
  told otherwise, and says so when told otherwise.

Values in rows become JSON: numbers and text as they are (a float NaN or infinity as
PostgreSQL's text, since JSON has neither), `numeric` as exact text,
dates and times in ISO 8601, `bytea` as PostgreSQL's hex text, anything else as text.
"""

import asyncio
import datetime
import json
import logging
import math
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from sqlwarden.agent import answer
from sqlwarden.answer import Answer, SourceNotAllowed
from sqlwarden.audit import AuditLog, AuditUnavailable, PostgresAuditLog
from sqlwarden.catalog import SchemaError
from sqlwarden.config import Config, ConfigError, DataSourceConfig, ModelConfig
from sqlwarden.doctor import Finding, check_source, refused
from sqlwarden.executor import DatabaseUnavailable, connect
from sqlwarden.progress import ProgressLog, Step
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import Provider, ProviderError, ProviderUnavailable
from sqlwarden.retry import KEY_ENV, InvalidToken, Signer, signer_from_environment
from sqlwarden.router import RetryOf, Router
from sqlwarden.semantic import check_catalog, load_layer

MAX_QUESTION_CHARS = 2_000
MAX_TOKEN_CHARS = 32_000  # a question and a hint of 2,000 characters each fit easily

logger = logging.getLogger(__name__)


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: str = Field(min_length=1, max_length=200)
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    evidence: str | None = Field(None, max_length=MAX_QUESTION_CHARS)


class RetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1, max_length=MAX_TOKEN_CHARS)


class Reason(BaseModel):
    reason: str
    detail: str | None


class Failure(BaseModel):
    kind: str
    message: str


class RouteMove(BaseModel):
    model: str
    action: str
    reason: str
    detail: str | None


class LinkingOut(BaseModel):
    tables: list[str]
    fallback: str | None


class AttemptOut(BaseModel):
    sql: str
    problem: str | None


class AskResponse(BaseModel):
    request_id: uuid.UUID
    source: str
    outcome: Literal["rows", "rejected", "failed", "stopped"]
    model: str
    sql: str | None  # the SQL that ran, or the model's SQL when the allowlist rejected it
    columns: list[str] | None
    rows: list[list[Any]] | None
    row_count: int | None
    truncated: bool | None
    tables_read: list[str] | None  # by the SQL that ran; empty: the rows are not data
    rejection: Reason | None
    failure: Failure | None
    stop: Reason | None
    attempts: list[AttemptOut]  # every attempt before the final one
    route: list[RouteMove]
    linking: LinkingOut | None
    notes: list[str]
    retry_of: uuid.UUID | None  # the request this one retried
    retry_token: str  # send to POST /v1/retry to ask again on the next model


class SourceStatus(BaseModel):
    name: str
    usable: bool
    data_policy: str
    tables: list[str]
    problems: list[str]
    warnings: list[str]


@dataclass(frozen=True)
class _Checked:
    source: DataSourceConfig
    findings: list[Finding]

    @property
    def usable(self) -> bool:
        return not refused(self.findings)

    def messages(self, level: str) -> list[str]:
        return [f"{f.check}: {f.message}" for f in self.findings if f.level == level]


@dataclass(frozen=True)
class _Job:
    """One accepted request: its source exists and passed the safety check."""

    source: DataSourceConfig
    question: str
    evidence: str | None
    retry: RetryOf | None


_NDJSON: dict[int | str, dict[str, Any]] = {
    200: {
        "description": "One JSON object per line: `step` lines, then one `answer` or `error`",
        "content": {"application/x-ndjson": {"schema": {"type": "string"}}},
    }
}


def create_app(
    config: Config,
    provider_factory: Callable[[ModelConfig], Provider] = create_provider,
    check: Callable[[Config, DataSourceConfig], list[Finding]] = check_source,
    signer: Signer | None = None,
) -> FastAPI:
    if signer is None:
        signer, persistent = signer_from_environment()
        if not persistent:
            logger.warning(
                "%s is not set: retry tokens stop working when the server restarts", KEY_ENV
            )
    checked = {s.name: _Checked(s, check(config, s)) for s in config.data_sources}
    router = Router(config, provider_factory)
    app = FastAPI(
        title="sqlwarden",
        summary="Safe text-to-SQL for PostgreSQL",
        version="0",
    )

    @app.get("/v1/health")
    def health() -> dict[str, Any]:
        usable = sum(c.usable for c in checked.values())
        return {"status": "ok", "usable_sources": usable, "refused_sources": len(checked) - usable}

    @app.get("/v1/sources")
    def sources() -> list[SourceStatus]:
        return [
            SourceStatus(
                name=c.source.name,
                usable=c.usable,
                data_policy=c.source.data_policy,
                tables=list(c.source.tables),
                problems=c.messages("refuse"),
                warnings=c.messages("warn"),
            )
            for c in checked.values()
        ]

    @app.post("/v1/ask")
    def ask(request: AskRequest) -> AskResponse:
        # A plain `def`: FastAPI runs it in its thread pool, since the agent blocks.
        return serve(asked(request))

    @app.post("/v1/retry")
    def retry(request: RetryRequest) -> AskResponse:
        return serve(retried(request))

    @app.post("/v1/ask/stream", response_class=StreamingResponse, responses=_NDJSON)
    def ask_stream(request: AskRequest) -> StreamingResponse:
        return stream(asked(request))

    @app.post("/v1/retry/stream", response_class=StreamingResponse, responses=_NDJSON)
    def retry_stream(request: RetryRequest) -> StreamingResponse:
        return stream(retried(request))

    def asked(request: AskRequest) -> _Job:
        return job(request.source, request.question, request.evidence, None)

    def retried(request: RetryRequest) -> _Job:
        try:
            token = signer.read(request.token)
        except InvalidToken as exc:
            raise HTTPException(400, str(exc)) from exc
        earlier = RetryOf(token.request_id, token.model_id)
        return job(token.source, token.question, token.evidence, earlier)

    def job(name: str, question: str, evidence: str | None, retry: RetryOf | None) -> _Job:
        entry = checked.get(name)
        if entry is None:
            raise HTTPException(404, f"unknown data source {name!r}")
        if not entry.usable:
            reasons = "; ".join(entry.messages("refuse"))
            raise HTTPException(409, f"data source refused by the safety check: {reasons}")
        return _Job(entry.source, question, evidence, retry)

    def serve(j: _Job, report: Callable[[Step], None] | None = None) -> AskResponse:
        try:
            result = _answer(config, router, j, report)
        except AuditUnavailable as exc:
            raise HTTPException(503, f"{exc}; nothing runs without the audit log") from exc
        except (DatabaseUnavailable, ProviderUnavailable) as exc:
            raise HTTPException(503, str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(502, str(exc)) from exc
        except (SchemaError, SourceNotAllowed, ConfigError) as exc:
            raise HTTPException(409, str(exc)) from exc
        token = signer.issue(
            result.request_id, j.source.name, j.question, j.evidence, result.model_id
        )
        return _response(result, token)

    working: set[asyncio.Task[None]] = set()  # asyncio itself keeps only weak references

    def stream(j: _Job) -> StreamingResponse:
        async def lines() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

            def send(line: dict[str, Any]) -> None:  # called from the agent's thread
                loop.call_soon_threadsafe(queue.put_nowait, line)

            def work() -> None:
                last: dict[str, Any]
                try:
                    done = serve(j, lambda step: send({"type": "step", **asdict(step)}))
                    last = {"type": "answer", "answer": done.model_dump(mode="json")}
                except HTTPException as exc:
                    last = {"type": "error", "status": exc.status_code, "detail": exc.detail}
                except Exception:
                    logger.exception("a streamed request failed")
                    last = {"type": "error", "status": 500, "detail": "Internal Server Error"}
                send(last)

            # The same thread pool as /v1/ask, so both share its limit on parallel
            # requests. A client that leaves does not stop the agent, as with /v1/ask.
            task = asyncio.create_task(run_in_threadpool(work))
            working.add(task)
            task.add_done_callback(working.discard)
            while True:
                line = await queue.get()
                yield json.dumps(line) + "\n"
                if line["type"] != "step":
                    return

        return StreamingResponse(lines(), media_type="application/x-ndjson")

    return app


def _answer(
    config: Config, router: Router, j: _Job, report: Callable[[Step], None] | None
) -> Answer:
    source = j.source
    with PostgresAuditLog(config.audit.dsn()) as log:
        audit: AuditLog = ProgressLog(log, report, config.agent.linking) if report else log
        layer = load_layer(
            config.semantic_dir, source, config.samples_allowed(source), config.agent.values
        )
        with connect(source.dsn()) as conn:
            check_catalog(conn, layer)
        return answer(
            config, source.name, j.question, router, audit, layer, j.evidence,
            entry_point="api", retry=j.retry,
        )  # fmt: skip


def _response(r: Answer, retry_token: str) -> AskResponse:
    res = r.result
    notes = []
    if r.model_output_truncated:
        notes.append("a reply reached the output limit and may be cut short")
    if r.context_dropped:
        notes.append(f"left out to fit the model's context: {', '.join(r.context_dropped)}")
    outcome: Literal["rows", "rejected", "failed", "stopped"]
    if res is not None:
        outcome = "rows"
    elif r.final is None:
        outcome = "stopped"
    elif r.rejection is not None:
        outcome = "rejected"
    else:
        outcome = "failed"
    sql = r.sql_from_model if r.rejection is not None else r.sql_executed
    return AskResponse(
        request_id=r.request_id,
        source=r.data_source,
        outcome=outcome,
        model=r.model_id,
        sql=sql,
        columns=list(res.columns) if res else None,
        rows=[[cell(v) for v in row] for row in res.rows] if res else None,
        row_count=len(res.rows) if res else None,
        truncated=res.truncated if res else None,
        tables_read=list(r.final.tables) if r.final and res else None,
        rejection=Reason(reason=r.rejection.reason, detail=r.rejection.detail)
        if r.rejection
        else None,
        failure=Failure(kind=r.failure.kind, message=r.failure.message) if r.failure else None,
        stop=Reason(reason=r.stop_reason, detail=r.stop_detail) if r.stop_reason else None,
        attempts=[
            AttemptOut(sql=a.sql_executed or a.sql_original, problem=_problem(a))
            for a in r.attempts[:-1]
        ],
        route=[
            RouteMove(model=n.model_id, action=n.action, reason=n.reason, detail=n.detail or None)
            for n in r.route
        ],
        linking=LinkingOut(tables=list(r.linking.tables), fallback=r.linking.fallback)
        if r.linking
        else None,
        notes=notes,
        retry_of=r.retry_of,
        retry_token=retry_token,
    )


def _problem(a: Any) -> str | None:
    if a.rejection is not None:
        return f"rejected ({a.rejection.reason}): {a.rejection.detail}"
    if a.failure is not None:
        return f"{a.failure.kind}: {a.failure.message}"
    return None


def cell(value: Any) -> Any:
    """One result value as JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        # JSON has no such numbers, and null would read as a missing value.
        return "NaN" if math.isnan(value) else "Infinity" if value > 0 else "-Infinity"
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal):
        return str(value)  # exact: a float could change the digits
    if isinstance(value, datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, bytes | memoryview):
        return "\\x" + bytes(value).hex()
    return str(value)
