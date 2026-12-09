"""Rule-based failure categories (F13, design 9). No model judges anything here.

One category per finished question, from its record alone:

| Category                  | Rule                                                        |
|---------------------------|-------------------------------------------------------------|
| correct                   | the scorer said so                                          |
| rejected:<reason>         | the allowlist rejected the final attempt                     |
| limit:<kind>              | stopped by the cost limit, the timeout, the size cap, or     |
|                           | truncated at the row limit                                  |
| database:<kind>           | PostgreSQL error, grouped by SQLSTATE (undefined_column...) |
| wrong_tables              | rows differ and the query reads other tables than gold      |
| wrong_columns             | the number of columns differs                               |
| wrong_rows                | same tables, same number of columns, different rows         |
| model_error, context_too_large, gold_failed: as the outcome says        |

"Other tables than gold" compares table names in the two queries (case-folded as
PostgreSQL folds them, CTE names left out). Reading other tables is a strong sign of a
linking or schema-understanding mistake; the same tables with different rows points to
filters, joins or aggregation. Both are signs, not proof: two different queries can
return the same answer, and this only runs when they did not.
"""

from collections.abc import Mapping
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

# SQLSTATE codes seen in practice, by name (PostgreSQL documentation, Appendix A).
SQLSTATES = {
    "42703": "undefined_column",
    "42P01": "undefined_table",
    "42883": "undefined_function",
    "42702": "ambiguous_column",
    "42803": "grouping_error",
    "42804": "type_mismatch",
    "42846": "type_mismatch",
    "22P02": "invalid_value",
    "22007": "invalid_value",
    "22008": "invalid_value",
    "22012": "division_by_zero",
    "42601": "syntax_error",
    "42725": "ambiguous_function",
    "21000": "more_than_one_row",
}

LIMITS = {"cost_limit", "timeout", "result_too_large", "truncated"}


def category(record: Mapping[str, Any]) -> str:
    outcome = str(record["outcome"])
    if outcome == "rejected":
        return f"rejected:{record.get('rejection_reason')}"
    if outcome in LIMITS:
        return f"limit:{outcome}"
    if outcome == "database_error":
        return f"database:{SQLSTATES.get(record.get('failure_sqlstate') or '', 'other')}"
    if outcome in {"wrong_rows", "wrong_columns"}:
        gold = tables_in(record.get("gold_sql"))
        predicted = tables_in(record.get("sql_executed"))
        if gold is not None and predicted is not None and gold != predicted:
            return "wrong_tables"
    return outcome


def gold_tables_covered(record: Mapping[str, Any]) -> bool | None:
    """Did linking show every table the gold query reads? None: no linking, or unknown."""
    linked = record.get("linked_tables")
    gold = tables_in(record.get("gold_sql"))
    if linked is None or gold is None:
        return None
    # Linked names are the catalog's own; tables_in resolves case the same way.
    return gold <= set(linked)


def tables_in(sql: str | None) -> frozenset[str] | None:
    """Table names a query reads, as PostgreSQL resolves their case; None if unparsable."""
    if not sql:
        return None
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError, TokenError:
        return None
    if not isinstance(tree, exp.Query):  # sqlglot reads some broken text as other nodes
        return None
    tree = normalize_identifiers(tree, dialect="postgres")
    ctes = {cte.alias_or_name for cte in tree.find_all(exp.CTE)}
    return frozenset(
        t.name for t in tree.find_all(exp.Table) if t.name and not (t.name in ctes and not t.db)
    )
