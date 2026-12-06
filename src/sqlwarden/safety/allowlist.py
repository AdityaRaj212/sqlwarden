"""Allowlist for model SQL on the sqlglot syntax tree (design 3.2, layer B; ADR 0007).

This is the M1 subset. It is deny by default where M1 needs it:
- exactly one statement, and its root is a query (SELECT or a set operation);
- the whole tree is walked, so a write hidden in a CTE or `SELECT ... INTO` is found;
- every table is a configured table of the data source, or a CTE visible at that point;
- every function is on a short list.

M2 completes it: an allowed list of node types and calibration against the gold SQL of
the tuning split. Until then, node types other than the ones checked here pass, which is
why the database layers behind it matter.

What runs is the SQL regenerated from the checked tree, not the model's string, so the
database executes what this module understood (S11). Every checked table is qualified
with the data source's schema in that SQL, so the session's search_path cannot make a
name mean a different table from the one checked.
"""

from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

DIALECT = "postgres"

type Reason = Literal[
    "parse_error",
    "multiple_statements",
    "not_a_query",
    "write",
    "unknown_table",
    "function_not_allowed",
    "unsupported",
]

# sqlglot class names. Small on purpose; M2 widens it from calibration on the tuning split.
ALLOWED_FUNCTIONS = frozenset(
    {
        "Count", "Sum", "Avg", "Min", "Max",
        "Round", "Abs",
        "Coalesce", "Nullif",
        "Lower", "Upper", "Length", "Substring", "Trim",
        "Cast", "Case", "If", "Extract", "Exists",
    }
)  # fmt: skip

# Nodes that write, change schema or create objects, wherever they appear in the tree.
WRITE_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Copy,
    exp.Into,
    exp.Command,
    exp.Set,
    exp.Grant,
    exp.Revoke,
)


@dataclass(frozen=True)
class Accepted:
    sql: str  # regenerated from the checked tree; this is what runs


@dataclass(frozen=True)
class Rejected:
    reason: Reason
    detail: str


def check_sql(sql: str, schema: str, tables: frozenset[str]) -> Accepted | Rejected:
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except (ParseError, TokenError) as exc:
        return Rejected("parse_error", str(exc).splitlines()[0][:200])
    if not statements:
        return Rejected("parse_error", "no SQL statement found")
    if len(statements) > 1:
        return Rejected(
            "multiple_statements", f"{len(statements)} statements; exactly one is allowed"
        )

    # Unquoted identifiers fold to lower case, as PostgreSQL folds them.
    tree = normalize_identifiers(statements[0], dialect=DIALECT)
    if not isinstance(tree, exp.Select | exp.SetOperation):
        return Rejected("not_a_query", f"{type(tree).__name__} statement; only queries are allowed")

    for node in tree.walk():
        if isinstance(node, WRITE_NODES):
            return Rejected("write", f"{type(node).__name__} inside the query")
        if isinstance(node, exp.Lock):
            return Rejected("unsupported", "locking clauses (FOR UPDATE and similar)")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            return Rejected("unsupported", "WITH RECURSIVE")
        if (
            isinstance(node, exp.Func)
            and not isinstance(node, exp.Connector)
            and (problem := _function_problem(node))
        ):
            return Rejected("function_not_allowed", problem)

    for table in list(tree.find_all(exp.Table)):
        if not table.db and not table.catalog and table.name in _visible_ctes(table):
            continue
        if problem := _table_problem(table, schema, tables):
            return Rejected("unknown_table", problem)
        table.set("db", exp.to_identifier(schema))

    # Comments are dropped: they cannot run, and nothing unchecked should reach the database.
    return Accepted(tree.sql(dialect=DIALECT, comments=False))


def _function_problem(node: exp.Func) -> str | None:
    if isinstance(node.parent, exp.Dot):
        return f"schema-qualified function {node.parent.sql(dialect=DIALECT)}"
    if isinstance(node, exp.Anonymous):
        return f"function {node.name}"
    if type(node).__name__ not in ALLOWED_FUNCTIONS:
        return f"function {node.sql_name()}"
    return None


def _visible_ctes(node: exp.Expression) -> set[str]:
    """CTE names a table reference can mean, following PostgreSQL's scoping.

    Walking up from the reference: a WITH list makes its CTEs visible to the query it
    belongs to, and each CTE sees only the CTEs defined before it (no RECURSIVE, which
    is rejected). Anything else with the same name is a real table.
    """
    visible: set[str] = set()
    child: object = node  # compared by identity only
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.With) and isinstance(child, exp.CTE):
            for cte in parent.expressions:
                if cte is child:
                    break
                visible.add(cte.alias_or_name)
        elif not isinstance(parent, exp.With) and child is not parent.args.get("with_"):
            with_ = parent.args.get("with_")
            if isinstance(with_, exp.With):
                visible.update(cte.alias_or_name for cte in with_.expressions)
        child, parent = parent, parent.parent
    return visible


def _table_problem(table: exp.Table, schema: str, tables: frozenset[str]) -> str | None:
    name, db, catalog = table.name, table.db, table.catalog
    if not name:
        return f"table function {table.sql(dialect=DIALECT)}"
    if catalog:
        return f"table {table.sql(dialect=DIALECT)}: database-qualified names are not allowed"
    if db and db != schema:
        return f"table {db}.{name} is outside schema {schema}"
    if name not in tables:
        return f"table {name} is not part of this data source"
    return None
