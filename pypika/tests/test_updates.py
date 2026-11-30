import sqlite3
import unittest

from pypika import SYSTEM_TIME, AliasedQuery, MySQLQuery, PostgreSQLQuery, Query, SQLLiteQuery, Table
from pypika.terms import Star

__author__ = "Timothy Heys"
__email__ = "theys@kayak.com"


class UpdateTests(unittest.TestCase):
    table_abc = Table("abc")
    table_def = Table("def")

    def test_empty_query(self):
        q = Query.update("abc")

        self.assertEqual("", str(q))

    def test_omit_where(self):
        q = Query.update(self.table_abc).set("foo", "bar")

        self.assertEqual('UPDATE "abc" SET "foo"=\'bar\'', str(q))

    def test_single_quote_escape_in_set(self):
        q = Query.update(self.table_abc).set("foo", "bar'foo")

        self.assertEqual("UPDATE \"abc\" SET \"foo\"='bar''foo'", str(q))

    def test_trailing_backslash_literal_without_escaping_dialect(self):
        # Without a backslash-escaping dialect (base Query, PostgreSQL, SQLite,
        # ...), backslashes stay literal, exactly as on master
        q = Query.update(self.table_abc).set("foo", "bar\\")

        self.assertEqual("UPDATE \"abc\" SET \"foo\"='bar\\'", str(q))

    def test_trailing_backslash_escape_in_set_mysql(self):
        # https://github.com/kayak/pypika/issues/366 - on MySQL a trailing
        # backslash escapes the closing quote, producing invalid SQL
        q = MySQLQuery.update(self.table_abc).set("foo", "bar\\")

        self.assertEqual("UPDATE `abc` SET `foo`='bar\\\\'", str(q))

    def test_backslash_and_quote_escape_in_set_mysql(self):
        q = MySQLQuery.update(self.table_abc).set("foo", "it\\'s")

        self.assertEqual("UPDATE `abc` SET `foo`='it\\\\''s'", str(q))

    def test_consecutive_backslashes_escape_in_set_mysql(self):
        q = MySQLQuery.update(self.table_abc).set("foo", "a\\\\b")

        self.assertEqual("UPDATE `abc` SET `foo`='a\\\\\\\\b'", str(q))

    def test_update__table_schema(self):
        table = Table("abc", "schema1")
        q = Query.update(table).set(table.foo, 1).where(table.foo == 0)

        self.assertEqual('UPDATE "schema1"."abc" SET "foo"=1 WHERE "foo"=0', str(q))

    def test_update_with_none(self):
        q = Query.update("abc").set("foo", None)
        self.assertEqual('UPDATE "abc" SET "foo"=null', str(q))

    def test_update_with_join(self):
        q = (
            Query.update(self.table_abc)
            .join(self.table_def)
            .on(self.table_def.abc_id == self.table_abc.id)
            .set(self.table_abc.lname, self.table_def.lname)
        )
        self.assertEqual(
            'UPDATE "abc" JOIN "def" ON "def"."abc_id"="abc"."id" SET "lname"="def"."lname"',
            str(q),
        )

    def test_update_with_limit(self):
        q = Query.update(self.table_abc).set(self.table_abc.lname, "test").limit(1)
        self.assertEqual('UPDATE "abc" SET "lname"=\'test\' LIMIT 1', str(q))

    def test_update_from(self):
        from_table = Table('from_table')

        q = Query.update(self.table_abc).set(self.table_abc.lname, from_table.long_name).from_(from_table)
        self.assertEqual('UPDATE "abc" SET "lname"="from_table"."long_name" FROM "from_table"', str(q))

    def test_update_from_with_where(self):
        from_table = Table('from_table')

        q = (
            Query.update(self.table_abc)
            .set(self.table_abc.lname, from_table.long_name)
            .from_(from_table)
            .where(self.table_abc.fname.eq(from_table.full_name))
        )
        self.assertEqual(
            'UPDATE "abc" SET "lname"="from_table"."long_name" FROM "from_table" '
            'WHERE "abc"."fname"="from_table"."full_name"',
            str(q),
        )

    def test_update_with_statement(self):
        table_efg = Table('efg')

        sub_query = Query.from_(table_efg).select("fizz")
        an_alias = AliasedQuery("an_alias")

        q = (
            Query.with_(sub_query, "an_alias")
            .update(self.table_abc)
            .from_(an_alias)
            .set(self.table_abc.lname, an_alias.long_name)
            .where(self.table_abc.comp.eq(an_alias.alias_comp))
        )
        self.assertEqual(
            'WITH an_alias AS (SELECT "fizz" FROM "efg") '
            'UPDATE "abc" SET "lname"="an_alias"."long_name" FROM an_alias '
            'WHERE "abc"."comp"="an_alias"."alias_comp"',
            str(q),
        )

    def test_for_portion(self):
        with self.subTest("with system time"):
            q = Query.update(self.table_abc.for_portion(SYSTEM_TIME.from_to('2020-01-01', '2020-02-01'))).set(
                "foo", "bar"
            )

            self.assertEqual(
                'UPDATE "abc" FOR PORTION OF SYSTEM_TIME FROM \'2020-01-01\' TO \'2020-02-01\' SET "foo"=\'bar\'',
                str(q),
            )

        with self.subTest("with column"):
            q = Query.update(
                self.table_abc.for_portion(self.table_abc.valid_period.from_to('2020-01-01', '2020-02-01'))
            ).set("foo", "bar")

            self.assertEqual(
                'UPDATE "abc" FOR PORTION OF "valid_period" FROM \'2020-01-01\' TO \'2020-02-01\' SET "foo"=\'bar\'',
                str(q),
            )


