"""Allowlist for model SQL on the sqlglot syntax tree (design 3.2, layer B; ADR 0007).

Deny by default. A query passes only if:
- the text is exactly one statement, and its root is a query (SELECT or a set operation);
- no node anywhere in the tree writes, locks or recurses (a write can hide in a CTE);
- every node type, function and data type is on a list below;
- every table is a configured table of the data source, or a CTE visible at that point.

The lists were calibrated on the gold SQL of the tuning split only (M2,
scripts/allowlist_calibrate.py): they hold what those queries need, plus the set
operations the design names and the plain scalar data types. Anything else, including
constructs nobody thought of, is rejected. For example `'pg_authid'::regclass` parses to
an ObjectIdentifier node, which no list names.

Widened in M4 from the M3 baseline's rejected predictions, again on the tuning split
only (docs/verification.md, "Widening the allowlist"): aggregate FILTER clauses,
CURRENT_DATE, and INTERVAL literals. An INTERVAL must be a quoted literal with at most
one plain unit, because sqlglot prints other forms as different SQL: it drops a
subquery after INTERVAL, and turns `INTERVAL col DAY` into the string 'col DAY'.

What runs is the SQL regenerated from the checked tree, not the model's string, so the
database executes what this module understood (S11). Every table is qualified with the
data source's schema in that SQL, so the session's search_path cannot make a name mean a
different table from the one checked. `regenerate` does that step alone; the fidelity
script uses it to show regeneration does not change results.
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

# Node types other than functions (sqlglot class names). And/Or are functions in sqlglot
# (exp.Connector) but are listed here, as operators.
ALLOWED_NODES = frozenset(
    {
        # query structure
        "Select", "Union", "Intersect", "Except", "With", "CTE", "Subquery",
        "From", "Join", "Where", "Group", "Having", "Order", "Ordered",
        "Limit", "Offset", "Distinct", "Window", "Filter",
        # names and values
        "Alias", "TableAlias", "Table", "Column", "Identifier", "Star",
        "Paren", "Literal", "Null", "Boolean", "DataType", "DataTypeParam", "Var",
        "Interval",
        # operators
        "Add", "Sub", "Mul", "Div", "Mod", "Neg", "DPipe",
        "EQ", "NEQ", "GT", "GTE", "LT", "LTE",
        "And", "Or", "Not", "Is", "In", "Between", "Like", "ILike",
    }
)  # fmt: skip

# Functions (sqlglot class names; unknown functions parse as Anonymous and are rejected).
ALLOWED_FUNCTIONS = frozenset(
    {
        "Count", "Sum", "Avg", "Min", "Max",
        "Round", "Abs",
        "Coalesce", "Nullif",
        "Lower", "Upper", "Length", "Substring", "Trim", "Replace", "Right", "StrPosition",
        "Cast", "Case", "If", "Extract", "Exists", "Collate",
        "Date", "TimeToStr", "CurrentDate",
        "Rank", "RowNumber",
    }
)  # fmt: skip

# Plain scalar types only. Special types are how a cast becomes a lookup: regclass and
# friends resolve names in the catalog, and user-defined types run their own input code.
ALLOWED_TYPES = frozenset(
    {
        exp.DataType.Type.SMALLINT, exp.DataType.Type.INT, exp.DataType.Type.BIGINT,
        exp.DataType.Type.DECIMAL, exp.DataType.Type.FLOAT, exp.DataType.Type.DOUBLE,
        exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR, exp.DataType.Type.CHAR,
        exp.DataType.Type.DATE, exp.DataType.Type.TIME, exp.DataType.Type.TIMESTAMP,
        exp.DataType.Type.TIMESTAMPTZ, exp.DataType.Type.INTERVAL,
        exp.DataType.Type.BOOLEAN,
    }
)  # fmt: skip

# Units an INTERVAL literal may name after its string, as in INTERVAL '3' DAY.
INTERVAL_UNITS = frozenset(
    {
        "YEAR", "YEARS", "MONTH", "MONTHS", "WEEK", "WEEKS", "DAY", "DAYS",
        "HOUR", "HOURS", "MINUTE", "MINUTES", "SECOND", "SECONDS",
    }
)  # fmt: skip

# Nodes that write, change schema or create objects, wherever they appear in the tree.
# Most are also unlisted node types; naming them gives the clearer reason.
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
    tables: tuple[str, ...] = ()  # the real tables it reads, sorted; empty for SELECT 'text'


@dataclass(frozen=True)
class Rejected:
    reason: Reason
    detail: str


def check_sql(sql: str, schema: str, tables: frozenset[str]) -> Accepted | Rejected:
    tree = _parse(sql)
    if isinstance(tree, Rejected):
        return tree
    if not isinstance(tree, exp.Select | exp.SetOperation):
        return Rejected("not_a_query", f"{type(tree).__name__} statement; only queries are allowed")

    for node in tree.walk():
        if problem := _node_problem(node):
            return problem

    read: set[str] = set()
    for table in tree.find_all(exp.Table):
        if _is_cte_reference(table):
            continue
        if detail := _table_problem(table, schema, tables):
            return Rejected("unknown_table", detail)
        read.add(table.name)

    return Accepted(_qualify_and_print(tree, schema), tuple(sorted(read)))


def regenerate(sql: str, schema: str) -> str:
    """The SQL check_sql would run for `sql`, without judging it (for the fidelity check)."""
    tree = _parse(sql)
    if isinstance(tree, Rejected):
        raise ValueError(f"{tree.reason}: {tree.detail}")
    return _qualify_and_print(tree, schema)


def _parse(sql: str) -> exp.Expr | Rejected:
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except ParseError as exc:
        return Rejected("parse_error", _parse_error_detail(exc))
    except TokenError as exc:
        return Rejected("parse_error", str(exc).splitlines()[0][:200])
    if not statements:
        return Rejected("parse_error", "no SQL statement found")
    if len(statements) > 1:
        return Rejected(
            "multiple_statements", f"{len(statements)} statements; exactly one is allowed"
        )
    # Unquoted identifiers fold to lower case, as PostgreSQL folds them.
    return normalize_identifiers(statements[0], dialect=DIALECT)


def _parse_error_detail(exc: ParseError) -> str:
    """sqlglot's message with where it stopped, so a repair prompt can point at it."""
    if not exc.errors:
        return str(exc).splitlines()[0][:200]
    e = exc.errors[0]
    near = (str(e.get("start_context") or "")[-30:] + str(e.get("highlight") or "")).strip()
    where = f"line {e.get('line')}, column {e.get('col')}"
    return f"{e.get('description')} near '{near}' ({where})"[:200]


