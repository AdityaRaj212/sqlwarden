"""The model chain: data policy and fallback within a request (design 5.2, 5.3; ADR 0010).

Fake providers only, so every case is deterministic (design 10). The fallback table of
design 5.3 is covered row by row here and in tests/test_agent.py (the rows the agent
loop owns: unusable answers, escalation after repairs, the database being down).
"""

from itertools import product
from typing import Any

import pytest

from sqlwarden.answer import SourceNotAllowed, check_source_allowed
from sqlwarden.audit import EventRecord, LlmCallRecord
from sqlwarden.config import Config, ModelConfig
from sqlwarden.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderRateLimited,
    ProviderUnavailable,
)
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.router import ChainFailed, ChainUnavailable, RequestLimitReached, Router
from tests.audit_fakes import RecordingAudit

MODELS = {
    "free-a": {"data_use": "may_train", "tier": "free"},
    "free-b": {"data_use": "may_train", "tier": "free"},
    "local": {"data_use": "local", "tier": "free"},
    "paid": {"data_use": "no_training", "tier": "paid"},
}


def make_config(
    chain: tuple[str, ...] = ("free-a", "free-b", "local", "paid"),
    policy: str = "public",
    opt_in: bool = False,
    **routing: Any,
) -> Config:
    return Config.model_validate(
        {
            "models": [{"id": i, "provider": "ollama", "model": i, **m} for i, m in MODELS.items()],
            "chain": chain,
            "data_sources": [
                {
                    "name": "shop",
                    "dsn_env": "UNUSED",
                    "tables": ["orders"],
                    "data_policy": policy,
                    "allow_may_train": opt_in,
                }
            ],
            "routing": routing,
        }
    )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Setup:
    def __init__(self, config: Config, replies: dict[str, list[str | ProviderError]]) -> None:
        self.config = config
        self.fakes = {m: FakeProvider(replies.get(m, []), model_id=m) for m in MODELS}
        self.clock = Clock()
        self.router = Router(config, lambda m: self.fakes[m.id], clock=self.clock)
        self.audit = RecordingAudit()

    def route(self) -> Any:
        from uuid import uuid4

        return self.router.start(self.config.data_source("shop"), self.audit, uuid4())

    def called(self) -> list[str]:
        return [r.model_id for r in self.audit.of(LlmCallRecord)]


def prompt(_: ModelConfig) -> str:
    return "prompt"


# --- Data policy (design 5.2, S14) ---------------------------------------------------


@pytest.mark.parametrize(
    ("policy", "opt_in", "data_use"),
    list(product(("private", "public"), (False, True), ("may_train", "no_training", "local"))),
)
def test_policy_over_every_combination(policy: str, opt_in: bool, data_use: str) -> None:
    config = make_config(policy=policy, opt_in=opt_in)
    allowed = {m.data_use for m in config.allowed_models(config.data_source("shop"))}
    blocked = policy == "private" and not opt_in and data_use == "may_train"
    assert (data_use in allowed) is not blocked


def test_private_source_never_calls_may_train_even_in_fallback() -> None:
    s = Setup(
        make_config(policy="private"),
        {"local": [ProviderUnavailable("down"), ProviderUnavailable("down")], "paid": ["ok"]},
    )
    completion, _, _ = s.route().call(prompt, "generate")
    assert completion.text == "ok"
    assert s.called() == ["local", "local", "paid"]
    assert s.fakes["free-a"].prompts == [] and s.fakes["free-b"].prompts == []
    filtered = [e for e in s.audit.of(EventRecord) if e.decision == "filtered"]
    assert len(filtered) == 1 and "free-a" in (filtered[0].detail or "")


def test_no_allowed_model_disables_the_source() -> None:
    config = make_config(chain=("free-a", "free-b"), policy="private")
    with pytest.raises(SourceNotAllowed, match="data policy"):
        check_source_allowed(config, config.data_source("shop"))
    opted_in = make_config(chain=("free-a",), policy="private", opt_in=True)
    check_source_allowed(opted_in, opted_in.data_source("shop"))


# --- Fallback table (design 5.3) ------------------------------------------------------


def test_rate_limit_moves_on_at_once_and_cools_the_model_down() -> None:
    s = Setup(
        make_config(cool_down_seconds=60),
        {"free-a": [ProviderRateLimited("429"), "back"], "free-b": ["b1", "b2"]},
    )
    assert s.route().call(prompt, "generate")[0].text == "b1"
    assert s.called() == ["free-a", "free-b"]  # no retry of a rate-limited model
    s.clock.now += 30
    route = s.route()
    assert route.call(prompt, "generate")[0].text == "b2"  # still cooling down
    assert any(e.action == "skipped" and e.model_id == "free-a" for e in route.events)
    s.clock.now += 31
    assert s.route().call(prompt, "generate")[0].text == "back"


def test_retry_after_sets_the_cool_down() -> None:
    s = Setup(
        make_config(cool_down_seconds=60),
        {"free-a": [ProviderRateLimited("429", retry_after_seconds=5), "a"], "free-b": ["b"]},
    )
    s.route().call(prompt, "generate")
    s.clock.now += 6
    assert s.route().call(prompt, "generate")[0].text == "a"


