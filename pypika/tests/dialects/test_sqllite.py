import sqlite3
import unittest

from pypika import Field, Order, Table
from pypika.dialects import MySQLQuery, PostgreSQLQuery, SQLLiteQuery


class SelectTests(unittest.TestCase):
    table_abc = Table("abc")

    def test_bool_true_as_one(self):
        q = SQLLiteQuery.from_("abc").select(True)

        self.assertEqual('SELECT 1 FROM "abc"', str(q))

    def test_bool_false_as_zero(self):
        q = SQLLiteQuery.from_("abc").select(False)

        self.assertEqual('SELECT 0 FROM "abc"', str(q))

    def test_backslashes_in_values_are_literal(self):
        # SQLite treats a backslash as a literal character in string literals,
        # so values are left untouched
        q = SQLLiteQuery.update(self.table_abc).set("foo", "bar\\")

        self.assertEqual('UPDATE "abc" SET "foo"=\'bar\\\'', str(q))


class PaginationTests(unittest.TestCase):
    def test_pagination_executes_in_sqlite(self):
        table = Table("abc")
        query = SQLLiteQuery.from_(table).select(table.id).orderby(table.id)
        cases = [
            (query.offset(2), [(3,), (4,)]),
            (query.offset(0), [(1,), (2,), (3,), (4,)]),
            (query.offset(10), []),
            (query.limit(2).offset(1), [(2,), (3,)]),
            (query.limit(0).offset(1), []),
            (query.limit(2).offset(0), [(1,), (2,)]),
            (query.offset(2).limit(None), [(3,), (4,)]),
        ]
        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE TABLE abc (id INTEGER)")
            connection.executemany("INSERT INTO abc VALUES (?)", [(1,), (2,), (3,), (4,)])
            for paginated_query, expected in cases:
                with self.subTest(sql=str(paginated_query)):
                    self.assertEqual(expected, connection.execute(str(paginated_query)).fetchall())

    def test_offset_only_does_not_change_the_limit(self):
        query = SQLLiteQuery.from_("abc").select("id").offset(2)
        self.assertEqual('SELECT "id" FROM "abc" LIMIT -1 OFFSET 2', str(query))
        self.assertEqual('SELECT "id" FROM "abc" LIMIT 1 OFFSET 2', str(query.limit(1)))


class SetOperationPaginationTests(unittest.TestCase):
    @staticmethod
    def _select(value):
        # SQLite's compound-SELECT grammar rejects parentheses around its flat members, so the
        # members are rendered without wrapping while nested set operations stay parenthesised.
        return SQLLiteQuery._builder(wrap_set_operation_queries=False).select(value)

    def test_offset_only_adds_an_unbounded_limit(self):
        query = self._select(1).union_all(self._select(2)).offset(1)

        self.assertEqual("SELECT 1 UNION ALL SELECT 2 LIMIT -1 OFFSET 1", str(query))

    def test_limit_and_offset_are_not_rewritten(self):
        query = self._select(1).union_all(self._select(2)).limit(5).offset(1)

        self.assertEqual("SELECT 1 UNION ALL SELECT 2 LIMIT 5 OFFSET 1", str(query))

    def test_limit_only_has_no_offset(self):
        query = self._select(1).union_all(self._select(2)).limit(1)

        self.assertEqual("SELECT 1 UNION ALL SELECT 2 LIMIT 1", str(query))

    def test_without_pagination_nothing_is_appended(self):
        query = self._select(1).union_all(self._select(2))

        self.assertEqual("SELECT 1 UNION ALL SELECT 2", str(query))

    def test_simple_select_keeps_its_own_pagination_sql(self):
        # The dialect-specific completion must not change how a plain single SELECT is rendered.
        query = SQLLiteQuery.from_("abc").select("id").offset(2)

        self.assertEqual('SELECT "id" FROM "abc" LIMIT -1 OFFSET 2', str(query))

    def test_offset_only_compound_executes_in_sqlite(self):
        query = self._select(1).union_all(self._select(2)).union_all(self._select(3)).orderby(1).offset(1)

        with sqlite3.connect(":memory:") as connection:
            self.assertEqual([(2,), (3,)], connection.execute(str(query)).fetchall())

    def test_derived_table_paginates_the_set_output(self):
        set_query = self._select(1).union_all(self._select(2)).union_all(self._select(3)).orderby(1).offset(1)
        derived = (
            SQLLiteQuery.from_(set_query.as_("d"))
            .select(Field("1", table="d"))
            .orderby(Field("1", table="d"), order=Order.desc)
            .limit(1)
        )

        with sqlite3.connect(":memory:") as connection:
            # The outer query only sees the two rows produced by the offset set (2 and 3).
            self.assertEqual([(3,)], connection.execute(str(derived)).fetchall())

    def test_member_limit_set_offset_and_outer_pagination_execute_independently(self):
        table = Table("abc")
        limited_member = SQLLiteQuery.from_(table).select(table.id).limit(2)
        left = SQLLiteQuery._builder(wrap_set_operation_queries=False).from_(limited_member.as_("m")).select("id")
        right = SQLLiteQuery._builder(wrap_set_operation_queries=False).from_(table).select("id")
        set_query = left.union_all(right).orderby("id").offset(2)
        outer = SQLLiteQuery.from_(set_query.as_("d2")).select("id").orderby("id", order=Order.desc).limit(2)

        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE TABLE abc (id INTEGER)")
            connection.executemany("INSERT INTO abc VALUES (?)", [(1,), (2,), (3,), (4,), (5,)])

            # Local member limit yields (1, 2); the full member yields (1..5); after ordering the
            # union is 1,1,2,2,3,4,5 and the set-level offset removes the first two rows.
            self.assertEqual(
                [(2,), (2,), (3,), (4,), (5,)],
                connection.execute(str(set_query)).fetchall(),
            )
            # The outer query applies its own descending order and limit on top of that result.
            self.assertEqual([(5,), (4,)], connection.execute(str(outer)).fetchall())

    def test_unpaginated_set_can_be_reused_with_a_limit_only_branch(self):
        base = self._select(1).union_all(self._select(2)).union_all(self._select(3))
        limit_only = base.limit(2)

        self.assertNotIn("OFFSET", str(limit_only))
        self.assertNotIn("LIMIT", str(base))

        with sqlite3.connect(":memory:") as connection:
            self.assertEqual([(1,), (2,)], connection.execute(str(limit_only)).fetchall())


