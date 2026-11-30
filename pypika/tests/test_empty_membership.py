import sqlite3
import unittest

from pypika import (
    Case,
    FormatParameter,
    NamedParameter,
    QmarkParameter,
    Query,
    Table,
)
from pypika.terms import ListParameter


class EmptyMembershipSQLiteTests(unittest.TestCase):
    """
    End-to-end checks against an in-memory SQLite database.

    A membership predicate against a container that is provably empty in Python must fold to a constant truth value
    whose three-valued logic still matches the real IN/NOT IN semantics, while runtime subqueries keep being
    evaluated by the database against their current contents.
    """

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute("CREATE TABLE t (x INTEGER)")
        self.connection.executemany("INSERT INTO t VALUES (?)", [(None,), (5,)])
        self.table = Table("t")

    def fetch(self, query):
        return self.connection.execute(str(query)).fetchall()

    def test_not_in_empty_container_returns_both_rows(self):
        query = Query.from_(self.table).select(self.table.x).where(self.table.x.notin([]))

        self.assertEqual('SELECT "x" FROM "t" WHERE true', str(query))
        self.assertEqual([(None,), (5,)], self.fetch(query))

    def test_in_empty_container_or_is_null_returns_only_the_null_row(self):
        query = (
            Query.from_(self.table)
            .select(self.table.x)
            .where(self.table.x.isin([]) | self.table.x.isnull())
        )

        self.assertEqual('SELECT "x" FROM "t" WHERE false OR "x" IS NULL', str(query))
        self.assertEqual([(None,)], self.fetch(query))

    def test_not_in_null_container_is_unknown_and_selects_no_rows(self):
        # A non-empty list containing NULL keeps ordinary (non-folded) NOT IN semantics: the result is unknown.
        query = Query.from_(self.table).select(self.table.x).where(self.table.x.notin([None]))

        self.assertEqual('SELECT "x" FROM "t" WHERE "x" NOT IN (null)', str(query))
        self.assertEqual([], self.fetch(query))

    def test_in_empty_container_selects_no_rows(self):
        query = Query.from_(self.table).select(self.table.x).where(self.table.x.isin([]))

        self.assertEqual('SELECT "x" FROM "t" WHERE false', str(query))
        self.assertEqual([], self.fetch(query))

    def test_negated_empty_in_matches_empty_not_in(self):
        not_in_query = Query.from_(self.table).select(self.table.x).where(self.table.x.notin([]))
        negated_in_query = Query.from_(self.table).select(self.table.x).where(~self.table.x.isin([]))

        self.assertEqual("NOT (false)", str(~self.table.x.isin([])))
        self.assertEqual(self.fetch(not_in_query), self.fetch(negated_in_query))
        self.assertEqual([(None,), (5,)], self.fetch(negated_in_query))


class RuntimeSubqueryMembershipSQLiteTests(unittest.TestCase):
    """The same generated SQL is reused while the database-side subquery changes from empty to a NULL member."""

    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute("CREATE TABLE t (x INTEGER)")
        self.connection.execute("CREATE TABLE s (v INTEGER)")
        self.connection.executemany("INSERT INTO t VALUES (?)", [(None,), (5,)])
        self.t = Table("t")
        self.s = Table("s")
        self.subquery = Query.from_(self.s).select(self.s.v)

        self.in_query = Query.from_(self.t).select(self.t.x).where(self.t.x.isin(self.subquery))
        self.not_in_query = Query.from_(self.t).select(self.t.x).where(self.t.x.notin(self.subquery))

    def test_subquery_predicates_are_not_folded_to_constants(self):
        self.assertEqual('SELECT "x" FROM "t" WHERE "x" IN (SELECT "v" FROM "s")', str(self.in_query))
        self.assertEqual('SELECT "x" FROM "t" WHERE "x" NOT IN (SELECT "v" FROM "s")', str(self.not_in_query))

    def test_same_sql_is_reused_as_the_subquery_goes_from_empty_to_null(self):
        in_sql = str(self.in_query)
        not_in_sql = str(self.not_in_query)

        # Phase 1: the runtime subquery returns no rows.
        self.assertEqual([], self.connection.execute(in_sql).fetchall())
        self.assertEqual([(None,), (5,)], self.connection.execute(not_in_sql).fetchall())

        # Phase 2: a NULL becomes a member of the set, with the exact same generated SQL.
        self.connection.execute("INSERT INTO s VALUES (NULL)")
        self.assertEqual([], self.connection.execute(in_sql).fetchall())
        self.assertEqual([], self.connection.execute(not_in_sql).fetchall())

        # Confirm the SQL string really was reused across both phases.
        self.assertEqual(in_sql, str(self.in_query))
        self.assertEqual(not_in_sql, str(self.not_in_query))


