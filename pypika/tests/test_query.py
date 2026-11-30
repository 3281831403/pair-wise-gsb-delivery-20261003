import sqlite3
import unittest
from contextlib import closing

from pypika import AliasedQuery, Case, Field, Query, Schema, Table, Tables, Tuple, functions
from pypika.dialects import (
    ClickHouseQuery,
    ClickHouseQueryBuilder,
    MSSQLQuery,
    MSSQLQueryBuilder,
    MySQLLoadQueryBuilder,
    MySQLQuery,
    MySQLQueryBuilder,
    OracleQuery,
    OracleQueryBuilder,
    PostgreSQLQuery,
    PostgreSQLQueryBuilder,
    RedshiftQuery,
    RedShiftQueryBuilder,
    SnowflakeQuery,
    SnowflakeQueryBuilder,
    SQLLiteQuery,
    SQLLiteQueryBuilder,
    VerticaCopyQueryBuilder,
    VerticaCreateQueryBuilder,
    VerticaQuery,
    VerticaQueryBuilder,
)
from pypika.queries import CreateQueryBuilder, DropQueryBuilder, QueryBuilder


class QueryTablesTests(unittest.TestCase):
    table_a, table_b, table_c, table_d = Tables("a", "b", "c", "d")

    def test_replace_table(self):
        query = Query.from_(self.table_a).select(self.table_a.time)
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual('SELECT "time" FROM "b"', str(query))

    def test_replace_only_specified_table(self):
        query = Query.from_(self.table_a).select(self.table_a.time)
        query = query.replace_table(self.table_b, self.table_c)

        self.assertEqual('SELECT "time" FROM "a"', str(query))

    def test_replace_insert_table(self):
        query = Query.into(self.table_a).insert(1)
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual('INSERT INTO "b" VALUES (1)', str(query))

    def test_replace_insert_table_current_table_not_match(self):
        query = Query.into(self.table_a).insert(1)
        query = query.replace_table(self.table_c, self.table_b)

        self.assertEqual('INSERT INTO "a" VALUES (1)', str(query))

    def test_replace_update_table(self):
        query = Query.update(self.table_a).set("foo", "bar")
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual('UPDATE "b" SET "foo"=\'bar\'', str(query))

    def test_replace_update_table_current_table_not_match(self):
        query = Query.update(self.table_a).set("foo", "bar")
        query = query.replace_table(self.table_c, self.table_b)

        self.assertEqual('UPDATE "a" SET "foo"=\'bar\'', str(query))

    def test_replace_delete_table(self):
        query = Query.from_(self.table_a).delete()
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual('DELETE FROM "b"', str(query))

    def test_replace_join_tables(self):
        query = (
            Query.from_(self.table_a)
            .join(self.table_b)
            .on(self.table_a.customer_id == self.table_b.id)
            .join(self.table_c)
            .on(self.table_b.seller_id == self.table_c.id)
            .select(self.table_a.star)
        )
        query = query.replace_table(self.table_a, self.table_d)

        self.assertEqual(
            'SELECT "d".* '
            'FROM "d" '
            'JOIN "b" ON "d"."customer_id"="b"."id" '
            'JOIN "c" ON "b"."seller_id"="c"."id"',
            str(query),
        )

    def test_replace_filter_tables(self):
        query = Query.from_(self.table_a).select(self.table_a.name).where(self.table_a.name == "Mustermann")
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual('SELECT "name" FROM "b" WHERE "name"=\'Mustermann\'', str(query))

    def test_replace_having_table(self):
        query = (
            Query.from_(self.table_a)
            .select(functions.Sum(self.table_a.revenue))
            .groupby(self.table_a.customer)
            .having(functions.Sum(self.table_a.revenue) >= 1000)
        )
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual(
            'SELECT SUM("revenue") ' 'FROM "b" ' 'GROUP BY "customer" ' 'HAVING SUM("revenue")>=1000',
            str(query),
        )

    def test_replace_case_table(self):
        query = Query.from_(self.table_a).select(
            Case()
            .when(self.table_a.fname == "Tom", "It was Tom")
            .when(self.table_a.fname == "John", "It was John")
            .else_("It was someone else.")
            .as_("who_was_it")
        )
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual(
            "SELECT CASE "
            "WHEN \"fname\"='Tom' THEN 'It was Tom' "
            "WHEN \"fname\"='John' THEN 'It was John' "
            "ELSE 'It was someone else.' END \"who_was_it\" "
            'FROM "b"',
            str(query),
        )

    def test_replace_orderby_table(self):
        query = Query.from_(self.table_a).select(self.table_a.customer).orderby(self.table_a.customer)
        query = query.replace_table(self.table_a, self.table_b)

        self.assertEqual('SELECT "customer" FROM "b" ORDER BY "customer"', str(query))

    def test_replace_tuple_table(self):
        query = (
            Query.from_(self.table_a)
            .select(self.table_a.cost, self.table_a.revenue)
            .where((self.table_a.cost, self.table_a.revenue) == Tuple(1, 2))
        )

        query = query.replace_table(self.table_a, self.table_b)

        # Order is reversed due to lack of right equals method
        self.assertEqual(
            'SELECT "cost","revenue" FROM "b" WHERE (1,2)=("cost","revenue")',
            str(query),
        )

    def test_is_joined(self):
        q = Query.from_(self.table_a).join(self.table_b).on(self.table_a.foo == self.table_b.boo)

        self.assertTrue(q.is_joined(self.table_b))
        self.assertFalse(q.is_joined(self.table_c))


