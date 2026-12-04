from __future__ import annotations

import sqlite3

import pytest

import ibis
from ibis.backends.sql.compilers.sqlite import SQLiteCompiler
from ibis.config import options


@pytest.fixture
def compiler():
    return SQLiteCompiler()


@pytest.fixture
def cursor():
    connection = sqlite3.connect(":memory:")
    cur = connection.cursor()
    cur.execute("CREATE TABLE t (x INTEGER, label TEXT)")
    cur.executemany(
        "INSERT INTO t VALUES (?, ?)", [(2, "a"), (5, "b")]
    )
    connection.commit()
    yield cur
    connection.close()


@pytest.fixture
def shared_base():
    t = ibis.table({"x": "int64", "label": "string"}, name="t")
    # a common, non-trivial cleaning step reused by every downstream branch
    return t.mutate(tag=ibis.literal("v-") + t.label.cast("string"))


def compile_sql(compiler, expr):
    return compiler.translate(expr.op(), params={}).sql(dialect="sqlite")


def test_disabled_by_default_leaves_sql_unchanged(compiler, shared_base):
    asc = shared_base.order_by(shared_base.x.asc()).limit(1)
    desc = shared_base.order_by(shared_base.x.desc()).limit(1)

    assert options.sql.reuse_identical_relations is False
    sql = compile_sql(compiler, ibis.union(asc, desc))
    # without the optimization the cleaning projection is inlined twice and
    # no common table expression is generated
    assert "WITH" not in sql
    assert sql.count("v-") == 2


def test_shares_common_cleaning_between_ordered_branches(
    compiler, cursor, shared_base
):
    asc = (
        shared_base.order_by(shared_base.x.asc())
        .limit(1)
        .mutate(source=ibis.literal("asc"))
    )
    desc = (
        shared_base.order_by(shared_base.x.desc())
        .limit(1)
        .mutate(source=ibis.literal("desc"))
    )
    expr = ibis.union(asc, desc)

    baseline = compile_sql(compiler, expr)

    options.sql.reuse_identical_relations = True
    try:
        optimized = compile_sql(compiler, expr)
    finally:
        options.sql.reuse_identical_relations = False

    # the cleaning projection is hoisted into a single shared CTE and the two
    # branches keep their own independent ordering
    assert optimized.startswith("WITH")
    assert optimized.count("v-") == 1
    assert "ASC" in optimized and "DESC" in optimized

    # equivalence is judged from the produced rows, not from execution time
    assert cursor.execute(baseline).fetchall() == cursor.execute(optimized).fetchall()
    assert cursor.execute(optimized).fetchall() == [
        (2, "a", "v-a", "asc"),
        (5, "b", "v-b", "desc"),
    ]


def test_equivalent_limit_branches_are_reused_despite_alias(
    compiler, cursor, shared_base
):
    plain = shared_base.order_by(shared_base.x.asc()).limit(1)
    # the wrapping alias must not cause the identical computation to be expanded
    aliased = shared_base.order_by(shared_base.x.asc()).limit(1).alias("wrapped")
    expr = ibis.union(plain, aliased)

    options.sql.reuse_identical_relations = True
    try:
        sql = compile_sql(compiler, expr)
    finally:
        options.sql.reuse_identical_relations = False

    rows = cursor.execute(sql).fetchall()
    assert rows == [(2, "a", "v-a"), (2, "a", "v-a")]


@pytest.mark.parametrize(
    ("build_left", "build_right"),
    [
        # different limit counts are not the same relation
        (lambda b: b.limit(1), lambda b: b.limit(2)),
        # different predicates are not the same relation
        (lambda b: b.filter(b.x == 2), lambda b: b.filter(b.x == 5)),
    ],
)
def test_non_equivalent_branches_remain_independent(
    compiler, cursor, shared_base, build_left, build_right
):
    expr = ibis.union(build_left(shared_base), build_right(shared_base))

    baseline = compile_sql(compiler, expr)
    options.sql.reuse_identical_relations = True
    try:
        optimized = compile_sql(compiler, expr)
    finally:
        options.sql.reuse_identical_relations = False

    assert cursor.execute(baseline).fetchall() == cursor.execute(optimized).fetchall()


def test_different_filters_share_only_the_cleaned_base(
    compiler, cursor, shared_base
):
    expr = ibis.union(
        shared_base.filter(shared_base.x == 2),
        shared_base.filter(shared_base.x == 5),
    )

    options.sql.reuse_identical_relations = True
    try:
        sql = compile_sql(compiler, expr)
    finally:
        options.sql.reuse_identical_relations = False

    # one shared base CTE, two independent WHERE clauses on top of it
    assert sql.count("WITH") == 1
    assert sql.count("WHERE") == 2
    assert cursor.execute(sql).fetchall() == [
        (2, "a", "v-a"),
        (5, "b", "v-b"),
    ]


def test_single_branch_query_does_not_gain_a_cte(compiler, shared_base):
    expr = shared_base.order_by(shared_base.x.asc()).limit(1)

    options.sql.reuse_identical_relations = True
    try:
        sql = compile_sql(compiler, expr)
    finally:
        options.sql.reuse_identical_relations = False

    assert "WITH" not in sql
