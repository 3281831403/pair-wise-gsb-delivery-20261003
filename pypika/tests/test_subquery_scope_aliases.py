import sqlite3
import unittest

from pypika import Query, Table, Tables


class SubqueryScopeAliasTests(unittest.TestCase):
    """One unnamed subquery template used by several outer queries keeps its own name per scope."""

    table_a, table_b, table_c, table_d, table_e = Tables("a", "b", "c", "d", "e")

    def setUp(self):
        self.subquery = Query.from_(self.table_b).select(self.table_b.x, self.table_b.y)

    def test_unnamed_subquery_used_alone(self):
        query = Query.from_(self.subquery).select(self.subquery.x)

        self.assertEqual('SELECT "sq0"."x" FROM (SELECT "x","y" FROM "b") "sq0"', str(query))

    def test_unnamed_subquery_keeps_no_alias_of_its_own(self):
        Query.from_(self.subquery).select(self.subquery.x)

        self.assertIsNone(self.subquery.alias)

    def test_second_outer_query_does_not_reuse_the_taken_name(self):
        Query.from_(self.subquery).select(self.subquery.x)

        occupancy = Query.from_(self.table_c).select(self.table_c.z, self.table_c.w)
        query = (
            Query.from_(occupancy)
            .select(occupancy.z)
            .join(self.subquery)
            .on(occupancy.z == self.subquery.x)
            .select(self.subquery.x)
        )

        self.assertEqual(
            'SELECT "sq0"."z","sq1"."x" FROM (SELECT "z","w" FROM "c") "sq0" '
            'JOIN (SELECT "x","y" FROM "b") "sq1" ON "sq0"."z"="sq1"."x"',
            str(query),
        )

    def test_both_outer_queries_distinguish_their_sources(self):
        alone = Query.from_(self.subquery).select(self.subquery.x)

        occupancy = Query.from_(self.table_c).select(self.table_c.z, self.table_c.w)
        joined = (
            Query.from_(occupancy)
            .select(occupancy.z)
            .join(self.subquery)
            .on(occupancy.z == self.subquery.x)
            .select(self.subquery.x)
        )

        self.assertEqual('SELECT "sq0"."x" FROM (SELECT "x","y" FROM "b") "sq0"', str(alone))
        self.assertIn('JOIN (SELECT "x","y" FROM "b") "sq1"', str(joined))
        self.assertIn('"sq1"."x"', str(joined))
        # sq0 is the occupancy subquery: its projection, its FROM alias and its join criterion.
        self.assertEqual(3, str(joined).count('"sq0"'))

    def test_render_order_does_not_matter(self):
        alone = Query.from_(self.subquery).select(self.subquery.x)

        occupancy = Query.from_(self.table_c).select(self.table_c.z, self.table_c.w)
        joined = (
            Query.from_(occupancy)
            .select(occupancy.z)
            .join(self.subquery)
            .on(occupancy.z == self.subquery.x)
            .select(self.subquery.x)
        )

        joined_first = (str(joined), str(alone))
        alone_first = (str(alone), str(joined))

        self.assertEqual(alone_first[0], joined_first[1])
        self.assertEqual(alone_first[1], joined_first[0])

    def test_render_is_repeatable(self):
        alone = Query.from_(self.subquery).select(self.subquery.x)
        joined = (
            Query.from_(self.table_c)
            .select(self.table_c.z)
            .join(self.subquery)
            .on(self.table_c.z == self.subquery.x)
            .select(self.subquery.x)
        )

        first = str(joined)
        str(alone)
        str(joined)
        str(alone)

        self.assertEqual(first, str(joined))
        self.assertEqual('SELECT "sq0"."x" FROM (SELECT "x","y" FROM "b") "sq0"', str(alone))

    def test_derived_outer_query_embeds_field_bindings_in_its_own_layer(self):
        occupancy = Query.from_(self.table_c).select(self.table_c.z, self.table_c.w)
        joined = (
            Query.from_(occupancy)
            .select(occupancy.z)
            .join(self.subquery)
            .on(occupancy.z == self.subquery.x)
            .select(self.subquery.x)
        )
        derived = joined.where(occupancy.z > 10).where(self.subquery.y == 20)

        self.assertIn('WHERE "sq0"."z">10 AND "sq1"."y"=20', str(derived))

        layer3 = Query.from_(derived).select(derived.z, derived.x)

        self.assertEqual(
            'SELECT "sq2"."z","sq2"."x" FROM ('
            'SELECT "sq0"."z","sq1"."x" FROM (SELECT "z","w" FROM "c") "sq0" '
            'JOIN (SELECT "x","y" FROM "b") "sq1" ON "sq0"."z"="sq1"."x" '
            'WHERE "sq0"."z">10 AND "sq1"."y"=20'
            ') "sq2"',
            str(layer3),
        )
        self.assertEqual(
            'SELECT "sq0"."z","sq1"."x" FROM (SELECT "z","w" FROM "c") "sq0" '
            'JOIN (SELECT "x","y" FROM "b") "sq1" ON "sq0"."z"="sq1"."x"',
            str(joined),
        )

    def test_same_explicit_name_at_different_levels(self):
        inner = Query.from_(self.table_d).select(self.table_d.v).as_("layer")
        middle = Query.from_(inner).select(inner.v)
        outer = Query.from_(middle.as_("layer")).select(middle.as_("layer").v)

        self.assertEqual(
            'SELECT "layer"."v" FROM (SELECT "layer"."v" FROM (SELECT "v" FROM "d") "layer") "layer"',
            str(outer),
        )

    def test_two_explicit_aliases_of_the_same_template(self):
        left = self.subquery.as_("left_s")
        right = self.subquery.as_("right_s")

        left_query = Query.from_(left).select(left.x)
        right_query = Query.from_(right).select(right.y)

        self.assertEqual('SELECT "left_s"."x" FROM (SELECT "x","y" FROM "b") "left_s"', str(left_query))
        self.assertEqual('SELECT "right_s"."y" FROM (SELECT "x","y" FROM "b") "right_s"', str(right_query))
        self.assertIsNone(self.subquery.alias)
        self.assertEqual("left_s", left.alias)
        self.assertEqual("right_s", right.alias)

    def test_automatic_name_does_not_take_a_siblings_explicit_name(self):
        sibling0 = Query.from_(self.table_d).select(self.table_d.v).as_("sq0")
        sibling1 = Query.from_(self.table_e).select(self.table_e.w).as_("sq1")

        query = (
            Query.from_(sibling0)
            .select(sibling0.v)
            .join(self.subquery)
            .on(sibling0.v == self.subquery.x)
            .select(self.subquery.x)
            .join(sibling1)
            .on(sibling1.w == self.subquery.y)
        )

        sql = str(query)

        self.assertIn('FROM (SELECT "v" FROM "d") "sq0"', sql)
        self.assertIn('JOIN (SELECT "w" FROM "e") "sq1"', sql)
        self.assertIn('JOIN (SELECT "x","y" FROM "b") "sq2"', sql)
        self.assertEqual("sq0", sibling0.alias)
        self.assertEqual("sq1", sibling1.alias)
        self.assertIsNone(self.subquery.alias)

    def test_set_operation_template_gets_its_own_name_per_scope(self):
        union = Query.from_(self.table_b).select(self.table_b.x).union(Query.from_(self.table_b).select(self.table_b.x))

        alone = Query.from_(union).select(union.x)

        occupancy = Query.from_(self.table_c).select(self.table_c.z)
        joined = Query.from_(occupancy).select(occupancy.z).join(union).on(occupancy.z == union.x).select(union.x)

        self.assertEqual(
            'SELECT "sq0"."x" FROM ((SELECT "x" FROM "b") UNION (SELECT "x" FROM "b")) "sq0"',
            str(alone),
        )
        self.assertEqual(
            'SELECT "sq0"."z","sq1"."x" FROM (SELECT "z" FROM "c") "sq0" '
            'JOIN ((SELECT "x" FROM "b") UNION (SELECT "x" FROM "b")) "sq1" ON "sq0"."z"="sq1"."x"',
            str(joined),
        )
        self.assertIsNone(union.alias)

    def test_nested_scope_does_not_shadow_an_outer_reference(self):
        template = Query.from_(self.table_b).select(self.table_b.x, self.table_b.y)
        occupancy = Query.from_(self.table_c).select(self.table_c.z, self.table_c.w)

        correlated = Query.from_(template).select(template.x).where(template.y == occupancy.w)
        query = Query.from_(occupancy).select(occupancy.z).where(occupancy.z.isin(correlated))

        self.assertEqual(
            'SELECT "sq0"."z" FROM (SELECT "z","w" FROM "c") "sq0" '
            'WHERE "sq0"."z" IN (SELECT "sq1"."x" FROM (SELECT "x","y" FROM "b") "sq1" '
            'WHERE "sq1"."y"="sq0"."w")',
            str(query),
        )

    def test_explicit_alias_set_after_use_is_a_copy_only(self):
        query = Query.from_(self.subquery).select(self.subquery.x)
        self.subquery.as_("custom")

        self.assertIsNone(self.subquery.alias)
        self.assertEqual('SELECT "sq0"."x" FROM (SELECT "x","y" FROM "b") "sq0"', str(query))

    def test_generated_queries_execute_in_sqlite(self):
        connection = sqlite3.connect(":memory:")
        cursor = connection.cursor()
        cursor.execute("CREATE TABLE b (x INTEGER, y INTEGER)")
        cursor.execute("CREATE TABLE c (z INTEGER, w INTEGER)")
        cursor.executemany("INSERT INTO b VALUES (?,?)", [(1, 10), (2, 20), (9, 90)])
        cursor.executemany("INSERT INTO c VALUES (?,?)", [(1, 30), (2, 40), (3, 50)])

        alone = Query.from_(self.subquery).select(self.subquery.x)
        occupancy = Query.from_(self.table_c).select(self.table_c.z, self.table_c.w)
        joined = (
            Query.from_(occupancy)
            .select(occupancy.z)
            .join(self.subquery)
            .on(occupancy.z == self.subquery.x)
            .select(self.subquery.x)
        )
        derived = joined.where(occupancy.z < 3)
        layer3 = Query.from_(derived).select(derived.z, derived.x)

        cursor.execute(str(alone))
        self.assertEqual([(1,), (2,), (9,)], cursor.fetchall())

        cursor.execute(str(joined))
        self.assertEqual([(1, 1), (2, 2)], cursor.fetchall())

        cursor.execute(str(layer3))
        self.assertEqual([(1, 1), (2, 2)], cursor.fetchall())

        connection.close()
