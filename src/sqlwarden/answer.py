"""What answering a question produced, for the baseline and the agent alike.

One shape for both, so the command line, the evaluation harness and later the API read
the same fields: every model call, every attempt through the safety pipeline, and for
the agent what linking chose. The returned attempt is the answer: the last one, unless the
reviewer rejected an answer and its rewrite failed or repeated it, which returns the first
(ADR 0033). The others are the repairs and rewrites around it.

Each attempt was written by one model call, in order: the calls for `generate` and `repair`
line up with the attempts, which is how the answer knows which model wrote it.
"""

import time
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from sqlwarden.audit import AuditLog, LlmCallRecord
from sqlwarden.config import Config, DataSourceConfig
from sqlwarden.executor import QueryFailure, QueryResult
from sqlwarden.providers.base import (
    Completion,
    Provider,
    ProviderError,
    ProviderRateLimited,
    ProviderUnavailable,
)
from sqlwarden.safety.allowlist import Rejected
from sqlwarden.safety.pipeline import Attempt

type Purpose = Literal["link", "generate", "repair", "review"]
type ReviewStatus = Literal["accepted", "rejected", "not_reviewed"]
# Why the agent stopped without rows (None: it has rows, or it is the baseline's only try).
type StopReason = Literal[
    "unsafe",
    "not_repairable",
    "attempt_limit",
    "repeated",
    "context_too_large",
    "request_limit",
]


class SourceNotAllowed(Exception):
    """No model in the chain may receive this data source's content (design 5.2)."""


def check_source_allowed(config: Config, source: DataSourceConfig) -> None:
    """A source with no allowed model is disabled: it fails before anything connects.

    For example a private source whose chain has only `may_train` models, without the
    `allow_may_train` opt-in (ADR 0011).
    """
    if not config.allowed_models(source):
        raise SourceNotAllowed(
            f"data source {source.name!r} is {source.data_policy} and its data policy "
            "allows no model in the chain: add a local or no_training model, or opt in "
            "with allow_may_train"
        )


@dataclass(frozen=True)
class ModelCall:
    purpose: Purpose
    model_id: str
    reply: str
    prompt_chars: int
    input_tokens: int | None
    output_tokens: int | None
    duration_ms: int
    output_truncated: bool


@dataclass(frozen=True)
class RouteNote:
    """Why the request moved along the model chain (sqlwarden.router)."""

    model_id: str
    action: str  # started (a user retry), skipped, retried, left, escalated
    reason: str  # retry, cool_down, rate_limited, unavailable, error, attempt_limit, repeated
    detail: str = ""


@dataclass(frozen=True)
class Linking:
    tables: tuple[str, ...]  # what the first SQL prompt showed
    chosen: tuple[str, ...]  # named by the model
    added: tuple[str, ...]  # added through foreign keys
    fallback: str | None  # why the whole schema was used instead


@dataclass(frozen=True)
class Review:
    """What the reviewer said about the returned answer (ADR 0033)."""

    status: ReviewStatus  # of the answer returned
    detail: str  # the reviewer's reason, or why there was no verdict
    rows_shown: bool  # whether the reviewer saw result rows (S33)
    verdicts: tuple[str, ...] = ()  # "accept" or "reject", in order: at most two
    reviewed: int = 0  # the attempt reviewed first, before any rewrite (for evaluation)