class SetOperationBranchIsolationTests(unittest.TestCase):
    @staticmethod
    def _select(value):
        return SQLLiteQuery._builder(wrap_set_operation_queries=False).select(value)

    def test_branches_keep_their_own_ordering_and_pagination(self):
        set_query = self._select(1).union_all(self._select(2)).union_all(self._select(3))

        first_page = set_query.orderby(1).limit(1)
        next_page = set_query.orderby(1).offset(1)

        self.assertEqual("SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 ORDER BY 1 LIMIT 1", str(first_page))
        self.assertEqual(
            "SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 ORDER BY 1 LIMIT -1 OFFSET 1",
            str(next_page),
        )
        # The shared builder itself is never modified by its branches.
        self.assertEqual("SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3", str(set_query))

    def test_branches_do_not_share_order_by_clauses(self):
        set_query = self._select(1).union_all(self._select(2))

        ordered = set_query.orderby(1)
        paginated = set_query.offset(1)

        self.assertEqual(1, str(ordered).count("ORDER BY"))
        self.assertNotIn("ORDER BY", str(paginated))
        self.assertNotIn("OFFSET", str(ordered))


class SetOperationDialectTests(unittest.TestCase):
    def test_sqlite_completion_is_not_used_by_other_dialects(self):
        from pypika import Query

        for query_cls, expected in (
            (Query, "(SELECT 1) UNION ALL (SELECT 2) OFFSET 1"),
            (MySQLQuery, "(SELECT 1) UNION ALL (SELECT 2) OFFSET 1"),
            (PostgreSQLQuery, "(SELECT 1) UNION ALL (SELECT 2) OFFSET 1"),
        ):
            with self.subTest(dialect=query_cls.__name__):
                query = query_cls.select(1).union_all(query_cls.select(2)).offset(1)
                self.assertEqual(expected, str(query))
                self.assertNotIn("LIMIT -1", str(query))

        sqlite_query = SQLLiteQuery.select(1).union_all(SQLLiteQuery.select(2)).offset(1)
        self.assertEqual("(SELECT 1) UNION ALL (SELECT 2) LIMIT -1 OFFSET 1", str(sqlite_query))


class ReplaceTests(unittest.TestCase):
    def test_normal_replace(self):
        query = SQLLiteQuery.into("abc").replace("v1", "v2", "v3")
        expected_output = "REPLACE INTO \"abc\" VALUES ('v1','v2','v3')"
        self.assertEqual(expected_output, str(query))

    def test_replace_subquery(self):
        query = SQLLiteQuery.into("abc").replace(SQLLiteQuery.from_("def").select("f1", "f2"))
        expected_output = 'REPLACE INTO "abc" VALUES ((SELECT "f1","f2" FROM "def"))'
        self.assertEqual(expected_output, str(query))

    def test_insert_or_replace(self):
        query = SQLLiteQuery.into("abc").insert_or_replace("v1", "v2", "v3")
        expected_output = "INSERT OR REPLACE INTO \"abc\" VALUES ('v1','v2','v3')"
        self.assertEqual(expected_output, str(query))
