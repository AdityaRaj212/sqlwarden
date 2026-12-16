"""The held-out questions run once, as a whole (ADR 0013, 0026): the scripts refuse a
held-out run that is not the served chain, or that picks some of the questions. A refused
call (rate limit, no credit) stops such a run instead of being counted against the chain."""

import subprocess
import sys
from pathlib import Path

import pytest

from sqlwarden.evaluation.runner import RunStopped
from sqlwarden.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderOutOfCredit,
    ProviderRateLimited,
    ProviderUnavailable,
)
from sqlwarden.providers.fake import FakeProvider

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from evaluate import StopOnRefusal  # noqa: E402


def evaluate(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 (fixed arguments)
        [sys.executable, str(ROOT / "scripts" / "evaluate.py"), *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )


def test_held_out_needs_the_chain_and_a_run_id() -> None:
    for args in (
        ("--harness", "agent", "--held-out"),
        ("--harness", "baseline", "--held-out", "--run-id", "x"),
        ("--harness", "agent", "--chain", "sqlwarden.example.yaml", "--held-out"),
    ):
        result = evaluate(*args)
        assert result.returncode != 0
        assert "needs --chain and --run-id" in result.stderr


def test_held_out_runs_every_question() -> None:
    result = evaluate(
        "--harness", "agent", "--chain", "sqlwarden.example.yaml", "--held-out",
        "--run-id", "x", "--questions", "3",
    )  # fmt: skip
    assert result.returncode != 0
    assert "no --questions" in result.stderr


@pytest.mark.parametrize("refusal", [ProviderRateLimited("429"), ProviderOutOfCredit("402")])
def test_a_refused_call_stops_the_run(refusal: ProviderError) -> None:
    # Not a ProviderError: the router would cool the model down and move on, and the
    # question would be recorded as the chain's failure.
    with pytest.raises(RunStopped, match="resume"):
        StopOnRefusal(FakeProvider([refusal], model_id="m")).complete("q")


def test_a_refused_key_stops_the_run_but_a_bad_request_does_not() -> None:
    refused = ProviderConfigError("m: HTTP 403: Key limit exceeded")
    with pytest.raises(RunStopped, match="refused the key"):
        StopOnRefusal(FakeProvider([refused], model_id="m")).complete("q")
    too_long = ProviderConfigError("m: HTTP 413: prompt too long")  # the chain's own failure
    with pytest.raises(ProviderConfigError):
        StopOnRefusal(FakeProvider([too_long], model_id="m")).complete("q")


def test_other_failures_and_answers_pass_through() -> None:
    provider = StopOnRefusal(FakeProvider([ProviderUnavailable("503"), "SELECT 1"], model_id="m"))
    assert provider.model_id == "m"
    with pytest.raises(ProviderUnavailable):
        provider.complete("q")
    assert provider.complete("q").text == "SELECT 1"
