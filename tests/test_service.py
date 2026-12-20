"""The service shared by the HTTP API and the MCP server (ADR 0031, design-v2 section 1).

It does what the API used to do between a request and the agent: it checks every source
once at startup, finds the source a request names, and answers with the audit log open.
The API's own tests cover the same paths through HTTP; these show that the service works
without HTTP, and records which way a request came in.
"""

from pathlib import Path

import psycopg
import pytest

from sqlwarden.config import Config, DataSourceConfig, load_config
from sqlwarden.doctor import Finding, SourceRefused
from sqlwarden.service import Service, UnknownSource
from tests.test_api import config_path, fake  # noqa: F401 - the fixture is used by name


def passes(config: Config, source: DataSourceConfig) -> list[Finding]:
    return [Finding("ok", "role", "read only")]


def refuses(config: Config, source: DataSourceConfig) -> list[Finding]:
    return [Finding("refuse", "role", "can write"), Finding("warn", "samples", "on")]


def service(path: Path, *replies: str, check=None) -> Service:  # type: ignore[no-untyped-def]
    config = load_config(path)
    return Service(config, provider_factory=fake(*replies), check=check or passes)


@pytest.mark.db
def test_each_source_is_checked_once_and_reported(config_path: Path) -> None:  # noqa: F811
    calls: list[str] = []

    def counting(config: Config, source: DataSourceConfig) -> list[Finding]:
        calls.append(source.name)
        return refuses(config, source) if source.name == "broken" else passes(config, source)

    s = service(config_path, check=counting)
    s.job("test", "q", None)
    s.job("test", "q", None)
    assert calls == ["test", "broken"]  # at startup only
    status = {c.source.name: c for c in s.sources()}
    assert status["test"].usable and not status["broken"].usable
    assert status["broken"].messages("refuse") == ["role: can write"]
    assert status["broken"].messages("warn") == ["samples: on"]


@pytest.mark.db
def test_an_unknown_source_and_a_refused_one_are_told_apart(config_path: Path) -> None:  # noqa: F811
    s = service(config_path, check=refuses)
    with pytest.raises(UnknownSource):
        s.job("nope", "q", None)
    with pytest.raises(SourceRefused, match="can write"):
        s.job("test", "q", None)


@pytest.mark.db
def test_an_answer_records_the_way_in(
    config_path: Path,  # noqa: F811
    audit_admin: psycopg.Connection,
) -> None:
    s = service(config_path, '["items"]', "SELECT id, name FROM items ORDER BY id")
    result = s.answer(s.job("test", "names?", None), entry_point="mcp")
    assert result.result is not None
    assert [list(r) for r in result.result.rows] == [[1, "apple"], [2, "pear"], [3, "plum"]]
    entry = audit_admin.execute(
        "SELECT entry_point FROM audit_request WHERE request_id = %s", (result.request_id,)
    ).fetchone()
    assert entry == ("mcp",)