class ReplaceTableWithPhysicalSourceTests(unittest.TestCase):
    """
    Migrating a physical source must follow what expressions are actually bound to, not the name
    they are displayed with.
    """

    def setUp(self):
        self.raw = Schema("raw")
        self.archive = Schema("archive")
        self.legacy = Schema("legacy")

        self.source = self.raw.snapshots
        self.archive_source = self.archive.snapshots
        self.legacy_source = self.legacy.snapshots

    def _physical_reader(self):
        return Table("snapshots", schema=self.raw, alias="physical")

    def _inner_query(self):
        # The CTE keeps the name 'snapshots' while the physical table is read directly a second
        # time under a local alias. Both must follow the physical source.
        cte = AliasedQuery("snapshots")
        physical = self._physical_reader()
        definition = Query.from_(self.source).select(self.source.id, self.source.value).where(self.source.value > 0)
        return (
            Query.with_(definition, "snapshots")
            .from_(cte)
            .join(physical)
            .on(cte.id == physical.id)
            .select(cte.id, physical.value + 1)
            .where(cte.value > 0)
            .orderby(cte.id)
        )

    def test_rebinds_cte_definition_and_aliased_physical_reader(self):
        query = self._inner_query()

        self.assertEqual(
            'WITH snapshots AS (SELECT "id","value" FROM "raw"."snapshots" WHERE "value">0) '
            'SELECT "snapshots"."id","physical"."value"+1 FROM snapshots '
            'JOIN "raw"."snapshots" "physical" ON "snapshots"."id"="physical"."id" '
            'WHERE "snapshots"."value">0 ORDER BY "snapshots"."id"',
            str(query),
        )

        migrated = query.replace_table(self.source, self.archive_source)

        self.assertEqual(
            'WITH snapshots AS (SELECT "id","value" FROM "archive"."snapshots" WHERE "value">0) '
            'SELECT "snapshots"."id","physical"."value"+1 FROM snapshots '
            'JOIN "archive"."snapshots" "physical" ON "snapshots"."id"="physical"."id" '
            'WHERE "snapshots"."value">0 ORDER BY "snapshots"."id"',
            str(migrated),
        )

    def test_cte_references_and_filters_keep_their_binding(self):
        migrated = self._inner_query().replace_table(self.source, self.archive_source)

        self.assertIn("FROM snapshots JOIN", str(migrated))
        self.assertIn('"snapshots"."value">0', str(migrated))
        self.assertIn('ORDER BY "snapshots"."id"', str(migrated))
        self.assertIn('"physical"."value"+1', str(migrated))
        # Both the CTE definition and the direct join now read the target schema.
        self.assertEqual(2, str(migrated).count('"archive"."snapshots"'))
        self.assertNotIn('"raw"."snapshots"', str(migrated))

    def test_only_the_target_binding_is_propagated(self):
        query = self._inner_query()
        before = str(query)

        untouched = query.replace_table(Table("other", schema=self.raw), self.archive_source)
        self.assertEqual(before, str(untouched))

        migrated = query.replace_table(self.source, self.archive_source)
        self.assertNotEqual(before, str(migrated))
        # Migrating a copy never mutates the builder it was derived from.
        self.assertEqual(before, str(query))

    def test_local_alias_stays_usable_when_replacing_the_aliased_reader(self):
        migrated = self._inner_query().replace_table(
            self._physical_reader(),
            Table("snapshots", schema=self.archive),
        )

        self.assertIn('JOIN "archive"."snapshots" "physical" ON', str(migrated))
        self.assertIn('"physical"."value"+1', str(migrated))
        self.assertIn('"physical"."id"', str(migrated))
        # The CTE definition itself was not part of this replacement.
        self.assertIn('WITH snapshots AS (SELECT "id","value" FROM "raw"."snapshots"', str(migrated))

    def test_replacing_the_cte_reference_keeps_the_definition(self):
        query = self._inner_query()
        migrated = query.replace_table(AliasedQuery("snapshots"), Table("x"))

        self.assertIn('WITH snapshots AS (SELECT "id","value" FROM "raw"."snapshots"', str(migrated))
        self.assertIn('FROM "x" JOIN "raw"."snapshots" "physical"', str(migrated))

    def test_nested_query_with_same_cte_name_keeps_each_identity(self):
        inner = self._inner_query()
        outer_definition = Query.from_(self.legacy_source).select(self.legacy_source.id, self.legacy_source.value)
        outer = (
            Query.with_(outer_definition, "snapshots")
            .from_(inner)
            .select(Field("id"))
        )

        migrated = outer.replace_table(self.source, self.archive_source)

        self.assertIn('WITH snapshots AS (SELECT "id","value" FROM "legacy"."snapshots")', str(migrated))
        self.assertIn('WITH snapshots AS (SELECT "id","value" FROM "archive"."snapshots"', str(migrated))
        self.assertNotIn('"raw"."snapshots"', str(migrated))
        self.assertEqual(1, str(migrated).count('"legacy"."snapshots"'))

    def test_second_migration_from_the_original_builder(self):
        original = self._inner_query()
        before = str(original)

        to_archive = original.replace_table(self.source, self.archive_source)
        to_legacy = original.replace_table(self.source, self.legacy_source)

        self.assertEqual(
            'WITH snapshots AS (SELECT "id","value" FROM "archive"."snapshots" WHERE "value">0) '
            'SELECT "snapshots"."id","physical"."value"+1 FROM snapshots '
            'JOIN "archive"."snapshots" "physical" ON "snapshots"."id"="physical"."id" '
            'WHERE "snapshots"."value">0 ORDER BY "snapshots"."id"',
            str(to_archive),
        )
        self.assertEqual(
            'WITH snapshots AS (SELECT "id","value" FROM "legacy"."snapshots" WHERE "value">0) '
            'SELECT "snapshots"."id","physical"."value"+1 FROM snapshots '
            'JOIN "legacy"."snapshots" "physical" ON "snapshots"."id"="physical"."id" '
            'WHERE "snapshots"."value">0 ORDER BY "snapshots"."id"',
            str(to_legacy),
        )

        # Interleave rendering the old and both new queries: none may leak into another.
        self.assertEqual(before, str(original))
        self.assertIn('"archive"."snapshots"', str(to_archive))
        self.assertEqual(before, str(original))
        self.assertIn('"legacy"."snapshots"', str(to_legacy))
        self.assertEqual(before, str(original))

    def test_migrated_query_executes_against_target_schema(self):
        original = self._inner_query()
        migrated = original.replace_table(self.source, self.archive_source)

        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute("ATTACH DATABASE ':memory:' AS raw")
            connection.execute("ATTACH DATABASE ':memory:' AS archive")
            for schema in ("raw", "archive"):
                connection.execute("CREATE TABLE {}.snapshots (id INTEGER, value INTEGER)".format(schema))
            connection.execute("INSERT INTO raw.snapshots VALUES (1,10),(2,20),(3,0)")
            connection.execute("INSERT INTO archive.snapshots VALUES (1,100),(2,200),(3,300)")

            self.assertEqual([(1, 11), (2, 21)], connection.execute(str(original)).fetchall())
            self.assertEqual([(1, 101), (2, 201), (3, 301)], connection.execute(str(migrated)).fetchall())
            # The original builder is still bound to the raw schema after rendering both.
            self.assertEqual([(1, 11), (2, 21)], connection.execute(str(original)).fetchall())

    def test_projection_expression_follows_the_actual_physical_source(self):
        aliased = Table("snapshots", schema=self.raw, alias="physical")
        query = Query.from_(aliased).select((aliased.value + 1).as_("next")).where(aliased.value > 0)

        migrated = query.replace_table(self.source, self.archive_source)

        self.assertEqual(
            'SELECT "physical"."value"+1 "next" FROM "archive"."snapshots" "physical" WHERE "physical"."value">0',
            str(migrated),
        )
        self.assertEqual(
            'SELECT "physical"."value"+1 "next" FROM "raw"."snapshots" "physical" WHERE "physical"."value">0',
            str(query),
        )

    def test_set_operation_branches_follow_the_physical_source(self):
        branch = Query.from_(self.source).select(self.source.id)
        derived = (branch + branch).as_("u")
        query = Query.from_(derived).select(derived.id)

        migrated = query.replace_table(self.source, self.archive_source)

        self.assertEqual(
            'SELECT "u"."id" FROM ('
            '(SELECT "id" FROM "archive"."snapshots") UNION (SELECT "id" FROM "archive"."snapshots")'
            ') "u"',
            str(migrated),
        )
        self.assertIn('"raw"."snapshots"', str(query))

    def test_update_keeps_the_local_alias_of_the_physical_source(self):
        aliased = Table("snapshots", schema=self.raw, alias="s")
        query = (
            Query.update(aliased)
            .set(Field("value", table=aliased), 1)
            .where(Field("id", table=aliased) > 0)
        )

        migrated = query.replace_table(self.source, self.archive_source)

        self.assertEqual(
            'UPDATE "archive"."snapshots" "s" SET "s"."value"=1 WHERE "s"."id">0',
            str(migrated),
        )
        self.assertEqual('UPDATE "raw"."snapshots" "s" SET "s"."value"=1 WHERE "s"."id">0', str(query))


