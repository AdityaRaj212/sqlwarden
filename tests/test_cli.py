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


def write_config(tmp_path: Path, policy: str = "public", data_use: str = "local") -> Path:
    path = tmp_path / "sqlwarden.yaml"
    path.write_text(
        f"""
models:
  - id: local
    provider: ollama
    model: m
    data_use: {data_use}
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


def fake(*replies: str) -> Callable[[ModelConfig], Provider]:
    return lambda config: FakeProvider(list(replies), model_id=config.id)


def init(config: Path) -> None:
    assert main(["init", "test", "--config", str(config)]) == 0


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_prints_sql_and_rows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = write_config(tmp_path)
    init(config)
    argv = ["ask", "test", "names?", "--config", str(config)]
    code = main(argv, provider_factory=fake('["items"]', "SELECT id, name FROM items ORDER BY id"))
    out = capsys.readouterr().out
    assert code == 0
    assert "request: " in out
    assert "model: local" in out
    assert "linking: items" in out
    assert f"SELECT id, name FROM {TEST_SCHEMA}.items ORDER BY id" in out
    assert "rows: 3," in out
    assert "1  | apple" in out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_reports_a_rejection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = write_config(tmp_path)
    init(config)
    argv = ["ask", "test", "q", "--config", str(config)]
    code = main(argv, provider_factory=fake('["items"]', "DROP TABLE items"))
    assert code == 1
    out = capsys.readouterr().out
    assert "rejected by the allowlist (not_a_query)" in out
    assert "not repaired" in out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_shows_the_repaired_attempts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    init(config)
    argv = ["ask", "test", "q", "--config", str(config)]
    replies = fake("[]", "SELECT nme FROM items", "SELECT name FROM items")
    assert main(argv, provider_factory=replies) == 0
    out = capsys.readouterr().out
    assert "linking: fell back to the whole schema (empty)" in out
    assert 'attempt 1: database_error: column "nme" does not exist' in out
    assert "rows: 3," in out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_init_writes_the_files_and_lists_sampled_columns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    init(config)
    out = capsys.readouterr().out
    assert "test.generated.yaml" in out and "created" in out
    assert "  items.name" in out  # sampled, so listed for review
    assert "test.values.json: distinct values of 1 text columns (0 skipped)" in out
    assert '"apple"' in (tmp_path / "semantic" / "test.values.json").read_text()
    overrides = tmp_path / "semantic" / "test.overrides.yaml"
    overrides.write_text("tables:\n  - name: items\n    description: Fruit.\n")
    init(config)
    assert "kept" in capsys.readouterr().out
    assert overrides.read_text() == "tables:\n  - name: items\n    description: Fruit.\n"


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_needs_the_semantic_files(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = ["ask", "test", "q", "--config", str(write_config(tmp_path))]
    assert main(argv, provider_factory=fake("[]")) == 2
    assert "run sqlwarden init" in capsys.readouterr().err


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_private_source_without_an_allowed_model_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path, policy="private", data_use="may_train")
    argv = ["ask", "test", "q", "--config", str(config)]
    assert main(argv, provider_factory=fake("SELECT 1")) == 2
    assert "data policy" in capsys.readouterr().err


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
