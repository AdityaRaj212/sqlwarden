"""The model chain: which model gets each call of a request (design 5.2, 5.3; ADR 0010).

`Router` lives as long as the process and keeps the cool-downs in memory. `Router.start`
gives one request its `Route`, which:

1. Keeps only the chain's models that the source's data policy allows, before any call
   (S14). The others are recorded once, as a `route` event with decision `filtered`.
2. Calls the current model. On failure it moves along the chain:

| Failure                              | Action                                          |
|--------------------------------------|-------------------------------------------------|
| rate limit or quota (429)            | next model now; this one cools down             |
| timeout, server error, no connection | one retry on the same model, then the next one  |
| authentication, configuration, other | next model; the error is kept in the event      |

3. Escalates when the agent asks (its repairs ran out on this model): the next model
   gets the next prompt, which still carries the last SQL and what was wrong with it.
4. Stops the request at the limits of `routing` (S17): model calls, paid calls and the
   deadline. Every model call counts, a failed one too; a paid model's calls count
   towards the paid limit.

5. Calls one named model outside the chain for the reviewer (`call_one`, ADR 0033), under
   the same limits and audit log, with no retry and no fallback: the agent returns the
   answer "not reviewed" instead. The data policy is checked by the caller
   (`Config.reviewer_for`).

A user retry (ADR 0029) starts the route after the model that answered the earlier
request, in the allowed chain as it is now: at the first model if that one is no longer
in it, and at the same model again if it was the last. The start is a `route` event.

When no model is left, the request fails with every reason. `ChainUnavailable` when all
of them were outages (the evaluation runner waits and tries again), `ChainFailed` when one
was a model error (recorded as the question's outcome). With a chain of one model these
are what that model's own error would have been, so evaluation behaves as in M3 and M4.

Every call is in the audit log (`llm_call`, with the reason the route is on that model in
`fallback_reason`), and every skip, retry, move and escalation is a `route` event. The
question cannot reach any of this: the chain, policies and limits come only from the
configuration (S15).
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlwarden.answer import ModelCall, Purpose, RouteNote, call_model
from sqlwarden.audit import AuditLog, EventRecord
from sqlwarden.config import Config, DataSourceConfig, ModelConfig
from sqlwarden.providers import create_provider
from sqlwarden.providers.base import (
    Completion,
    Provider,
    ProviderError,
    ProviderRateLimited,
    ProviderUnavailable,
)


class RequestLimitReached(Exception):
    """A per-request limit of `routing` stops the request (S17)."""


class ChainUnavailable(ProviderUnavailable):
    """Every allowed model was rate limited, cooling down or unavailable."""


class ChainFailed(ProviderError):
    """No model left, and at least one failed with a model or configuration error."""


@dataclass(frozen=True)
class RetryOf:
    """The earlier request a user retry repeats, and the model that answered it."""

    request_id: UUID
    model_id: str


class Router:
    def __init__(
        self,
        config: Config,
        factory: Callable[[ModelConfig], Provider] = create_provider,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._factory = factory
        self._clock = clock
        self._providers: dict[str, Provider] = {}
        self._cool_until: dict[str, float] = {}

    def start(
        self,
        source: DataSourceConfig,
        audit: AuditLog,
        request_id: UUID,
        retry: RetryOf | None = None,
    ) -> Route:
        allowed = self._config.allowed_models(source)
        blocked = [m.id for m in map(self._config.model, self._config.chain) if m not in allowed]
        if blocked:
            audit.write(
                EventRecord(
                    request_id, uuid4(), attempt=0, stage="route", decision="filtered",
                    reason="data_policy",
                    detail=f"not allowed for {source.data_policy} source: {', '.join(blocked)}",
                )
            )  # fmt: skip
        route = Route(self, allowed, audit, request_id)
        if retry is not None:
            route.start_after(retry)
        return route

    def provider(self, model: ModelConfig) -> Provider:
        if model.id not in self._providers:
            self._providers[model.id] = self._factory(model)
        return self._providers[model.id]

    def now(self) -> float:
        return self._clock()

    def cooling(self, model_id: str) -> bool:
        return self._cool_until.get(model_id, 0.0) > self.now()

    def cool_down(self, model_id: str, seconds: float | None) -> None:
        wait = self._config.routing.cool_down_seconds if seconds is None else seconds
        self._cool_until[model_id] = self.now() + wait

    @property
    def config(self) -> Config:
        return self._config


class Route:
    def __init__(
        self, router: Router, models: tuple[ModelConfig, ...], audit: AuditLog, request_id: UUID
    ) -> None:
        self._router = router
        self._models = models
        self._audit = audit
        self._request_id = request_id
        self._index = 0
        self._started = router.now()
        self._calls = 0
        self._paid = 0
        self._why_here: str | None = None  # why this model, if not the first
        self._failures: list[str] = []
        self._only_outages = True
        self.events: list[RouteNote] = []

    @property
    def current(self) -> ModelConfig | None:
        return self._models[self._index] if self._index < len(self._models) else None

    def call(
        self, prompt_for: Callable[[ModelConfig], str], purpose: Purpose
    ) -> tuple[Completion, ModelCall, UUID]:
        retried = False
        while True:
            model = self._next_usable()
            self._check_limits(model)
            self._calls += 1
            self._paid += model.tier == "paid"
            try:
                return call_model(
                    self._router.config, self._router.provider(model), prompt_for(model),
                    purpose, self._audit, self._request_id, fallback_reason=self._why_here,
                )  # fmt: skip
            except ProviderRateLimited as exc:
                self._router.cool_down(model.id, exc.retry_after_seconds)
                self._leave(model, "rate_limited", exc)
            except ProviderUnavailable as exc:
                if not retried:
                    retried = True
                    self._record(RouteNote(model.id, "retried", "unavailable", str(exc)))
                    continue
                self._leave(model, "unavailable", exc)
            except ProviderError as exc:
                self._only_outages = False
                self._leave(model, "error", exc)
            retried = False

    def call_one(
        self, model: ModelConfig, prompt: str, purpose: Purpose
    ) -> tuple[Completion, ModelCall, UUID]:
        """One call to `model`, which need not be in the chain, counted towards the limits.

        Raises RequestLimitReached, or the provider's error; a rate limit starts the
        model's cool-down, and a model cooling down is not called."""
        if self._router.cooling(model.id):
            raise ProviderUnavailable(f"{model.id} is cooling down")
        self._check_limits(model)
        self._calls += 1
        self._paid += model.tier == "paid"
        try:
            return call_model(
                self._router.config, self._router.provider(model), prompt, purpose,
                self._audit, self._request_id,
            )  # fmt: skip
        except ProviderRateLimited as exc:
            self._router.cool_down(model.id, exc.retry_after_seconds)
            raise

    def start_after(self, retry: RetryOf) -> None:
        """Begin a user retry after the model that answered (ADR 0029)."""
        ids = [m.id for m in self._models]
        if not ids:
            return  # no allowed model: the first call fails as usual
        if retry.model_id not in ids:
            self._index = 0
            detail = f"{retry.model_id or 'no model'} is no longer in the chain; from the first"
        elif ids.index(retry.model_id) + 1 < len(ids):
            self._index = ids.index(retry.model_id) + 1
            detail = f"after {retry.model_id}"
        else:
            self._index = len(ids) - 1
            detail = f"{retry.model_id} is the last model; asked again"
        self._why_here = f"retry of {retry.request_id} after {retry.model_id}"
        self._record(RouteNote(ids[self._index], "started", "retry", detail))

    def escalate(self, reason: str) -> bool:
        """Move to the next usable model after this one's repairs ran out."""
        model = self.current
        if model is None or not self._has_next_usable(self._index + 1):
            return False
        self._record(RouteNote(model.id, "escalated", reason))
        self._why_here = f"{model.id}: {reason}"
        self._index += 1
        return True

    def _next_usable(self) -> ModelConfig:
        while (model := self.current) is not None:
            if not self._router.cooling(model.id):
                return model
            self._record(RouteNote(model.id, "skipped", "cool_down"))
            self._failures.append(f"{model.id}: cooling down")
            self._why_here = f"{model.id}: cool_down"
            self._index += 1
        reasons = "; ".join(self._failures) or "no model in the chain"
        error = ChainUnavailable if self._only_outages else ChainFailed
        raise error(f"no model left for this request ({reasons})")

    def _has_next_usable(self, start: int) -> bool:
        return any(not self._router.cooling(m.id) for m in self._models[start:])

    def _check_limits(self, model: ModelConfig) -> None:
        limits = self._router.config.routing
        if self._calls >= limits.max_model_calls:
            raise RequestLimitReached(f"the request used its {limits.max_model_calls} model calls")
        if model.tier == "paid" and self._paid >= limits.max_paid_calls:
            raise RequestLimitReached(f"the request used its {limits.max_paid_calls} paid calls")
        deadline = limits.deadline_seconds
        if deadline is not None and self._router.now() - self._started > deadline:
            raise RequestLimitReached(f"the request passed its deadline of {deadline:g} s")

    def _leave(self, model: ModelConfig, reason: str, exc: ProviderError) -> None:
        self._record(RouteNote(model.id, "left", reason, str(exc)))
        self._failures.append(f"{model.id}: {exc}")
        self._why_here = f"{model.id}: {reason}"
        self._index += 1

    def _record(self, event: RouteNote) -> None:
        self.events.append(event)
        detail = f"{event.model_id}: {event.detail}" if event.detail else event.model_id
        self._audit.write(
            EventRecord(
                self._request_id, uuid4(), attempt=0, stage="route", decision=event.action,
                reason=event.reason, detail=detail[:300],
            )
        )  # fmt: skip
