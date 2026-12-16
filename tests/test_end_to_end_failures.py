"""S12 and S13 end to end: through the HTTP API and the command line, with the real agent,
safety pipeline, test database and audit log (plan M7).

- S12: the model cannot produce a valid query within the repair bound. The request ends
  with a failure and its reason; nothing else is run in its place.
- S13: a model or the database is down. The request falls back to the next allowed
  model; if none is left, or the database is down, a clear error, and nothing runs.

The model outage uses the real Ollama adapter pointed at a port where nothing listens,
so the failure is a real refused connection. The other models are scripted fakes
(design 10: fallback cases are deterministic).
"""

from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from sqlwarden.api import create_app
from sqlwarden.cli import main
from sqlwarden.config import ModelConfig, load_config
from sqlwarden.providers.base import Completion, Provider
from sqlwarden.providers.ollama import OllamaProvider
from tests.test_api import AUDIT_ENV, DSN_ENV, OWNER_ENV, SIGNER, write_config

pytestmark = pytest.mark.db

NOWHERE = "http://127.0.0.1:9"  # nothing listens on port 9 (discard)
DOWN_DSN = "postgresql://nobody:x@127.0.0.1:1/none"


class Scripted:
    """Links to `items`; answers every SQL prompt with the next of `sqls`, repeating the
    last. Counts its calls."""

    def __init__(self, model_id: str, *sqls: str) -> None:
        self._model_id = model_id
        self._sqls = list(sqls)
        self.calls = 0

    @property
    def model_id(self) -> str:
        return self._model_id

    def complete(self, prompt: str) -> Completion:
        self.calls += 1
        if "JSON array of the table names" in prompt:
            return Completion('["items"]', self._model_id, 1, 1, False)
        sql = self._sqls.pop(0) if len(self._sqls) > 1 else self._sqls[0]
        return Completion(f"```sql\n{sql}\n```", self._model_id, 1, 1, False)


class NeverValid(Scripted):
    """A different invalid query each time, so the agent never sees a repeat."""

    def complete(self, prompt: str) -> Completion:
        self._sqls = [f"SELECT missing_{self.calls} FROM items"]
        return super().complete(prompt)


@pytest.fixture
def config_path(
    tmp_path: Path,
    reader_dsn: str,
    owner_dsn: str,
    audit_dsn: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """The API tests' configuration: the chain [local, second], the usable source `test`
    and `broken`, which the safety check refuses and these tests do not use."""
    monkeypatch.setenv(DSN_ENV, reader_dsn)
    monkeypatch.setenv(OWNER_ENV, owner_dsn)
    monkeypatch.setenv(AUDIT_ENV, audit_dsn)
    path = write_config(tmp_path)
    assert main(["init", "test", "--config", str(path)]) == 0
    return path


def factory(**providers: Provider | str) -> Callable[[ModelConfig], Provider]:
    """A provider per model id; the string "down" means the real adapter, unreachable."""

    def make(config: ModelConfig) -> Provider:
        found = providers[config.id]
        if found == "down":
            return OllamaProvider(config.model_copy(update={"base_url": NOWHERE}))
        assert not isinstance(found, str)
        return found

    return make


def api(path: Path, make: Callable[[ModelConfig], Provider]) -> TestClient:
    return TestClient(create_app(load_config(path), make, signer=SIGNER))


def ask(client: TestClient) -> tuple[int, dict]:  # type: ignore[type-arg]
    response = client.post("/v1/ask", json={"source": "test", "question": "how many?"})
    return response.status_code, response.json()


# ---- S12: no valid query within the repair bound --------------------------------------


def test_s12_api_ends_with_the_failure_and_runs_nothing_else(config_path: Path) -> None:
    make = factory(local=NeverValid("local", ""), second=NeverValid("second", ""))
    status, body = ask(api(config_path, make))
    assert status == 200
    assert body["outcome"] == "failed"
    assert body["stop"]["reason"] in {"attempt_limit", "request_limit"}
    assert body["rows"] is None
    assert body["failure"]["kind"] == "database_error"
    tried = [a["sql"] for a in body["attempts"]] + [body["sql"]]
    assert all("missing_" in sql for sql in tried)  # only the model's own SQL ran


def test_s12_cli_exits_with_the_reason(
    config_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make = factory(local=NeverValid("local", ""), second=NeverValid("second", ""))
    assert main(["ask", "test", "how many?", "--config", str(config_path)], make) == 1
    out = capsys.readouterr().out
    assert "missing_" in out
    assert "stopped:" in out or "attempt" in out


# ---- S13: a model or the database is down --------------------------------------------


def test_s13_a_model_down_falls_back_to_the_next(config_path: Path) -> None:
    second = Scripted("second", "SELECT count(*) FROM items")
    status, body = ask(api(config_path, factory(local="down", second=second)))
    assert status == 200
    assert body["outcome"] == "rows"
    assert body["model"] == "second"
    assert body["rows"] == [[3]]
    assert any(m["model"] == "local" and m["reason"] == "unavailable" for m in body["route"])


def test_s13_every_model_down_is_an_error_and_nothing_runs(
    config_path: Path, audit_admin: psycopg.Connection
) -> None:
    status, body = ask(api(config_path, factory(local="down", second="down")))
    assert status == 503
    assert "no model left" in body["detail"]
    latest = audit_admin.execute(
        "SELECT request_id FROM audit_request WHERE entry_point = 'api'"
        " ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    assert latest is not None  # the request was logged before any model was tried
    ran = audit_admin.execute(
        "SELECT count(*) FROM audit_event WHERE request_id = %s AND stage = 'execute'", latest
    ).fetchone()
    assert ran == (0,)


def test_s13_database_down_is_an_error_before_any_model_call(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local, second = Scripted("local", "SELECT 1"), Scripted("second", "SELECT 1")
    client = api(config_path, factory(local=local, second=second))  # checked while up
    monkeypatch.setenv(DSN_ENV, DOWN_DSN)
    status, _ = ask(client)
    assert status == 503
    assert local.calls == second.calls == 0


def test_s13_cli_database_down_is_an_error_before_any_model_call(
    config_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    local, second = Scripted("local", "SELECT 1"), Scripted("second", "SELECT 1")
    monkeypatch.setenv(DSN_ENV, DOWN_DSN)
    argv = ["ask", "test", "how many?", "--config", str(config_path)]
    assert main(argv, factory(local=local, second=second)) == 2
    assert local.calls == second.calls == 0
    assert capsys.readouterr().err
