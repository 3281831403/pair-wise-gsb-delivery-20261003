from __future__ import annotations

import sqlite3

import pytest

import ibis
import ibis.common.exceptions as com
from ibis import _

pytestmark = pytest.mark.core


ROWS = [("North", 2), (None, 4)]
EXPECTED = [[None, 4, 0], ["North", 2, 0], [None, 6, 1]]


def _sqlite_execute(expr, rows, *, table="o", ddl="region text, value integer"):
    sql = str(ibis.to_sql(expr, dialect="sqlite"))
    con = sqlite3.connect(":memory:")
    try:
        con.execute(f"create table {table}({ddl})")
        columns = ddl.split(", ")
        placeholders = ", ".join("?" for _ in columns)
        con.executemany(
            f"insert into {table} values ({placeholders})", rows
        )
        cur = con.execute(sql)
        names = [description[0] for description in cur.description]
        result = [list(row) for row in cur.fetchall()]
        return sql, names, result
    finally:
        con.close()


def _table():
    return ibis.table({"region": "string", "value": "int64"}, name="o")


def test_grouping_sets_canonical_acceptance():
    """The deciding report scenario: region subtotals plus the grand total."""
    t = _table()
    expr = t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []])

    assert list(expr.schema().names) == ["region", "total", "region_grouping"]
    assert expr.schema()["region"].is_string()
    assert expr.schema()["total"].is_int64()
    assert expr.schema()["region_grouping"].is_int64()

    sql, columns, result = _sqlite_execute(expr, ROWS)
    assert columns == ["region", "total", "region_grouping"]
    assert result == EXPECTED
    assert "UNION ALL" in sql.upper()


def test_grouping_sets_matches_gsb_probe_contract():
    """Reproduce the exact values/positions of the critical ibis-03 case."""
    t = _table()
    expr = t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []])

    sql = str(ibis.to_sql(expr, dialect="sqlite"))
    db = sqlite3.connect(":memory:")
    db.execute("create table o(region, value)")
    db.executemany("insert into o values(?,?)", ROWS)
    observed = [list(row) for row in db.execute(sql)]
    db.close()

    assert observed == [[None, 4, 0], ["North", 2, 0], [None, 6, 1]]
    # The real NULL-region group and the synthetic grand-total NULL slot are
    # the same SQL NULL but carry different grouping flags.
    assert observed[0][0] is None and observed[0][2] == 0
    assert observed[2][0] is None and observed[2][2] == 1


def test_grouping_sets_via_grouped_table_entry():
    t = _table()
    expr = t.group_by("region").aggregate(
        total=t.value.sum(), grouping_sets=[["region"], []]
    )
    _, columns, result = _sqlite_execute(expr, ROWS)
    assert columns == ["region", "total", "region_grouping"]
    assert result == EXPECTED


def test_grouping_flag_selects_real_null_group_vs_grand_total():
    t = _table()
    expr = t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []])

    _, _, real_groups = _sqlite_execute(
        expr.filter(expr.region_grouping == 0), ROWS
    )
    assert sorted((str(row[0]), row[1]) for row in real_groups) == [
        ("None", 4),
        ("North", 2),
    ]

    _, _, grand_total = _sqlite_execute(
        expr.filter(expr.region_grouping == 1), ROWS
    )
    assert grand_total == [[None, 6, 1]]


def test_grouping_sets_empty_input_preserves_sql_aggregate_semantics():
    t = _table()

    sum_expr = t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []])
    _, _, result = _sqlite_execute(sum_expr, [])
    # Grand-total SUM over zero rows is NULL; the region set yields no rows,
    # so no phantom region subtotal appears.
    assert result == [[None, None, 1]]

    count_expr = t.aggregate(n=t.value.count(), grouping_sets=[["region"], []])
    _, _, result = _sqlite_execute(count_expr, [])
    assert result == [[None, 0, 1]]

    _, _, one_row = _sqlite_execute(
        t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []]),
        [("North", 2)],
    )
    assert one_row == [["North", 2, 0], [None, 2, 1]]


