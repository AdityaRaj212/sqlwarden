# 0002. Python runtime, libraries and tooling

- Status: Approved
- Date: 2026-12-04

## Context

The project needs a language version, a small set of libraries and a way to manage, check and test code (requirements open question 12). Conventions require approval before anything is added.

## Options considered

1. **uv, ruff, mypy, pytest.** uv handles environments and a lock file; ruff lints and formats. Few tools, fast.
2. **pip and venv with separate linter and formatter.** Most familiar, but locking needs extra tooling.
3. **Poetry.** Mature, but another resolver and workflow with no advantage needed here.

## Decision

Option 1, on **Python 3.14**.

| Purpose | Choice |
|---------|--------|
| API | FastAPI with Uvicorn |
| SQL parsing | sqlglot |
| PostgreSQL driver | psycopg 3 |
| Validation and settings | Pydantic |
| YAML | PyYAML, using safe loading only |
| Gemini | Google Gen AI SDK |
| OpenAI-compatible endpoints | httpx |
| Command line | `argparse` from the standard library |
| Tests, lint, types | pytest, ruff, mypy |
| Local services | Docker Compose |

Accepting this ADR approves the list. Each package is still added only in the milestone that first needs it (see `docs/plan.md`), with its version pinned in the lock file.

## Consequences

- A reproducible environment from one lock file.
- Library support for Python 3.14 must be confirmed in milestone M0. If something essential lacks it, a new ADR changes the version.
- Tests use a PostgreSQL container from Docker Compose, so no extra test-container library is needed.
- Anything not in the table needs a new approval.
