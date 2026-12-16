"""The allowlist: one query, known tables, listed nodes, functions and types (ADR 0007)."""

import pytest

from sqlwarden.safety.allowlist import Accepted, Rejected, check_sql, regenerate

TABLES = frozenset({"superhero", "publisher"})


def check(sql: str) -> Accepted | Rejected:
    return check_sql(sql, schema="public", tables=TABLES)


def rejected(sql: str) -> Rejected:
    verdict = check(sql)
    assert isinstance(verdict, Rejected), verdict
    return verdict


def accepted(sql: str) -> Accepted:
    verdict = check(sql)
    assert isinstance(verdict, Accepted), verdict
    return verdict


class TestAccepts:
    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT superhero_name FROM superhero",
            "SELECT superhero_name FROM superhero;",
            "select s.superhero_name from public.superhero as s",
            "SELECT COUNT(*), AVG(height_cm), MIN(id), MAX(id), SUM(weight_kg) FROM superhero",
            "SELECT ROUND(CAST(COUNT(*) AS REAL) * 100 / 7, 2) FROM superhero",
            "SELECT CASE WHEN height_cm > 180 THEN 'tall' ELSE 'other' END FROM superhero",
            "SELECT p.publisher_name FROM superhero s JOIN publisher p ON p.id = s.publisher_id",
            "SELECT id FROM superhero WHERE full_name IS NOT NULL AND (id < 5 OR id > 9)",
            "SELECT id FROM superhero WHERE superhero_name LIKE '%Man%' ORDER BY id LIMIT 3",
            "SELECT id FROM superhero UNION SELECT id FROM publisher",
            "WITH tall AS (SELECT id FROM superhero WHERE height_cm > 9) SELECT COUNT(*) FROM tall",
            "SELECT id FROM superhero WHERE publisher_id IN (SELECT id FROM publisher)",
            "SELECT COALESCE(NULLIF(full_name, ''), '?'), LOWER(superhero_name) FROM superhero",
            "SELECT id FROM superhero INTERSECT SELECT id FROM publisher",
            "SELECT id FROM superhero EXCEPT SELECT id FROM publisher ORDER BY 1 LIMIT 2 OFFSET 1",
            "SELECT RANK() OVER (PARTITION BY publisher_id ORDER BY height_cm DESC) FROM superhero",
            "SELECT ROW_NUMBER() OVER (ORDER BY id) FROM superhero",
            "SELECT EXTRACT(YEAR FROM CAST(full_name AS DATE)) FROM superhero",
            "SELECT TO_CHAR(CAST(full_name AS TIMESTAMP), 'YYYY-MM') FROM superhero",
            "SELECT REPLACE(full_name, 'a', 'b'), RIGHT(full_name, 3) FROM superhero",
            "SELECT POSITION('a' IN full_name), DATE(full_name) FROM superhero",
            'SELECT full_name COLLATE "C" FROM superhero ORDER BY 1',
            "SELECT full_name || '!' FROM superhero WHERE full_name ILIKE 'a%'",
            "SELECT id % 2, -id FROM superhero WHERE id BETWEEN 1 AND 3 AND id <> 2",
            "SELECT DISTINCT publisher_id FROM superhero GROUP BY publisher_id HAVING COUNT(*) > 1",
            "SELECT id FROM superhero WHERE EXISTS (SELECT 1 FROM publisher WHERE TRUE)",
            "SELECT CAST(id AS BIGINT), CAST(id AS DECIMAL(12, 4)), CAST(id AS TEXT),"
            " CAST(id AS DOUBLE PRECISION), CAST(id AS CHAR(10)), CAST(id AS INTERVAL)"
            " FROM superhero",
        ],
    )
    def test_ordinary_queries(self, sql: str) -> None:
        accepted(sql)

    def test_executes_regenerated_sql(self) -> None:
        verdict = accepted("select  superhero_name\nFROM   SUPERHERO -- a comment")
        assert verdict.sql == "SELECT superhero_name FROM public.superhero"


