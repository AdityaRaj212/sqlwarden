from datetime import date, datetime
from decimal import Decimal

from sqlwarden.evaluation.result_compare import equal_within, portable, strict_equal


class TestStrictEqual:
    """The official BIRD rule: set(predicted) == set(gold)."""

    def test_row_order_is_ignored(self) -> None:
        assert strict_equal([(1,), (2,)], [(2,), (1,)])

    def test_duplicate_rows_are_ignored(self) -> None:
        assert strict_equal([(1,), (1,), (2,)], [(1,), (2,)])

    def test_column_order_matters(self) -> None:
        assert not strict_equal([(1, "a")], [("a", 1)])

    def test_decimal_equals_int_of_same_value(self) -> None:
        # Question 383: PostgreSQL returns Decimal('4.0000'), the manifest expects 4.
        assert strict_equal([(Decimal("4.0000"),)], [(4,)])

    def test_decimal_and_float_must_match_exactly(self) -> None:
        assert not strict_equal([(Decimal("0.1"),)], [(0.1,)])

    def test_null_equals_null(self) -> None:
        assert strict_equal([(None, 1)], [(None, 1)])

    def test_bool_equals_int(self) -> None:
        # PostgreSQL returns booleans, SQLite returns 0 and 1; Python treats them as equal.
        assert strict_equal([(True,)], [(1,)])


class TestEqualWithin:
    """Numbers may differ by less than the tolerance; everything else must match."""

    def test_rounding_difference_within_tolerance(self) -> None:
        assert equal_within([(Decimal("33.3333"),)], [(33.333333333,)], 0.001)

    def test_difference_at_or_above_tolerance(self) -> None:
        assert not equal_within([(1.0,)], [(1.002,)], 0.001)

    def test_row_order_is_ignored(self) -> None:
        left = [(1, 2.0001), (3, 4.0)]
        right = [(3, 4.0), (1, 2.0)]
        assert equal_within(left, right, 0.001)

    def test_duplicates_are_ignored(self) -> None:
        assert equal_within([(1.0,), (1.0,)], [(1.0,)], 0.001)

    def test_different_row_counts(self) -> None:
        assert not equal_within([(1,), (2,)], [(1,)], 0.001)

    def test_strings_must_match_exactly(self) -> None:
        assert not equal_within([("Alice",)], [("alice",)], 0.001)

    def test_column_order_matters(self) -> None:
        assert not equal_within([(1, "a")], [("a", 1)], 0.001)

    def test_null_is_not_zero(self) -> None:
        assert not equal_within([(None,)], [(0,)], 0.001)

    def test_mixed_types_in_a_column_do_not_crash(self) -> None:
        left = [(None,), (1,), ("x",)]
        right = [("x",), (None,), (1.0,)]
        assert equal_within(left, right, 0.001)

    def test_strict_equality_implies_equal_within(self) -> None:
        rows = [(Decimal("4.0000"), "a", None)]
        assert strict_equal(rows, [(4, "a", None)])
        assert equal_within(rows, [(4, "a", None)], 0.001)


class TestPortable:
    """Dialect type differences made comparable; only for cross-dialect checks."""

    def test_date_becomes_iso_text(self) -> None:
        # PostgreSQL returns a date; SQLite has no date type and returns text.
        assert portable([(date(2013, 6, 7),)]) == [("2013-06-07",)]

    def test_numeric_text_becomes_a_number(self) -> None:
        # SQLite's strftime('%Y', ...) returns '1996'; PostgreSQL returns a number.
        assert portable([("1996", "-19809.53")]) == [(Decimal("1996"), Decimal("-19809.53"))]

    def test_other_text_is_unchanged(self) -> None:
        assert portable([("1996-01-01", "abc", "1e5", "")]) == [("1996-01-01", "abc", "1e5", "")]

    def test_datetime_is_unchanged(self) -> None:
        # datetime is a subclass of date; timestamps are not converted.
        moment = datetime(2014, 8, 27, 3, 21, 41)
        assert portable([(moment,)]) == [(moment,)]

    def test_other_values_are_unchanged(self) -> None:
        assert portable([(None, 1, 2.5, Decimal("3"))]) == [(None, 1, 2.5, Decimal("3"))]
