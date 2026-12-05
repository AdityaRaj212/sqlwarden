"""Comparing query results the way BIRD does.

- `strict_equal` is the official execution-accuracy rule: `set(a) == set(b)`. Row order
  and duplicate rows are ignored, column order is not, and values compare with Python's
  `==`, so `Decimal("4.0000")` equals `4`.
- `equal_within` is the same, except that numbers may differ by less than an absolute
  tolerance. It is for comparing gold answers across SQL dialects, where PostgreSQL
  `numeric` and SQLite floating point round differently, as the dataset maintainers did.
  It is not a scoring rule.
- `portable` converts values whose Python type depends on the dialect (dates, numbers
  returned as text), also for cross-dialect checks only.
"""

import re
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

type Row = tuple[Any, ...]

_NUMERIC_TEXT = re.compile(r"-?\d+(\.\d+)?")


def strict_equal(a: Iterable[Row], b: Iterable[Row]) -> bool:
    return set(a) == set(b)


def _is_number(value: object) -> bool:
    # bool is a subclass of int, so True and 1 are both numbers, as they are for ==.
    return isinstance(value, int | float | Decimal)


def _sort_key(row: Row) -> tuple[tuple[int, float, str], ...]:
    """A total order over rows of mixed types: nulls, then numbers, then the rest."""
    key = []
    for value in row:
        if value is None:
            key.append((0, 0.0, ""))
        elif _is_number(value):
            key.append((1, float(value), ""))
        else:
            key.append((2, 0.0, f"{type(value).__name__}:{value}"))
    return tuple(key)


def _values_close(x: object, y: object, tolerance: float) -> bool:
    if _is_number(x) and _is_number(y):
        return abs(float(x) - float(y)) < tolerance  # type: ignore[arg-type]
    return x == y


def equal_within(a: Iterable[Row], b: Iterable[Row], tolerance: float) -> bool:
    """Set equality, with numbers allowed to differ by less than `tolerance`.

    Distinct rows on each side are sorted and paired in order. Two rows whose sort
    columns differ by less than the tolerance could pair the wrong way round; that can
    only report a false difference, never a false match.
    """
    left = sorted(set(a), key=_sort_key)
    right = sorted(set(b), key=_sort_key)
    if len(left) != len(right):
        return False
    return all(
        len(x) == len(y) and all(_values_close(u, v, tolerance) for u, v in zip(x, y, strict=True))
        for x, y in zip(left, right, strict=True)
    )


def _portable_value(value: object) -> object:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and _NUMERIC_TEXT.fullmatch(value):
        return Decimal(value)
    return value


def portable(rows: Iterable[Row]) -> list[Row]:
    """Rows with dialect-dependent types made comparable.

    A date becomes ISO text, as SQLite stores it; text that is a plain decimal number
    becomes a Decimal. Timestamps are left alone.
    """
    return [tuple(_portable_value(v) for v in row) for row in rows]