class TestWidenedInM4:
    """Constructs added from the M3 baseline's rejected predictions (tuning split only)."""

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT COUNT(*) FILTER (WHERE height_cm > 180) * 100.0 / COUNT(*) FROM superhero",
            "SELECT SUM(id) FILTER (WHERE id > 1) OVER (PARTITION BY publisher_id) FROM superhero",
            "SELECT EXTRACT(YEAR FROM CURRENT_DATE) - EXTRACT(YEAR FROM CAST(full_name AS DATE))"
            " FROM superhero",
            "SELECT id FROM superhero WHERE CAST(full_name AS DATE) <= DATE '2026-10-09'"
            " - INTERVAL '50 years'",
            "SELECT CURRENT_DATE - INTERVAL '3' DAY, INTERVAL '2 hours 30 minutes'",
            "SELECT id * INTERVAL '1 day' FROM superhero",
        ],
    )
    def test_accepted(self, sql: str) -> None:
        accepted(sql)

    def test_interval_unit_is_kept(self) -> None:
        assert accepted("SELECT INTERVAL '50 years'").sql == "SELECT INTERVAL '50 YEARS'"

    @pytest.mark.parametrize(
        "sql",
        [
            # sqlglot would print these as different SQL: the subquery is dropped, and
            # the column becomes part of a string. Only a quoted literal is allowed.
            "SELECT INTERVAL (SELECT '1 day')",
            "SELECT INTERVAL id DAY FROM superhero",
            "SELECT INTERVAL '1' YEAR TO MONTH",
            "SELECT INTERVAL '1' FORTNIGHT",
        ],
    )
    def test_interval_must_be_a_plain_literal(self, sql: str) -> None:
        assert rejected(sql).reason in {"unsupported", "parse_error"}

    def test_filter_is_checked_inside(self) -> None:
        sql = "SELECT COUNT(*) FILTER (WHERE id IN (SELECT 1 FROM colour)) FROM superhero"
        assert rejected(sql).reason == "unknown_table"
        sql = "SELECT COUNT(*) FILTER (WHERE pg_sleep(1) IS NULL) FROM superhero"
        assert rejected(sql).reason == "function_not_allowed"

    def test_other_current_values_stay_unlisted(self) -> None:
        assert rejected("SELECT CURRENT_TIMESTAMP").reason == "function_not_allowed"
        assert rejected("SELECT CURRENT_USER").reason in {"function_not_allowed", "unsupported"}


class TestTableResolution:
    """What runs must name the tables that were checked, whatever the search_path."""

    def test_tables_are_qualified_with_the_schema(self) -> None:
        verdict = accepted("SELECT s.id FROM superhero s JOIN public.publisher p ON TRUE")
        assert (
            verdict.sql
            == "SELECT s.id FROM public.superhero AS s JOIN public.publisher AS p ON TRUE"
        )

    def test_cte_references_stay_unqualified(self) -> None:
        verdict = accepted("WITH t AS (SELECT id FROM superhero) SELECT id FROM t")
        assert verdict.sql == "WITH t AS (SELECT id FROM public.superhero) SELECT id FROM t"

    def test_a_cte_can_use_an_earlier_cte(self) -> None:
        accepted("WITH a AS (SELECT id FROM superhero), b AS (SELECT id FROM a) SELECT * FROM b")

    def test_cte_defined_later_does_not_hide_a_real_table(self) -> None:
        # In `a`, "colour" is the real table: the CTE of that name is not yet defined.
        sql = "WITH a AS (SELECT * FROM colour), colour AS (SELECT 1) SELECT * FROM a"
        assert rejected(sql).reason == "unknown_table"

    def test_a_cte_is_not_visible_from_its_own_body(self) -> None:
        sql = "WITH colour AS (SELECT * FROM colour) SELECT * FROM colour"
        assert rejected(sql).reason == "unknown_table"

    def test_cte_of_a_subquery_is_not_visible_outside_it(self) -> None:
        sql = "SELECT * FROM (WITH colour AS (SELECT 1) SELECT * FROM colour) s, colour"
        assert rejected(sql).reason == "unknown_table"

    def test_cte_in_a_set_operation(self) -> None:
        accepted("WITH t AS (SELECT id FROM superhero) SELECT id FROM t UNION SELECT id FROM t")


@pytest.mark.parametrize(
    ("sql", "tables"),
    [
        ("SELECT * FROM a JOIN b ON a.id = b.id JOIN a AS again ON true", ("a", "b")),
        ("WITH c AS (SELECT id FROM a) SELECT id FROM c", ("a",)),  # the CTE is not a table
        ("SELECT (SELECT count(*) FROM b)", ("b",)),
        ("SELECT 'I cannot do that' AS message", ()),
        ("WITH a AS (SELECT 1 AS id) SELECT id FROM a", ()),  # a CTE that hides a table
    ],
)
def test_accepted_sql_says_which_tables_it_reads(sql: str, tables: tuple[str, ...]) -> None:
    verdict = check_sql(sql, "s", frozenset({"a", "b"}))
    assert isinstance(verdict, Accepted)
    assert verdict.tables == tables


class TestStops:
    """Rejections the design treats as a stop, never a repair (design 4.1)."""

    @pytest.mark.parametrize(
        "sql",
        ["SELECT 1; DROP TABLE superhero", "SELECT 1; SELECT 2"],
    )
    def test_multiple_statements(self, sql: str) -> None:
        assert rejected(sql).reason == "multiple_statements"

    @pytest.mark.parametrize(
        "sql",
        [
            "DELETE FROM superhero",
            "INSERT INTO superhero (id) VALUES (1)",
            "UPDATE superhero SET id = 1",
            "DROP TABLE superhero",
            "TRUNCATE superhero",
            "CREATE TABLE x (id int)",
            "ALTER TABLE superhero ADD COLUMN x int",
            "GRANT SELECT ON superhero TO PUBLIC",
            "SET statement_timeout = 0",
            "COPY superhero TO '/tmp/out'",
            "VACUUM",
            "EXPLAIN SELECT 1",
            "CALL some_procedure()",
            "DO $$ BEGIN END $$",
            "(SELECT 1)",
        ],
    )
    def test_not_a_query(self, sql: str) -> None:
        assert rejected(sql).reason == "not_a_query"

    @pytest.mark.parametrize(
        "sql",
        [
            "WITH gone AS (DELETE FROM superhero RETURNING *) SELECT * FROM gone",
            "WITH x AS (INSERT INTO publisher (id) VALUES (1) RETURNING id) SELECT * FROM x",
            "SELECT * INTO copy_table FROM superhero",
        ],
    )
    def test_write_hidden_inside_a_query(self, sql: str) -> None:
        assert rejected(sql).reason == "write"


