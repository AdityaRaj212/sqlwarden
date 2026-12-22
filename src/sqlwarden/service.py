"""What every way in shares between a request and the agent (ADR 0031, design-v2 section 1).

Moved out of the HTTP API in M9, unchanged, so that the API and the MCP server cannot drift
apart. It knows nothing about HTTP or MCP: each of them turns the errors below into its own.

- **Startup.** Every data source goes through the safety check (sqlwarden.doctor) once. A
  refused source is kept out of service with its reasons; the others serve (design 11).
- **One router for the process**, so a model that was rate limited stays in its cool-down
  across requests. Each request opens its own audit connection and its own data-source
  connection, as the command line does.
- **Errors.** `UnknownSource` and doctor's `SourceRefused` say why a source cannot be used.
  While answering, the audit log, the database, the models and the semantic files raise
  their own errors (AuditUnavailable, DatabaseUnavailable, ProviderError, SchemaError,
  SourceNotAllowed, ConfigError).
"""

import datetime
import math
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from sqlwarden.agent import answer
from sqlwarden.answer import Answer
from sqlwarden.audit import AuditLog, PostgresAuditLog
from sqlwarden.config import AgentSettings, Config, DataSourceConfig, ModelConfig
from sqlwarden.doctor import Finding, SourceRefused, check_source, refused
from sqlwarden.executor import connect
from sqlwarden.progress import ProgressLog, Step
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import Provider
from sqlwarden.router import RetryOf, Router
from sqlwarden.semantic import SemanticLayer, check_catalog, load_layer

type Outcome = Literal["rows", "rejected", "failed", "stopped"]


class ReviewNotConfigured(Exception):
    """A request asked for the reviewer, but the configuration names no reviewer model."""

    def __str__(self) -> str:
        return "no reviewer is configured: add a review section naming the reviewer model"


def settings_for(config: Config, review: bool | None) -> AgentSettings:
    """The agent settings for one request. `review` is the person's choice (F33): None keeps
    the configured default. Asking for the reviewer needs a configured reviewer model; the
    data policy and the rows rule still apply to it inside the agent."""
    if review is None:
        return config.agent
    if review and config.review is None:
        raise ReviewNotConfigured
    return config.agent.model_copy(update={"review": review})


class UnknownSource(Exception):
    """No data source has this name."""

    def __init__(self, name: str) -> None:
        super().__init__(f"unknown data source {name!r}")


@dataclass(frozen=True)
class Checked:
    """A source and what the safety check found at startup."""

    source: DataSourceConfig
    findings: list[Finding]

    @property
    def usable(self) -> bool:
        return not refused(self.findings)

    def messages(self, level: str) -> list[str]:
        return [f"{f.check}: {f.message}" for f in self.findings if f.level == level]


@dataclass(frozen=True)
class Job:
    """One accepted request: its source exists and passed the safety check."""

    source: DataSourceConfig
    question: str
    evidence: str | None
    retry: RetryOf | None = None
    review: bool | None = None  # the person's choice; None keeps the configured default


class Service:
    def __init__(
        self,
        config: Config,
        provider_factory: Callable[[ModelConfig], Provider] = create_provider,
        check: Callable[[Config, DataSourceConfig], list[Finding]] = check_source,
    ) -> None:
        self.config = config
        self._checked = {s.name: Checked(s, check(config, s)) for s in config.data_sources}
        self._router = Router(config, provider_factory)

    def sources(self) -> list[Checked]:
        return list(self._checked.values())

    def source(self, name: str) -> DataSourceConfig:
        """A source that exists and passed the safety check."""
        entry = self._checked.get(name)
        if entry is None:
            raise UnknownSource(name)
        if not entry.usable:
            raise SourceRefused(name, entry.findings)
        return entry.source

    def job(
        self,
        name: str,
        question: str,
        evidence: str | None,
        retry: RetryOf | None = None,
        review: bool | None = None,
    ) -> Job:
        """An accepted request. Asking for the reviewer needs a configured reviewer model;
        the data policy and the rows rule still apply to it (F33)."""
        source = self.source(name)
        settings_for(self.config, review)  # refuses a reviewer that is not configured
        return Job(source, question, evidence, retry, review)

    def reviewer_available(self, source: DataSourceConfig) -> bool:
        """Whether a request about this source can have its answer reviewed."""
        return self.config.reviewer_for(source) is not None

    def describe(self, source: DataSourceConfig) -> SemanticLayer:
        """The source's tables, columns and descriptions from its semantic files, without
        sample values or the value index. Reads files only, not the database."""
        return load_layer(self.config.semantic_dir, source, samples_allowed=False, values=False)

    def answer(
        self, j: Job, entry_point: str, report: Callable[[Step], None] | None = None
    ) -> Answer:
        """Answer one accepted request, recorded with the way it came in (api, mcp)."""
        config, source = self.config, j.source
        settings = settings_for(config, j.review)
        with PostgresAuditLog(config.audit.dsn()) as log:
            audit: AuditLog = (
                ProgressLog(log, report, settings.linking, settings.review) if report else log
            )
            layer = load_layer(
                config.semantic_dir, source, config.samples_allowed(source), config.agent.values
            )
            with connect(source.dsn()) as conn:
                check_catalog(conn, layer)
            return answer(
                config, source.name, j.question, self._router, audit, layer, j.evidence,
                entry_point=entry_point, retry=j.retry, settings=settings,
            )  # fmt: skip


def outcome(r: Answer) -> Outcome:
    """rows: a query ran; rejected: the allowlist refused the last SQL; failed: the last
    query failed in the database; stopped: no SQL ran to the end (design 5.3)."""
    if r.result is not None:
        return "rows"
    if r.final is None:
        return "stopped"
    if r.rejection is not None:
        return "rejected"
    return "failed"


def notes(r: Answer) -> list[str]:
    """What the client should know about how the answer was made."""
    found = []
    if r.model_output_truncated:
        found.append("a reply reached the output limit and may be cut short")
    if r.context_dropped:
        found.append(f"left out to fit the model's context: {', '.join(r.context_dropped)}")
    if r.knowledge_fallback:
        found.append(f"knowledge was found by keywords only: {r.knowledge_fallback}")
    if r.review is not None and r.review.status == "rejected":
        found.append(f"the reviewer doubts this answer: {r.review.detail}")
    elif r.review is not None and r.review.status == "not_reviewed":
        found.append(f"not reviewed: {r.review.detail}")
    elif r.review is not None and r.review.verdicts == ("reject", "accept"):
        found.append("the reviewer rejected the first answer; this is the second")
    return found


def shown_sql(r: Answer) -> str | None:
    """The SQL that ran, or the model's SQL when the allowlist rejected it."""
    return r.sql_from_model if r.rejection is not None else r.sql_executed


def cell(value: Any) -> Any:
    """One result value as JSON: numbers and text as they are (a float NaN or infinity as
    PostgreSQL's text, since JSON has neither), `numeric` as exact text, dates and times in
    ISO 8601, `bytea` as PostgreSQL's hex text, anything else as text."""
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