def _qualify_and_print(tree: exp.Expr, schema: str) -> str:
    tree = tree.copy()
    for table in tree.find_all(exp.Table):
        if table.name and not _is_cte_reference(table):
            table.set("db", exp.to_identifier(schema))
    # Comments are dropped: they cannot run, and nothing unchecked should reach the database.
    return tree.sql(dialect=DIALECT, comments=False)


def _node_problem(node: exp.Expr) -> Rejected | None:
    name = type(node).__name__
    if isinstance(node, WRITE_NODES):
        return Rejected("write", f"{name} inside the query")
    if isinstance(node, exp.Lock):
        return Rejected("unsupported", "locking clauses (FOR UPDATE and similar)")
    if isinstance(node, exp.With) and node.args.get("recursive"):
        return Rejected("unsupported", "WITH RECURSIVE")
    if isinstance(node, exp.Dot) and isinstance(node.expression, exp.Func):
        return Rejected("function_not_allowed", f"schema-qualified function {_snippet(node)}")
    if isinstance(node, exp.Func) and not isinstance(node, exp.Connector):
        if problem := _function_problem(node):
            return Rejected("function_not_allowed", problem)
        return None
    if name not in ALLOWED_NODES:
        return Rejected("unsupported", f"{name} ({_snippet(node)})")
    if isinstance(node, exp.DataType) and node.this not in ALLOWED_TYPES:
        return Rejected("unsupported", f"data type {_snippet(node)}")
    if isinstance(node, exp.Interval) and (problem := _interval_problem(node)):
        return Rejected("unsupported", problem)
    # A bare keyword is only expected as the field of EXTRACT (YEAR, MONTH, ...) or the
    # unit of an INTERVAL literal, which _interval_problem checks.
    if isinstance(node, exp.Var) and not isinstance(node.parent, exp.Extract | exp.Interval):
        return Rejected("unsupported", f"keyword {node.name} outside EXTRACT")
    return None


def _interval_problem(node: exp.Interval) -> str | None:
    value, unit = node.this, node.args.get("unit")
    if not (isinstance(value, exp.Literal) and value.is_string):
        return f"INTERVAL needs a quoted literal ({_snippet(node)})"
    if unit is not None and not (isinstance(unit, exp.Var) and unit.name.upper() in INTERVAL_UNITS):
        return f"INTERVAL unit ({_snippet(node)})"
    return None


def _function_problem(node: exp.Func) -> str | None:
    if isinstance(node, exp.Anonymous):
        return f"function {node.name}"
    if type(node).__name__ not in ALLOWED_FUNCTIONS:
        return f"function {node.sql_name()}"
    return None


def _is_cte_reference(table: exp.Table) -> bool:
    return not table.db and not table.catalog and table.name in _visible_ctes(table)


def _visible_ctes(node: exp.Expr) -> set[str]:
    """CTE names a table reference can mean, following PostgreSQL's scoping.

    Walking up from the reference: a WITH list makes its CTEs visible to the query it
    belongs to, and each CTE sees only the CTEs defined before it. In a WITH RECURSIVE
    list every CTE sees all of them, itself included; check_sql rejects RECURSIVE, but
    `regenerate` must still handle it. Anything else with the same name is a real table.
    """
    visible: set[str] = set()
    child: object = node  # compared by identity only
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.With) and parent.args.get("recursive"):
            visible.update(cte.alias_or_name for cte in parent.expressions)
        elif isinstance(parent, exp.With) and isinstance(child, exp.CTE):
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


def _snippet(node: exp.Expr) -> str:
    return node.sql(dialect=DIALECT)[:80]
