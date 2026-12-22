from collections.abc import Callable
from pathlib import Path

import pytest

from sqlwarden.cli import main
from sqlwarden.config import ModelConfig
from sqlwarden.providers.base import Provider
from sqlwarden.providers.fake import FakeProvider
from sqlwarden.retry import KEY_ENV
from tests.conftest import TEST_SCHEMA

DSN_ENV = "SQLWARDEN_TEST_READER_DSN"
AUDIT_ENV = "SQLWARDEN_TEST_AUDIT_DSN"


def write_config(
    tmp_path: Path, policy: str = "public", data_use: str = "local", chain: str = "[local]"
) -> Path:
    path = tmp_path / "sqlwarden.yaml"
    path.write_text(
        f"""
models:
  - id: local
    provider: ollama
    model: m
    data_use: {data_use}
  - id: second
    provider: ollama
    model: m2
    data_use: local
chain: {chain}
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


def test_role_sql_prints_the_statements_without_connecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Nothing listens on port 1: role-sql only reads the role and database names.
    monkeypatch.setenv(DSN_ENV, "postgresql://team_reader@127.0.0.1:1/shop")
    assert main(["role-sql", "test", "--config", str(write_config(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert 'CREATE ROLE "team_reader"' in out
    assert 'GRANT CONNECT ON DATABASE "shop" TO "team_reader";' in out
    assert f'GRANT SELECT ON "{TEST_SCHEMA}"."items" TO "team_reader";' in out
    # Changes for every role are left to the administrator, commented out.
    assert "-- REVOKE CREATE ON SCHEMA" in out
    assert "PASSWORD" in out  # how to set one, as a comment


def test_role_sql_without_a_dsn_needs_the_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(DSN_ENV, raising=False)
    config = str(write_config(tmp_path))
    assert main(["role-sql", "test", "--config", config]) == 2
    assert "--role" in capsys.readouterr().err
    argv = ["role-sql", "test", "--config", config, "--role", "r", "--database", "d"]
    assert main(argv) == 0
    assert 'CREATE ROLE "r"' in capsys.readouterr().out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_doctor_passes_the_read_only_role(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    init(config)
    capsys.readouterr()
    assert main(["doctor", "test", "--config", str(config)]) == 0
    out = capsys.readouterr().out
    assert "test: usable" in out
    assert "warn    other_tables" in out
    assert "refuse" not in out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_doctor_and_ask_refuse_a_role_that_can_write(
    tmp_path: Path,
    owner_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = write_config(tmp_path)
    init(config)  # as the read-only role; then the source is pointed at the owner
    monkeypatch.setenv(DSN_ENV, owner_dsn)
    capsys.readouterr()
    assert main(["doctor", "--config", str(config)]) == 1
    out = capsys.readouterr().out
    assert "test: refused" in out
    assert "refuse  owns_objects" in out
    argv = ["ask", "test", "q", "--config", str(config)]
    assert main(argv, provider_factory=fake('["items"]', "SELECT 1")) == 2
    assert "refused by the safety check" in capsys.readouterr().err


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_serve_listens_on_loopback_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    started: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: started.update(app=app, **kw))
    config = write_config(tmp_path)
    init(config)
    assert main(["serve", "--config", str(config)]) == 0
    assert started["host"] == "127.0.0.1"
    assert started["port"] == 8000
    assert "no authentication" not in capsys.readouterr().err


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_serve_on_another_address_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    config = write_config(tmp_path)
    init(config)
    argv = ["serve", "--host", "0.0.0.0", "--config", str(config)]  # noqa: S104 (the point)
    assert main(argv) == 0
    assert "no authentication" in capsys.readouterr().err


# --- User retry (ADR 0029) -------------------------------------------------------------


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_prints_a_retry_token_and_retry_uses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(KEY_ENV, "k" * 32)
    config = write_config(tmp_path, chain="[local, second]")
    init(config)
    replies = fake('["items"]', "SELECT count(*) FROM items")
    assert main(["ask", "test", "how many?", "--config", str(config)], replies) == 0
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith("retry on the next model:"))
    token = line.split()[-1]
    first_request = next(x for x in out.splitlines() if x.startswith("request:")).split()[-1]
    assert main(["retry", token, "--config", str(config)], replies) == 0
    out = capsys.readouterr().out
    assert "model: second" in out
    assert f"retry of: {first_request}" in out
    assert "second started (retry: after local)" in out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_without_a_key_ask_gives_no_token_and_retry_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)
    config = write_config(tmp_path)
    init(config)
    assert main(["ask", "test", "q", "--config", str(config)], fake('["items"]', "SELECT 1")) == 0
    captured = capsys.readouterr()
    assert "sqlwarden retry" not in captured.out
    assert f"set {KEY_ENV}" in captured.err
    assert main(["retry", "abc.def", "--config", str(config)]) == 2
    assert f"{KEY_ENV} is not set" in capsys.readouterr().err


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_retry_with_a_bad_token_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(KEY_ENV, "k" * 32)
    config = write_config(tmp_path)
    init(config)
    assert main(["retry", "abc.def", "--config", str(config)]) == 2
    assert "not recognised" in capsys.readouterr().err


# --- audit-setup (deploy/compose.yaml) ------------------------------------------------


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_audit_setup_uses_the_admin_dsn_and_the_configured_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.conftest import AUDIT_WRITER, audit_admin_dsn

    config = write_config(tmp_path)
    monkeypatch.delenv("SQLWARDEN_AUDIT_ADMIN_DSN", raising=False)
    assert main(["audit-setup", "--config", str(config)]) == 2
    assert "SQLWARDEN_AUDIT_ADMIN_DSN is not set" in capsys.readouterr().err
    monkeypatch.setenv("SQLWARDEN_AUDIT_ADMIN_DSN", audit_admin_dsn())
    assert main(["audit-setup", "--config", str(config)]) == 0
    assert f"{AUDIT_WRITER} may only INSERT" in capsys.readouterr().out


def with_reviewer(config: Path) -> Path:
    """A local reviewer model, configured and off by default."""
    text = config.read_text().replace(
        "chain:",
        "  - id: reviewer\n    provider: ollama\n    model: r\n    data_use: local\nchain:",
    )
    config.write_text(text + "review:\n  model: reviewer\n")
    return config


def by_model(replies: dict[str, list[str]]) -> Callable[[ModelConfig], Provider]:
    return lambda config: FakeProvider(list(replies.get(config.id, [])), model_id=config.id)


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_can_switch_the_reviewer_on(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = with_reviewer(write_config(tmp_path))
    init(config)
    replies = {"local": ['["items"]', "SELECT name FROM items"],
               "reviewer": ['{"verdict": "accept", "reason": "Every name."}']}  # fmt: skip
    argv = ["ask", "test", "names?", "--review", "--config", str(config)]
    assert main(argv, provider_factory=by_model(replies)) == 0
    assert "review: accepted (accept): Every name." in capsys.readouterr().out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_without_the_flag_keeps_the_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = with_reviewer(write_config(tmp_path))
    init(config)
    replies = {"local": ['["items"]', "SELECT name FROM items"]}  # the reviewer is never asked
    assert main(["ask", "test", "names?", "--config", str(config)], by_model(replies)) == 0
    assert "review:" not in capsys.readouterr().out


@pytest.mark.db
@pytest.mark.usefixtures("envs")
def test_ask_for_a_reviewer_that_is_not_configured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = write_config(tmp_path)
    init(config)
    argv = ["ask", "test", "names?", "--review", "--config", str(config)]
    assert main(argv, provider_factory=fake('["items"]', "SELECT 1")) == 2
    assert "no reviewer is configured" in capsys.readouterr().err
