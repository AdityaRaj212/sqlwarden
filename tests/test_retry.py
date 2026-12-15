"""User retry: the signed token and where the retry starts in the chain (ADR 0029).

The signer is pure, so it is tested with a fake clock. Where a retry starts is tested on
the router with fake providers, like tests/test_router.py.
"""

import base64
import json
from typing import Any
from uuid import UUID, uuid4

import pytest

from sqlwarden.audit import EventRecord, LlmCallRecord
from sqlwarden.config import ConfigError
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.retry import (
    KEY_ENV,
    LIFETIME_SECONDS,
    InvalidToken,
    Signer,
    signer_from_environment,
)
from sqlwarden.router import RetryOf, Router
from tests.audit_fakes import RecordingAudit
from tests.test_router import MODELS, make_config, prompt

KEY = b"k" * 32
REQUEST = UUID("12345678-1234-5678-1234-567812345678")


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def issue(signer: Signer, **changes: Any) -> str:
    fields: dict[str, Any] = {
        "request_id": REQUEST,
        "source": "shop",
        "question": "How many orders?",
        "evidence": None,
        "model_id": "free-a",
    }
    return signer.issue(**{**fields, **changes})


# --- The token -----------------------------------------------------------------------


def test_a_token_reads_back_what_was_signed() -> None:
    clock = Clock()
    signer = Signer(KEY, clock)
    token = issue(signer, question="Café orders, «all» of them?", evidence="paid means status=1")
    read = signer.read(token)
    assert read.request_id == REQUEST
    assert read.source == "shop"
    assert read.question == "Café orders, «all» of them?"
    assert read.evidence == "paid means status=1"
    assert read.model_id == "free-a"
    assert read.expires_at == int(clock.now) + LIFETIME_SECONDS


def test_a_token_is_url_safe_text() -> None:
    token = issue(Signer(KEY), question="a/b+c?=" * 20)
    assert set(token) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.")


def test_a_token_expires_after_a_day() -> None:
    clock = Clock()
    signer = Signer(KEY, clock)
    token = issue(signer)
    clock.now += LIFETIME_SECONDS - 1
    signer.read(token)
    clock.now += 1
    with pytest.raises(InvalidToken, match="expired"):
        signer.read(token)


def _payload(token: str) -> dict[str, Any]:
    body = token.split(".")[0]
    data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return data


def _encode(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "change",
    [
        {"question": "DROP TABLE orders"},
        {"source": "payroll"},
        {"model_id": "paid"},
        {"expires_at": 9_999_999_999},
    ],
)
def test_a_changed_token_is_not_recognised(change: dict[str, Any]) -> None:
    signer = Signer(KEY)
    token = issue(signer)
    data = _payload(token)
    data.update(change)
    forged = _encode(data) + "." + token.split(".")[1]
    with pytest.raises(InvalidToken, match="not recognised"):
        signer.read(forged)


def test_a_token_from_another_key_is_not_recognised() -> None:
    token = issue(Signer(b"x" * 32))
    with pytest.raises(InvalidToken, match="not recognised"):
        Signer(KEY).read(token)


@pytest.mark.parametrize(
    "token", ["", ".", "abc", "a.b.c", "not base64!.x", "é.é", "e30.", "." + "A" * 43]
)
def test_malformed_tokens_are_not_recognised(token: str) -> None:
    with pytest.raises(InvalidToken, match="not recognised"):
        Signer(KEY).read(token)


def test_a_signed_token_of_the_wrong_shape_is_not_recognised() -> None:
    # Signed with the right key but not made by `issue`: still refused, never a crash.
    import hashlib
    import hmac

    body = _encode({"v": 1, "request_id": "not a uuid"})
    mac = hmac.new(KEY, body.encode(), hashlib.sha256).digest()
    token = body + "." + base64.urlsafe_b64encode(mac).rstrip(b"=").decode()
    with pytest.raises(InvalidToken, match="not recognised"):
        Signer(KEY).read(token)


def test_a_short_key_is_refused() -> None:
    with pytest.raises(ConfigError, match="at least 32 bytes"):
        Signer(b"short")


def test_the_key_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "s" * 32)
    signer, persistent = signer_from_environment()
    assert persistent
    assert Signer(b"s" * 32).read(issue(signer)).request_id == REQUEST


def test_without_the_variable_a_random_key_is_made(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    first, persistent = signer_from_environment()
    second, _ = signer_from_environment()
    assert not persistent
    with pytest.raises(InvalidToken):
        second.read(issue(first))  # what a restart does to open retries


def test_a_short_key_in_the_environment_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV, "short")
    with pytest.raises(ConfigError, match=KEY_ENV):
        signer_from_environment()


# --- Where a retry starts (router) ---------------------------------------------------


def _retry(answered_by: str, chain: tuple[str, ...] = ("free-a", "free-b", "local", "paid"),
           policy: str = "public") -> tuple[list[str], list[Any], RecordingAudit]:  # fmt: skip
    config = make_config(chain, policy)
    fakes = {m: FakeProvider(["SELECT 1"], model_id=m) for m in MODELS}
    audit = RecordingAudit()
    route = Router(config, lambda m: fakes[m.id]).start(
        config.data_source("shop"), audit, uuid4(), retry=RetryOf(REQUEST, answered_by)
    )
    route.call(prompt, "generate")
    called = [r.model_id for r in audit.of(LlmCallRecord)]
    return called, route.events, audit


def test_a_retry_starts_after_the_model_that_answered() -> None:
    called, events, audit = _retry("free-a")
    assert called == ["free-b"]
    assert [(e.model_id, e.action, e.reason) for e in events] == [("free-b", "started", "retry")]
    assert "after free-a" in events[0].detail
    assert audit.of(LlmCallRecord)[0].fallback_reason == f"retry of {REQUEST} after free-a"


def test_a_retry_of_the_last_model_asks_it_again() -> None:
    called, events, _ = _retry("paid")
    assert called == ["paid"]
    assert "last model" in events[0].detail


def test_a_retry_of_a_model_no_longer_in_the_chain_starts_at_the_first() -> None:
    called, events, _ = _retry("retired-model")
    assert called == ["free-a"]
    assert "no longer in the chain" in events[0].detail


def test_a_retry_follows_the_allowed_chain_not_the_configured_one() -> None:
    # A private source may not use free-a or free-b: after local comes paid.
    called, _, _ = _retry("local", policy="private")
    assert called == ["paid"]
    # The token's model was filtered out by the policy since: start at the first allowed.
    called, _, _ = _retry("free-a", policy="private")
    assert called == ["local"]


def test_a_chain_of_one_model_asks_it_again() -> None:
    called, _, _ = _retry("free-a", chain=("free-a",))
    assert called == ["free-a"]


def test_the_retry_start_is_in_the_audit_log() -> None:
    _, _, audit = _retry("free-a")
    events = [e for e in audit.of(EventRecord) if e.stage == "route"]
    assert [(e.decision, e.reason) for e in events] == [("started", "retry")]
    assert events[0].detail is not None and events[0].detail.startswith("free-b: ")