class PostgresUpdateTests(unittest.TestCase):
    table_abc = Table("abc")

    def test_update_returning_str(self):
        q = PostgreSQLQuery.update(self.table_abc).where(self.table_abc.foo == 0).set("foo", "bar").returning("id")

        self.assertEqual('UPDATE "abc" SET "foo"=\'bar\' WHERE "foo"=0 RETURNING "abc"."id"', str(q))

    def test_update_returning(self):
        q = (
            PostgreSQLQuery.update(self.table_abc)
            .where(self.table_abc.foo == 0)
            .set("foo", "bar")
            .returning(self.table_abc.id)
        )

        self.assertEqual('UPDATE "abc" SET "foo"=\'bar\' WHERE "foo"=0 RETURNING "abc"."id"', str(q))

    def test_update_returning_from_different_tables(self):
        table_bcd = Table('bcd')

        q = (
            PostgreSQLQuery.update(self.table_abc)
            .from_(table_bcd)
            .set(self.table_abc.lname, table_bcd.long_name)
            .returning(self.table_abc.id, table_bcd.fname)
        )
        self.assertEqual(
            'UPDATE "abc" SET "lname"="bcd"."long_name" FROM "bcd" RETURNING "abc"."id","bcd"."fname"', str(q)
        )

    def test_update_returning_star(self):
        q = PostgreSQLQuery.update(self.table_abc).where(self.table_abc.foo == 0).set("foo", "bar").returning(Star())

        self.assertEqual('UPDATE "abc" SET "foo"=\'bar\' WHERE "foo"=0 RETURNING *', str(q))


class SQLLiteUpdateTests(unittest.TestCase):
    table_abc = Table("abc")

    def test_update_with_bool(self):
        q = SQLLiteQuery.update(self.table_abc).set(self.table_abc.foo, True)

        self.assertEqual('UPDATE "abc" SET "foo"=1', str(q))


class UpdateFromReplaceTableTests(unittest.TestCase):
    base = Table("base")
    next_table = Table("next")
    other = Table("other")
    delta = Table("delta")

    def template(self):
        # The target partition ("base") appears on both sides of SET and in the
        # join key, while the independent delta source keeps the same column names.
        return (
            Query.update(self.base)
            .set(self.base.amount, self.base.amount + self.delta.amount)
            .from_(self.delta)
            .where(self.base.id == self.delta.id)
        )

    def test_replace_table_migrates_set_and_where_but_keeps_delta_source(self):
        switched = self.template().replace_table(self.base, self.next_table)

        self.assertEqual(
            'UPDATE "next" SET "amount"="next"."amount"+"delta"."amount" FROM "delta" '
            'WHERE "next"."id"="delta"."id"',
            str(switched),
        )

    def test_original_template_still_renders_after_switch(self):
        template = self.template()
        before = str(template)

        template.replace_table(self.base, self.next_table)

        # Deriving a new target must not mutate the shared template.
        self.assertEqual(before, str(template))
        self.assertEqual(
            'UPDATE "base" SET "amount"="base"."amount"+"delta"."amount" FROM "delta" '
            'WHERE "base"."id"="delta"."id"',
            str(template),
        )

    def test_two_distinct_targets_derive_from_one_template(self):
        template = self.template()

        switched_to_next = template.replace_table(self.base, self.next_table)
        switched_to_other = template.replace_table(self.base, self.other)

        self.assertEqual(
            'UPDATE "next" SET "amount"="next"."amount"+"delta"."amount" FROM "delta" '
            'WHERE "next"."id"="delta"."id"',
            str(switched_to_next),
        )
        self.assertEqual(
            'UPDATE "other" SET "amount"="other"."amount"+"delta"."amount" FROM "delta" '
            'WHERE "other"."id"="delta"."id"',
            str(switched_to_other),
        )
        # Rendering order must not leak a previous switch into the next derivation.
        self.assertNotIn('"next"', str(switched_to_other))
        self.assertNotIn('"other"', str(switched_to_next))


