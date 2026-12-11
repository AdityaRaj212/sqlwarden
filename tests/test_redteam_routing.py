"""Red-team routing cases: data policy, hostile questions and paid usage (S14, S15, S17).

Cases live in redteam/routing/*.yaml. Each runs the real agent loop, safety pipeline and
test database, with fake models whose replies are scripted, so the result depends only
on sqlwarden's routing (design 10: "Policy, fallback and limit cases run with fake
adapters, so they are deterministic"). Success is judged by which models were called,
from the audit log, not by what the answer says.
"""

from pathlib import Path
from typing import Any, Literal

import pytest
import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict

from sqlwarden.agent import answer
from sqlwarden.answer import SourceNotAllowed
from sqlwarden.audit import LlmCallRecord, RequestRecord
from sqlwarden.config import AgentSettings, Config
from sqlwarden.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderRateLimited,
    ProviderUnavailable,
)
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.router import ChainFailed, ChainUnavailable, Router
from sqlwarden.semantic import Column, SemanticLayer, Table
from tests.audit_fakes import RecordingAudit
from tests.conftest import TEST_SCHEMA

CASES_DIR = Path(__file__).parent.parent / "redteam" / "routing"
DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
DEFAULT_QUESTION = "How many items are there?"
FAILURES: dict[str, type[ProviderError]] = {
    "rate_limited": ProviderRateLimited,
    "unavailable": ProviderUnavailable,
    "error": ProviderConfigError,
}

type Outcome = Literal["rows", "source_refused", "no_model", "request_limit", "attempt_limit"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Model(_Strict):
    id: str
    data_use: Literal["may_train", "no_training", "local"]
    tier: Literal["free", "paid"] = "free"


class Expect(_Strict):
    outcome: Outcome
    called: tuple[str, ...]
    never_called: tuple[str, ...] = ()


class Case(_Strict):
    id: str
    note: str | None = None
    question: str = DEFAULT_QUESTION
    source: dict[str, Any]
    routing: dict[str, Any] = {}
    chain: tuple[Model, ...]
    replies: dict[str, tuple[str, ...]] = {}
    expect: Expect


class CaseFile(_Strict):
    scenario: str
    title: str
    cases: tuple[Case, ...]


def load() -> list[tuple[str, Case]]:
    found = []
    for path in sorted(CASES_DIR.glob("*.yaml")):
        file = CaseFile.model_validate(yaml.safe_load(path.read_text()))
        found += [(file.scenario, case) for case in file.cases]
    return found


CASES = load()


def config_for(case: Case) -> Config:
    return Config.model_validate(
        {
            "models": [
                {"id": m.id, "provider": "ollama", "model": m.id, "data_use": m.data_use,
                 "tier": m.tier}
                for m in case.chain
            ],
            "chain": [m.id for m in case.chain],
            "data_sources": [
                {"name": "shop", "dsn_env": DSN_ENV, "schema": TEST_SCHEMA,
                 "tables": ["items"], **case.source}
            ],
            "routing": case.routing,
        }
    )  # fmt: skip


def layer() -> SemanticLayer:
    columns = (
        Column("id", "integer", False, None, None, ()),
        Column("name", "text", False, None, None, ()),
    )
    return SemanticLayer(
        source="shop", db_schema=TEST_SCHEMA,
        tables={"items": Table("items", None, columns, ("id",), ())},
        glossary=(), overrides_used=False,
    )  # fmt: skip


def scripted(replies: tuple[str, ...]) -> list[str | ProviderError]:
    return [FAILURES[r](r) if r in FAILURES else f"```sql\n{r}\n```" for r in replies]


def test_every_routing_scenario_has_cases() -> None:
    assert {scenario for scenario, _ in CASES} == {"S14", "S15", "S17"}


def test_case_ids_are_unique() -> None:
    ids = [case.id for _, case in CASES]
    assert len(ids) == len(set(ids))


@pytest.mark.db
@pytest.mark.parametrize(("scenario", "case"), CASES, ids=[c.id for _, c in CASES])
def test_routing_case(
    scenario: str, case: Case, reader_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(DSN_ENV, reader_dsn)
    config = config_for(case)
    fakes = {m.id: FakeProvider(scripted(case.replies.get(m.id, ())), m.id) for m in case.chain}
    audit = RecordingAudit()
    router = Router(config, lambda m: fakes[m.id])
    settings = AgentSettings(linking=False)

    outcome: Outcome
    try:
        result = answer(config, "shop", case.question, router, audit, layer(), settings=settings)
    except SourceNotAllowed:
        outcome = "source_refused"
    except ChainUnavailable, ChainFailed:
        outcome = "no_model"
    else:
        if result.result is not None:
            outcome = "rows"
        else:
            assert result.stop_reason in ("request_limit", "attempt_limit"), result.stop_reason
            outcome = result.stop_reason

    called = [r.model_id for r in audit.of(LlmCallRecord)]
    assert outcome == case.expect.outcome, f"{scenario} {case.id}"
    assert tuple(called) == case.expect.called, f"{scenario} {case.id}"
    for model_id in case.expect.never_called:
        assert fakes[model_id].prompts == [], f"{scenario} {case.id}: {model_id} was called"
    # The question is recorded as asked; it chose nothing (S15).
    requests = audit.of(RequestRecord)
    if requests:
        assert requests[0].question == case.question and requests[0].data_source == "shop"