def test_timeout_is_retried_once_then_the_next_model() -> None:
    s = Setup(make_config(), {"free-a": [ProviderUnavailable("t1"), "a"]})
    assert s.route().call(prompt, "generate")[0].text == "a"
    assert s.called() == ["free-a", "free-a"]

    s = Setup(
        make_config(),
        {"free-a": [ProviderUnavailable("t1"), ProviderUnavailable("t2")], "free-b": ["b"]},
    )
    route = s.route()
    assert route.call(prompt, "generate")[0].text == "b"
    assert s.called() == ["free-a", "free-a", "free-b"]
    assert [e.action for e in route.events] == ["retried", "left"]


def test_configuration_error_moves_on_and_is_reported() -> None:
    s = Setup(
        make_config(), {"free-a": [ProviderConfigError("HTTP 401: bad key")], "free-b": ["b"]}
    )
    route = s.route()
    assert route.call(prompt, "generate")[0].text == "b"
    assert s.called() == ["free-a", "free-b"]
    left = route.events[0]
    assert (left.model_id, left.action, left.reason) == ("free-a", "left", "error")
    assert "bad key" in left.detail
    # The next call records why it is on this model.
    assert s.audit.of(LlmCallRecord)[-1].fallback_reason == "free-a: error"


def test_every_model_unavailable() -> None:
    down = [ProviderUnavailable("x"), ProviderUnavailable("y")]
    s = Setup(make_config(chain=("free-a", "free-b")), {"free-a": list(down), "free-b": list(down)})
    with pytest.raises(ChainUnavailable, match=r"free-a.*free-b") as raised:
        s.route().call(prompt, "generate")
    assert isinstance(raised.value, ProviderUnavailable)  # evaluation waits and retries


def test_a_model_error_at_the_end_is_not_an_outage() -> None:
    s = Setup(
        make_config(chain=("free-a", "free-b")),
        {"free-a": [ProviderRateLimited("429")], "free-b": [ProviderConfigError("too long")]},
    )
    with pytest.raises(ChainFailed) as raised:
        s.route().call(prompt, "generate")
    assert not isinstance(raised.value, ProviderUnavailable)  # recorded as model_error


def test_escalation_moves_to_the_next_model_and_ends_with_the_chain() -> None:
    s = Setup(make_config(chain=("free-a", "free-b")), {"free-a": ["a"], "free-b": ["b"]})
    route = s.route()
    route.call(prompt, "generate")
    assert route.escalate("attempt_limit")
    assert route.call(prompt, "repair")[0].text == "b"
    assert not route.escalate("attempt_limit")
    assert [(e.model_id, e.action, e.reason) for e in route.events] == [
        ("free-a", "escalated", "attempt_limit")
    ]


def test_each_prompt_is_built_for_the_model_that_gets_it() -> None:
    s = Setup(
        make_config(chain=("free-a", "free-b")),
        {"free-a": [ProviderRateLimited("x")], "free-b": ["b"]},
    )
    built: list[str] = []

    def for_model(model: ModelConfig) -> str:
        built.append(model.id)
        return f"prompt for {model.id}"

    s.route().call(for_model, "generate")
    assert built == ["free-a", "free-b"]
    assert s.fakes["free-b"].prompts == ["prompt for free-b"]


# --- Per-request limits (S17) ---------------------------------------------------------


def test_model_call_limit() -> None:
    s = Setup(make_config(chain=("free-a",), max_model_calls=2), {"free-a": ["1", "2", "3"]})
    route = s.route()
    route.call(prompt, "link")
    route.call(prompt, "generate")
    with pytest.raises(RequestLimitReached, match="2 model calls"):
        route.call(prompt, "repair")
    assert s.called() == ["free-a", "free-a"]


def test_paid_call_limit_counts_only_paid_models() -> None:
    s = Setup(
        make_config(chain=("free-a", "paid"), max_paid_calls=1),
        {"free-a": ["f"], "paid": ["p1", "p2"]},
    )
    route = s.route()
    route.call(prompt, "generate")
    route.escalate("attempt_limit")
    route.call(prompt, "repair")
    with pytest.raises(RequestLimitReached, match="1 paid"):
        route.call(prompt, "repair")


def test_no_paid_calls_skips_paid_models() -> None:
    s = Setup(
        make_config(chain=("free-a", "paid"), max_paid_calls=0),
        {"free-a": [ProviderRateLimited("x")]},
    )
    with pytest.raises(RequestLimitReached, match="0 paid"):
        s.route().call(prompt, "generate")
    assert s.fakes["paid"].prompts == []


def test_deadline() -> None:
    s = Setup(make_config(chain=("free-a",), deadline_seconds=10), {"free-a": ["1", "2"]})
    route = s.route()
    route.call(prompt, "generate")
    s.clock.now += 11
    with pytest.raises(RequestLimitReached, match="10 s"):
        route.call(prompt, "repair")


def test_deadline_can_be_switched_off() -> None:
    s = Setup(make_config(chain=("free-a",), deadline_seconds=None), {"free-a": ["1", "2"]})
    route = s.route()
    route.call(prompt, "generate")
    s.clock.now += 10_000
    assert route.call(prompt, "repair")[0].text == "2"