class QueryBuilderTests(unittest.TestCase):
    def test_query_builders_have_reference_to_correct_query_class(self):
        with self.subTest('QueryBuilder'):
            self.assertEqual(Query, QueryBuilder.QUERY_CLS)

        with self.subTest('DropQueryBuilder'):
            self.assertEqual(Query, DropQueryBuilder.QUERY_CLS)

        with self.subTest('CreateQueryBuilder'):
            self.assertEqual(Query, CreateQueryBuilder.QUERY_CLS)

        with self.subTest('MySQLQueryBuilder'):
            self.assertEqual(MySQLQuery, MySQLQueryBuilder.QUERY_CLS)

        with self.subTest('MySQLLoadQueryBuilder'):
            self.assertEqual(MySQLQuery, MySQLLoadQueryBuilder.QUERY_CLS)

        with self.subTest('VerticaQueryBuilder'):
            self.assertEqual(VerticaQuery, VerticaQueryBuilder.QUERY_CLS)

        with self.subTest('VerticaCreateQueryBuilder'):
            self.assertEqual(VerticaQuery, VerticaCreateQueryBuilder.QUERY_CLS)

        with self.subTest('VerticaCopyQueryBuilder'):
            self.assertEqual(VerticaQuery, VerticaCopyQueryBuilder.QUERY_CLS)

        with self.subTest('PostgreSQLQueryBuilder'):
            self.assertEqual(PostgreSQLQuery, PostgreSQLQueryBuilder.QUERY_CLS)

        with self.subTest('MSSQLQueryBuilder'):
            self.assertEqual(MSSQLQuery, MSSQLQueryBuilder.QUERY_CLS)

        with self.subTest('SnowflakeQueryBuilder'):
            self.assertEqual(SnowflakeQuery, SnowflakeQueryBuilder.QUERY_CLS)

        with self.subTest('ClickHouseQueryBuilder'):
            self.assertEqual(ClickHouseQuery, ClickHouseQueryBuilder.QUERY_CLS)

        with self.subTest('RedShiftQueryBuilder'):
            self.assertEqual(RedshiftQuery, RedShiftQueryBuilder.QUERY_CLS)

        with self.subTest('SQLLiteQueryBuilder'):
            self.assertEqual(SQLLiteQuery, SQLLiteQueryBuilder.QUERY_CLS)

        with self.subTest('OracleQueryBuilder'):
            self.assertEqual(OracleQuery, OracleQueryBuilder.QUERY_CLS)

    def test_pipe(self) -> None:
        base_query = Query.from_("test")

        def select(query: QueryBuilder) -> QueryBuilder:
            return query.select("test1", "test2")

        def count_group(query: QueryBuilder, *groups) -> QueryBuilder:
            return query.groupby(*groups).select(*groups, functions.Count("*"))

        for func, args, kwargs, expected_str in [
            (select, [], {}, 'SELECT "test1","test2" FROM "test"'),
            (
                count_group,
                ["test1", "test2"],
                {},
                'SELECT "test1","test2",COUNT(*) FROM "test" GROUP BY "test1","test2"',
            ),
            (count_group, ["test1"], {}, 'SELECT "test1",COUNT(*) FROM "test" GROUP BY "test1"'),
        ]:
            result_str = str(base_query.pipe(func, *args, **kwargs))
            self.assertEqual(result_str, str(func(base_query, *args, **kwargs)))
            self.assertEqual(result_str, expected_str)

        def where_clause(query: QueryBuilder, num_days: int) -> QueryBuilder:
            return query.where(Field("date") > functions.Now() - num_days)

        result_str = str(base_query.pipe(select).pipe(where_clause, num_days=1))
        self.assertEqual(
            result_str,
            str(select(where_clause(base_query, num_days=1))),
        )
        self.assertEqual(
            result_str,
            'SELECT "test1","test2" FROM "test" WHERE "date">NOW()-1',
        )