def test_grouping_sets_deduplicates_equivalent_declarations():
    t = _table()
    expr = t.aggregate(
        total=t.value.sum(),
        grouping_sets=[["region"], ["region"], [], ["region"]],
    )
    sql, _, result = _sqlite_execute(expr, ROWS)
    assert result == EXPECTED
    assert sql.upper().count("UNION ALL") == 1

    wide = ibis.table(
        {"region": "string", "channel": "string", "value": "int64"},
        name="o2",
    )
    rows = [("North", "web", 2), (None, "web", 4), ("North", None, 3)]
    expr = wide.aggregate(
        total=wide.value.sum(),
        grouping_sets=[
            ["region", "channel"],
            ["channel", "region"],
            ["region"],
            [],
        ],
    )
    sql, columns, result = _sqlite_execute(
        expr,
        rows,
        table="o2",
        ddl="region text, channel text, value integer",
    )
    assert sql.upper().count("UNION ALL") == 2
    assert columns == [
        "region",
        "channel",
        "total",
        "region_grouping",
        "channel_grouping",
    ]
    assert {(row[3], row[4]) for row in result} == {(0, 0), (0, 1), (1, 1)}
    region_only = sorted(
        (str(row[0]), str(row[1]), row[2])
        for row in result
        if row[3] == 0 and row[4] == 1
    )
    assert region_only == [("None", "None", 4), ("North", "None", 5)]
    assert [row for row in result if row[3] == 1 and row[4] == 1] == [
        [None, None, 9, 1, 1]
    ]


def test_grouping_sets_declaration_order_is_preserved():
    t = _table()
    expr = t.aggregate(total=t.value.sum(), grouping_sets=[[], ["region"]])
    _, _, result = _sqlite_execute(expr, ROWS)
    # The grand-total set is declared first here, so its branch comes first.
    assert result == [[None, 6, 1], [None, 4, 0], ["North", 2, 0]]


def test_grouping_sets_propagate_source_filter_and_having():
    t = _table()
    filtered = t.filter(t.value > 2)
    expr = filtered.aggregate(
        total=filtered.value.sum(), grouping_sets=[["region"], []]
    )
    _, _, result = _sqlite_execute(expr, ROWS)
    assert result == [[None, 4, 0], [None, 4, 1]]

    having_expr = t.aggregate(
        total=t.value.sum(),
        having=[t.value.sum() > 5],
        grouping_sets=[["region"], []],
    )
    _, _, result = _sqlite_execute(having_expr, ROWS)
    assert result == [[None, 6, 1]]


def test_aggregate_without_grouping_sets_is_unchanged():
    t = _table()
    expr = t.group_by("region").aggregate(total=t.value.sum())
    sql, columns, result = _sqlite_execute(expr, ROWS)
    assert columns == ["region", "total"]
    assert result == [[None, 4], ["North", 2]]
    assert "UNION" not in sql.upper()

    plain = t.aggregate(total=t.value.sum())
    assert "UNION" not in str(ibis.to_sql(plain, dialect="sqlite")).upper()
    assert list(plain.schema().names) == ["total"]


@pytest.mark.parametrize(
    ("flags", "expected_names", "expected_last_value"),
    [
        (False, ["region", "total"], None),
        ("grouping", ["region", "total", "grouping"], 1),
        ({"region": "level"}, ["region", "total", "level"], 1),
        (["rg"], ["region", "total", "rg"], 1),
        (None, ["region", "total", "region_grouping"], 1),
    ],
)
def test_grouping_flags_options(flags, expected_names, expected_last_value):
    t = _table()
    expr = t.aggregate(
        total=t.value.sum(), grouping_sets=[["region"], []], grouping_flags=flags
    )
    assert list(expr.schema().names) == expected_names
    _, columns, result = _sqlite_execute(expr, ROWS)
    assert columns == expected_names
    if expected_last_value is not None:
        assert result[-1][-1] == expected_last_value