class EmptyMembershipParameterizedTests(unittest.TestCase):
    """Folded predicates must not consume bind slots or shift the ordering of real parameters."""

    def setUp(self):
        self.a = Table("a")
        self.b = Table("b")

    def test_parameterized_join_keeps_real_bind_order(self):
        query = (
            Query.from_(self.a)
            .join(self.b)
            .on((self.a.id == self.b.a_id) & self.b.code.notin([]))
            .select(self.a.id, self.b.val)
            .where(self.a.name == "widget")
        )

        parameter = QmarkParameter()
        sql = query.get_sql(parameter=parameter)
        self.assertEqual(
            'SELECT "a"."id","b"."val" FROM "a" JOIN "b" ON "a"."id"="b"."a_id" AND true '
            'WHERE "a"."name"=?',
            sql,
        )
        self.assertEqual(["widget"], parameter.get_parameters())
        self.assertNotIn("()", sql)

    def test_constant_only_join_condition_is_valid(self):
        query = Query.from_(self.a).join(self.b).on(self.b.code.notin([])).select(self.a.id)
        self.assertEqual('SELECT "a"."id" FROM "a" JOIN "b" ON true', str(query))

        query = Query.from_(self.a).join(self.b).on(self.b.code.isin([])).select(self.a.id)
        self.assertEqual('SELECT "a"."id" FROM "a" JOIN "b" ON false', str(query))

    def test_multi_branch_case_does_not_create_placeholder_for_folded_branch(self):
        case = (
            Case()
            .when(self.a.kind.isin([]), "none")
            .when(self.a.kind == "special", "sp")
            .when(self.a.amount.notin([]), "some")
            .else_("other")
        )
        query = Query.from_(self.a).select(case.as_("label")).where(self.a.tenant == 42)

        parameter = ListParameter(placeholder=lambda idx: f"&{idx + 1}")
        sql = query.get_sql(parameter=parameter)
        self.assertEqual(
            'SELECT CASE WHEN false THEN &1 WHEN "kind"=&2 THEN &3 WHEN true THEN &4 ELSE &5 END "label" '
            'FROM "a" WHERE "tenant"=&6',
            sql,
        )
        # The folded branches contribute no bind values: only the real literals remain, in order.
        self.assertEqual(["none", "special", "sp", "some", "other", 42], parameter.get_parameters())

    def test_named_and_format_parameters_skip_folded_predicate(self):
        query = (
            Query.from_(self.a)
            .select(self.a.id)
            .where(self.a.flag.isin([]))
            .where(self.a.name == "widget")
        )

        named = NamedParameter()
        self.assertEqual(
            'SELECT "id" FROM "a" WHERE false AND "name"=:param1',
            query.get_sql(parameter=named),
        )
        self.assertEqual({"param1": "widget"}, named.get_parameters())

        formatted = FormatParameter()
        self.assertEqual(
            'SELECT "id" FROM "a" WHERE false AND "name"=%s',
            query.get_sql(parameter=formatted),
        )
        self.assertEqual(["widget"], formatted.get_parameters())


if __name__ == "__main__":
    unittest.main()