class UpdateFromReplaceTableSQLiteTests(unittest.TestCase):
    base = Table("base")
    next_table = Table("next")
    delta = Table("delta")
    extra = Table("extra", alias="ex")

    def connect_with_seed_data(self):
        connection = sqlite3.connect(":memory:")
        cursor = connection.cursor()
        cursor.execute("CREATE TABLE base (id INTEGER, amount INTEGER)")
        cursor.execute("CREATE TABLE next (id INTEGER, amount INTEGER)")
        cursor.execute("CREATE TABLE delta (id INTEGER, amount INTEGER)")
        cursor.execute("CREATE TABLE extra (id INTEGER, bump INTEGER)")
        # Deliberately distinct values so predicates can only pass when they read
        # the intended target table.
        cursor.executemany("INSERT INTO base VALUES (?, ?)", [(1, 2), (2, 9)])
        cursor.executemany("INSERT INTO next VALUES (?, ?)", [(1, 6), (2, 7)])
        cursor.executemany("INSERT INTO delta VALUES (?, ?)", [(1, 3), (2, 30)])
        cursor.executemany("INSERT INTO extra VALUES (?, ?)", [(1, 10), (2, 100)])
        connection.commit()
        return connection

    def template(self):
        return (
            Query.update(self.base)
            .set(self.base.amount, self.base.amount + self.delta.amount)
            .from_(self.delta)
            .where(self.base.id == self.delta.id)
        )

    def filtered_template(self):
        # Only update rows whose target still holds the old value, joining an
        # independent aliased source alongside the delta table.
        return (
            Query.update(self.base)
            .set(self.base.amount, self.base.amount + self.delta.amount + self.extra.bump)
            .from_(self.delta)
            .from_(self.extra)
            .where(
                (self.base.id == self.delta.id)
                & (self.extra.id == self.base.id)
                & (self.base.amount < 5)
            )
        )

    def test_switching_target_only_updates_next_partition(self):
        switched = self.template().replace_table(self.base, self.next_table)
        self.assertEqual(
            'UPDATE "next" SET "amount"="next"."amount"+"delta"."amount" FROM "delta" '
            'WHERE "next"."id"="delta"."id"',
            str(switched),
        )

        connection = self.connect_with_seed_data()
        try:
            cursor = connection.cursor()
            rowcount = cursor.execute(str(switched)).rowcount
            connection.commit()

            self.assertEqual(2, rowcount)
            # next: 6 + 3 = 9 for id=1; the base partition keeps its old value 2.
            self.assertEqual((9,), cursor.execute("SELECT amount FROM next WHERE id=1").fetchone())
            self.assertEqual((2,), cursor.execute("SELECT amount FROM base WHERE id=1").fetchone())
        finally:
            connection.close()

    def test_original_template_still_executes_against_base(self):
        template = self.template()
        # Render a switched variant first to prove the template is not carried over.
        template.replace_table(self.base, self.next_table)

        connection = self.connect_with_seed_data()
        try:
            cursor = connection.cursor()
            rowcount = cursor.execute(str(template)).rowcount
            connection.commit()

            self.assertEqual(2, rowcount)
            # base: 2 + 3 = 5 for id=1; next stays at its seed value 6.
            self.assertEqual((5,), cursor.execute("SELECT amount FROM base WHERE id=1").fetchone())
            self.assertEqual((6,), cursor.execute("SELECT amount FROM next WHERE id=1").fetchone())
        finally:
            connection.close()

    def test_old_value_filter_reads_switched_target(self):
        switched = self.filtered_template().replace_table(self.base, self.next_table)
        self.assertEqual(
            'UPDATE "next" SET "amount"="next"."amount"+"delta"."amount"+"ex"."bump" '
            'FROM "delta","extra" "ex" WHERE "next"."id"="delta"."id" AND "ex"."id"="next"."id" '
            'AND "next"."amount"<5',
            str(switched),
        )

        connection = self.connect_with_seed_data()
        try:
            cursor = connection.cursor()
            # Both next rows (6 and 7) fail the old-value check (< 5), so nothing moves.
            rowcount = cursor.execute(str(switched)).rowcount
            connection.commit()

            self.assertEqual(0, rowcount)
            self.assertEqual([(1, 6), (2, 7)], cursor.execute("SELECT * FROM next ORDER BY id").fetchall())
        finally:
            connection.close()

    def test_old_value_filter_reads_base_and_keeps_delta_local_join(self):
        template = self.filtered_template()

        connection = self.connect_with_seed_data()
        try:
            cursor = connection.cursor()
            rowcount = cursor.execute(str(template)).rowcount
            connection.commit()

            # Only base id=1 holds the old value (2 < 5): 2 + delta 3 + extra 10 = 15.
            self.assertEqual(1, rowcount)
            self.assertEqual((15,), cursor.execute("SELECT amount FROM base WHERE id=1").fetchone())
            # base id=2 (amount 9) fails the old-value predicate, so delta's 30 and
            # extra's 100 never leak into it through a cross-partition match.
            self.assertEqual((9,), cursor.execute("SELECT amount FROM base WHERE id=2").fetchone())
            # The next partition is never touched by a query targeting base.
            self.assertEqual([(1, 6), (2, 7)], cursor.execute("SELECT * FROM next ORDER BY id").fetchall())
        finally:
            connection.close()