def test_grouping_flags_string_requires_single_dimension():
    wide = ibis.table(
        {"region": "string", "channel": "string", "value": "int64"}, name="o2"
    )
    with pytest.raises(com.IbisInputError, match="single grouping dimension"):
        wide.aggregate(
            total=wide.value.sum(),
            grouping_sets=[["region", "channel"], []],
            grouping_flags="grouping",
        )


def test_grouping_sets_accept_tuples_and_deferred_keys():
    t = _table()
    tuple_expr = t.aggregate(
        total=t.value.sum(), grouping_sets=[("region",), ()]
    )
    _sql, _cols, result = _sqlite_execute(tuple_expr, ROWS)
    assert result == EXPECTED

    flat_expr = t.aggregate(total=t.value.sum(), grouping_sets=["region"])
    _sql, columns, result = _sqlite_execute(flat_expr, ROWS)
    assert columns == ["region", "total", "region_grouping"]
    assert result == [[None, 4, 0], ["North", 2, 0]]

    deferred_expr = t.aggregate(
        total=t.value.sum(), grouping_sets=[[_.region], []]
    )
    _sql, _cols, result = _sqlite_execute(deferred_expr, ROWS)
    assert result == EXPECTED


def test_single_empty_set_is_just_grand_total():
    t = _table()
    expr = t.aggregate(total=t.value.sum(), grouping_sets=[[]])
    assert list(expr.schema().names) == ["total"]
    _, columns, result = _sqlite_execute(expr, ROWS)
    assert columns == ["total"]
    assert result == [[6]]


@pytest.mark.parametrize(
    "declaration",
    [
        [],
        "region",
        [["region"], "nope"],
        123,
        [["region"], 7],
    ],
)
def test_grouping_sets_invalid_declaration(declaration):
    t = _table()
    with pytest.raises(com.IbisInputError):
        t.aggregate(total=t.value.sum(), grouping_sets=declaration)


def test_grouping_flag_name_collision_is_rejected():
    t = _table()
    with pytest.raises(com.IbisInputError, match="conflicts"):
        t.aggregate(
            region_grouping=t.value.sum(), grouping_sets=[["region"], []]
        )


def test_duplicate_flag_names_are_rejected():
    wide = ibis.table(
        {"region": "string", "channel": "string", "value": "int64"}, name="o2"
    )
    with pytest.raises(com.IbisInputError, match="unique"):
        wide.aggregate(
            total=wide.value.sum(),
            grouping_sets=[["region", "channel"], []],
            grouping_flags=["same", "same"],
        )


def test_grouping_sets_plan_is_a_table_expression():
    t = _table()
    expr = t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []])
    assert isinstance(expr, ibis.expr.types.Table)
    assert isinstance(expr.op(), ibis.expr.operations.Union)


def test_normalize_grouping_sets_dedupes_order_independently():
    from ibis.expr.types.grouping_sets import normalize_grouping_sets

    t = ibis.table({"region": "string", "channel": "string"}, name="o")
    normalized = normalize_grouping_sets(
        t, [["region", "channel"], ["channel", "region"], ["region"]]
    )
    assert [dimension.name for dimension in normalized.dimensions] == [
        "region",
        "channel",
    ]
    assert normalized.sets == (("region", "channel"), ("region",))
    assert normalized.flag_names == ("region_grouping", "channel_grouping")


def test_grouping_sets_result_supports_further_projection_and_filter():
    t = _table()
    expr = (
        t.aggregate(total=t.value.sum(), grouping_sets=[["region"], []])
        .filter(_.region_grouping == 1)
        .select("region", "total")
    )
    _sql, columns, result = _sqlite_execute(expr, ROWS)
    assert columns == ["region", "total"]
    assert result == [[None, 6]]
