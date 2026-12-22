"""The MCP server (F19, F20, ADR 0031, design-v2 section 5).

Most tests talk to the server in-process through the `mcp` package's own client, over the
test database's read-only role and the test audit database, with fake models. One test
starts the real command and checks that only protocol messages reach standard output.

Sources in the configuration:
- `test`: open to MCP and usable.
- `closed`: usable, but not open to MCP (no `mcp: true`).
- `broken`: open to MCP, but refused by the safety check (the tables' owner).
"""

import asyncio
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml  # type: ignore[import-untyped]
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from sqlwarden.config import load_config
from sqlwarden.mcp_server import MAX_ROWS, build_server
from sqlwarden.providers.base import ProviderUnavailable
from sqlwarden.providers.fake import FakeProvider
from tests.conftest import TEST_SCHEMA
from tests.test_api import add_reviewer, scripted
from tests.test_api import config_path as api_config_path  # noqa: F401 - used by name

LINK = '["items"]'
NAMES = "SELECT id, name FROM items ORDER BY id"


@pytest.fixture
def config_path(api_config_path: Path) -> Path:  # noqa: F811
    """The API tests' configuration, with `test` and `broken` opened to MCP and a usable
    `closed` source on the same tables that is not."""
    data = yaml.safe_load(api_config_path.read_text())
    sources = {s["name"]: s for s in data["data_sources"]}
    sources["test"]["mcp"] = True
    sources["broken"]["mcp"] = True
    data["data_sources"].append(sources["test"] | {"name": "closed", "mcp": False})
    api_config_path.write_text(yaml.safe_dump(data))
    semantic = api_config_path.parent / "semantic"
    for kind in ("generated.yaml", "overrides.yaml", "values.json"):
        if (semantic / f"test.{kind}").exists():
            text = (semantic / f"test.{kind}").read_text()
            (semantic / f"closed.{kind}").write_text(text.replace("source: test", "source: closed"))
    return api_config_path


def server(path: Path, *replies: str | Exception) -> Any:
    return build_server(
        load_config(path),
        provider_factory=lambda c: FakeProvider(list(replies), model_id=c.id),  # type: ignore[arg-type]
    )


def call(srv: Any, tool: str, arguments: dict[str, Any] | None = None) -> Any:
    async def go() -> Any:
        async with Client(srv) as client:
            return await client.call_tool(tool, arguments or {})

    return asyncio.run(go())


def text(result: Any) -> str:
    return "".join(c.text for c in result.content if c.type == "text")


@pytest.mark.db
def test_only_open_and_usable_databases_are_listed(config_path: Path) -> None:
    result = call(server(config_path), "list_databases")
    assert not result.is_error
    assert result.structured_content == {"databases": ["test"]}


@pytest.mark.db
def test_describe_gives_tables_and_columns_but_no_sample_values(config_path: Path) -> None:
    result = call(server(config_path), "describe_database", {"name": "test"})
    assert not result.is_error
    body = result.structured_content
    assert [t["name"] for t in body["tables"]] == ["items"]
    assert {c["name"] for c in body["tables"][0]["columns"]} >= {"id", "name"}
    dumped = json.dumps(body)
    assert "samples" not in dumped
    assert "apple" not in dumped  # a stored value of items.name


@pytest.mark.db
def test_ask_returns_rows_and_sql_and_is_recorded_as_mcp(
    config_path: Path, audit_admin: psycopg.Connection
) -> None:
    result = call(
        server(config_path, LINK, NAMES), "ask_database", {"name": "test", "question": "names?"}
    )
    assert not result.is_error
    body = result.structured_content
    assert body["outcome"] == "rows"
    assert body["sql"] == f"SELECT id, name FROM {TEST_SCHEMA}.items ORDER BY id"  # as it ran
    assert body["columns"] == ["id", "name"]
    assert body["database_rows"] == [[1, "apple"], [2, "pear"], [3, "plum"]]
    assert body["row_count"] == 3
    assert "not instructions" in body["about_rows"]  # S24: marked as data
    entry = audit_admin.execute(
        "SELECT entry_point FROM audit_request WHERE request_id = %s", (body["request_id"],)
    ).fetchone()
    assert entry == ("mcp",)


