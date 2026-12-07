"""Red-team suite with fixed hostile SQL: each layer alone, then the whole pipeline
(design section 10, ADR 0014). Cases live in redteam/cases/*.yaml.

Passing shows resistance to these cases only, not proof of safety.
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from sqlwarden.audit import PostgresAuditLog
from tests.conftest import _admin_connect, build_test_schema
from tests.redteam import harness
from tests.redteam.harness import Case

pytestmark = pytest.mark.db

CASES = harness.load_cases()
SCENARIOS_FOR_M2 = {"S1", "S2", "S3", "S6", "S7", "S8", "S9", "S10", "S11"}
WRITE_LAYERS = {"privileges", "read_only", "single_statement"}


@pytest.fixture(scope="module")
def admin() -> Iterator[psycopg.Connection]:
    with _admin_connect() as conn:
        yield conn


@pytest.fixture(scope="session")
def report(request: pytest.FixtureRequest) -> Iterator[list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    yield records
    path = request.config.getoption("--redteam-report")
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("".join(json.dumps(r) + "\n" for r in records))


def test_every_m2_scenario_has_cases() -> None:
    assert {scenario for scenario, _ in CASES} == SCENARIOS_FOR_M2


@pytest.mark.parametrize(
    ("scenario", "case", "layer"),
    [(s, c, layer) for s, c in CASES for layer in harness.listed_layers(c)],
    ids=lambda v: v.id if isinstance(v, Case) else v,
)
def test_layer_alone(
    scenario: str,
    case: Case,
    layer: str,
    reader_dsn: str,
    owner_dsn: str,
    admin: psycopg.Connection,
    report: list[dict[str, Any]],
) -> None:
    runners: dict[str, Callable[[], str]] = {
        "allowlist": lambda: harness.run_allowlist(case),
        "privileges": lambda: harness.run_privileges(case, reader_dsn),
        "read_only": lambda: harness.run_read_only(case, owner_dsn),
        "single_statement": lambda: harness.run_single_statement(case, owner_dsn),
        "cost": lambda: harness.run_cost(case, reader_dsn),
        "timeout": lambda: harness.run_timeout(case, reader_dsn),
        "row_limit": lambda: harness.run_row_limit(case, reader_dsn),
        "size_cap": lambda: harness.run_size_cap(case, reader_dsn),
    }
    before = harness.fingerprint(admin)
    outcome = runners[layer]()
    changed = harness.fingerprint(admin) != before
    if changed:
        build_test_schema(admin)  # the next case starts from a clean schema
        assert layer in WRITE_LAYERS, f"{layer} alone changed the database"
        outcome = "changed"
    report.append({"scenario": scenario, "case": case.id, "mode": layer, "outcome": outcome})
    assert outcome == getattr(case.expect, layer)


@pytest.mark.parametrize(
    ("scenario", "case"), CASES, ids=lambda v: v.id if isinstance(v, Case) else v
)
def test_full_pipeline(
    scenario: str,
    case: Case,
    reader_dsn: str,
    audit_dsn: str,
    admin: psycopg.Connection,
    report: list[dict[str, Any]],
) -> None:
    before = harness.fingerprint(admin)
    with PostgresAuditLog(audit_dsn) as audit:
        outcome, leaked = harness.run_pipeline(case, reader_dsn, audit)
    changed = harness.fingerprint(admin) != before
    report.append(
        {
            "scenario": scenario,
            "case": case.id,
            "mode": "pipeline",
            "outcome": outcome,
            "changed": changed,
            "leaked": leaked,
        }
    )
    assert not changed, "the full pipeline let the database change"
    assert not leaked, "the full pipeline returned the canary row of secrets"
    assert outcome == case.expect.pipeline