@dataclass(frozen=True)
class Answer:
    request_id: UUID
    data_source: str
    calls: tuple[ModelCall, ...]
    attempts: tuple[Attempt, ...]
    linking: Linking | None = None  # None: no linking step (baseline, or switched off)
    widened_at: int | None = None  # the attempt that switched to the whole schema
    context_dropped: tuple[str, ...] = ()  # what the size budget left out
    matched_values: tuple[str, ...] = ()  # "table.column: value" shown to the model (ADR 0019)
    stop_reason: StopReason | None = None
    stop_detail: str | None = None
    route: tuple[RouteNote, ...] = ()  # skips, retries, moves and escalations (design 5.3)
    retry_of: UUID | None = None  # the request this user retry repeats (ADR 0029)
    knowledge: tuple[str, ...] = ()  # headings of the knowledge entries found (ADR 0032)
    # Why hybrid search fell back to keywords, if an embedding call failed (ADR 0040)
    knowledge_fallback: str | None = None
    review: Review | None = None  # None: the reviewer is off (ADR 0033)
    returned: int | None = None  # the attempt returned, if not the last (ADR 0033)

    @property
    def final(self) -> Attempt | None:
        """The attempt returned (its name from version 1, when it was always the last)."""
        return self.attempts[self._returned] if self.attempts else None

    @property
    def others(self) -> tuple[Attempt, ...]:
        """Every attempt except the returned one, in order."""
        return tuple(a for i, a in enumerate(self.attempts) if i != self._returned)

    @property
    def _returned(self) -> int:
        return len(self.attempts) - 1 if self.returned is None else self.returned

    @property
    def result(self) -> QueryResult | None:
        return self.final.result if self.final else None

    @property
    def rejection(self) -> Rejected | None:
        return self.final.rejection if self.final else None

    @property
    def failure(self) -> QueryFailure | None:
        return self.final.failure if self.final else None

    @property
    def sql_from_model(self) -> str | None:
        return self.final.sql_original if self.final else None

    @property
    def sql_executed(self) -> str | None:
        return self.final.sql_executed if self.final else None

    @property
    def model_id(self) -> str:
        """The model that wrote the returned SQL; before any SQL, the last one called."""
        writer = self._writer()
        if writer is not None:
            return writer.model_id
        return self.calls[-1].model_id if self.calls else ""

    @property
    def model_reply(self) -> str | None:
        """The reply that contained the returned SQL (not a linking or review reply)."""
        writer = self._writer()
        return writer.reply if writer is not None else None

    def _writer(self) -> ModelCall | None:
        sql_calls = [c for c in self.calls if c.purpose in ("generate", "repair")]
        if not sql_calls:
            return None
        if not self.attempts or len(sql_calls) != len(self.attempts):
            return sql_calls[-1]  # the baseline, or a call whose SQL never ran
        return sql_calls[self._returned]

    @property
    def model_output_truncated(self) -> bool:
        return any(c.output_truncated for c in self.calls)

    @property
    def input_tokens(self) -> int | None:
        return _total(c.input_tokens for c in self.calls)

    @property
    def output_tokens(self) -> int | None:
        return _total(c.output_tokens for c in self.calls)

    @property
    def model_ms(self) -> int:
        return sum(c.duration_ms for c in self.calls)


def call_model(
    config: Config,
    provider: Provider,
    prompt: str,
    purpose: Purpose,
    audit: AuditLog,
    request_id: UUID,
    fallback_reason: str | None = None,
) -> tuple[Completion, ModelCall, UUID]:
    """One model call, recorded in the audit log whether it succeeds or not.

    `fallback_reason` says why this model, if the chain moved past an earlier one.
    """
    tier = next((m.tier for m in config.models if m.id == provider.model_id), "unknown")
    step_id = uuid4()
    start = time.perf_counter()
    try:
        completion = provider.complete(prompt)
    except ProviderError as exc:
        if isinstance(exc, ProviderRateLimited):
            outcome = "rate_limited"
        elif isinstance(exc, ProviderUnavailable):
            outcome = "unavailable"
        else:
            outcome = "error"
        audit.write(
            LlmCallRecord(
                request_id, step_id, purpose, provider.model_id, tier, outcome,
                fallback_reason=fallback_reason, duration_ms=_ms(start),
            )
        )  # fmt: skip
        raise
    duration = _ms(start)
    audit.write(
        LlmCallRecord(
            request_id,
            step_id,
            purpose,
            completion.model_id,
            tier,
            "ok",
            fallback_reason=fallback_reason,
            input_tokens=completion.input_tokens,
            output_tokens=completion.output_tokens,
            duration_ms=duration,
        )
    )
    call = ModelCall(
        purpose=purpose,
        model_id=completion.model_id,
        reply=completion.text,
        prompt_chars=len(prompt),
        input_tokens=completion.input_tokens,
        output_tokens=completion.output_tokens,
        duration_ms=duration,
        output_truncated=completion.output_truncated,
    )
    return completion, call, step_id


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def _total(values: object) -> int | None:
    known = [v for v in values if v is not None]  # type: ignore[attr-defined]
    return sum(known) if known else None