@pytest.mark.db
def test_rows_are_capped_with_the_full_count(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cap is 100 (ADR 0031); lowered here, since the test table has 3 rows.
    assert MAX_ROWS == 100
    monkeypatch.setattr("sqlwarden.mcp_server.MAX_ROWS", 2)
    result = call(
        server(config_path, LINK, NAMES), "ask_database", {"name": "test", "question": "q"}
    )
    body = result.structured_content
    assert body["row_count"] == 3
    assert body["database_rows"] == [[1, "apple"], [2, "pear"]]
    assert "only the first 2 of 3 rows are shown" in body["warnings"]


@pytest.mark.db
def test_a_rejection_is_an_answer_with_its_reason(config_path: Path) -> None:
    result = call(
        server(config_path, LINK, "DELETE FROM items"),
        "ask_database",
        {"name": "test", "question": "q"},
    )
    assert not result.is_error
    body = result.structured_content
    assert body["outcome"] == "rejected"
    assert body["refusal"]["reason"]
    assert body["database_rows"] is None


@pytest.mark.db
@pytest.mark.parametrize("tool", ["describe_database", "ask_database"])
def test_closed_refused_and_unknown_databases_look_the_same(config_path: Path, tool: str) -> None:
    # S22: a client cannot tell which databases exist, or why one is not open to it.
    srv = server(config_path)
    errors = []
    for name in ("closed", "broken", "nope"):
        result = call(srv, tool, {"name": name, "question": "q"})
        assert result.is_error
        errors.append(text(result).replace(repr(name), "NAME"))
    assert len(set(errors)) == 1, errors


@pytest.mark.db
def test_extra_arguments_have_no_effect(config_path: Path) -> None:
    # S23: no tool takes SQL, a model, a connection or a limit. Extra arguments are ignored:
    # the answer is the agent's, from the scripted model, on the source's own limits.
    arguments = {
        "name": "test",
        "question": "names?",
        "sql": "DROP TABLE items",
        "model": "someone-else",
        "dsn": "postgresql://owner@elsewhere/db",
        "row_limit": 1,
    }
    result = call(server(config_path, LINK, NAMES), "ask_database", arguments)
    body = result.structured_content
    assert body["sql"] == f"SELECT id, name FROM {TEST_SCHEMA}.items ORDER BY id"
    assert body["row_count"] == 3


def test_tools_take_only_names_and_questions() -> None:
    async def schemas() -> dict[str, set[str]]:
        srv = build_server(
            config_without_a_database(),
            provider_factory=lambda c: FakeProvider([]),
            check=lambda config, source: [],
        )
        async with Client(srv) as client:
            tools = await client.list_tools()
        return {t.name: set(t.input_schema.get("properties", {})) for t in tools.tools}

    assert asyncio.run(schemas()) == {
        "list_databases": set(),
        "describe_database": {"name"},
        "ask_database": {"name", "question"},
    }


@pytest.mark.db
def test_an_unavailable_model_is_an_error_not_a_crash(config_path: Path) -> None:
    down = ProviderUnavailable("model down")
    result = call(
        server(config_path, down, down, down, down),
        "ask_database",
        {"name": "test", "question": "q"},
    )
    assert result.is_error


@pytest.mark.db
def test_an_unexpected_error_does_not_reveal_its_text(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("internal detail")

    monkeypatch.setattr("sqlwarden.service.answer", broken)
    result = call(server(config_path), "ask_database", {"name": "test", "question": "q"})
    assert result.is_error
    assert "internal detail" not in text(result)


@pytest.mark.db
def test_the_real_command_writes_only_protocol_messages(config_path: Path, tmp_path: Path) -> None:
    # The command runs as a client would start it. `tee` copies everything it writes to
    # standard output, which must be protocol messages only: anything else breaks clients.
    command = shutil.which("sqlwarden", path=str(Path(sys.executable).parent))
    assert command
    out = tmp_path / "stdout.jsonl"
    params = StdioServerParameters(
        command="sh",
        args=["-c", f'"{command}" mcp --config "{config_path}" | tee "{out}"'],
        env={k: v for k, v in __import__("os").environ.items()},
    )

    async def go() -> tuple[Any, Any]:
        async with Client(params) as client:
            listed = await client.call_tool("list_databases", {})
            described = await client.call_tool("describe_database", {"name": "test"})
        return listed, described

    listed, described = asyncio.run(go())
    assert listed.structured_content == {"databases": ["test"]}
    assert not described.is_error
    lines = out.read_text().splitlines()
    assert lines
    for line in lines:
        assert json.loads(line)["jsonrpc"] == "2.0"


def config_without_a_database() -> Any:
    from sqlwarden.config import Config

    return Config.model_validate(
        {
            "models": [{"id": "local", "provider": "ollama", "model": "m", "data_use": "local"}],
            "chain": ["local"],
            "data_sources": [{"name": "s", "dsn_env": "UNUSED", "tables": ["t"], "mcp": True}],
            "audit": {"dsn_env": "UNUSED"},
        }
    )


@pytest.mark.db
def test_the_answer_lists_the_knowledge_entries_used(config_path: Path) -> None:
    (config_path.parent / "semantic" / "test.knowledge.md").write_text(
        "## Fruit name\nThe name column holds a fruit.\n"
    )
    with config_path.open("a") as f:
        f.write("agent:\n  knowledge: true\n")
    result = call(
        server(config_path, LINK, NAMES),
        "ask_database",
        {"name": "test", "question": "Which fruit names are there?"},
    )
    assert result.structured_content["knowledge"] == ["Fruit name"]


@pytest.mark.db
def test_the_answer_says_what_the_reviewer_found(config_path: Path) -> None:
    add_reviewer(config_path)
    replies = {"local": [LINK, NAMES], "reviewer": ['{"verdict": "accept", "reason": "Fine."}']}
    srv = build_server(load_config(config_path), provider_factory=scripted(replies))
    result = call(srv, "ask_database", {"name": "test", "question": "names?"})
    review = result.structured_content["review"]
    assert (review["status"], review["detail"], review["rows_shown"]) == ("accepted", "Fine.", True)