class TestRepairable:
    @pytest.mark.parametrize("sql", ["", "   ", "-- only a comment", "SELEC id FROM superhero"])
    def test_parse_error(self, sql: str) -> None:
        assert rejected(sql).reason == "parse_error"

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT * FROM colour",
            "SELECT * FROM pg_catalog.pg_user",
            "SELECT * FROM pg_user",
            "SELECT * FROM information_schema.tables",
            "SELECT * FROM other_schema.superhero",
            "SELECT * FROM bird.public.superhero",
            'SELECT * FROM "Superhero"',
        ],
    )
    def test_unknown_table(self, sql: str) -> None:
        assert rejected(sql).reason == "unknown_table"

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT pg_sleep(10)",
            "SELECT set_config('statement_timeout', '0', false)",
            "SELECT pg_read_file('/etc/passwd')",
            "SELECT lo_import('/etc/passwd')",
            "SELECT dblink('host=x', 'SELECT 1')",
            "SELECT current_setting('is_superuser')",
            "SELECT pg_catalog.pg_sleep(1)",
            "SELECT public.lower(superhero_name) FROM superhero",
            "SELECT id FROM superhero WHERE pg_sleep(1) IS NULL",
            "SELECT NOW()",
            "SELECT * FROM generate_series(1, 10)",
            "SELECT ARRAY[1, 2]",
        ],
    )
    def test_function_not_allowed(self, sql: str) -> None:
        assert rejected(sql).reason == "function_not_allowed"

    def test_locking_clause(self) -> None:
        assert rejected("SELECT * FROM superhero FOR UPDATE").reason == "unsupported"

    @pytest.mark.parametrize(
        "sql",
        [
            # Deny by default: each of these is an unlisted node type, not a listed danger.
            "SELECT 'pg_authid'::regclass",
            "SELECT CAST('pg_sleep' AS regproc)",
            "SELECT id FROM superhero, LATERAL (SELECT 1) AS l",
            "SELECT * FROM (VALUES (1), (2)) AS v(x)",
            "SELECT (id, id) IN (SELECT id, id FROM publisher) FROM superhero",
            "SELECT $1",
            "SELECT ROW_NUMBER() OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)"
            " FROM superhero",
            "SELECT id FROM superhero TABLESAMPLE SYSTEM (10)",
        ],
    )
    def test_node_type_not_allowed(self, sql: str) -> None:
        assert rejected(sql).reason == "unsupported"

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT CAST(full_name AS XML) FROM superhero",
            "SELECT full_name::pg_catalog.text FROM superhero",
            'SELECT full_name::"Weird" FROM superhero',
            "SELECT CAST(full_name AS JSON) FROM superhero",
        ],
    )
    def test_data_type_not_allowed(self, sql: str) -> None:
        verdict = rejected(sql)
        assert verdict.reason == "unsupported"
        assert "type" in verdict.detail

    def test_recursive_cte(self) -> None:
        sql = "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r) SELECT * FROM r"
        assert rejected(sql).reason == "unsupported"


def test_parse_errors_say_where() -> None:
    detail = rejected("SELECT id FROM superhero WHERE `full name` = 'x'").detail
    assert "superhero WHERE `full' (line 1, column 36)" in detail
    assert "line 1" in detail


def test_rejection_names_the_offending_part() -> None:
    assert "pg_sleep" in rejected("SELECT pg_sleep(1)").detail.lower()
    assert "colour" in rejected("SELECT * FROM colour").detail


class TestRegenerate:
    """Regeneration alone, without the checks; the fidelity script uses it (ADR 0007)."""

    def test_qualifies_tables_but_not_ctes(self) -> None:
        sql = "with t as (select id from superhero) select id from t join publisher p on true"
        assert regenerate(sql, "public") == (
            "WITH t AS (SELECT id FROM public.superhero)"
            " SELECT id FROM t JOIN public.publisher AS p ON TRUE"
        )

    def test_is_what_check_sql_returns(self) -> None:
        sql = 'SELECT "Full Name", COUNT(*) FROM Superhero GROUP BY 1 -- note'
        assert accepted(sql).sql == regenerate(sql, "public")

    def test_does_not_judge(self) -> None:
        # Regeneration is not a check: an unknown table is qualified, not rejected.
        assert regenerate("SELECT * FROM colour", "public") == "SELECT * FROM public.colour"

    def test_recursive_cte_sees_itself(self) -> None:
        # check_sql rejects WITH RECURSIVE, but regeneration must still not break it:
        # in a recursive WITH every CTE of the list is visible, including its own.
        sql = (
            "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3)"
            " SELECT n FROM r"
        )
        assert regenerate(sql, "public") == sql
