from __future__ import annotations

import sqlite3

import pytest

import ibis
import ibis.common.exceptions as com
import ibis.expr.operations as ops
from ibis.backends.sql.binding import Binding, Bindings
from ibis.backends.sql.compilers import duckdb, postgres, sqlite


@pytest.fixture
def params_and_expr():
    a = ibis.param("int64")
    b = ibis.param("int64")
    t = ibis.table({"x": "int64"}, name="t")
    expr = t.select(diff=b - a, inc=a + a)
    return a, b, expr


def test_layout_deduplicates_repeated_identity(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())

    # `a` is referenced three times in the SQL, but the graph only contains
    # the two distinct parameter identities
    assert set(expr.op().find(ops.ScalarParameter, ordered=True)) == {
        a.op(),
        b.op(),
    }
    assert len(layout) == 2
    assert layout.params == (b.op(), a.op())


def test_layout_is_identity_keyed(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())

    assert layout.index_of(b.op()) == 0
    assert layout.index_of(a.op()) == 1
    assert layout.name_of(b.op()) != layout.name_of(a.op())


def test_same_display_name_does_not_collide(params_and_expr, monkeypatch):
    a, b, expr = params_and_expr
    monkeypatch.setattr(
        ops.ScalarParameter, "name", property(lambda self: "limit")
    )

    layout = Bindings.from_expr(expr.op())
    assert a.op() is not b.op()
    assert layout.names == ("limit", "limit_1")

    bound = layout.bind({a: 4, b: 9})
    assert bound.named() == {"limit": 9, "limit_1": 4}


def test_bind_is_reusable_without_mutation(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())

    first = layout.bind({a: 4, b: 9})
    second = layout.bind({a: 40, b: 90})

    # the template keeps its stable layout; values differ
    assert first.names == second.names == layout.names
    assert first.unique_positional() == (9, 4)
    assert second.unique_positional() == (90, 40)


def test_missing_value_is_reported_by_name(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())

    with pytest.raises(com.IbisInputError, match=layout.name_of(b.op())):
        layout.bind({a: 4})


def test_bad_type_points_at_the_broken_parameter(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())

    with pytest.raises(com.IbisTypeError) as exc_info:
        layout.bind({a: "not-an-int", b: 9})

    message = str(exc_info.value)
    assert layout.name_of(a.op()) in message
    assert "not-an-int" in message


def test_null_binding_is_allowed(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())
    bound = layout.bind({a: None, b: 9})
    assert bound.named()[layout.name_of(a.op())] is None


def test_bind_accepts_expr_operation_and_name_keys(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())
    name_a = layout.name_of(a.op())
    name_b = layout.name_of(b.op())

    by_expr = layout.bind({a: 1, b: 2})
    by_op = layout.bind({a.op(): 3, b.op(): 4})
    by_name = layout.bind({name_a: 5, name_b: 6})

    assert by_expr.named() == {name_a: 1, name_b: 2}
    assert by_op.named() == {name_a: 3, name_b: 4}
    assert by_name.named() == {name_a: 5, name_b: 6}


def test_bind_unknown_name_raises(params_and_expr):
    a, b, expr = params_and_expr
    layout = Bindings.from_expr(expr.op())
    with pytest.raises(com.IbisInputError, match="Unknown parameter name"):
        layout.bind({"does_not_exist": 1})


def test_binding_standalone_normalizes():
    param = ibis.param("int64").op()
    binding = Binding(param, name="p", index=0)
    assert binding.bind("7").value == 7
    with pytest.raises(com.IbisTypeError):
        binding.bind("nope")


def test_positional_placeholders_for_sqlite(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler
    query = compiler.to_sqlglot(expr)
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)

    # b once and a three times -> four anonymous qmark placeholders
    assert sql.count("?") == 4
    layout = compiler.bindings

    bound = layout.bind({a: 4, b: 9})
    # one value per placeholder occurrence (a appears twice)
    assert bound.positional() == (9, 4, 4, 4)


def test_named_placeholders_for_postgres(params_and_expr):
    a, b, expr = params_and_expr
    compiler = postgres.compiler
    query = compiler.to_sqlglot(expr)
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)

    layout = compiler.bindings
    name_a = layout.name_of(a.op())
    name_b = layout.name_of(b.op())
    assert f"%({name_b})s" in sql
    assert sql.count(f"%({name_a})s") == 3

    bound = layout.bind({a: 4, b: 9})
    assert bound.named() == {name_b: 9, name_a: 4}


