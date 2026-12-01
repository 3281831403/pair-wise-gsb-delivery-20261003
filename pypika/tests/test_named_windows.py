import sqlite3
import unittest
from contextlib import closing

from pypika import MSSQLQuery, Order, PostgreSQLQuery, Query, Table, Window, WindowException
from pypika import analytics as an
from pypika.dialects import SnowflakeQuery


class NamedWindowTests(unittest.TestCase):
    def setUp(self):
        self.report = Table("report")
        self.window = Window("w").partition_by(self.report.team).orderby(self.report.ts)

    def _base_query(self):
        return (
            Query.from_(self.report)
            .select(
                self.report.team,
                self.report.ts,
                an.Sum(self.report.amount).over(self.window).as_("total"),
                an.Count(self.report.amount).over(self.window).as_("cnt"),
                an.Sum(self.report.amount).over(self.report.team).as_("team_total"),
            )
            .window(self.window)
        )

    def test_named_window_is_shared_and_can_be_mixed_with_inline_over(self):
        sql = str(self._base_query())

        self.assertEqual(
            'SELECT "team","ts",'
            'SUM("amount") OVER "w" "total",'
            'COUNT("amount") OVER "w" "cnt",'
            'SUM("amount") OVER(PARTITION BY "team") "team_total" '
            'FROM "report" '
            'WINDOW "w" AS (PARTITION BY "team" ORDER BY "ts")',
            sql,
        )
        self.assertEqual(1, sql.count('WINDOW "w" AS'))

    def test_named_window_executes_in_sqlite(self):
        query = self._base_query()

        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE report (team TEXT, ts INTEGER, amount INTEGER)")
            connection.executemany(
                "INSERT INTO report VALUES (?, ?, ?)",
                [("a", 1, 10), ("a", 2, 20), ("b", 1, 7), ("b", 2, 8)],
            )

            self.assertEqual(
                [
                    ("a", 1, 10, 1, 30),
                    ("a", 2, 30, 2, 30),
                    ("b", 1, 7, 1, 15),
                    ("b", 2, 15, 2, 15),
                ],
                connection.execute(str(query)).fetchall(),
            )

    def test_window_name_can_be_referenced_by_string(self):
        query = (
            Query.from_(self.report)
            .window("w", partition_by=[self.report.team], order_by=[self.report.ts])
            .select(an.Sum(self.report.amount).over("w").as_("total"))
        )

        self.assertIn('SUM("amount") OVER "w" "total"', str(query))

    def test_named_window_can_be_extended_inline(self):
        query = (
            Query.from_(self.report)
            .window("w", partition_by=[self.report.team])
            .select(
                an.Sum(self.report.amount)
                .over("w")
                .orderby(self.report.ts)
                .rows(an.Preceding(1), an.CURRENT_ROW)
                .as_("rolling")
            )
        )

        self.assertIn(
            'SUM("amount") OVER("w" ORDER BY "ts" ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) "rolling"',
            str(query),
        )

    def test_window_name_can_match_a_projection_alias(self):
        query = (
            Query.from_(self.report)
            .select(an.Sum(self.report.amount).over(self.window).as_("w"))
            .window(self.window)
        )

        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE report (team TEXT, ts INTEGER, amount INTEGER)")
            connection.execute("INSERT INTO report VALUES ('a', 1, 10)")
            self.assertEqual([(10,)], connection.execute(str(query)).fetchall())

    def test_derived_window_adds_a_frame_without_changing_original(self):
        query = self._base_query()
        original_sql = str(query)
        rolling = Window("w_rolling", base="w").rows(an.Preceding(1), an.CURRENT_ROW)

        derived = query.window(rolling).select(
            an.Sum(self.report.amount).over_window("w_rolling").as_("rolling")
        )

        self.assertEqual(original_sql, str(query))
        self.assertIn(
            '"w_rolling" AS ("w" ROWS BETWEEN 1 PRECEDING AND CURRENT ROW)',
            str(derived),
        )
        self.assertEqual(1, str(derived).count('WINDOW "w" AS'))
        self.assertEqual(original_sql, str(query))

    def test_window_inheritance_can_span_multiple_definitions(self):
        query = (
            Query.from_(self.report)
            .select(an.Sum(self.report.amount).over_window("rolling"))
            .window(
                Window("w").partition_by(self.report.team),
                Window("ordered", base="w").orderby(self.report.ts),
                Window("rolling", base="ordered").rows(an.Preceding(1)),
            )
        )

        self.assertIn(
            '"rolling" AS ("ordered" ROWS 1 PRECEDING)',
            str(query),
        )

    def test_nested_queries_keep_window_names_in_their_own_scope(self):
        query = self._base_query()
        original_sql = str(query)
        source = query.as_("source")
        outer = (
            Query.from_(source)
            .select(
                source.total,
                source.cnt,
                an.RowNumber().over_window("w").as_("outer_row"),
            )
            .window(
                Window("w")
                .partition_by(source.team)
                .orderby(source.total, order=Order.desc)
            )
            .orderby(source.team, source.ts)
        )

        self.assertEqual(original_sql, str(query))
        outer_sql = str(outer)
        self.assertEqual(original_sql, str(query))
        self.assertIn('SELECT "source"."total","source"."cnt",ROW_NUMBER() OVER "w" "outer_row"', outer_sql)
        self.assertIn(
            'WINDOW "w" AS (PARTITION BY "source"."team" ORDER BY "source"."total" DESC)',
            outer_sql,
        )
        self.assertIn(
            'SELECT "team","ts",SUM("amount") OVER "w" "total"',
            outer_sql,
        )

        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("CREATE TABLE report (team TEXT, ts INTEGER, amount INTEGER)")
            connection.executemany(
                "INSERT INTO report VALUES (?, ?, ?)",
                [("a", 1, 10), ("a", 2, 20), ("b", 1, 7), ("b", 2, 8)],
            )
            self.assertEqual(
                [(10, 1, 2), (30, 2, 1), (7, 1, 2), (15, 2, 1)],
                connection.execute(outer_sql).fetchall(),
            )
        self.assertEqual(original_sql, str(query))

    def test_inner_string_reference_wins_over_outer_window_with_same_name(self):
        inner = (
            Query.from_(self.report)
            .window("w", partition_by=[self.report.team], order_by=[self.report.ts])
            .select(an.Sum(self.report.amount).over("w").as_("total"))
        )
        source = inner.as_("source")
        outer = (
            Query.from_(source)
            .select(source.total, an.RowNumber().over("w").as_("outer_row"))
            .window(
                Window("w")
                .partition_by(source.team)
                .orderby(source.total, order=Order.desc)
            )
        )

        self.assertIn(
            'FROM "report" WINDOW "w" AS (PARTITION BY "team" ORDER BY "ts")',
            str(outer),
        )
        self.assertIn(
            'WINDOW "w" AS (PARTITION BY "source"."team" ORDER BY "source"."total" DESC)',
            str(outer),
        )

    def test_duplicate_window_names_fail_at_sql_generation(self):
        query = self._base_query().window(Window("w").orderby(self.report.team))

        with self.assertRaisesRegex(WindowException, "Duplicate window name 'w'.*#2"):
            query.get_sql()

    def test_undefined_window_fails_at_sql_generation(self):
        query = Query.from_(self.report).select(
            an.Sum(self.report.amount).over_window("missing").as_("total")
        )

        with self.assertRaisesRegex(WindowException, "Window 'missing'.*definition"):
            str(query)

    def test_outer_window_reference_is_rejected(self):
        inner = Query.from_(self.report).select(
            an.Sum(self.report.amount).over_window("w").as_("total")
        )
        outer = Query.from_(inner.as_("inner")).select("total").window(self.window)

        with self.assertRaisesRegex(WindowException, "scoped to one SELECT"):
            str(outer)

    def test_invalid_window_inheritance_fails_at_sql_generation(self):
        cases = {
            "order": Window("derived", base="w").orderby(self.report.team),
            "partition": Window("derived", base="w").partition_by(self.report.ts),
        }
        for label, derived in cases.items():
            with self.subTest(label=label):
                query = (
                    Query.from_(self.report)
                    .select(an.Sum(self.report.amount).over_window("derived"))
                    .window(self.window, derived)
                )
                with self.assertRaisesRegex(WindowException, "definition #2"):
                    str(query)

        framed_base = Window("w").orderby(self.report.ts).rows(an.Preceding(1))
        query = (
            Query.from_(self.report)
            .select(an.Sum(self.report.amount).over_window("derived"))
            .window(framed_base, Window("derived", base="w").rows(an.Preceding(2)))
        )
        with self.assertRaisesRegex(WindowException, "definition #2"):
            str(query)

    def test_base_window_must_be_defined_first(self):
        query = (
            Query.from_(self.report)
            .select(an.Sum(self.report.amount).over_window("derived"))
            .window(
                Window("derived", base="w").rows(an.Preceding(2)),
                self.window,
            )
        )

        with self.assertRaisesRegex(WindowException, "definition #1 references 'w' before its definition"):
            str(query)

    def test_unsupported_dialect_does_not_fall_back_to_inline_over(self):
        query = (
            MSSQLQuery.from_(self.report)
            .select(an.Sum(self.report.amount).over(self.window).as_("total"))
            .window(self.window)
        )

        with self.assertRaisesRegex(WindowException, "not supported by mssql"):
            str(query)

        inline = MSSQLQuery.from_(self.report).select(
            an.Sum(self.report.amount).over(self.report.team).as_("total")
        )
        self.assertNotIn("WINDOW", str(inline))

    def test_supported_dialect_uses_the_window_clause(self):
        query = (
            PostgreSQLQuery.from_(self.report)
            .select(an.Sum(self.report.amount).over(self.window).as_("total"))
            .window(self.window)
        )

        self.assertIn('WINDOW "w" AS (PARTITION BY "team" ORDER BY "ts")', str(query))

    def test_snowflake_places_window_after_qualify(self):
        query = (
            SnowflakeQuery.from_(self.report)
            .select(an.Sum(self.report.amount).over(self.window).as_("total"))
            .qualify(an.RowNumber().over(self.window) > 1)
            .window(self.window)
        )
        sql = str(query)

        self.assertLess(sql.index("QUALIFY"), sql.index(" WINDOW "))


