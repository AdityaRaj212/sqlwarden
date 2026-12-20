"""The connection boundary, checked on the source code (M4 acceptance criterion).

"No code path reaches the data source except through run_query." Concretely:
- only the executor opens data-source connections (the audit log opens its own, to a
  different database) and only the executor runs statements on them;
- the executor's run_query is called only by the safety pipeline and by two trusted
  callers with fixed SQL: catalog reads and the evaluation's gold SQL;
- the safety pipeline is entered only through the run_query tool;
- the agent, linker and context boundary hold no connection and import neither psycopg
  nor the executor.

The checks read the syntax tree of every module, so a new path cannot appear without
this test naming it. They cover the library (src/sqlwarden); setup scripts, which run
with administrator credentials, are outside it (design 2, "Setup scripts").
"""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "sqlwarden"


def modules() -> dict[str, ast.Module]:
    return {
        str(path.relative_to(PACKAGE)): ast.parse(path.read_text())
        for path in sorted(PACKAGE.rglob("*.py"))
    }


def calls(tree: ast.Module) -> set[str]:
    """Names of called functions and methods: `connect`, `psycopg.connect`, `.execute`."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                found.add(func.id)
            elif isinstance(func, ast.Attribute):
                owner = func.value.id if isinstance(func.value, ast.Name) else ""
                found.add(f"{owner}.{func.attr}" if owner == "psycopg" else f".{func.attr}")
    return found


def imports(tree: ast.Module) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found |= {f"{node.module}.{a.name}" for a in node.names}
    return found


def where(predicate: object) -> set[str]:
    return {name for name, tree in modules().items() if predicate(tree)}  # type: ignore[operator]


def test_only_the_executor_and_the_audit_log_open_connections() -> None:
    assert where(lambda t: "psycopg.connect" in calls(t)) == {"executor.py", "audit/__init__.py"}


def test_only_the_executor_and_the_audit_log_run_statements() -> None:
    # psycopg's COPY needs a cursor first, so `.cursor` covers it; `.copy` alone would
    # also match sqlglot's tree.copy().
    statement_methods = {".execute", ".executemany", ".cursor", ".pipeline", ".stream"}
    assert where(lambda t: calls(t) & statement_methods) == {"executor.py", "audit/__init__.py"}


def test_run_query_has_four_callers() -> None:
    assert where(lambda t: "sqlwarden.executor.run_query" in imports(t)) == {
        "safety/pipeline.py",  # model SQL, after the allowlist
        "catalog.py",  # fixed catalog and sample SQL, names quoted by psycopg
        "evaluation/scorer.py",  # the dataset's gold SQL, trusted (M3)
        "doctor.py",  # fixed catalog SQL of the safety check, values quoted by psycopg
    }


def test_the_pipeline_is_entered_only_through_the_tool() -> None:
    assert where(lambda t: "sqlwarden.safety.pipeline.run_checked" in imports(t)) == {"tool.py"}


def test_data_source_connections_are_opened_by_the_tool_and_setup_code() -> None:
    assert where(lambda t: "sqlwarden.executor.connect" in imports(t)) == {
        "tool.py",  # one connection per request, hidden inside the tool
        "cli.py",  # `sqlwarden init` and the semantic check at start
        "doctor.py",  # the safety check, as the source's own role (M6)
        "service.py",  # the semantic check at each request, as `ask` does (M6; api.py until M9)
    }


@pytest.mark.parametrize(
    "module", ["agent.py", "linker.py", "context.py", "answer.py", "matching.py"]
)
def test_the_agent_side_has_no_database_access(module: str) -> None:
    found = imports(modules()[module])
    assert not {i for i in found if i == "psycopg" or i.startswith("psycopg.")}
    assert not {i for i in found if i.startswith("sqlwarden.executor.") and i[19:] in {
        "connect", "run_query", "estimate_cost"
    }}  # fmt: skip
    assert "sqlwarden.safety.pipeline.run_checked" not in found


def test_the_mcp_server_has_no_database_access_and_no_agent() -> None:
    # ADR 0031: a thin layer over sqlwarden.service, like the API; it never sees a connection.
    found = imports(modules()["mcp_server.py"])
    assert not {i for i in found if i == "psycopg" or i.startswith("psycopg.")}
    assert not {i for i in found if i.startswith("sqlwarden.executor.") and i[19:] in {
        "connect", "run_query", "estimate_cost"
    }}  # fmt: skip
    assert not {i for i in found if i.startswith(("sqlwarden.agent.", "sqlwarden.tool."))}
