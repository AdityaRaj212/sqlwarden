from collections.abc import Callable
from pathlib import Path

import pytest

from sqlwarden.cli import main
from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import Provider
from sqlwarden.providers.fake import FakeProvider
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
AUDIT_ENV = "SQLWARDEN_TEST_AUDIT_DSN"


def write_config(tmp_path: Path, policy: str = "public") -> Path:
    path = tmp_path / "sqlwarden.yaml"
    path.write_text(
        f"""
models:
  - id: local
    provider: ollama
    model: m
    data_use: local
chain: [local]
data_sources:
  - name: test
    dsn_env: {DSN_ENV}
    schema: {TEST_SCHEMA}
    tables: [items]
    data_policy: {policy}
audit:
  dsn_env: {AUDIT_ENV}
"""
    )
    return path


@pytest.fixture
def envs(reader_dsn: str, audit_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DSN_ENV, reader_dsn)
    monkeypatch.setenv(AUDIT_ENV, audit_dsn)


def fake(reply: str) -> Callable[[ModelConfig], Provider]:
    return lambda config: FakeProvider([reply], model_id=config.id)


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_prints_sql_and_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["ask", "test", "names?", "--config", str(write_config(tmp_path))]
    code = main(argv, provider_factory=fake("SELECT id, name FROM items ORDER BY id"))
    out = capsys.readouterr().out
    assert code == 0
    assert "request: " in out
    assert "model: local" in out
    assert f"SELECT id, name FROM {TEST_SCHEMA}.items ORDER BY id" in out
    assert "rows: 3," in out
    assert "1  | apple" in out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_reports_a_rejection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["ask", "test", "q", "--config", str(write_config(tmp_path))]
    code = main(argv, provider_factory=fake("DROP TABLE items"))
    assert code == 1
    assert "rejected by the allowlist (not_a_query)" in capsys.readouterr().out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_private_source_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["ask", "test", "q", "--config", str(write_config(tmp_path, policy="private"))]
    assert main(argv, provider_factory=fake("SELECT 1")) == 2
    assert "only public data sources" in capsys.readouterr().err


def test_missing_config_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ask", "test", "q", "--config", str(tmp_path / "none.yaml")]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_missing_audit_setting_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(AUDIT_ENV, raising=False)
    argv = ["ask", "test", "q", "--config", str(write_config(tmp_path))]
    assert main(argv, provider_factory=fake("SELECT 1")) == 2
    assert "nothing runs without the audit log" in capsys.readouterr().err


def test_unreachable_audit_database_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(AUDIT_ENV, "postgresql://nobody@127.0.0.1:1/none")
    argv = ["ask", "test", "q", "--config", str(write_config(tmp_path))]
    assert main(argv, provider_factory=fake("SELECT 1")) == 2
    assert "Nothing runs without the audit log." in capsys.readouterr().err
