"""Client-side pacing for model comparison runs (ADR 0025)."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sqlwarden.config import ModelConfig
from sqlwarden.evaluation.pacing import (
    CreditExhausted,
    DailyBudgetReached,
    PacedProvider,
    Pacing,
    QuotaLedger,
    RateLimitedTooOften,
)
from sqlwarden.evaluation.runner import RunStopped
from sqlwarden.providers.base import (
    Completion,
    ProviderConfigError,
    ProviderError,
    ProviderOutOfCredit,
    ProviderRateLimited,
)

MODEL = ModelConfig(
    id="m", provider="openai_compatible", model="x", data_use="may_train", max_output_tokens=100
)
NOON = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += seconds


class Inner:
    model_id = "m"

    def __init__(self, replies: list[str | ProviderError] | None = None, takes: float = 1.0):
        self.replies = list(replies or [])
        self.takes = takes
        self.clock: Clock | None = None
        self.calls = 0

    def complete(self, prompt: str) -> Completion:
        self.calls += 1
        if self.clock:
            self.clock.t += self.takes
        reply = self.replies.pop(0) if self.replies else "ok"
        if isinstance(reply, ProviderError):
            raise reply
        return Completion(reply, "m", 10, 5, False)


def paced(
    tmp_path: Path, pacing: Pacing, inner: Inner | None = None, day: datetime = NOON
) -> tuple[PacedProvider, Inner, Clock]:
    clock = Clock()
    inner = inner or Inner()
    inner.clock = clock
    provider = PacedProvider(
        inner, MODEL, pacing, QuotaLedger(tmp_path / "quota.json"), tmp_path / "calls.jsonl",
        clock=clock.now, sleep=clock.sleep, today=lambda: day,
    )  # fmt: skip
    return provider, inner, clock


def log(tmp_path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]


def test_no_limits_no_waiting(tmp_path: Path) -> None:
    p, inner, clock = paced(tmp_path, Pacing())
    for _ in range(5):
        p.complete("hello")
    assert inner.calls == 5 and clock.slept == []


def test_requests_per_minute(tmp_path: Path) -> None:
    p, _, clock = paced(tmp_path, Pacing(requests_per_minute=2))
    p.complete("a")  # t 0 -> 1
    p.complete("a")  # t 1 -> 2
    p.complete("a")  # waits until the first request is 60 s old
    assert clock.slept == [pytest.approx(58.0)]


def test_tokens_per_minute_counts_the_reserved_output(tmp_path: Path) -> None:
    # 250 characters is 100 estimated tokens, plus 100 reserved for the output: 200 a call.
    p, _, clock = paced(tmp_path, Pacing(tokens_per_minute=450))
    p.complete("x" * 250)
    p.complete("x" * 250)
    assert clock.slept == []
    p.complete("x" * 250)  # at t 2, 600 > 450: wait until the first call (t 0) leaves
    assert clock.slept == [pytest.approx(58.0)]


def test_the_estimate_can_use_the_providers_own_token_size(tmp_path: Path) -> None:
    # At 5 characters a token, 250 characters is 50 tokens: 150 a call, three fit in 450.
    p, _, clock = paced(tmp_path, Pacing(tokens_per_minute=450, chars_per_token=5.0))
    for _ in range(3):
        p.complete("x" * 250)
    assert clock.slept == []


def test_one_call_larger_than_the_minute_still_runs(tmp_path: Path) -> None:
    p, inner, clock = paced(tmp_path, Pacing(tokens_per_minute=50))
    p.complete("x" * 1000)
    assert inner.calls == 1 and clock.slept == []


def test_latency_in_the_log_excludes_waiting(tmp_path: Path) -> None:
    p, _, _ = paced(tmp_path, Pacing(requests_per_minute=1), Inner(takes=2.0))
    p.start_question(7)
    p.complete("a")
    p.complete("a")
    start, first, second = log(tmp_path)
    assert start == {"question_id": 7, "outcome": "start"}
    assert (first["question_id"], first["outcome"], first["call_ms"]) == (7, "ok", 2000)
    assert second["waited_ms"] == 58000 and second["call_ms"] == 2000


def test_daily_cap_is_shared_by_the_quota_group(tmp_path: Path) -> None:
    pacing = Pacing(requests_per_day=3, quota_group="openrouter", question_reserve=1)
    a, _, _ = paced(tmp_path, pacing)
    b, _, _ = paced(tmp_path, pacing)  # another model, same account
    a.complete("x")
    a.complete("x")
    b.complete("x")
    with pytest.raises(DailyBudgetReached):
        b.complete("x")
    assert issubclass(DailyBudgetReached, RunStopped)


def test_a_question_starts_only_with_its_reserve_left(tmp_path: Path) -> None:
    p, _, _ = paced(tmp_path, Pacing(requests_per_day=5, question_reserve=4))
    p.start_question(1)
    p.complete("x")
    p.complete("x")
    with pytest.raises(DailyBudgetReached):
        p.start_question(2)  # 3 left, 4 needed


def test_the_daily_count_starts_again_the_next_day(tmp_path: Path) -> None:
    pacing = Pacing(requests_per_day=1, question_reserve=1)
    p, _, _ = paced(tmp_path, pacing)
    p.complete("x")
    with pytest.raises(DailyBudgetReached):
        p.complete("x")
    tomorrow, _, _ = paced(tmp_path, pacing, day=datetime(2026, 12, 12, 12, 0, tzinfo=UTC))
    tomorrow.complete("x")


def test_the_day_follows_the_providers_time_zone(tmp_path: Path) -> None:
    # 05:00 UTC on 12 December is still 11 December in Pacific time.
    early = datetime(2026, 12, 12, 5, 0, tzinfo=UTC)
    pacing = Pacing(requests_per_day=1, question_reserve=1, day_timezone="America/Los_Angeles")
    p, _, _ = paced(tmp_path, pacing)  # noon UTC on 11 December
    p.complete("x")
    later, _, _ = paced(tmp_path, pacing, day=early)
    with pytest.raises(DailyBudgetReached):
        later.complete("x")


def test_a_rate_limit_is_waited_out_and_retried(tmp_path: Path) -> None:
    inner = Inner([ProviderRateLimited("429"), ProviderRateLimited("429", 5.0), "fine"])
    p, inner, clock = paced(tmp_path, Pacing(), inner)
    assert p.complete("x").text == "fine"
    assert clock.slept == [60.0, 5.0]  # its own wait, then the provider's retry-after
    assert [e["outcome"] for e in log(tmp_path)] == ["rate_limited", "rate_limited", "ok"]


def test_too_many_rate_limits_stop_the_run(tmp_path: Path) -> None:
    inner = Inner([ProviderRateLimited("429")] * 4)
    p, _, _ = paced(tmp_path, Pacing(), inner)
    with pytest.raises(RateLimitedTooOften) as stopped:
        p.complete("x")
    assert isinstance(stopped.value, RunStopped)


def test_other_errors_pass_through_and_are_logged(tmp_path: Path) -> None:
    p, _, _ = paced(tmp_path, Pacing(), Inner([ProviderConfigError("bad key")]))
    with pytest.raises(ProviderConfigError):
        p.complete("x")
    assert log(tmp_path)[0]["outcome"] == "error"


def test_the_host_that_answered_is_logged(tmp_path: Path) -> None:
    class Served(Inner):
        def complete(self, prompt: str) -> Completion:
            return Completion("ok", "m", 10, 5, False, served_by="DeepInfra")

    p, _, _ = paced(tmp_path, Pacing(), Served())
    p.complete("x")
    assert log(tmp_path)[0]["served_by"] == "DeepInfra"


def test_out_of_credit_stops_the_run(tmp_path: Path) -> None:
    # A paid model without credit must not fail the question: the runner would record
    # it as wrong. Stopping leaves the question unrecorded, to answer on resume.
    p, _, _ = paced(tmp_path, Pacing(), Inner([ProviderOutOfCredit("HTTP 402")]))
    with pytest.raises(CreditExhausted) as stopped:
        p.complete("x")
    assert isinstance(stopped.value, RunStopped)
    assert log(tmp_path)[0]["outcome"] == "out_of_credit"


def test_failed_requests_count_against_the_day(tmp_path: Path) -> None:
    inner = Inner([ProviderRateLimited("429"), "ok"])
    p, _, _ = paced(tmp_path, Pacing(requests_per_day=2, question_reserve=1), inner)
    p.complete("x")
    with pytest.raises(DailyBudgetReached):
        p.complete("x")


def _add_many(path: str, group: str, n: int) -> None:
    ledger = QuotaLedger(Path(path))
    for _ in range(n):
        ledger.add(group, "2026-12-11")


def test_runs_in_separate_processes_share_the_ledger_safely(tmp_path: Path) -> None:
    # Several model runs write one ledger at once: no count may be lost, no write may fail.
    import multiprocessing

    path = str(tmp_path / "quota.json")
    workers = [
        multiprocessing.get_context("spawn").Process(target=_add_many, args=(path, g, 40))
        for g in ("a", "b", "a")
    ]
    for w in workers:
        w.start()
    for w in workers:
        w.join(60)
    assert [w.exitcode for w in workers] == [0, 0, 0]
    ledger = QuotaLedger(Path(path))
    assert (ledger.used("a", "2026-12-11"), ledger.used("b", "2026-12-11")) == (80, 40)