def test_duckdb_uses_dollar_named_placeholders(params_and_expr):
    a, b, expr = params_and_expr
    compiler = duckdb.compiler
    query = compiler.to_sqlglot(expr)
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)
    layout = compiler.bindings
    assert f"${layout.name_of(b.op())}" in sql


def test_sqlite_driver_positional_execution(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler
    query = compiler.to_sqlglot(expr)
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)
    layout = compiler.bindings

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t (x) VALUES (1)")

    bound = layout.bind({a: 4, b: 9})
    (diff, inc), = con.execute(sql, bound.positional()).fetchall()
    assert (diff, inc) == (5, 8)

    # rebind with new values against the unchanged SQL text
    rebound = layout.bind({a: 40, b: 90})
    (diff, inc), = con.execute(sql, rebound.positional()).fetchall()
    assert (diff, inc) == (50, 80)


def test_sqlite_driver_named_execution(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler
    # keep names in the text by bypassing the positional renderer
    named_sql = compiler.to_sqlglot(expr).sql(dialect=compiler.dialect)
    layout = compiler.bindings

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t (x) VALUES (1)")

    bound = layout.bind({a: 4, b: 9})
    (diff, inc), = con.execute(named_sql, bound.named()).fetchall()
    assert (diff, inc) == (5, 8)


def test_fully_bound_compiles_to_literals(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler
    query = compiler.to_sqlglot(expr, params={a: 4, b: 9})
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)

    assert "?" not in sql
    assert "9 - 4" in sql
    assert "4 + 4" in sql


def test_partial_binding_inlines_and_keeps_remaining_placeholder(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler
    query = compiler.to_sqlglot(expr, params={a: 4})
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)

    # a is inlined, only b survives as a single placeholder
    assert "4" in sql
    assert sql.count("?") == 1
    layout = compiler.bindings
    assert layout.params == (b.op(),)

    bound = layout.bind({b: 9})
    assert bound.positional() == (9,)


def test_dialect_without_inline_placeholders_rejects_unbound(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler
    cls = type(compiler)
    cls.supports_inline_placeholders = False
    try:
        with pytest.raises(com.UnboundExpressionError):
            compiler.to_sqlglot(expr)
        # supplying every value still works under the old contract
        query = compiler.to_sqlglot(expr, params={a: 4, b: 9})
        assert "?" not in query.sql(dialect=compiler.dialect)
    finally:
        cls.supports_inline_placeholders = True


def test_task_scenario_difference_self_add_and_reuse():
    # position A -> 4, position B -> 9; output B - A and A + A
    a = ibis.param("int64")
    b = ibis.param("int64")
    table = ibis.table({"x": "int64"}, name="t")
    expr = table.select(diff=b - a, self_add=a + a)

    compiler = sqlite.compiler
    query = compiler.to_sqlglot(expr)
    sql = compiler.render_sql(query).sql(dialect=compiler.dialect)
    layout = compiler.bindings

    # two distinct identities even if their display names were identical
    assert len(layout) == 2
    assert layout.index_of(a.op()) != layout.index_of(b.op())

    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (1)")

    first = layout.bind({a: 4, b: 9})
    (diff, self_add), = con.execute(sql, first.positional()).fetchall()
    assert (diff, self_add) == (5, 8)

    # reuse the unchanged SQL template with different values
    second = layout.bind({a: 10, b: 25})
    (diff, self_add), = con.execute(sql, second.positional()).fetchall()
    assert (diff, self_add) == (15, 20)

    # NULL keeps consistent semantics in both binding styles
    null_bound = layout.bind({a: None, b: 9})
    (diff, self_add), = con.execute(sql, null_bound.positional()).fetchall()
    assert (diff, self_add) == (None, None)


def test_layout_is_stable_across_recompilations(params_and_expr):
    a, b, expr = params_and_expr
    compiler = sqlite.compiler

    names_seen = []
    sql_seen = []
    for _ in range(3):
        query = compiler.to_sqlglot(expr)
        sql_seen.append(compiler.render_sql(query).sql("sqlite"))
        names_seen.append(compiler.bindings.names)

    assert names_seen[0] == names_seen[1] == names_seen[2]
    assert sql_seen[0] == sql_seen[1] == sql_seen[2]
